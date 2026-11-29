import datetime as dt

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from finops_analytics import accounts
from finops_analytics.accounts import GROWING, SHRINKING, STEADY, AccountError, Settings
from finops_analytics.cli import main
from finops_analytics.synthetic import generate

START = dt.date(2025, 3, 3)  # a Monday


def weekly(days: int, level: float = 100.0, weekend: float = 0.5) -> np.ndarray:
    """A flat series with quiet weekends, starting on a Monday."""
    return np.array([level * (weekend if d % 7 >= 5 else 1.0) for d in range(days)])


def charges(series: dict[str, np.ndarray]) -> pa.Table:
    rows = [
        (d, account, float(cost))
        for account, costs in series.items()
        for d, cost in enumerate(costs)
    ]
    n = len(rows)
    return pa.table(
        {
            "ChargePeriodStart": [
                dt.datetime.combine(START + dt.timedelta(days=r[0]), dt.time()) for r in rows
            ],
            "SubAccountId": [r[1] for r in rows],
            "SubAccountName": [f"team-{r[1]}" for r in rows],
            "ServiceName": ["Compute Engine"] * n,
            "RegionId": ["us-east-1"] * n,
            "EffectiveCost": [r[2] for r in rows],
            "ChargeCategory": ["Usage"] * n,
            "CommitmentDiscountStatus": [None] * n,
        }
    )


def test_a_flat_account_with_a_weekly_rhythm_is_steady_on_every_day() -> None:
    costs = weekly(120)
    assert accounts.change(costs) == pytest.approx(0.0)
    assert set(accounts.statuses(costs)) == {STEADY}
    assert len(accounts.statuses(costs)) == 120


def test_the_change_is_the_ratio_of_the_two_levels() -> None:
    costs = np.concatenate([weekly(28), weekly(28, level=130.0)])
    assert accounts.change(costs) == pytest.approx(0.30)
    assert accounts.status(costs) == GROWING
    assert accounts.status(np.concatenate([weekly(28, 130.0), weekly(28)])) == SHRINKING
    assert accounts.status(costs, Settings(threshold=0.5)) == STEADY


def test_a_spike_of_a_few_days_does_not_read_as_growth_or_as_a_later_decline() -> None:
    costs = weekly(120)
    costs[100:104] *= 6.0
    assert float(costs[92:].sum()) > 1.5 * float(costs[64:92].sum())  # the plain sums do move
    assert set(accounts.statuses(costs)) == {STEADY}


def test_a_week_long_window_has_no_such_protection() -> None:
    costs = weekly(120)
    costs[100:104] *= 6.0
    assert GROWING in accounts.statuses(costs, Settings(window=7))
    assert SHRINKING in accounts.statuses(costs, Settings(window=7))


def test_an_account_with_no_earlier_spend_has_no_change_and_stays_steady() -> None:
    costs = np.concatenate([np.zeros(28), weekly(28)])
    assert accounts.change(costs) is None
    assert accounts.status(costs) == STEADY


def test_short_histories_and_bad_settings_are_refused() -> None:
    with pytest.raises(AccountError, match="need 56 days"):
        accounts.change(weekly(55))
    with pytest.raises(AccountError, match="multiple of 7"):
        Settings(window=10)
    with pytest.raises(AccountError, match="threshold"):
        Settings(threshold=0.0)
    assert accounts.statuses(weekly(30)) == [STEADY] * 30


def test_planting_moves_in_a_straight_line_and_then_holds() -> None:
    planted = accounts.plant(np.full(200, 10.0), onset=50, target=0.4, ramp=100)
    assert planted[:51].tolist() == [10.0] * 51
    assert planted[100] == pytest.approx(7.0)
    assert planted[150:].tolist() == pytest.approx([4.0] * 50)
    with pytest.raises(AccountError):
        accounts.plant(np.ones(10), onset=10, target=0.5)
    with pytest.raises(AccountError):
        accounts.plant(np.ones(10), onset=1, target=-0.1)


def test_the_scorecard_lists_accounts_by_spend_with_their_status() -> None:
    table = charges(
        {
            "a": weekly(56),
            "b": np.concatenate([weekly(28, 400.0), weekly(28, 300.0)]),
            "c": np.concatenate([weekly(28, 10.0), weekly(28, 20.0)]),
        }
    )
    cards = accounts.scorecard(table)
    assert [(c.account, c.status) for c in cards] == [
        ("b", SHRINKING),
        ("a", STEADY),
        ("c", GROWING),
    ]
    assert cards[0].recent == pytest.approx(300.0 * 24)  # 20 weekdays and 8 half days
    assert cards[0].earlier == pytest.approx(400.0 * 24)
    assert cards[0].change == pytest.approx(-0.25)
    text = accounts.format_scorecard(cards, Settings(), {"b": "team-b"})
    assert text.splitlines()[1].split() == ["team-b", "7,200", "9,600", "-25.0%", "shrinking"]
    assert text.endswith("2 of 3 accounts moved by 10% or more between the two periods")


def test_the_backtest_finds_every_slide_on_a_quiet_history_and_reports_the_delay() -> None:
    rng = np.random.default_rng(3)
    series = {name: weekly(400) * rng.lognormal(0, 0.03, size=400) for name in ("a", "b", "c")}
    result = accounts.backtest(series, target=0.3, ramp=90, onsets=5)
    assert (result.trials, result.found) == (15, 15)
    assert result.false_days == 0.0
    # A 28-day window sees a tenth of a 70% slide over 90 days after about four weeks.
    assert result.median_delay is not None and 22 <= result.median_delay <= 34
    assert result.slowest_delay is not None and result.slowest_delay >= result.median_delay
    assert result.change_at_detection == pytest.approx(result.median_delay / 90)
    wide = accounts.backtest(series, Settings(threshold=0.2), target=0.3, onsets=5)
    assert wide.median_delay is not None and wide.median_delay > result.median_delay
    text = accounts.format_backtests([result, wide])
    assert text.startswith("A slide to 30% of the account's spend over 90 days, planted 15 times")
    assert len(text.splitlines()) == 4


def test_a_move_too_small_for_the_threshold_is_never_found() -> None:
    series = {"a": weekly(400)}
    result = accounts.backtest(series, Settings(threshold=0.2), target=1.1, onsets=4)
    assert (result.found, result.median_delay, result.slowest_delay) == (0, None, None)
    with pytest.raises(AccountError, match="plants nothing"):
        accounts.backtest(series, target=1.0)
    with pytest.raises(AccountError, match="too short"):
        accounts.backtest({"a": weekly(150)})


def test_the_synthetic_history_has_no_account_changing_course() -> None:
    cards = accounts.scorecard(generate().charges)
    assert len(cards) == 18
    assert {c.status for c in cards} == {STEADY}
    assert all(c.change is not None and -0.02 < c.change < 0.08 for c in cards)


def test_the_command_prints_the_scorecard_and_the_backtest(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    table = charges({"a": weekly(260), "b": np.concatenate([weekly(232), weekly(28, 150.0)])})
    target = tmp_path / "synthetic_charges" / "synthetic_charges.parquet"
    target.parent.mkdir()
    pq.write_table(table, target)
    assert main(["accounts", "--raw", str(tmp_path)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].split()[:1] == ["account"]
    assert out[1].split()[0] == "team-b" and out[1].split()[-1] == "growing"
    assert out[-1].startswith("1 of 2 accounts moved")
    assert main(["accounts", "--raw", str(tmp_path), "--backtest"]) == 0
    out = capsys.readouterr().out
    assert out.count("planted 20 times") == 2 and "A climb to 200%" in out
    assert main(["accounts", "--raw", str(tmp_path), "--window", "10"]) == 2
    assert "multiple of 7" in capsys.readouterr().out
    assert main(["accounts", "--raw", str(tmp_path / "missing")]) == 2
    assert "no charges at" in capsys.readouterr().out
