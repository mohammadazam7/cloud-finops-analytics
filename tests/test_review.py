import datetime as dt
import re

import pyarrow.parquet as pq
import pytest

from finops_analytics import accounts, anomalies, attribution
from finops_analytics.cli import main
from finops_analytics.review import ReviewError, month_of, monthly_review
from finops_analytics.synthetic import generate


@pytest.fixture(scope="module")
def charges():  # type: ignore[no-untyped-def]
    return generate().charges


def numbers(line: str) -> list[float]:
    return [float(n.replace(",", "")) for n in re.findall(r"[-+]?\d[\d,]*\.?\d*", line)]


def test_month_of_reads_a_month_and_refuses_anything_else() -> None:
    assert month_of("2026-05") == dt.date(2026, 5, 1)
    for bad in ("2026", "May 2026", "2026-13", "2026-05-01"):
        with pytest.raises(ReviewError, match="write it as YYYY-MM"):
            month_of(bad)


def test_the_headline_compares_months_per_day(charges) -> None:  # type: ignore[no-untyped-def]
    text = monthly_review(charges, dt.date(2026, 3, 1))
    lines = text.splitlines()
    assert lines[0] == "# Cloud spend review: March 2026"
    days, series = anomalies.daily_series(charges)
    total = sum(series.values())
    march = sum(total[i] for i, d in enumerate(days) if (d.year, d.month) == (2026, 3))
    february = sum(total[i] for i, d in enumerate(days) if (d.year, d.month) == (2026, 2))
    headline = numbers(lines[2])
    assert headline[0] == pytest.approx(march, abs=1) and headline[1] == 31
    assert headline[3] == pytest.approx(february, abs=1) and headline[4] == 28
    # 31 days against 28: the totals differ by far more than the daily rate does.
    assert headline[-1] == pytest.approx(((march / 31) / (february / 28) - 1) * 100, abs=0.06)
    assert march / february - 1 > 0.09 > abs(headline[-1]) / 100


def test_what_moved_is_the_attribution_of_that_month(charges) -> None:  # type: ignore[no-untyped-def]
    month, last = dt.date(2026, 3, 1), dt.date(2026, 3, 31)
    text = monthly_review(charges, month)
    by_service = attribution.explain(charges, month, last, by=("service",))
    first = by_service.drivers[0]
    assert (
        f"| {first.key[0]} | {first.expected:,.0f} | {first.actual:,.0f} | {first.change:+,.0f} |"
        in text
    )
    assert f"| {by_service.others} others | | | {by_service.others_change:+,.0f} |" in text
    by_account = attribution.explain(charges, month, last, by=("account",))
    names = dict(
        zip(charges["SubAccountId"].to_pylist(), charges["SubAccountName"].to_pylist(), strict=True)
    )
    assert f"| {names[by_account.drivers[0].key[0]]} | " in text  # names, not account IDs


def test_incidents_are_those_inside_the_month_and_use_no_later_data(charges) -> None:  # type: ignore[no-untyped-def]
    found = anomalies.detect(charges)
    busiest = max(
        {
            (i.first_day.year, i.first_day.month)
            for i in found
            if i.first_day >= dt.date(2025, 1, 1)
        },
        key=lambda ym: sum(i.excess for i in found if (i.first_day.year, i.first_day.month) == ym),
    )
    month = dt.date(*busiest, 1)
    text = monthly_review(charges, month)
    section = text.split("## What spiked")[1].split("## Accounts changing course")[0]
    assert "Cost above baseline" in section and "incident" in section
    listed = [line for line in section.splitlines() if line.startswith("| ") and "---" not in line]
    assert 2 <= len(listed) <= 6  # the header and at most five incidents
    # A review written with only the data up to the month's end says the same thing.
    end = (month.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    days = [d.as_py().date() for d in charges["ChargePeriodStart"]]
    early = charges.filter([d < end for d in days])
    assert monthly_review(early, month) == text


def test_account_statuses_are_read_on_the_last_day_of_the_month(charges) -> None:  # type: ignore[no-untyped-def]
    text = monthly_review(charges, dt.date(2026, 5, 1))
    assert "None of the 18 accounts moved by 10% or more" in text
    days = [d.as_py().date() for d in charges["ChargePeriodStart"]]
    until_may = charges.filter([d <= dt.date(2026, 5, 31) for d in days])
    assert {card.status for card in accounts.scorecard(until_may)} == {accounts.STEADY}


def test_a_month_without_enough_history_is_refused(charges) -> None:  # type: ignore[no-untyped-def]
    for month in (dt.date(2024, 10, 1), dt.date(2024, 11, 1), dt.date(2026, 10, 1)):
        with pytest.raises(ReviewError, match="needs the whole month and the 56 days before it"):
            monthly_review(charges, month)
    assert monthly_review(charges, dt.date(2024, 12, 1)).startswith(
        "# Cloud spend review: December"
    )


def test_the_command_prints_or_writes_the_review(charges, tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    target = tmp_path / "synthetic_charges" / "synthetic_charges.parquet"
    target.parent.mkdir()
    pq.write_table(charges, target)
    assert main(["review", "2026-05", "--raw", str(tmp_path)]) == 0
    assert capsys.readouterr().out == monthly_review(charges, dt.date(2026, 5, 1))
    out = tmp_path / "reviews" / "may.md"
    assert main(["review", "2026-05", "--raw", str(tmp_path), "--out", str(out)]) == 0
    assert out.read_text() == monthly_review(charges, dt.date(2026, 5, 1))
    assert main(["review", "2031-01", "--raw", str(tmp_path)]) == 2
    assert "cannot be reviewed" in capsys.readouterr().out
    assert main(["review", "soon", "--raw", str(tmp_path)]) == 2
    assert main(["review", "2026-05", "--raw", str(tmp_path / "none")]) == 2
