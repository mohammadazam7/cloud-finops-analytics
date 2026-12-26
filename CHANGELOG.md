# Changelog

All notable changes are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [1.0.0] - 2026-12-26

First stable release: FOCUS ingestion, the cost models and metric layer, forecasting,
anomalies, commitment planning and coverage, account trends, budgets and the monthly
review. The `finops` command-line options follow semantic versioning from here.

### Added
- `finops coverage --json`: the coverage table as JSON.
- `finops coverage --discount D --service NAME --backtest`: the forward check of the sizing
  per named service, from the command line.
- `coverage.backtest_proposal`: sizes the extra commitment on past uncovered cost and
  scores it on the following window, against the best level in hindsight.
- `finops coverage --discount [--service NAME]`: the extra commitment per service that
  would have saved the most on the uncovered cost, with its saving and utilization.
- `finops coverage`: commitment coverage by service, with how steady the uncovered
  usage is and the floor a commitment could cover without going unused.
- `finops budget --method robust`: a forecast from four-week weekday medians that a cost
  spike in the last week cannot steer, with its track record next to the default's.
- `finops budget` ends with the projection's track record at six days of the month.
- `finops budget AMOUNT --as-of DATE`: the month projected against a budget, with the
  error of the same projection on the last twelve months at the same day.
- `finops review YYYY-MM`: the monthly business review as Markdown, drawn from
  attribution, anomaly detection and account trends, with months compared per day.
- `finops accounts`: a growing, steady or shrinking status per account from two
  28-day periods compared on weekday medians, and a backtest that plants slides and
  climbs to measure how many days the status takes to follow and how often it is wrong.
- Commitment planning (`finops_analytics.commitments`): the saving-maximising level as
  the discount quantile of usage, a rolling backtest of five rules against the
  hindsight optimum, and the break-even fall in usage for a commitment.
- Attribution of a change in spend to accounts, services, regions and SKUs
  (`attribution.explain`), with an additive same-weekday baseline so the parts sum to
  the total.
- Spend forecasting baselines with rolling-origin backtests and conformal prediction
  intervals (`finops forecast`).
- Daily anomaly detection per account, service and region against a median and MAD
  baseline, scored against the anomalies planted in the synthetic history.

### Fixed
- `finops metrics --out` creates the folder if it does not exist, as `finops review --out`
  already did.

## [0.2.0] - 2026-11-11

### Added
- dbt project on DuckDB and BigQuery targets: typed staging over the FOCUS sample and the
  synthetic history, keyed intermediate charges, service, region, account and date
  dimensions, an incremental `fct_cost_daily` with an enforced contract and a restatement
  window, `fct_commitment_utilization` and `agg_commitment_daily`, with reconciliation
  and bounds tests.
- Governed metric layer: seven cost metrics in `metrics/metrics.yml`, compiled to SQL at
  any grain (`finops metric`), and a generated metric dictionary (`finops metrics`).
- Architecture notes and ADRs on rollups from additive parts and the incremental
  lookback.

## [0.1.0] - 2026-11-04

### Added
- FOCUS 1.0 conformance checks with repairable and error findings, and normalisation of
  unambiguous repairs (`finops check`).
- Download of the FinOps Foundation FOCUS sample pinned to a commit and checksum.
- Seeded synthetic 24-month billing history in FOCUS columns, labelled `x_Synthetic`,
  with an anomaly ground-truth table (`finops synthesize`).
- Parquet raw zone with a manifest of row counts, checksums and provenance
  (`finops load-sample`, `finops verify`).
- CONTRIBUTING, SECURITY, CODEOWNERS, pre-commit hooks, a lock file and a dependency
  audit in CI.
- Project foundation: package layout, CI (ruff, mypy in strict mode, pytest on Python
  3.11 to 3.13), roadmap, issue and pull request templates.

[Unreleased]: https://github.com/mohammadazam7/cloud-finops-analytics/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/mohammadazam7/cloud-finops-analytics/compare/v0.2.0...v1.0.0
[0.2.0]: https://github.com/mohammadazam7/cloud-finops-analytics/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/mohammadazam7/cloud-finops-analytics/releases/tag/v0.1.0
