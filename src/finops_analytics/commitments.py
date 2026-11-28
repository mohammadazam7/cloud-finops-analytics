"""How much to commit: a savings plan as a bet on future usage.

A commitment buys a fixed amount of usage for every period (here, a day) at a discount,
whether or not it is used. With eligible usage ``u`` (at the on-demand price), a
commitment covering ``c`` of it per day and a discount ``d``:

    cost      = c * (1 - d)            the commitment, always paid
              + max(0, u - c)          usage above it, at the on-demand price
    saving    = u - cost = min(u, c) - c * (1 - d)

Each committed dollar saves ``d`` on the days it is used and loses ``1 - d`` on the days
it is not. Raising ``c`` is worth it while the chance of using the next dollar,
P(u > c), is above ``1 - d``. So the commitment that would have saved the most on a
history is the level usage stayed above on a share ``1 - d`` of the days: the ``d``
quantile of daily usage. With a 28% discount that is the 28th percentile, far below the
average. This is the newsvendor problem, and the tests check the quantile rule against
a search over every level.

That is the best level for the past. The risk is the future: a commitment is a contract
for a year or three, and if usage falls it keeps being paid. ``backtest`` therefore
chooses a level from one window and scores it on the days after it, and
``break_even_scale`` says how far usage can fall before the commitment costs more than
it saves.

Daily data hides the variation inside a day. Real commitments are hourly, and a day
whose total exceeds the commitment can still have hours below it, so savings computed
here are an upper bound for the same level applied hourly.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc


@dataclass(frozen=True)
class Outcome:
    commitment: float  # on-demand value of the usage covered per day
    days: int
    on_demand_cost: float  # what the usage would cost with no commitment
    cost: float
    covered: float  # usage that ran under the commitment, at the on-demand price
    unused: float  # commitment paid for and not used, in money actually paid

    @property
    def saving(self) -> float:
        return self.on_demand_cost - self.cost

    @property
    def saving_share(self) -> float:
        return self.saving / self.on_demand_cost if self.on_demand_cost else 0.0

    @property
    def coverage(self) -> float:
        """The share of usage that ran under the commitment."""
        return self.covered / self.on_demand_cost if self.on_demand_cost else 0.0

    @property
    def utilization(self) -> float:
        """The share of the commitment that was used; 1.0 means none was wasted."""
        bought = self.commitment * self.days
        return self.covered / bought if bought else 1.0


def _usage(values: Sequence[float] | np.ndarray) -> np.ndarray:
    usage = np.asarray(values, dtype=np.float64)
    if usage.ndim != 1 or usage.size == 0:
        raise ValueError("usage must be a non-empty series of daily amounts")
    if np.any(usage < 0) or not np.all(np.isfinite(usage)):
        raise ValueError("usage must be finite and cannot be negative")
    return usage


def _discount(discount: float) -> float:
    if not 0 < discount < 1:
        raise ValueError("the discount must be between 0 and 1")
    return discount


def evaluate(usage: Sequence[float] | np.ndarray, commitment: float, discount: float) -> Outcome:
    """What ``commitment`` would have cost and saved on ``usage``."""
    u, d = _usage(usage), _discount(discount)
    if commitment < 0:
        raise ValueError("a commitment cannot be negative")
    covered = float(np.minimum(u, commitment).sum())
    over = float(np.maximum(u - commitment, 0).sum())
    paid = commitment * (1 - d) * len(u)
    return Outcome(
        commitment=float(commitment),
        days=len(u),
        on_demand_cost=float(u.sum()),
        cost=paid + over,
        covered=covered,
        unused=paid - covered * (1 - d),
    )


def best_level(usage: Sequence[float] | np.ndarray, discount: float) -> float:
    """The commitment that would have saved the most on ``usage``.

    Saving is concave and piecewise linear in the commitment, with corners at the
    observed usage values, so the maximum is at one of them: the largest level that at
    least a share ``1 - discount`` of the days reached.
    """
    u, d = np.sort(_usage(usage)), _discount(discount)
    n = len(u)
    # At the k-th smallest value (k from 0), n - k days reach it. Keep raising the level
    # while more than (1 - d) of the days use the next dollar.
    k = int(np.ceil(d * n - 1e-12)) - 1
    return float(u[max(k, 0)])


def trended(usage: np.ndarray, horizon: int) -> np.ndarray:
    """``usage`` moved to where a straight-line trend puts it over the next ``horizon``
    days: each day keeps its distance from the trend line, and the line is read at the
    middle of the horizon. A level chosen on this is chosen for the usage expected, not
    the usage seen. The projection never goes below zero."""
    n = len(usage)
    if n < 2:
        return usage
    days = np.arange(n)
    slope, intercept = np.polyfit(days, usage, 1)
    ahead = slope * (n - 1 + horizon / 2) + intercept
    projected: np.ndarray = np.maximum(usage - (slope * days + intercept) + ahead, 0.0)
    return projected


# A rule chooses a daily commitment from past usage, the discount and the horizon.
Rule = Callable[[np.ndarray, float, int], float]

RULES: dict[str, Rule] = {
    "none": lambda usage, discount, horizon: 0.0,
    "minimum": lambda usage, discount, horizon: float(usage.min()),
    "best past level": lambda usage, discount, horizon: best_level(usage, discount),
    "average": lambda usage, discount, horizon: float(usage.mean()),
    "best level on the trend": lambda usage, discount, horizon: best_level(
        trended(usage, horizon), discount
    ),
}


@dataclass(frozen=True)
class Fold:
    first_day: int  # index of the first scored day
    commitment: float
    outcome: Outcome  # on the scored days
    hindsight: Outcome  # the best level for the scored days, known only afterwards


def backtest(
    usage: Sequence[float] | np.ndarray,
    discount: float,
    *,
    rule: str = "best past level",
    history: int = 90,
    horizon: int = 90,
    step: int = 30,
) -> list[Fold]:
    """Choose a level from ``history`` days and score it on the next ``horizon`` days,
    moving forward ``step`` days at a time. Nothing after a fold's history is used to
    choose its level."""
    u, d = _usage(usage), _discount(discount)
    if rule not in RULES:
        raise ValueError(f"unknown rule {rule!r}; choose from {', '.join(RULES)}")
    if min(history, horizon, step) < 1:
        raise ValueError("history, horizon and step must be at least one day")
    folds = []
    for start in range(history, len(u) - horizon + 1, step):
        past, future = u[start - history : start], u[start : start + horizon]
        level = RULES[rule](past, d, horizon)
        folds.append(
            Fold(
                start, level, evaluate(future, level, d), evaluate(future, best_level(future, d), d)
            )
        )
    if not folds:
        raise ValueError(
            f"{len(u)} days are too few for {history} days of history and {horizon} to score"
        )
    return folds


@dataclass(frozen=True)
class Summary:
    rule: str
    folds: int
    saving: float  # summed over folds
    saving_share: float  # of on-demand cost over the same days
    worst_fold_share: float
    utilization: float
    hindsight_share: float  # what the best level per fold would have saved


def summarize(rule: str, folds: Sequence[Fold]) -> Summary:
    on_demand = sum(f.outcome.on_demand_cost for f in folds)
    saving = sum(f.outcome.saving for f in folds)
    bought = sum(f.outcome.commitment * f.outcome.days for f in folds)
    covered = sum(f.outcome.covered for f in folds)
    return Summary(
        rule=rule,
        folds=len(folds),
        saving=saving,
        saving_share=saving / on_demand if on_demand else 0.0,
        worst_fold_share=min(f.outcome.saving_share for f in folds),
        utilization=covered / bought if bought else 1.0,
        hindsight_share=sum(f.hindsight.saving for f in folds) / on_demand if on_demand else 0.0,
    )


def break_even_scale(
    usage: Sequence[float] | np.ndarray, commitment: float, discount: float
) -> float:
    """How far usage can fall before ``commitment`` stops paying for itself.

    Returns the factor ``s`` such that on ``s * usage`` the commitment saves exactly
    nothing; below it the commitment costs more than on-demand. 0.6 means usage can
    drop by 40%. Returns 0.0 for no commitment, which can never lose.
    """
    u, d = _usage(usage), _discount(discount)
    if commitment <= 0:
        return 0.0
    if evaluate(u, commitment, d).saving < 0:
        raise ValueError("this commitment already loses money on this usage")
    low, high = 0.0, 1.0
    for _ in range(60):  # saving rises with the scale, so bisection finds the crossing
        middle = (low + high) / 2
        if evaluate(u * middle, commitment, d).saving < 0:
            low = middle
        else:
            high = middle
    return high


def eligible_daily_usage(
    charges: pa.Table, category: str = "Compute"
) -> tuple[list[dt.date], np.ndarray]:
    """Daily usage of one service category at the on-demand price (``ListCost``), with
    any existing commitment undone: rows that ran under a commitment count at their
    list price, and purchase and unused-commitment rows are left out."""
    usage = pc.equal(charges["ChargeCategory"], "Usage")
    unused = pc.fill_null(pc.equal(charges["CommitmentDiscountStatus"], "Unused"), False)
    in_category = pc.fill_null(pc.equal(charges["ServiceCategory"], category), False)
    rows = charges.filter(pc.and_(pc.and_(usage, pc.invert(unused)), in_category))
    if rows.num_rows == 0:
        raise ValueError(f"no usage rows in the service category {category!r}")
    data = rows.select(["ChargePeriodStart", "ListCost"]).to_pydict()
    days = [v.date() if isinstance(v, dt.datetime) else v for v in data["ChargePeriodStart"]]
    first, last = min(days), max(days)
    calendar = [first + dt.timedelta(days=i) for i in range((last - first).days + 1)]
    index = {day: i for i, day in enumerate(calendar)}
    totals = np.zeros(len(calendar))
    for day, cost in zip(days, data["ListCost"], strict=True):
        totals[index[day]] += cost or 0.0
    return calendar, totals
