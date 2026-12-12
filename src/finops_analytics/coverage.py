"""Where is steady usage still paid at the on-demand rate?

A commitment is cheapest where usage is steady, and wasted where it is not. For each
service this reports how much of its usage cost a commitment already covered, and how
steady the uncovered part is from day to day. A service with a large, steady uncovered
remainder is the next candidate for a commitment; one whose uncovered cost swings is
better left on demand.

Steadiness is the coefficient of variation of the daily uncovered cost (standard
deviation over mean): 0 is perfectly flat. The floor is the uncovered cost of the
quietest tenth of days, which is what a commitment sized not to go unused could cover.
"""

from __future__ import annotations

import datetime as dt
import json
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass

import numpy as np
import pyarrow as pa

from finops_analytics.commitments import Summary, backtest, best_level, evaluate, summarize


class CoverageError(ValueError):
    """The charges cannot answer the question."""


@dataclass(frozen=True)
class ServiceCoverage:
    service: str
    usage: float  # effective cost of usage charges over the period
    covered: float  # of which charged against a commitment
    uncovered_daily_mean: float
    steadiness: float  # coefficient of variation of the daily uncovered cost
    floor: float  # 10th percentile of daily uncovered cost

    @property
    def covered_share(self) -> float:
        return self.covered / self.usage if self.usage else 0.0


def _daily(
    charges: pa.Table, last_days: int
) -> tuple[dict[str, float], dict[str, float], dict[str, np.ndarray]]:
    """Usage cost, covered cost and daily uncovered cost per service."""
    starts = charges["ChargePeriodStart"].to_pylist()
    if not starts:
        raise CoverageError("there are no charges")
    end = max(starts).date()
    first = end - dt.timedelta(days=last_days - 1)
    days = [first + dt.timedelta(days=i) for i in range(last_days)]
    position = {day: i for i, day in enumerate(days)}
    usage: dict[str, float] = defaultdict(float)
    covered: dict[str, float] = defaultdict(float)
    uncovered: dict[str, np.ndarray] = defaultdict(lambda: np.zeros(last_days))
    for start, category, status, service, cost in zip(
        starts,
        charges["ChargeCategory"].to_pylist(),
        charges["CommitmentDiscountStatus"].to_pylist(),
        charges["ServiceName"].to_pylist(),
        charges["EffectiveCost"].to_pylist(),
        strict=True,
    ):
        day = start.date()
        if category != "Usage" or day not in position:
            continue
        cost = float(cost)
        usage[service] += cost
        if status == "Used":
            covered[service] += cost
        else:
            uncovered[service][position[day]] += cost
    return usage, covered, uncovered


def coverage(charges: pa.Table, last_days: int = 90) -> list[ServiceCoverage]:
    """One row per service over the last ``last_days`` days of the charges, by uncovered
    cost, largest first."""
    usage, covered, uncovered = _daily(charges, last_days)
    rows = []
    for service, total in usage.items():
        daily = uncovered[service]
        mean = float(daily.mean())
        rows.append(
            ServiceCoverage(
                service,
                total,
                covered[service],
                mean,
                float(daily.std() / mean) if mean > 0 else 0.0,
                float(np.percentile(daily, 10)),
            )
        )
    return sorted(rows, key=lambda r: (-(r.usage - r.covered), r.service))


def format_coverage(rows: list[ServiceCoverage], *, top: int = 10, last_days: int = 90) -> str:
    lines = [
        f"Usage cost over the last {last_days} days, by what is still paid on demand:",
        f"{'service':<34}{'usage':>11}{'covered':>9}{'uncovered/day':>15}{'steadiness':>12}"
        f"{'floor/day':>11}",
    ]
    for r in rows[:top]:
        lines.append(
            f"{r.service[:33]:<34}{r.usage:>11,.0f}{r.covered_share:>9.0%}"
            f"{r.uncovered_daily_mean:>15,.0f}{r.steadiness:>12.2f}{r.floor:>11,.0f}"
        )
    return "\n".join(lines)


@dataclass(frozen=True)
class Proposal:
    service: str
    commitment: float  # on-demand value of usage to commit per day
    saving: float  # over the period, had it been in place
    saving_share: float  # of the uncovered cost
    utilization: float  # share of the commitment that would have been used


def proposals(
    charges: pa.Table,
    discount: float,
    last_days: int = 90,
    services: Collection[str] | None = None,
) -> list[Proposal]:
    """For each service, the extra commitment that would have saved the most.

    The level is chosen on the uncovered daily cost alone, so it sits on top of the
    commitments already bought, with the rule from ``commitments.best_level``. It is a
    look back, not a forecast: it says what the last ``last_days`` days would have
    rewarded, and ``commitments.backtest`` is the check on whether that holds. Whether a
    service can take a commitment at ``discount`` at all depends on the provider and
    the plan, so ``services`` limits the answer to those that can (storage and network
    charges usually cannot); ``None`` keeps them all. Services with nothing to commit are
    left out. Largest saving first.
    """
    _, _, uncovered = _daily(charges, last_days)
    rows = []
    for service, daily in uncovered.items():
        if services is not None and service not in services:
            continue
        level = best_level(daily, discount)
        if level <= 0:
            continue
        outcome = evaluate(daily, level, discount)
        rows.append(
            Proposal(service, level, outcome.saving, outcome.saving_share, outcome.utilization)
        )
    return sorted(rows, key=lambda r: (-r.saving, r.service))


def format_proposals(
    rows: list[Proposal], *, discount: float, top: int = 10, last_days: int = 90
) -> str:
    lines = [
        f"Extra commitment that would have saved the most over the last {last_days} days, "
        f"at a {discount:.0%} discount:",
        f"{'service':<34}{'commit/day':>12}{'saving':>10}{'of uncovered':>14}{'used':>7}",
    ]
    for r in rows[:top]:
        lines.append(
            f"{r.service[:33]:<34}{r.commitment:>12,.0f}{r.saving:>10,.0f}"
            f"{r.saving_share:>14.1%}{r.utilization:>7.0%}"
        )
    return "\n".join(lines)


def backtest_proposal(
    charges: pa.Table,
    service: str,
    discount: float,
    *,
    history: int = 60,
    horizon: int = 30,
    step: int = 30,
) -> Summary:
    """Would sizing the extra commitment on past uncovered cost have paid off?

    ``proposals`` looks back; this checks it forward. Over every day in the charges,
    the level is chosen from ``history`` days of the service's uncovered daily cost
    with the same rule and scored on the next ``horizon`` days, as in
    ``commitments.backtest``. The summary's ``hindsight_share`` is what the best level
    for each scored window would have saved, which no rule can know in advance.
    """
    starts = charges["ChargePeriodStart"].to_pylist()
    if not starts:
        raise CoverageError("there are no charges")
    span = (max(starts).date() - min(starts).date()).days + 1
    _, _, uncovered = _daily(charges, span)
    if service not in uncovered:
        raise CoverageError(f"no usage charges for {service!r}")
    rule = "best past level"
    return summarize(
        rule,
        backtest(
            uncovered[service], discount, rule=rule, history=history, horizon=horizon, step=step
        ),
    )


def format_backtests(rows: list[tuple[str, Summary]], *, discount: float) -> str:
    """One line per service: sized on 60 days, scored on the next 30, at ``discount``."""
    lines = [
        f"Sized on the past 60 days, scored on the next 30, at a {discount:.0%} discount:",
        f"{'service':<34}{'windows':>8}{'saved':>8}{'worst':>8}{'used':>7}{'hindsight':>11}",
    ]
    for name, r in rows:
        lines.append(
            f"{name[:33]:<34}{r.folds:>8}{r.saving_share:>8.1%}{r.worst_fold_share:>8.1%}"
            f"{r.utilization:>7.0%}{r.hindsight_share:>11.1%}"
        )
    lines.append("saved, worst and hindsight are shares of the uncovered cost")
    return "\n".join(lines)


def coverage_json(rows: list[ServiceCoverage], *, last_days: int = 90) -> str:
    """The coverage rows as JSON, largest uncovered cost first, for a dashboard."""
    return json.dumps(
        {
            "last_days": last_days,
            "services": [
                {
                    "service": r.service,
                    "usage": round(r.usage, 2),
                    "covered": round(r.covered, 2),
                    "covered_share": round(r.covered_share, 4),
                    "uncovered_daily_mean": round(r.uncovered_daily_mean, 2),
                    "steadiness": round(r.steadiness, 4),
                    "floor": round(r.floor, 2),
                }
                for r in rows
            ],
        },
        indent=2,
    )
