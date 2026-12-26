# Roadmap

Each milestone lands on its own branch with tests and is merged when complete. Checked
items are done.

- [x] **M1: Foundation and billing data** (Nov 2 to Nov 5). Package layout, CI, a
      download script for the FOCUS sample data, ingestion with conformance checks
      against the FOCUS specification, and a seeded synthetic multi-account history
      that follows the same schema.
- [x] **M2: Cost models and metrics** (Nov 6 to Nov 10). dbt project on DuckDB and
      BigQuery targets: staging, intermediate and mart layers; incremental daily cost
      fact with partitioning and clustering; tests and contracts; governed cost metrics
      reconciled to invoice totals.
- [x] **M3: Forecasting and anomalies** (Nov 27). Per-service spend
      forecasting with rolling-origin backtests and prediction intervals; anomaly
      detection with attribution to service, account, region and SKU.
- [x] **M4: Commitments and accounts** (Nov 20 to Dec 20). Commitment planning as an
      optimisation over the usage distribution, with expected savings and risk;
      commitment coverage by service with a backtested sizing; a growing or shrinking
      status per account with its detection delay measured.
- [x] **M5: Reporting** (Nov 28 to Dec 20). An automated monthly business review and a
      budget projection with its track record.
- [x] **M6: v1.0** (Dec 26). Architecture notes, decision records and the 1.0.0 release.

After 1.0, not scheduled: cohort analysis of accounts, a LookML model validated in CI,
and an interactive 3D view of spend.
