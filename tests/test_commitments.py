import datetime as dt

import numpy as np
import pyarrow as pa
import pytest

from finops_analytics.commitments import (
    RULES,
    backtest,
    best_level,
    break_even_scale,
    eligible_daily_usage,
    evaluate,
    summarize,
    trended,
)
from finops_analytics.synthetic import SAVINGS_PLAN_DISCOUNT, generate


def test_cost_and_saving_on_a_case_worked_by_hand() -> None:
    # Four days of usage and a commitment covering 100 a day at 30% off.
    outcome = evaluate([80, 100, 120, 200], commitment=100, discount=0.3)
    assert outcome.on_demand_cost == 500
    # The commitment costs 70 a day, 280. Usage above it: 20 + 100 = 120.
    assert outcome.cost == pytest.approx(400)
    assert outcome.saving == pytest.approx(100)
    assert outcome.saving_share == pytest.approx(0.2)
    assert outcome.covered == 380  # 80 + 100 + 100 + 100
    assert outcome.coverage == pytest.approx(0.76)
    assert outcome.utilization == pytest.approx(0.95)
    # 20 of the first day's commitment went unused, and it was paid at 70%.
    assert outcome.unused == pytest.approx(14)


def test_no_commitment_costs_exactly_the_on_demand_price() -> None:
    outcome = evaluate([80, 100], commitment=0, discount=0.3)
    assert (outcome.cost, outcome.saving, outcome.coverage, outcome.utilization) == (180, 0, 0, 1.0)


def test_a_commitment_above_all_usage_can_cost_more_than_none() -> None:
    outcome = evaluate([50, 60], commitment=200, discount=0.3)
    assert outcome.cost == pytest.approx(280) and outcome.saving == pytest.approx(-170)


@pytest.mark.parametrize("discount", [0.1, 0.28, 0.5, 0.72])
@pytest.mark.parametrize("seed", [0, 1, 2])
def test_the_quantile_rule_agrees_with_trying_every_level(discount: float, seed: int) -> None:
    usage = np.random.default_rng(seed).gamma(shape=4, scale=250, size=365)
    level = best_level(usage, discount)
    best = evaluate(usage, level, discount).saving
    # Saving is piecewise linear with corners at the observed values, so trying every
    # observed value (and a fine grid between them) covers every possible maximum.
    candidates = np.concatenate([usage, np.linspace(0, usage.max(), 2000)])
    assert all(evaluate(usage, c, discount).saving <= best + 1e-6 for c in candidates)
    # About a share 1 - discount of the days reach the chosen level.
    assert np.mean(usage >= level) == pytest.approx(1 - discount, abs=1 / 365 + 1e-9)


def test_a_bigger_discount_justifies_a_bigger_commitment() -> None:
    usage = np.random.default_rng(0).gamma(shape=4, scale=250, size=365)
    levels = [best_level(usage, d) for d in (0.1, 0.3, 0.5, 0.7, 0.9)]
    assert levels == sorted(levels) and levels[0] < np.median(usage) < levels[-1]


def test_flat_usage_is_committed_in_full() -> None:
    assert best_level([100.0] * 30, 0.28) == 100.0
    assert evaluate([100.0] * 30, 100.0, 0.28).saving_share == pytest.approx(0.28)


def test_the_trend_projection_moves_usage_to_where_it_is_heading() -> None:
    rising = 100.0 + 2.0 * np.arange(90)  # ends at 278, rising 2 a day
    projected = trended(rising, horizon=60)
    # The middle of the next 60 days is day 89 + 30, where the line reads 338.
    assert np.allclose(projected, 338.0)
    flat = np.full(90, 500.0)
    assert np.allclose(trended(flat, 60), 500.0)
    falling = 100.0 - 5.0 * np.arange(30)
    assert trended(falling, 90).min() == 0.0  # never below zero
    assert np.array_equal(trended(np.array([5.0]), 30), np.array([5.0]))


def test_a_backtest_never_uses_the_days_it_scores() -> None:
    rng = np.random.default_rng(3)
    usage = rng.gamma(4, 250, size=400)
    folds = backtest(usage, 0.28, history=90, horizon=60, step=50)
    assert [f.first_day for f in folds] == [90, 140, 190, 240, 290, 340]
    changed = usage.copy()
    changed[200:] *= 10  # nothing before day 200 changes
    again = backtest(changed, 0.28, history=90, horizon=60, step=50)
    assert [f.commitment for f in again[:3]] == [f.commitment for f in folds[:3]]
    assert again[3].commitment != folds[3].commitment
    for fold in folds:
        assert fold.outcome.days == 60
        assert fold.hindsight.saving >= fold.outcome.saving - 1e-9  # hindsight is an upper bound


def test_rules_are_ordered_as_expected_on_steady_usage() -> None:
    usage = np.random.default_rng(5).gamma(8, 100, size=720)
    result = {rule: summarize(rule, backtest(usage, 0.28, rule=rule)) for rule in RULES}
    assert result["none"].saving == 0 and result["none"].utilization == 1.0
    assert result["minimum"].utilization > 0.99
    assert result["best past level"].saving > result["minimum"].saving > 0
    assert result["best past level"].saving_share <= result["best past level"].hindsight_share
    assert result["average"].utilization < result["best past level"].utilization
    assert all(r.folds == 19 for r in result.values())


def test_on_shrinking_usage_the_trend_rule_holds_up_and_the_average_does_not() -> None:
    _, usage = eligible_daily_usage(generate().charges)
    shrinking = usage[::-1].copy()
    scores = {
        rule: summarize(rule, backtest(shrinking, SAVINGS_PLAN_DISCOUNT, rule=rule))
        for rule in RULES
    }
    assert scores["best level on the trend"].saving > scores["best past level"].saving
    assert scores["best past level"].saving > scores["average"].saving
    assert scores["best level on the trend"].worst_fold_share > scores["average"].worst_fold_share


def test_break_even_is_where_the_saving_crosses_zero() -> None:
    usage = np.full(30, 100.0)
    # Flat usage, fully committed at 28% off: paying 72 a day breaks even at usage 72.
    assert break_even_scale(usage, 100.0, 0.28) == pytest.approx(0.72, abs=1e-9)
    assert break_even_scale(usage, 0.0, 0.28) == 0.0
    rng = np.random.default_rng(1)
    varied = rng.gamma(4, 250, size=365)
    level = best_level(varied, 0.28)
    scale = break_even_scale(varied, level, 0.28)
    assert 0 < scale < 1
    assert evaluate(varied * scale, level, 0.28).saving == pytest.approx(0, abs=1e-3)
    assert evaluate(varied * (scale - 0.05), level, 0.28).saving < 0
    # A smaller commitment survives a bigger fall.
    assert break_even_scale(varied, level / 2, 0.28) < scale
    with pytest.raises(ValueError, match="already loses money"):
        break_even_scale(usage, 500.0, 0.28)


def test_eligible_usage_undoes_the_commitment_already_in_the_bill() -> None:
    def ts(day: int) -> dt.datetime:
        return dt.datetime(2025, 1, day)

    rows = [
        # day 1: 100 of compute, 60 of it under a plan (list 60), 40 on demand
        (ts(1), "Usage", "Compute", 60.0, "Used"),
        (ts(1), "Usage", "Compute", 40.0, None),
        (ts(1), "Usage", "Storage", 500.0, None),  # not eligible
        (ts(1), "Usage", "Compute", 0.0, "Unused"),  # the wasted part of the plan
        (ts(1), "Purchase", "Compute", 999.0, None),  # the plan's fee
        # day 2 has no compute at all; day 3 has 70
        (ts(2), "Usage", "Storage", 500.0, None),
        (ts(3), "Usage", "Compute", 70.0, None),
    ]
    charges = pa.table(
        {
            "ChargePeriodStart": [r[0] for r in rows],
            "ChargeCategory": [r[1] for r in rows],
            "ServiceCategory": [r[2] for r in rows],
            "ListCost": [r[3] for r in rows],
            "CommitmentDiscountStatus": pa.array([r[4] for r in rows], type=pa.string()),
        }
    )
    days, usage = eligible_daily_usage(charges)
    assert days == [dt.date(2025, 1, 1), dt.date(2025, 1, 2), dt.date(2025, 1, 3)]
    assert usage.tolist() == [100.0, 0.0, 70.0]
    with pytest.raises(ValueError, match="no usage rows in the service category 'Database'"):
        eligible_daily_usage(charges, "Database")


def test_the_synthetic_history_gives_two_years_of_daily_compute() -> None:
    days, usage = eligible_daily_usage(generate().charges)
    assert len(days) == len(usage) == 730 and usage.min() > 0
    assert usage[-90:].mean() > usage[:90].mean()  # the history grows


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (lambda: evaluate([], 1, 0.3), "non-empty series"),
        (lambda: evaluate([1, -1], 1, 0.3), "cannot be negative"),
        (lambda: evaluate([1, float("nan")], 1, 0.3), "finite"),
        (lambda: evaluate([1], -1, 0.3), "commitment cannot be negative"),
        (lambda: evaluate([1], 1, 0), "discount must be between 0 and 1"),
        (lambda: best_level([1], 1.0), "discount must be between 0 and 1"),
        (lambda: backtest([1.0] * 100, 0.3, rule="guess"), "unknown rule 'guess'"),
        (lambda: backtest([1.0] * 100, 0.3, step=0), "at least one day"),
        (lambda: backtest([1.0] * 100, 0.3), "100 days are too few"),
    ],
)
def test_bad_inputs_are_refused(call, message: str) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValueError, match=message):
        call()
