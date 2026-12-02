"""Will this month come in under budget? A projection, with its own track record.

Part of the way through a month the question is always the same: at this rate, where
does the month end? The projection here is the spend so far plus a forecast of the days
left, from the model that won the backtest in :mod:`finops_analytics.forecast`
(the same weekday a week earlier, plus the recent weekly drift).

A projection is only as useful as its error is known. So the same procedure is replayed
on each of the previous months, cut at the same day of the month, and compared with
what those months actually came to. The report states that error next to the
projection: "on this day of the month, the last twelve projections were within x% of
the final figure, the worst off by y%". A budget call made on day 3 and one made on
day 25 deserve different confidence, and this says how different.

Nothing after the ``as_of`` day is read when projecting, in the report or in the replay.
"""

from __future__ import annotations

import calendar
import datetime as dt
import statistics
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from finops_analytics.forecast import ForecastError, seasonal_drift

MIN_HISTORY = 63  # days before the month starts: the forecast needs nine weeks


class BudgetError(ValueError):
    """The month cannot be projected from this history."""


@dataclass(frozen=True)
class Projection:
    as_of: dt.date
    month_to_date: float
    days_left: int
    rest: float  # forecast for the days after ``as_of`` to the end of the month
    projected: float


@dataclass(frozen=True)
class TrackRecord:
    """How the same projection did in earlier months, cut at the same day."""

    errors: tuple[float, ...]  # projected / actual - 1, oldest first

    @property
    def median_abs(self) -> float:
        return statistics.median(abs(e) for e in self.errors)

    @property
    def worst(self) -> float:
        return max(self.errors, key=abs)


def _month_end(day: dt.date) -> dt.date:
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])


def project(days: Sequence[dt.date], total: np.ndarray, as_of: dt.date) -> Projection:
    """The month containing ``as_of``, projected from what was known at the end of it."""
    position = {day: i for i, day in enumerate(days)}
    first = as_of.replace(day=1)
    if as_of not in position or first not in position:
        raise BudgetError(f"the history does not cover {first} to {as_of}")
    if position[first] < MIN_HISTORY:
        raise BudgetError(
            f"projecting {first:%Y-%m} needs {MIN_HISTORY} days of history before it starts"
        )
    known = np.asarray(total[: position[as_of] + 1], dtype=float)
    to_date = float(known[position[first] :].sum())
    days_left = (_month_end(as_of) - as_of).days
    try:
        rest = float(seasonal_drift(known, days_left).sum()) if days_left else 0.0
    except ForecastError as err:
        raise BudgetError(f"cannot forecast the rest of the month: {err}") from None
    return Projection(as_of, to_date, days_left, rest, to_date + rest)


def track_record(
    days: Sequence[dt.date], total: np.ndarray, as_of: dt.date, months: int = 12
) -> TrackRecord:
    """Replay the projection on up to ``months`` earlier months, each cut at the same day
    of the month as ``as_of`` (or its last day, for a shorter month), against the
    spend those months really came to."""
    position = {day: i for i, day in enumerate(days)}
    errors: list[float] = []
    cursor = as_of.replace(day=1)
    while len(errors) < months:
        cursor = (cursor - dt.timedelta(days=1)).replace(day=1)
        end = _month_end(cursor)
        cut = cursor.replace(day=min(as_of.day, end.day))
        if cursor not in position or position[cursor] < MIN_HISTORY:
            break
        actual = float(total[position[cursor] : position[end] + 1].sum())
        errors.append(project(days, total, cut).projected / actual - 1)
    if not errors:
        raise BudgetError("there is no earlier full month to check the projection against")
    return TrackRecord(tuple(reversed(errors)))


def format_check(budget: float, projection: Projection, record: TrackRecord) -> str:
    if budget <= 0:
        raise BudgetError("the budget must be positive")
    p = projection
    month = f"{p.as_of:%B %Y}"
    gap = p.projected - budget
    low = p.projected / (1 + max(record.errors))
    high = p.projected / (1 + min(record.errors))
    if low > budget:
        verdict = "over budget even if this projection is as high as it has ever been"
    elif high < budget:
        verdict = "under budget even if this projection is as low as it has ever been"
    else:
        verdict = "too close to call: the budget is inside the range of past errors"
    lines = [
        f"{month}, as of {p.as_of:%b %-d} with {p.days_left} days left",
        f"  spent so far        {p.month_to_date:>12,.0f}",
        f"  forecast for rest   {p.rest:>12,.0f}",
        f"  projected month     {p.projected:>12,.0f}",
        f"  budget              {budget:>12,.0f}",
        f"  projected - budget  {gap:>+12,.0f}  ({gap / budget:+.1%})",
        "",
        f"On day {p.as_of.day} of the last {len(record.errors)} months this projection was off "
        f"by {record.median_abs:.1%} at the median and {record.worst:+.1%} at worst.",
        f"Allowing for errors that size, the month ends between {low:,.0f} and {high:,.0f}.",
        f"Verdict: {verdict}.",
    ]
    return "\n".join(lines)


CHECKPOINTS = (1, 5, 10, 15, 20, 25)


def accuracy_by_day(
    days: Sequence[dt.date],
    total: np.ndarray,
    as_of: dt.date,
    checkpoints: Sequence[int] = CHECKPOINTS,
    months: int = 12,
) -> list[tuple[int, TrackRecord]]:
    """The track record of the projection at several days of the month, over the same
    earlier months that ``track_record`` uses for ``as_of``. It answers "from which day
    is this projection worth acting on?", which one day's record cannot."""
    first = as_of.replace(day=1)
    return [(day, track_record(days, total, first.replace(day=day), months)) for day in checkpoints]


def format_accuracy(rows: Sequence[tuple[int, TrackRecord]]) -> str:
    months = len(rows[0][1].errors)
    lines = [
        f"The same projection on the last {months} months, by the day it was made:",
        f"{'day':>5}{'median error':>14}{'worst':>9}",
    ]
    for day, record in rows:
        lines.append(f"{day:>5}{record.median_abs:>14.1%}{record.worst:>+9.1%}")
    return "\n".join(lines)
