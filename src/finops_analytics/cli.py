"""Command-line entry point: ``finops``."""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import logging
from collections.abc import Sequence
from pathlib import Path

import duckdb
import numpy as np
import pyarrow.parquet as pq

from finops_analytics import accounts as account_trends
from finops_analytics import budget as budget_check
from finops_analytics import coverage as commitment_coverage
from finops_analytics import forecast as forecasting
from finops_analytics import metrics as metric_layer
from finops_analytics import raw_zone
from finops_analytics.anomalies import daily_series
from finops_analytics.focus import check, load_csv, normalise
from finops_analytics.review import ReviewError, month_of, monthly_review
from finops_analytics.sample_data import ATTRIBUTION, SAMPLE_100K, download
from finops_analytics.synthetic import SyntheticConfig, generate


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="finops", description="Cloud cost analytics on FOCUS data.")
    sub = p.add_subparsers(dest="command", required=True)
    d = sub.add_parser("download", help="download the pinned FOCUS sample data")
    d.add_argument("--out", type=Path, default=Path("data/focus-sample"))
    c = sub.add_parser("check", help="check a FOCUS CSV file against the specification")
    c.add_argument("path", type=Path)
    c.add_argument(
        "--strict",
        action="store_true",
        help="exit non-zero on repairable findings as well as errors",
    )
    ld = sub.add_parser("load-sample", help="normalise the FOCUS sample into the raw zone")
    ld.add_argument("--sample", type=Path, default=Path("data/focus-sample"))
    ld.add_argument("--out", type=Path, default=Path("data/raw"))
    sy = sub.add_parser("synthesize", help="write the seeded synthetic history to the raw zone")
    sy.add_argument("--out", type=Path, default=Path("data/raw"))
    sy.add_argument("--seed", type=int, default=SyntheticConfig.seed)
    sy.add_argument("--start", type=dt.date.fromisoformat, default=SyntheticConfig.start)
    sy.add_argument("--days", type=int, default=SyntheticConfig.days)
    v = sub.add_parser("verify", help="check raw zone files against their manifest")
    v.add_argument("--out", type=Path, default=Path("data/raw"))
    m = sub.add_parser("metrics", help="write the metric dictionary from metrics/metrics.yml")
    m.add_argument("--out", type=Path, default=Path("docs/metric_dictionary.md"))
    q = sub.add_parser("metric", help="compute one governed metric from the warehouse")
    q.add_argument("name", help="metric name from metrics/metrics.yml")
    q.add_argument("--by", action="append", default=[], help="dimension to group by")
    q.add_argument("--warehouse", type=Path, default=Path("data/warehouse.duckdb"))
    q.add_argument("--sql", action="store_true", help="print the SQL instead of running it")

    f = sub.add_parser("forecast", help="backtest the baseline forecasters on daily spend")
    f.add_argument("--service", help="service name; all services together when omitted")
    f.add_argument("--warehouse", type=Path, default=Path("data/warehouse.duckdb"))
    f.add_argument("--horizon", type=int, default=28, help="days ahead to forecast")
    f.add_argument("--initial", type=int, default=365, help="days of history before fold 1")
    f.add_argument("--level", type=float, default=0.8, help="prediction interval level")
    a = sub.add_parser("accounts", help="which accounts are growing or shrinking")
    a.add_argument("--raw", type=Path, default=Path("data/raw"), help="raw zone to read")
    a.add_argument("--table", default="synthetic_charges", help="raw zone table of charges")
    a.add_argument("--window", type=int, default=28, help="days in each period, in whole weeks")
    a.add_argument("--threshold", type=float, default=0.10, help="change that counts")
    a.add_argument(
        "--backtest",
        action="store_true",
        help="plant slides and climbs and report how many days the status takes to follow",
    )
    r = sub.add_parser("review", help="write the monthly business review as Markdown")
    r.add_argument("month", help="the month to review, as YYYY-MM")
    r.add_argument("--raw", type=Path, default=Path("data/raw"), help="raw zone to read")
    r.add_argument("--table", default="synthetic_charges", help="raw zone table of charges")
    r.add_argument("--out", type=Path, help="write the review here instead of printing it")
    c = sub.add_parser("coverage", help="steady usage still paid at the on-demand rate")
    c.add_argument("--raw", type=Path, default=Path("data/raw"), help="raw zone to read")
    c.add_argument("--table", default="synthetic_charges", help="raw zone table of charges")
    c.add_argument("--days", type=int, default=90, help="how many recent days to look at")
    c.add_argument("--json", action="store_true", help="print the coverage table as JSON")
    c.add_argument(
        "--discount",
        type=float,
        help="also size the extra commitment that would have saved the most at this discount",
    )
    c.add_argument(
        "--service",
        action="append",
        metavar="NAME",
        help="size commitments only for this service; repeatable (default: every service)",
    )
    c.add_argument(
        "--backtest",
        action="store_true",
        help="with --discount and --service, also check the sizing forward in time: "
        "size on 60 days, score the next 30, across all the charges",
    )

    b = sub.add_parser("budget", help="project the month against a budget")
    b.add_argument("amount", type=float, help="the budget for the month's usage cost")
    b.add_argument("--as-of", required=True, help="the last day of known spend, YYYY-MM-DD")
    b.add_argument(
        "--method",
        choices=budget_check.METHODS,
        default="last_week",
        help="how the remaining days are forecast: repeat the last week with drift, or the "
        "median of each weekday over four weeks, which one bad week cannot steer",
    )
    b.add_argument("--raw", type=Path, default=Path("data/raw"), help="raw zone to read")
    b.add_argument("--table", default="synthetic_charges", help="raw zone table of charges")
    return p


def _budget(args: argparse.Namespace) -> int:
    path = args.raw / args.table / f"{args.table}.parquet"
    if not path.exists():
        print(f"no charges at {path}; run 'finops synthesize' or 'finops load-sample' first")
        return 2
    try:
        as_of = dt.date.fromisoformat(args.as_of)
    except ValueError:
        print(f"finops: {args.as_of!r} is not a date; write it as YYYY-MM-DD")
        return 2
    days, series = daily_series(pq.read_table(path))
    total = np.sum(list(series.values()), axis=0)
    try:
        projection = budget_check.project(days, total, as_of, args.method)
        record = budget_check.track_record(days, total, as_of, method=args.method)
        print(budget_check.format_check(args.amount, projection, record))
        by_day = budget_check.accuracy_by_day(days, total, as_of, method=args.method)
        print("\n" + budget_check.format_accuracy(by_day))
    except budget_check.BudgetError as err:
        print(f"finops: {err}")
        return 2
    return 0


def _review(args: argparse.Namespace) -> int:
    path = args.raw / args.table / f"{args.table}.parquet"
    if not path.exists():
        print(f"no charges at {path}; run 'finops synthesize' or 'finops load-sample' first")
        return 2
    try:
        text = monthly_review(pq.read_table(path), month_of(args.month))
    except ReviewError as err:
        print(f"finops: {err}")
        return 2
    if args.out is None:
        print(text, end="")
    else:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(f"review written to {args.out}")
    return 0


def _accounts(args: argparse.Namespace) -> int:
    path = args.raw / args.table / f"{args.table}.parquet"
    if not path.exists():
        print(f"no charges at {path}; run 'finops synthesize' or 'finops load-sample' first")
        return 2
    charges = pq.read_table(path)
    try:
        settings = account_trends.Settings(args.window, args.threshold)
        if args.backtest:
            _, series = account_trends.account_series(charges)
            for target in (0.3, 2.0):
                results = [
                    account_trends.backtest(
                        series, account_trends.Settings(window, threshold), target=target
                    )
                    for window in (7, 14, 28)
                    for threshold in (0.05, 0.10, 0.20)
                ]
                print(account_trends.format_backtests(results) + "\n")
            return 0
        cards = account_trends.scorecard(charges, settings)
    except account_trends.AccountError as err:
        print(f"cannot read account trends: {err}")
        return 2
    names = dict(
        zip(
            charges["SubAccountId"].to_pylist(),
            charges["SubAccountName"].to_pylist(),
            strict=True,
        )
    )
    print(account_trends.format_scorecard(cards, settings, names))
    return 0


def daily_spend(warehouse: Path, service: str | None) -> list[float]:
    """Synthetic effective cost per day, oldest first, for one service or all of them."""
    query = (
        "select f.charge_date, cast(sum(f.effective_cost) as double) "
        "from marts.fct_cost_daily as f join marts.dim_service as s using (service_key) "
        "where f.is_synthetic and (? is null or s.service_name = ?) group by 1 order by 1"
    )
    with duckdb.connect(str(warehouse), read_only=True) as con:
        return [float(row[1]) for row in con.execute(query, [service, service]).fetchall()]


def _forecast(args: argparse.Namespace) -> int:
    series = daily_spend(args.warehouse, args.service)
    if not series:
        print(f"no synthetic spend found for service {args.service!r}")
        return 2
    try:
        scores = forecasting.compare(
            series, horizon=args.horizon, initial=args.initial, level=args.level
        )
    except forecasting.ForecastError as err:
        print(f"cannot backtest: {err}")
        return 2
    print(f"{len(series)} days, {scores[0].folds} folds, horizon {args.horizon} days")
    print(f"{'model':<16} {'WAPE':>7} {'bias':>8} {'coverage at ' + format(args.level, '.0%'):>16}")
    for s in scores:
        covered = "too few folds" if s.coverage is None else format(s.coverage, ".1%")
        print(f"{s.model:<16} {s.wape:>7.1%} {s.bias:>+8.1%} {covered:>16}")
    return 0


def _metric(name: str, by: Sequence[str], warehouse: Path, show_sql: bool) -> int:
    spec = metric_layer.load()
    if name not in spec:
        print(f"unknown metric {name!r}; known: {', '.join(spec)}")
        return 2
    query = metric_layer.sql(spec[name], group_by=by)
    if show_sql:
        print(query)
        return 0
    with duckdb.connect(str(warehouse), read_only=True) as con:
        rows = con.sql(query).fetchall()
    for row in rows:
        print("\t".join(str(v) for v in row))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if args.command == "download":
        path = download(SAMPLE_100K, args.out)
        print(f"{path}\n{ATTRIBUTION}")
        return 0
    if args.command == "load-sample":
        source = download(SAMPLE_100K, args.sample)
        table = normalise(load_csv(source))
        raw_zone.write_tables(
            {"focus_sample": table},
            args.out,
            {"source": SAMPLE_100K.url, "sha256": SAMPLE_100K.sha256, "license": ATTRIBUTION},
        )
        print(f"focus_sample {table.num_rows:,} rows")
        return 0
    if args.command == "synthesize":
        cfg = SyntheticConfig(seed=args.seed, start=args.start, days=args.days)
        billing = generate(cfg)
        provenance = {"synthetic": True} | {k: str(v) for k, v in dataclasses.asdict(cfg).items()}
        raw_zone.write_tables(
            {"synthetic_charges": billing.charges, "synthetic_anomalies": billing.anomalies},
            args.out,
            provenance,
        )
        print(f"synthetic_charges {billing.charges.num_rows:,} rows (synthetic)")
        return 0
    if args.command == "metrics":
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(metric_layer.dictionary(metric_layer.load()), encoding="utf-8")
        print(args.out)
        return 0
    if args.command == "metric":
        return _metric(args.name, args.by, args.warehouse, args.sql)
    if args.command == "forecast":
        return _forecast(args)
    if args.command == "accounts":
        return _accounts(args)
    if args.command == "review":
        return _review(args)
    if args.command == "budget":
        return _budget(args)
    if args.command == "coverage":
        path = args.raw / args.table / f"{args.table}.parquet"
        if not path.exists():
            print(f"no charges at {path}; run 'finops synthesize' or 'finops load-sample' first")
            return 2
        try:
            table = pq.read_table(path)
            rows = commitment_coverage.coverage(table, args.days)
        except commitment_coverage.CoverageError as err:
            print(f"finops: {err}")
            return 2
        if args.json:
            print(commitment_coverage.coverage_json(rows, last_days=args.days))
            return 0
        print(commitment_coverage.format_coverage(rows, last_days=args.days))
        if args.discount is not None:
            if not 0 < args.discount < 1:
                print("finops: --discount must be between 0 and 1")
                return 2
            sized = commitment_coverage.proposals(table, args.discount, args.days, args.service)
            print()
            print(
                commitment_coverage.format_proposals(
                    sized, discount=args.discount, last_days=args.days
                )
            )
            if args.backtest:
                if not args.service:
                    print("finops: --backtest needs at least one --service")
                    return 2
                print()
                print(
                    commitment_coverage.format_backtests(
                        [
                            (
                                name,
                                commitment_coverage.backtest_proposal(table, name, args.discount),
                            )
                            for name in args.service
                        ],
                        discount=args.discount,
                    )
                )
        elif args.backtest:
            print("finops: --backtest needs --discount")
            return 2
        return 0
    if args.command == "verify":
        problems = raw_zone.verify(args.out)
        for p in problems:
            print(p)
        print("raw zone consistent" if not problems else f"{len(problems)} problem(s)")
        return 1 if problems else 0
    table = load_csv(args.path)
    findings = check(table)
    for f in findings:
        print(f)
    errors = [f for f in findings if not f.repairable]
    print(
        f"{table.num_rows:,} rows, {len(errors)} errors, {len(findings) - len(errors)} repairable"
    )
    return 1 if errors or (args.strict and findings) else 0


if __name__ == "__main__":
    raise SystemExit(main())
