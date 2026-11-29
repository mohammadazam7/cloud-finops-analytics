"""Which accounts are changing course? A trend status per account, and how late it is.

A forecast answers "what will the total be"; anomaly detection answers "what spiked
today". Neither says that one team's account has been shrinking for a month, which is the
question behind a commitment that will go unused or a budget that will be missed.

For each account, the last ``window`` days of usage cost are compared with the ``window``
days before them:

    level  = for each weekday, the median daily cost on that weekday in the period,
             summed over the week
    change = level of the recent period / level of the earlier period - 1

and the account is ``growing`` or ``shrinking`` when the change passes a threshold, and
``steady`` otherwise. The window is a whole number of weeks so that both periods hold the
same weekdays. The median is used so that a spike of a few days, which is the anomaly
detector's business, does not read as growth and then, a month later, as a decline.

A longer window is steadier and later. ``backtest`` measures both sides of that: it plants
a ramp (an account sliding to a fraction of its spend, or climbing to a multiple) at many
starting days in a history that has none, and counts the days until the status changes,
and separately how often the status is wrong on the untouched history.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pyarrow as pa

from finops_analytics.anomalies import daily_series

STEADY, GROWING, SHRINKING = "steady", "growing", "shrinking"


class AccountError(ValueError):
    """The request cannot be answered from this history."""


@dataclass(frozen=True)
class Settings:
    window: int = 28  # days in each of the two periods; a multiple of 7
    threshold: float = 0.10  # change between the periods that counts as a new course

    def __post_init__(self) -> None:
        if self.window < 7 or self.window % 7:
            raise AccountError("window must be a positive multiple of 7 days")
        if self.threshold <= 0:
            raise AccountError("threshold must be positive")


@dataclass(frozen=True)
class Card:
    account: str
    recent: float  # usage cost in the last ``window`` days
    earlier: float  # usage cost in the ``window`` days before those
    change: float | None  # between the two levels; None when there was no earlier spend
    status: str


def account_series(charges: pa.Table) -> tuple[list[dt.date], dict[str, np.ndarray]]:
    """Daily usage cost per account, on the same rows the anomaly detector reads."""
    days, series = daily_series(charges)
    totals: dict[str, np.ndarray] = defaultdict(lambda: np.zeros(len(days)))
    for (account, _, _), costs in series.items():
        totals[account] += costs
    return days, dict(totals)


def _level(costs: np.ndarray) -> float:
    """Typical cost of one week: the median of each weekday, summed."""
    return float(np.median(costs.reshape(-1, 7), axis=0).sum())


def change(costs: Sequence[float] | np.ndarray, window: int = 28) -> float | None:
    """Change in level between the last ``window`` days and the ``window`` before them."""
    values = np.asarray(costs, dtype=float)
    if len(values) < 2 * window:
        raise AccountError(f"need {2 * window} days of history, have {len(values)}")
    earlier = _level(values[-2 * window : -window])
    return _level(values[-window:]) / earlier - 1 if earlier > 0 else None


def status(costs: Sequence[float] | np.ndarray, settings: Settings | None = None) -> str:
    settings = settings or Settings()
    moved = change(costs, settings.window)
    if moved is None or abs(moved) < settings.threshold:
        return STEADY
    return GROWING if moved > 0 else SHRINKING


def statuses(costs: Sequence[float] | np.ndarray, settings: Settings | None = None) -> list[str]:
    """The status as it would have been read at the end of every day, oldest first.
    Days without two full periods behind them are ``steady``."""
    settings = settings or Settings()
    values = np.asarray(costs, dtype=float)
    first = 2 * settings.window
    return [STEADY] * min(first - 1, len(values)) + [
        status(values[:end], settings) for end in range(first, len(values) + 1)
    ]


def scorecard(charges: pa.Table, settings: Settings | None = None) -> list[Card]:
    """One card per account as of the last day in ``charges``, largest spend first."""
    settings = settings or Settings()
    _, series = account_series(charges)
    cards = [
        Card(
            account,
            float(costs[-settings.window :].sum()),
            float(costs[-2 * settings.window : -settings.window].sum()),
            change(costs, settings.window),
            status(costs, settings),
        )
        for account, costs in series.items()
    ]
    return sorted(cards, key=lambda c: (-c.recent, c.account))


def plant(costs: np.ndarray, onset: int, target: float, ramp: int = 90) -> np.ndarray:
    """A copy of ``costs`` that moves in a straight line from its own level at ``onset``
    to ``target`` times that level ``ramp`` days later, and stays there."""
    if not 0 <= onset < len(costs):
        raise AccountError("onset must be a day inside the history")
    if target < 0 or ramp < 1:
        raise AccountError("target cannot be negative and ramp must be at least one day")
    progress = np.clip((np.arange(len(costs)) - onset) / ramp, 0.0, 1.0)
    return np.asarray(costs * (1 + (target - 1) * progress))


@dataclass(frozen=True)
class Backtest:
    settings: Settings
    target: float
    ramp: int
    trials: int
    found: int  # trials in which the status followed, by two periods after the ramp ended
    median_delay: float | None  # days from onset to the first right status
    slowest_delay: int | None
    change_at_detection: float | None  # median share of the move already made by then
    false_days: float  # share of untouched account-days with a status other than steady


def backtest(
    series: dict[str, np.ndarray],
    settings: Settings | None = None,
    *,
    target: float = 0.3,
    ramp: int = 90,
    onsets: int = 10,
    seed: int = 0,
) -> Backtest:
    """Plant one ramp at a time and count the days until the status follows it.

    Each account gets ``onsets`` ramps, one per copy of its history, starting on days
    drawn with ``seed`` that leave room for two periods before and a full ramp after.
    A status that only turns up more than two periods after the ramp has ended is not
    counted: by then both periods sit on the new level and any change is a coincidence.
    ``false_days`` is read from the histories as they are, on the assumption that they
    hold no lasting change of course; a history that does will make it look worse.
    """
    settings = settings or Settings()
    if target == 1:
        raise AccountError("a target of 1 plants nothing")
    wanted = GROWING if target > 1 else SHRINKING
    rng = np.random.default_rng(seed)
    delays: list[int] = []
    done: list[float] = []
    trials = 0
    wrong = total = 0
    for account in sorted(series):
        costs = series[account]
        first, last = 2 * settings.window, len(costs) - ramp - settings.window
        if last <= first:
            raise AccountError(f"history of {len(costs)} days is too short for this backtest")
        read = statuses(costs, settings)[first:]
        wrong += sum(s != STEADY for s in read)
        total += len(read)
        for onset in rng.integers(first, last, size=onsets):
            trials += 1
            horizon = int(onset) + ramp + 2 * settings.window
            after = statuses(plant(costs, int(onset), target, ramp), settings)[int(onset) : horizon]
            if wanted in after:
                delay = after.index(wanted)
                delays.append(delay)
                done.append(min(delay / ramp, 1.0))
    return Backtest(
        settings,
        target,
        ramp,
        trials,
        len(delays),
        float(np.median(delays)) if delays else None,
        max(delays) if delays else None,
        float(np.median(done)) if done else None,
        wrong / total,
    )


def format_scorecard(cards: Sequence[Card], settings: Settings, names: dict[str, str]) -> str:
    lines = [
        f"{'account':<22} {'last ' + str(settings.window) + ' days':>14} "
        f"{'the ' + str(settings.window) + ' before':>14} {'change':>8}  status"
    ]
    for card in cards:
        moved = "" if card.change is None else f"{card.change:+.1%}"
        lines.append(
            f"{names.get(card.account, card.account):<22} {card.recent:>14,.0f} "
            f"{card.earlier:>14,.0f} {moved:>8}  {card.status}"
        )
    moving = sum(card.status != STEADY for card in cards)
    lines.append(
        f"{moving} of {len(cards)} accounts moved by {settings.threshold:.0%} or more "
        "between the two periods"
    )
    return "\n".join(lines)


def format_backtests(results: Sequence[Backtest]) -> str:
    first = results[0]
    course = "slide to" if first.target < 1 else "climb to"
    lines = [
        f"A {course} {first.target:.0%} of the account's spend over {first.ramp} days, "
        f"planted {first.trials} times",
        f"{'window':>6} {'threshold':>10} {'found':>9} {'median delay':>13} {'slowest':>8} "
        f"{'of the move made':>17} {'false days':>11}",
    ]
    for r in results:
        delay = "" if r.median_delay is None else f"{r.median_delay:.0f} days"
        slowest = "" if r.slowest_delay is None else f"{r.slowest_delay} days"
        made = "" if r.change_at_detection is None else f"{r.change_at_detection:.0%}"
        lines.append(
            f"{r.settings.window:>6} {r.settings.threshold:>10.0%} "
            f"{str(r.found) + '/' + str(r.trials):>9} {delay:>13} {slowest:>8} {made:>17} "
            f"{r.false_days:>11.2%}"
        )
    return "\n".join(lines)
