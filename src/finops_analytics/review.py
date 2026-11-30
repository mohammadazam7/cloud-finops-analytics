"""The monthly business review, written from the data instead of by hand.

A review of a month's cloud spend answers the same four questions every time, and each
is already answered by a module in this package. This one asks them for a calendar
month and writes the answers as one Markdown document:

1. **How much, and against last month?** Usage cost for the month and the month before,
   compared per day, because months differ in length and a 31-day month is not 3% more
   expensive than a 30-day one.
2. **What moved?** The change against what the 28 days before the month would predict
   for the same weekdays, split by service and by account (``attribution.explain``).
3. **What spiked?** Incidents the anomaly detector found inside the month.
4. **Who is changing course?** The account statuses as they read on the month's last day.

Every number in the document comes from one of those calls. The review adds arithmetic
and wording, never a figure of its own, and it says when a section has nothing in it
instead of leaving it out.
"""

from __future__ import annotations

import calendar
import datetime as dt

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from finops_analytics import accounts, anomalies, attribution


class ReviewError(ValueError):
    """The month cannot be reviewed from this history."""


def month_of(text: str) -> dt.date:
    """``2026-05`` as the first day of that month."""
    try:
        year, month = text.split("-")
        return dt.date(int(year), int(month), 1)
    except ValueError:
        raise ReviewError(f"{text!r} is not a month; write it as YYYY-MM") from None


def _until(charges: pa.Table, last_day: dt.date) -> pa.Table:
    """The charges up to and including ``last_day``."""
    end = pa.scalar(
        dt.datetime.combine(last_day + dt.timedelta(days=1), dt.time(), dt.UTC),
        type=charges.schema.field("ChargePeriodStart").type,
    )
    return charges.filter(pc.less(charges["ChargePeriodStart"], end))


def _money(value: float) -> str:
    return f"{value:,.0f}"


def _signed(value: float) -> str:
    return f"{value:+,.0f}"


def _drivers(result: attribution.Explanation, names: dict[str, str]) -> list[str]:
    lines = ["| | Expected | Actual | Change |", "|---|---|---|---|"]
    for driver in result.drivers:
        label = " / ".join(names.get(part, part) for part in driver.key)
        lines.append(
            f"| {label} | {_money(driver.expected)} | {_money(driver.actual)} "
            f"| {_signed(driver.change)} |"
        )
    if result.others:
        lines.append(f"| {result.others} others | | | {_signed(result.others_change)} |")
    return lines


def monthly_review(charges: pa.Table, month: dt.date, *, top: int = 5) -> str:
    """The review of the calendar month that starts on ``month``, as Markdown."""
    first = month.replace(day=1)
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    previous_last = first - dt.timedelta(days=1)
    previous_first = previous_last.replace(day=1)

    days, series = anomalies.daily_series(charges)
    if not days or first < days[0] + dt.timedelta(days=56) or last > days[-1]:
        have = f"{days[0]} to {days[-1]}" if days else "nothing"
        raise ReviewError(
            f"{first:%Y-%m} cannot be reviewed: the history covers {have}, and a review needs "
            "the whole month and the 56 days before it"
        )
    total = np.sum(list(series.values()), axis=0)
    position = {day: i for i, day in enumerate(days)}

    def spend(start: dt.date, end: dt.date) -> float:
        return float(total[position[start] : position[end] + 1].sum())

    this, before = spend(first, last), spend(previous_first, previous_last)
    per_day = this / last.day
    per_day_before = before / previous_last.day
    names = dict(
        zip(charges["SubAccountId"].to_pylist(), charges["SubAccountName"].to_pylist(), strict=True)
    )

    out = [
        f"# Cloud spend review: {first:%B %Y}",
        "",
        f"Usage cost was {_money(this)} over {last.day} days, {_money(per_day)} a day. "
        f"{previous_first:%B} was {_money(before)} over {previous_last.day} days, "
        f"{_money(per_day_before)} a day. Per day that is "
        f"{per_day / per_day_before - 1:+.1%}.",
    ]

    by_service = attribution.explain(charges, first, last, by=("service",), top=top)
    by_account = attribution.explain(charges, first, last, by=("account",), top=top)
    gap = by_service.actual - by_service.expected
    out += [
        "",
        "## What moved",
        "",
        f"Against what the {by_service.baseline_days} days before the month predict for the same "
        f"weekdays ({_money(by_service.expected)}), the month came in at "
        f"{_money(by_service.actual)}: {_signed(gap)}, or {gap / by_service.expected:+.1%}.",
        "",
        "By service:",
        "",
        *_drivers(by_service, names),
        "",
        "By account:",
        "",
        *_drivers(by_account, names),
    ]

    found = [
        incident
        for incident in anomalies.detect(_until(charges, last))
        if incident.last_day >= first and incident.first_day <= last
    ]
    out += ["", "## What spiked", ""]
    if found:
        out += [
            "| Account | Service | Region | Days | Cost above baseline |",
            "|---|---|---|---|---|",
        ]
        for incident in sorted(found, key=lambda i: -i.excess)[:top]:
            account, service, region = incident.key
            span = (
                f"{incident.first_day:%b %-d}"
                if incident.first_day == incident.last_day
                else f"{incident.first_day:%b %-d} to {incident.last_day:%b %-d}"
            )
            out.append(
                f"| {names.get(account, account)} | {service} | {region} | {span} "
                f"| {_money(incident.excess)} |"
            )
        if len(found) > top:
            out.append(f"\n{len(found) - top} smaller incidents are not listed.")
        out.append(
            f"\n{len(found)} incident{'' if len(found) == 1 else 's'}, "
            f"{_money(sum(i.excess for i in found))} above baseline in total, "
            f"{sum(i.excess for i in found) / this:.1%} of the month's usage cost."
        )
    else:
        out.append("The anomaly detector found no incident in this month.")

    cards = accounts.scorecard(_until(charges, last))
    moving = [card for card in cards if card.status != accounts.STEADY]
    out += ["", "## Accounts changing course", ""]
    if moving:
        out += [
            "| Account | Last 28 days | The 28 before | Change | Status |",
            "|---|---|---|---|---|",
        ]
        for card in moving:
            change = "" if card.change is None else f"{card.change:+.1%}"
            out.append(
                f"| {names.get(card.account, card.account)} | {_money(card.recent)} "
                f"| {_money(card.earlier)} | {change} | {card.status} |"
            )
    else:
        out.append(
            f"None of the {len(cards)} accounts moved by 10% or more between the last 28 days "
            "of the month and the 28 before."
        )
    return "\n".join(out) + "\n"
