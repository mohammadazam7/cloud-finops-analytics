import datetime as dt

import numpy as np
import pyarrow.parquet as pq
import pytest

from finops_analytics import budget
from finops_analytics.anomalies import daily_series
from finops_analytics.budget import BudgetError, Projection, TrackRecord
from finops_analytics.cli import main
from finops_analytics.synthetic import generate

START = dt.date(2025, 1, 6)  # a Monday


def flat(days: int, level: float = 100.0) -> tuple[list[dt.date], np.ndarray]:
    return [START + dt.timedelta(days=i) for i in range(days)], np.full(days, level)


def test_a_flat_history_projects_the_month_at_its_own_rate() -> None:
    days, total = flat(200)
    p = budget.project(days, total, dt.date(2025, 4, 10))
    assert (p.month_to_date, p.days_left) == (1000.0, 20)
    assert p.rest == pytest.approx(2000.0) and p.projected == pytest.approx(3000.0)
    last = budget.project(days, total, dt.date(2025, 4, 30))
    assert (last.days_left, last.rest, last.projected) == (0, 0.0, 3000.0)


def test_nothing_after_the_as_of_day_is_read() -> None:
    days, total = flat(200)
    changed = total.copy()
    changed[days.index(dt.date(2025, 4, 11)) :] = 9999.0
    assert budget.project(days, changed, dt.date(2025, 4, 10)) == budget.project(
        days, total, dt.date(2025, 4, 10)
    )


def test_the_track_record_replays_earlier_months_at_the_same_day() -> None:
    days, total = flat(400)
    record = budget.track_record(days, total, dt.date(2025, 12, 31), months=6)
    assert len(record.errors) == 6 and record.median_abs == pytest.approx(0.0, abs=1e-12)
    # A month that doubled half way through was under-projected by a third on day 10:
    # 1,000 so far and 2,000 forecast, against the 4,500 it really came to.
    total[days.index(dt.date(2025, 9, 16)) : days.index(dt.date(2025, 10, 1))] = 200.0
    record = budget.track_record(days, total, dt.date(2025, 10, 10), months=1)
    assert record.errors == (pytest.approx(3000 / 4500 - 1),)
    assert record.worst == pytest.approx(-1 / 3)


def test_a_cut_day_past_the_end_of_a_shorter_month_uses_its_last_day() -> None:
    days, total = flat(260)
    record = budget.track_record(days, total, dt.date(2025, 7, 31), months=2)
    assert len(record.errors) == 2  # June (30 days, cut on its 30th) and May
    assert all(error == pytest.approx(0.0) for error in record.errors)


def test_months_without_enough_history_are_refused() -> None:
    days, total = flat(200)
    with pytest.raises(BudgetError, match="needs 63 days of history"):
        budget.project(days, total, dt.date(2025, 2, 10))
    with pytest.raises(BudgetError, match="does not cover"):
        budget.project(days, total, dt.date(2026, 2, 10))
    with pytest.raises(BudgetError, match="no earlier full month"):
        budget.track_record(days, total, dt.date(2025, 4, 10))


def test_the_verdict_depends_on_the_size_of_past_errors() -> None:
    p = Projection(dt.date(2026, 7, 5), 100.0, 26, 900.0, 1000.0)
    wide = TrackRecord((-0.05, 0.02, 0.10))
    tight = TrackRecord((-0.001, 0.002))
    assert "too close to call" in budget.format_check(1020.0, p, wide)
    assert "under budget even if" in budget.format_check(1020.0, p, tight)
    assert "over budget even if" in budget.format_check(900.0, p, wide)
    text = budget.format_check(1020.0, p, wide)
    assert "off by 5.0% at the median and +10.0% at worst" in text
    # A projection that ran 10% high means the month may end at 1000 / 1.10.
    assert "between 909 and 1,053" in text
    with pytest.raises(BudgetError, match="positive"):
        budget.format_check(0.0, p, wide)


def test_on_the_synthetic_history_the_projection_tightens_through_the_month() -> None:
    days, series = daily_series(generate().charges)
    total = np.sum(list(series.values()), axis=0)
    july = sum(total[i] for i, d in enumerate(days) if (d.year, d.month) == (2026, 7))
    early = budget.track_record(days, total, dt.date(2026, 7, 5))
    late = budget.track_record(days, total, dt.date(2026, 7, 25))
    assert len(early.errors) == len(late.errors) == 12
    assert abs(late.worst) < abs(early.worst) and late.median_abs < early.median_abs
    for day in (5, 15, 25):
        p = budget.project(days, total, dt.date(2026, 7, day))
        assert p.projected == pytest.approx(july, rel=0.03)


def test_the_command(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    target = tmp_path / "synthetic_charges" / "synthetic_charges.parquet"
    target.parent.mkdir()
    pq.write_table(generate().charges, target)
    assert main(["budget", "300000", "--as-of", "2026-07-05", "--raw", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("July 2026, as of Jul 5 with 26 days left")
    assert "On day 5 of the last 12 months" in out and "Verdict: " in out
    assert main(["budget", "300000", "--as-of", "July", "--raw", str(tmp_path)]) == 2
    assert main(["budget", "300000", "--as-of", "2031-01-05", "--raw", str(tmp_path)]) == 2
    assert main(["budget", "300000", "--as-of", "2026-07-05", "--raw", str(tmp_path / "x")]) == 2


def test_accuracy_by_day_uses_the_same_months_and_tightens_on_the_synthetic_history() -> None:
    days, series = daily_series(generate().charges)
    total = np.sum(list(series.values()), axis=0)
    rows = budget.accuracy_by_day(days, total, dt.date(2026, 7, 17))
    assert [day for day, _ in rows] == [1, 5, 10, 15, 20, 25]
    assert all(len(record.errors) == 12 for _, record in rows)
    # The row for a day is exactly that day's own track record.
    assert rows[1][1] == budget.track_record(days, total, dt.date(2026, 7, 5))
    medians = [record.median_abs for _, record in rows]
    assert medians[2] > medians[3] > medians[4] > medians[5]  # the typical error shrinks
    # The worst error does not shrink steadily: a projection made in the week of an
    # incident copies the incident forward, and the largest miss is on day 10.
    worst = [abs(record.worst) for _, record in rows]
    assert max(worst) == worst[2] > 0.10 and worst[-1] < 0.01
    text = budget.format_accuracy(rows)
    lines = text.splitlines()
    assert lines[0] == "The same projection on the last 12 months, by the day it was made:"
    assert len(lines) == 8 and lines[2].split()[0] == "1" and lines[-1].split()[0] == "25"


def test_accuracy_by_day_on_a_flat_history_is_exact_on_every_day() -> None:
    days, total = flat(300)
    rows = budget.accuracy_by_day(days, total, dt.date(2025, 9, 10), months=3)
    assert all(record.median_abs == pytest.approx(0.0, abs=1e-12) for _, record in rows)
    assert "0.0%" in budget.format_accuracy(rows)


def test_the_robust_forecast_ignores_a_spike_in_the_last_week() -> None:
    days, total = flat(200)
    spiked = total.copy()
    cut = days.index(dt.date(2025, 4, 10))
    spiked[cut - 2 : cut + 1] = 400.0  # three days at four times the usual cost
    calm = budget.project(days, total, dt.date(2025, 4, 10), "robust")
    robust = budget.project(days, spiked, dt.date(2025, 4, 10), "robust")
    copied = budget.project(days, spiked, dt.date(2025, 4, 10))
    assert calm.rest == pytest.approx(2000.0)
    assert robust.rest == pytest.approx(2000.0)  # the forecast of the rest is unmoved
    assert copied.rest > 2500.0  # repeating last week repeats the spike in every week left
    assert robust.month_to_date == copied.month_to_date == 1000.0 + 3 * 300.0


def test_the_robust_forecast_follows_a_steady_trend() -> None:
    days = [START + dt.timedelta(days=i) for i in range(200)]
    total = 100.0 + np.arange(200, dtype=float)  # one more every day
    as_of = dt.date(2025, 4, 10)
    p = budget.project(days, total, as_of, "robust")
    actual = float(total[days.index(as_of) + 1 : days.index(dt.date(2025, 4, 30)) + 1].sum())
    assert p.rest == pytest.approx(actual, rel=0.01)


def test_on_the_synthetic_history_the_two_methods_trade_typical_for_worst_error() -> None:
    days, series = daily_series(generate().charges)
    total = np.sum(list(series.values()), axis=0)
    last = dict(budget.accuracy_by_day(days, total, dt.date(2026, 7, 17)))
    robust = dict(budget.accuracy_by_day(days, total, dt.date(2026, 7, 17), method="robust"))
    # Where an incident sat in the copied week, the robust forecast is far closer...
    assert abs(last[10].worst) > 0.10 > 0.02 > abs(robust[10].worst)
    assert abs(robust[15].worst) < abs(last[15].worst)
    # ...and in the first days of a month it is the less accurate of the two.
    assert robust[1].median_abs > last[1].median_abs
    assert robust[5].median_abs > last[5].median_abs


def test_an_unknown_method_and_a_short_history_are_refused() -> None:
    days, total = flat(200)
    with pytest.raises(BudgetError, match="method must be one of last_week, robust"):
        budget.project(days, total, dt.date(2025, 4, 10), "magic")
    from finops_analytics.forecast import ForecastError

    with pytest.raises(ForecastError, match="eight weeks"):
        budget.robust_rest(np.ones(40), 5)
