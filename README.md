# cloud-finops-analytics

[![CI](https://github.com/mohammadazam7/cloud-finops-analytics/actions/workflows/ci.yml/badge.svg)](https://github.com/mohammadazam7/cloud-finops-analytics/actions/workflows/ci.yml)

Cloud cost and consumption analytics on billing data in the FinOps Foundation's FOCUS
format: where the money goes, where it is heading, why it moved, and how much a
commitment would save.

> **Status:** in development. FOCUS ingestion, the dbt cost models and the governed
> metric layer, forecasting, anomaly detection, attribution of a change in spend,
> commitment planning, account trends and the monthly review are in place. See the
> [roadmap](docs/ROADMAP.md) for milestone dates.

## Results at a glance

Measured on the seeded synthetic 24-month history (labelled synthetic, not a real bill)
plus the FinOps Foundation FOCUS sample:

| What | Value |
|---|---|
| Synthetic effective cost, 24 months | 5,921,698 USD |
| Synthetic effective savings rate (1 minus effective over list cost) | 37.7% |
| AWS savings plan utilization / coverage | 99.8% / 83.6% |
| Unused AWS commitment | 3,916 USD |
| dbt build (models, contracts and tests) | 42 of 42 pass |
| Planted cost anomalies found (synthetic) | 17 of 18 |
| Anomaly incidents raised that match a planted anomaly | 17 of 21 |

The anomaly detector compares each day's cost per account, service and region with a
robust baseline (median and median absolute deviation of the previous 28 days). All
four incidents that match no planted anomaly are lasting step changes, where a series'
cost rose and stayed up (CloudWatch in one account went from about 10 to 50 USD a day);
the generator plants those as workloads moving between services, and they are worth an
alert even though they are not spikes. The one planted anomaly it missed is on a series
costing 0.22 USD a day, where the whole spike is under the 1 USD a day minimum excess.

### Why did it move?

`finops_analytics.attribution.explain` splits a change in spend between accounts,
services, regions or SKUs. On the synthetic history, for the three days of the largest
planted anomaly:

```text
2025-07-08 to 2025-07-10: 32,223.79 against 24,596.48 expected (+7,627.31), by account and service
  100000000000 / Amazon Elastic Compute Cloud     +6,630.44   86.9% of the change
  100000031676 / Amazon Elastic Compute Cloud       +280.34    3.7% of the change
  100000039595 / Amazon Elastic Compute Cloud       +161.44    2.1% of the change
  100000015838 / Amazon Elastic Compute Cloud       +146.78    1.9% of the change
  121 others                                        +408.32
```

Each value is compared with its mean cost on the same weekdays in the previous 28 days.
The mean is used because means add up, so the lines always sum to the total and nothing
is left unexplained. The same weekday is used because spend has a weekly rhythm: against
a plain four-week average, every weekend looks like a fall in the largest service.

How well it points at the cause, measured on the 18 planted anomalies by asking what
drove total spend on each one's days:

| | Same-weekday baseline | Plain 28-day mean |
|---|---|---|
| Planted series is the top driver | 10 of 18 | 8 of 18 |
| Planted anomalies of 100 USD or more in the top two | 11 of 11 | 11 of 11 |
| Planted anomalies under 30 USD in the top five | 0 of 6 | 0 of 6 |

Attribution answers what moved the total, so a 9 USD spike is buried under the ordinary
movement of a service that costs thousands a day. Small anomalies are the detector's
job, one series at a time; the two tools are meant to be used together.

### What would a commitment save?

A savings plan buys a fixed amount of usage every day at a discount, used or not. Each
committed dollar saves the discount on a day it is used and loses the rest on a day it
is not, so it pays to keep raising the commitment only while the chance of using the
next dollar is above one minus the discount. The level that would have saved the most
on a history is therefore the discount quantile of daily usage: with a 28% discount,
the 28th percentile, well below the average. `finops_analytics.commitments.best_level`
computes it, and a test checks it against trying every level.

On the synthetic history's last 90 days of compute usage (6,850 USD a day on average at
the on-demand price):

| Commit to | Level per day | Usage can fall to |
|---|---|---|
| the minimum day | 5,563 USD | 58% before it loses money |
| the best past level (28th percentile) | 6,124 USD | 64% |
| the average | 6,850 USD | 72% |

The best past level would have saved 23.95% on those 90 days with 98.8% of the
commitment used. But a commitment is a bet on the next year, so each rule is also
scored the honest way: choose from 90 days, score on the following 90, 19 times across
the two years. Saving as a share of on-demand cost:

| Rule | Usage growing (as generated) | Usage shrinking (history reversed) |
|---|---|---|
| Minimum of the past 90 days | 21.44% | 23.37% |
| Best past level | 23.80% | 23.78% |
| Average of the past 90 days | 23.91% | 23.17% |
| Best level on the trend | 23.86% | 23.83% |
| Best level in hindsight (not achievable) | 23.94% | 23.93% |

Committing to the average looks best while usage grows, because the past understates
the future, and is the worst of the four rules when usage shrinks. Fitting a trend first
and choosing the level for where usage is heading is about 0.1 points from hindsight in
both directions. The differences are small here because this synthetic usage is smooth;
real usage with sharper swings would spread the rules further apart.

Two limits: the data is daily, and real commitments are hourly, so a day above the
commitment can still hide hours below it and these savings are an upper bound. And the
planner covers one commitment type on one service category; it does not yet choose
between one-year and three-year terms.

### Which accounts are changing course?

A forecast is about the total and the anomaly detector about single days. Neither says
that one team's account has been shrinking for a month, which is what leaves a
commitment unused. `finops accounts` compares each account's last 28 days with the 28
before and calls it growing or shrinking when the level moved by 10% or more. The level
is the median cost of each weekday, summed, so a spike of a few days does not read as
growth and then, four weeks later, as a decline.

On the synthetic history all 18 accounts read as steady, between -0.0% and +4.9%, which
is correct: the generator grows every account at the same rate and plants no account
that changes course. So the useful question is how late the status would be if one did.
`finops accounts --backtest` plants one at a time (an account sliding in a straight line
to 30% of its spend over 90 days, at 10 starting days in each of the 18 accounts) and
counts the days until the status follows:

```text
A slide to 30% of the account's spend over 90 days, planted 180 times
window  threshold     found  median delay  slowest  of the move made  false days
     7         5%   180/180       10 days  23 days               11%       4.45%
     7        10%   180/180       49 days  72 days               54%       0.95%
     7        20%    12/180       40 days  92 days               44%       0.50%
    14         5%   180/180       14 days  21 days               16%       2.52%
    14        10%   180/180       24 days  40 days               27%       1.11%
    14        20%   180/180       81 days  89 days               90%       0.83%
    28         5%   180/180       22 days  27 days               24%       0.48%
    28        10%   180/180       29 days  33 days               32%       0.00%
    28        20%   180/180       45 days  55 days               50%       0.00%
```

"False days" is the share of account-days in the untouched history with a status other
than steady. Three things to read from it:

- **The default is about a month late.** With 28 days and 10%, every slide is found, in
  29 days at the median and 33 at worst, when a third of the fall has already happened,
  and no untouched day is misread. That delay is the price of the window: the status
  can only move once the recent period differs from the earlier one.
- **A lower threshold is faster and noisier.** 5% on a 14-day window finds the slide in
  14 days and misreads 2.5% of ordinary days, about one day in 40 for every account.
- **A one-week window is not a shortcut.** A slide this gradual moves spend by at most
  about 5% of its starting level from one week to the next, so a 10% weekly threshold
  only trips once the account has lost over a third of its spend (49 days at the
  median). The median of one value per weekday also gives no protection from spikes,
  which is where its false days come from.

A climb to twice the spend over 90 days is found in 21 days at the median with the
default. These delays are for planted straight-line ramps in synthetic data with mild
noise (about 7% a day on each series); real accounts are noisier and will need a wider
threshold or be later. The command reads the raw zone, so it runs before the warehouse
is built.

### The monthly review

`finops review 2025-07` writes the monthly business review as Markdown from the modules
above: the month against the one before per day, what moved by service and by account,
the incidents inside the month, and the accounts changing course on its last day. The
review adds arithmetic and wording and no figure of its own. For July 2025 of the
synthetic history it begins and ends:

```text
# Cloud spend review: July 2025

Usage cost was 249,383 over 31 days, 8,045 a day. June was 228,413 over 30 days,
7,614 a day. Per day that is +5.7%.

## What moved

Against what the 28 days before the month predict for the same weekdays (238,514), the
month came in at 249,383: +10,869, or +4.6%.

## What spiked

| Account | Service | Region | Days | Cost above baseline |
|---|---|---|---|---|
| platform-prod | Amazon Elastic Compute Cloud | us-east-1 | Jul 8 to Jul 10 | 6,660 |
| search-prod | Amazon Virtual Private Cloud | us-west-2 | Jul 19 to Jul 31 | 2,863 |
| data-prod | Azure Machine Learning | eastus | Jul 28 to Jul 29 | 453 |
| web-prod | Amazon CloudFront | us-east-1 | Jul 25 | 267 |

4 incidents, 10,242 above baseline in total, 4.1% of the month's usage cost.
```

Read together, the two sections say the month ran 10,869 over expectation and the
incidents add up to 10,242 above their own baselines, about the size of the overrun.
The two figures use different baselines, so they are compared and not subtracted.
Months are compared per day because July has one more day than June. A test checks
that a review written with only the data up to the month's end is identical, so it
does not look ahead. The lines are wrapped here; the command writes each paragraph on
one line.

### Will the month come in under budget?

`finops budget 300000 --as-of 2026-07-05` projects the month from what is known on that
day: the spend so far plus a forecast of the days left, from the model that won the
forecast backtest. It then replays the same projection on each of the last twelve
months, cut at the same day, and reports how far off it was:

```text
July 2026, as of Jul 5 with 26 days left
  spent so far              45,880
  forecast for rest        252,006
  projected month          297,886
  budget                   300,000
  projected - budget        -2,114  (-0.7%)

On day 5 of the last 12 months this projection was off by 0.7% at the median and -4.2% at worst.
Allowing for errors that size, the month ends between 293,837 and 310,798.
Verdict: too close to call: the budget is inside the range of past errors.
```

On July 25 the same command projects 293,392, says the projection has been within 0.4%
on that day of every one of the last twelve months, and calls it under budget. July
came to 292,620. A projection made on day 5 and one made on day 25 deserve different
confidence, and the track record is what says how different. The command ends with
that record for six days of the month:

```text
The same projection on the last 12 months, by the day it was made:
  day  median error    worst
    1          0.6%    +2.1%
    5          0.7%    -4.2%
   10          0.7%   +11.1%
   15          0.4%    +6.8%
   20          0.2%    -0.8%
   25          0.1%    -0.4%
```

The typical error shrinks as the month fills in, but the worst one does not: the
largest miss is on day 10. The forecast repeats the last week it saw, so a projection
made in the week of a cost spike carries the spike to the end of the month. The median
is the error to expect and the worst is the reason to look at the anomaly list before
trusting a projection that has just jumped.

`--method robust` forecasts the remaining days from the median of each weekday over the
last four weeks, which one bad week cannot steer. On the same twelve months:

| Day | Last week, median | Last week, worst | Robust, median | Robust, worst |
|---|---|---|---|---|
| 1 | 0.6% | +2.1% | 1.0% | -3.1% |
| 5 | 0.7% | -4.2% | 1.0% | -2.9% |
| 10 | 0.7% | +11.1% | 0.7% | +1.1% |
| 15 | 0.4% | +6.8% | 0.2% | +0.6% |
| 20 | 0.2% | -0.8% | 0.1% | -0.5% |
| 25 | 0.1% | -0.4% | 0.1% | -0.4% |

It removes the day-10 miss (11.1% down to 1.1%) and pays for it early in the month,
where it is typically 1.0% off against 0.6% and runs low, because a four-week median
lags a growing bill. Neither is better everywhere, so the default is unchanged and the
choice is a flag: the robust method for a budget call that must not be thrown by an
incident, the default when the first week of the month matters most. The range is the span of
past errors, not a statistical interval, and twelve months is a small sample; the data
is synthetic.

### Where is steady usage still on demand?

`finops coverage` reports, per service over the last 90 days, how much usage cost a
commitment covered, and how steady the uncovered remainder is (the coefficient of
variation of its daily cost; 0 is flat). The floor is the uncovered cost of the
quietest tenth of days, which a commitment sized never to go unused could cover:

```text
service                                 usage  covered  uncovered/day  steadiness  floor/day
Amazon Relational Database Servic     112,484       0%          1,250        0.12      1,015
Amazon Simple Storage Service          91,026       0%          1,011        0.14        786
Amazon Elastic Compute Cloud          426,250      80%            955        0.57         63
Virtual Machines                       32,697       0%            363        0.10        303
```

Compute is 80% covered, and what is left swings (0.57) with a floor of 63 a day, so a
larger commitment would mostly go unused. The database is the opposite: nothing is
covered and its 1,250 a day barely moves, so it is the next candidate. Not every row is
a candidate in practice: storage usually has no commitment to buy, and the synthetic
generator only applies commitments to compute (EC2 and Lambda), so this is a demonstration of the
method on synthetic data.

`--discount` adds how large an extra commitment would have saved the most, sized on the
uncovered daily cost with the rule in `commitments.best_level` (the discount quantile), and
`--service` limits it to services that can take one:

```bash
finops coverage --discount 0.28 --service "Amazon Relational Database Service" \
  --service "Virtual Machines" --service "Amazon Elastic Compute Cloud" --service "AWS Lambda"
```

```text
service                             commit/day    saving  of uncovered   used
Amazon Relational Database Servic        1,082    25,705         22.9%    98%
Virtual Machines                           351     7,765         23.7%    97%
Amazon Elastic Compute Cloud               351     2,930          3.4%    81%
AWS Lambda                                   9        87          3.2%    82%
```

The steadiness column predicted this. The database and the virtual machines are flat, so
a commitment near their floor is used 97% to 98% of the time and saves close to the full
28% on what it covers. Compute's remainder swings, so the best extra commitment saves
3.4% of it and a fifth would go unused. These are 90-day look-backs on synthetic data,
and daily totals overstate what an hourly commitment would save.

`finops coverage --json` prints the coverage table as JSON for a dashboard.

That table looks back. `--backtest` (or `coverage.backtest_proposal`) checks it forward: over the two
years of charges, size on 60 days of a service's uncovered cost, score on the next 30,
and move on 30 days, 22 windows in all:

| Service | Saved, share of uncovered | Worst window | Used | Best possible in hindsight |
|---|---|---|---|---|
| Amazon Relational Database Service | 22.7% | 20.4% | 97% | 23.1% |
| Virtual Machines | 23.6% | 23.1% | 98% | 23.9% |
| Amazon Elastic Compute Cloud | 2.9% | -0.8% | 77% | 4.2% |
| AWS Lambda | 2.6% | -1.4% | 77% | 4.0% |

For the flat services, sizing on the past gets within half a point of the best level
known only afterwards, and no window loses money. For compute, sized the same way,
some 30-day windows cost more than paying on demand, and even perfect hindsight saves
about 4%. Synthetic data, daily totals, a 28% discount.

## What this demonstrates

- Billing data modelled to the FOCUS specification, with conformance checks on input.
- A dbt project with typed staging, enforced contracts, an incremental fact with a
  restatement window, and tests that reconcile marts back to source.
- A governed metric layer: one YAML definition per metric, compiled to SQL at any
  grain, with ratios always computed from additive parts.
- Decisions recorded as ADRs: [rollups from additive parts](docs/adr/0001-roll-up-from-additive-parts.md)
  and [the incremental lookback](docs/adr/0002-incremental-cost-fact-with-lookback.md).

## Overview

Cloud bills are large, granular and hard to read. Finance sees one invoice total,
engineering sees resource usage, and account teams see a customer's consumption trend;
none of them sees the same number. Spikes are found weeks late, and commitment purchases
are sized by instinct rather than by the usage they are meant to cover.

This project builds the analytics layer that answers four questions from one set of
tested models:

1. **Where does the money go?** Cost by service, account, region and SKU, on billed,
   effective and amortized bases, reconciled to the invoice total.
2. **Where is it heading?** A spend forecast per service with prediction intervals,
   evaluated on past months it did not see.
3. **Why did it move?** Anomaly detection that attributes each spike to the service,
   account, region or SKU behind it.
4. **What would a commitment save?** A planner that recommends a commitment level from
   the usage distribution, with the expected saving and the risk of paying for unused
   commitment.

A sales-operations view adds account health: which customers are expanding, flat or
contracting, and which show early signs of churn.

The input is the FinOps Foundation's FOCUS sample billing data, extended with a seeded
synthetic multi-account history where the sample is too short for forecasting. Every
table and chart states which source it comes from.

## Architecture

```mermaid
flowchart LR
    F[FOCUS sample<br/>billing data] --> I[Ingestion and<br/>conformance checks]
    S[Synthetic history<br/>generator] --> I
    I --> R[(Raw zone)]
    R --> D[dbt staging and<br/>intermediate]
    D --> M[(Cost marts)]
    M --> CM[Cost metrics]
    CM --> FC[Spend forecasting]
    CM --> AD[Anomaly detection<br/>and attribution]
    CM --> CP[Commitment planner]
    CM --> AH[Account health<br/>and churn risk]
    CM --> L[LookML model]
    CM --> MBR[Monthly business review]
    CM --> SA[Spend Atlas<br/>3D web app]
```

| Layer | Responsibility |
|---|---|
| Ingestion | Load FOCUS files, check them against the specification (required columns, types, allowed values, cost identities), and record what failed |
| dbt models | `fct_cost_daily`, `fct_commitment_utilization`, `dim_service`, `dim_account`, `dim_region`, `dim_sku`; incremental, partitioned by charge date and clustered by service and account |
| Cost metrics | Billed, effective and amortized cost, unit cost, commitment coverage and utilization, savings rate |
| Analytics | Forecasting with backtests, anomaly detection with attribution, commitment planning, account health |
| Reporting | LookML model, automated monthly business review, interactive 3D app |

SQL is written in the BigQuery dialect. Continuous integration runs the same dbt models
on DuckDB, so every change is built and tested without cloud credentials; a BigQuery
target deploys them unchanged.

## Getting started

```bash
python -m venv .venv && source .venv/bin/activate
make install
make check
finops download                     # FOCUS sample, pinned commit, checksum verified
finops check data/focus-sample/focus_sample_100000.csv.gz
```

Build the warehouse and query a governed metric:

```bash
make data                                  # FOCUS sample and synthetic history
make models                                # dbt build on DuckDB
finops metric commitment_utilization --by provider
finops metric effective_cost --by month --by service_category
finops metric effective_cost --by team --sql   # print the SQL instead
finops accounts                            # which accounts are growing or shrinking
finops accounts --backtest                 # how late that status is on planted ramps
finops review 2025-07                      # the monthly business review as Markdown
finops budget 300000 --as-of 2026-07-05    # the month projected against a budget
finops coverage                            # steady usage still paid on demand
```

Definitions live in [metrics/metrics.yml](metrics/metrics.yml); the
[metric dictionary](docs/metric_dictionary.md) and the
[architecture notes](docs/architecture.md) explain each one.

`finops check` reports every rule a file breaks, with the row count, example values and
whether the problem can be repaired safely. On the FinOps Foundation's 100,000-row
sample it finds 6 errors (for example 27 rows with no `ServiceCategory` and 4 with no
`BillingCurrency`) and 6 repairable issues (for example 683 rows that spell
`ChargeFrequency` as `Usage-based`).

## License

MIT. The FOCUS sample data is published by the FinOps Foundation under its own licence;
it is downloaded by a script and not redistributed in this repository.
