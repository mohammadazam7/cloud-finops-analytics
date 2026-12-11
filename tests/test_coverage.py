import datetime as dt

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from finops_analytics.cli import main
from finops_analytics.coverage import CoverageError, coverage, format_coverage
from finops_analytics.synthetic import generate

START = dt.datetime(2025, 3, 3)


def charges(rows: list[tuple[int, str, str | None, str, float]]) -> pa.Table:
    """Rows of (day, category, commitment status, service, cost)."""
    return pa.table(
        {
            "ChargePeriodStart": [START + dt.timedelta(days=r[0]) for r in rows],
            "ChargeCategory": [r[1] for r in rows],
            "CommitmentDiscountStatus": [r[2] for r in rows],
            "ServiceName": [r[3] for r in rows],
            "EffectiveCost": [r[4] for r in rows],
        }
    )


def test_covered_share_steadiness_and_floor_per_service() -> None:
    rows = []
    for day in range(10):
        rows.append((day, "Usage", "Used", "compute", 80.0))
        rows.append((day, "Usage", None, "compute", 20.0 if day % 2 else 0.0))
        rows.append((day, "Usage", None, "database", 50.0))
    rows.append((3, "Purchase", None, "compute", 999.0))  # not usage: left out
    compute, database = sorted(coverage(charges(rows), last_days=10), key=lambda r: r.service)
    assert (compute.usage, compute.covered) == (900.0, 800.0)
    assert compute.covered_share == pytest.approx(800 / 900)
    assert compute.uncovered_daily_mean == 10.0 and compute.steadiness == pytest.approx(1.0)
    assert compute.floor == 0.0
    assert (database.covered_share, database.steadiness, database.floor) == (0.0, 0.0, 50.0)


def test_rows_are_ordered_by_uncovered_cost_and_only_the_window_counts() -> None:
    rows = [(day, "Usage", None, "small", 1.0) for day in range(30)]
    rows += [(day, "Usage", None, "big", 5.0) for day in range(30)]
    rows += [(0, "Usage", None, "old", 1000.0)]  # outside the last 7 days
    result = coverage(charges(rows), last_days=7)
    assert [r.service for r in result] == ["big", "small"]  # "old" has no usage in the window
    assert result[0].usage == 35.0
    with pytest.raises(CoverageError):
        coverage(charges([]))


def test_on_the_synthetic_history_only_compute_and_functions_are_covered() -> None:
    result = coverage(generate().charges)
    by_service = {r.service: r for r in result}
    ec2 = by_service["Amazon Elastic Compute Cloud"]
    assert 0.7 < ec2.covered_share < 0.9 and ec2.steadiness > 0.4
    covered = {r.service for r in result if r.covered > 0}
    assert covered == {"Amazon Elastic Compute Cloud", "AWS Lambda"}
    assert result[0].service == "Amazon Relational Database Service" and result[0].steadiness < 0.2
    text = format_coverage(result)
    assert text.splitlines()[0].startswith("Usage cost over the last 90 days")


def test_the_command(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    target = tmp_path / "synthetic_charges" / "synthetic_charges.parquet"
    target.parent.mkdir()
    pq.write_table(generate().charges, target)
    assert main(["coverage", "--raw", str(tmp_path), "--days", "30"]) == 0
    assert capsys.readouterr().out.startswith("Usage cost over the last 30 days")
    assert main(["coverage", "--raw", str(tmp_path / "none")]) == 2


def test_a_proposal_commits_where_usage_is_steady_and_not_where_it_spikes() -> None:
    from finops_analytics.coverage import proposals

    rows = []
    for day in range(10):
        rows.append((day, "Usage", None, "steady", 100.0))
        rows.append((day, "Usage", None, "spiky", 100.0 if day == 0 else 0.0))
        rows.append((day, "Usage", "Used", "covered", 50.0))
    sized = proposals(charges(rows), discount=0.3, last_days=10)
    assert [p.service for p in sized] == ["steady"]  # nothing uncovered or nothing steady
    steady = sized[0]
    assert steady.commitment == 100.0 and steady.utilization == 1.0
    assert steady.saving == pytest.approx(300.0) and steady.saving_share == pytest.approx(0.3)
    assert proposals(charges(rows), discount=0.3, last_days=10, services={"spiky"}) == []


def test_the_command_sizes_commitments_for_the_named_services(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    target = tmp_path / "synthetic_charges" / "synthetic_charges.parquet"
    target.parent.mkdir()
    pq.write_table(generate().charges, target)
    args = ["coverage", "--raw", str(tmp_path), "--discount", "0.28", "--service", "AWS Lambda"]
    assert main(args) == 0
    out = capsys.readouterr().out.split("\n\n")[1].splitlines()
    assert (
        out[0].endswith("at a 28% discount:") and len(out) == 3 and out[2].startswith("AWS Lambda")
    )
    assert main(["coverage", "--raw", str(tmp_path), "--discount", "1.5"]) == 2


def test_the_proposal_backtest_sizes_on_the_past_and_scores_the_next_window() -> None:
    from finops_analytics.coverage import CoverageError, backtest_proposal

    rows = [(day, "Usage", None, "steady", 100.0) for day in range(90)]
    summary = backtest_proposal(charges(rows), "steady", 0.3, history=60, horizon=30)
    assert summary.folds == 1 and summary.utilization == 1.0
    assert summary.saving == pytest.approx(30 * 30) and summary.saving_share == pytest.approx(0.3)
    assert summary.hindsight_share == pytest.approx(0.3)
    with pytest.raises(CoverageError, match="no usage charges for 'other'"):
        backtest_proposal(charges(rows), "other", 0.3)


def test_the_command_backtests_the_sizing_for_named_services(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    target = tmp_path / "synthetic_charges" / "synthetic_charges.parquet"
    target.parent.mkdir()
    pq.write_table(generate().charges, target)
    base = ["coverage", "--raw", str(tmp_path)]
    assert main([*base, "--discount", "0.28", "--service", "AWS Lambda", "--backtest"]) == 0
    block = capsys.readouterr().out.split("\n\n")[2].splitlines()
    assert block[0].startswith("Sized on the past 60 days") and block[2].startswith("AWS Lambda")
    assert main([*base, "--backtest"]) == 2
    assert main([*base, "--discount", "0.28", "--backtest"]) == 2


def test_the_coverage_table_as_json(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    import json

    target = tmp_path / "synthetic_charges" / "synthetic_charges.parquet"
    target.parent.mkdir()
    pq.write_table(generate().charges, target)
    assert main(["coverage", "--raw", str(tmp_path), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["last_days"] == 90 and data["services"]
    first = data["services"][0]
    assert set(first) == {
        "service",
        "usage",
        "covered",
        "covered_share",
        "uncovered_daily_mean",
        "steadiness",
        "floor",
    }
    uncovered = [s["usage"] - s["covered"] for s in data["services"]]
    assert uncovered == sorted(uncovered, reverse=True)
