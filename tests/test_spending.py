from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext

import pytest

from kestrel_sdk.spending import (
    MAX_MICROS,
    BudgetSnapshot,
    CostCeiling,
    FixedExposure,
    InferenceTariff,
    SpendingWindow,
    usd_micros,
)


def test_rounds_costs_up_independently_of_context():
    with localcontext() as ctx:
        ctx.prec = 3
        assert usd_micros(Decimal("0.0625")) == 62500
        assert usd_micros(Decimal("119.00000001")) == 119000001
        assert usd_micros(Decimal("1e-300")) == 1
        assert usd_micros(Decimal(0)) == 0
    assert CostCeiling(1, 2, 3).total == 6


@pytest.mark.parametrize(
    "bad", [1.0, True, Decimal("NaN"), Decimal("-0.1"), Decimal("Infinity"), Decimal("1e16")]
)
def test_invalid_dollars(bad):
    with pytest.raises(ValueError):
        usd_micros(bad)


@pytest.mark.parametrize("bad", [False, 1.0, -1, MAX_MICROS, 2**64])
def test_rejects_unbounded_totals(bad):
    with pytest.raises(ValueError):
        CostCeiling(bad, 1, 0)


def test_nonrenewing_window_respects_holds_and_pause():
    start = datetime(2026, 1, 31, tzinfo=UTC)
    end = start + timedelta(days=30)
    window = SpendingWindow("s", start, end, 100)
    view = BudgetSnapshot(window, 50, 30, False)
    assert not view.permits(start - timedelta(seconds=1), 1)
    assert view.permits(start, 20)
    assert not view.permits(start + timedelta(days=1), 21)
    assert not view.permits(end, 0)
    assert not BudgetSnapshot(window, 0, 0, True).permits(start, 1)
    with pytest.raises(ValueError):
        BudgetSnapshot(window, 100, 1, False)
    with pytest.raises(ValueError):
        CostCeiling(0, 0, 0)
    for args in [
        ("", start, end, 100),
        ("s", start, end, 0),
        ("s", end, start, 5),
        ("s", start.replace(tzinfo=None), end, 5),
    ]:
        with pytest.raises(ValueError):
            SpendingWindow(*args)


def test_fixed_exposure_is_part_of_the_same_limit():
    start = datetime(2026, 1, 31, tzinfo=UTC)
    end = start + timedelta(days=30)
    window = SpendingWindow("s", start, end, 100, 20)
    assert BudgetSnapshot(window, 5, 30, False).remaining == 65
    with pytest.raises(ValueError):
        BudgetSnapshot(window, 0, 19, False)
    with pytest.raises(ValueError):
        SpendingWindow("s", start, end, 100, 101)


def test_inference_tariff_uses_full_context_and_conservative_integer_rounding():
    plan = InferenceTariff(400_000, 500, 750_000, 4_500_000, 550)
    assert plan.ceiling() == 318_874
    assert plan.ceiling(output_tokens=250) == 317_687
    assert InferenceTariff(1, 1, 1, 1, 1, 1).ceiling() == 4
    with localcontext() as ctx:
        ctx.prec = 1
        assert plan.ceiling(output_tokens=250) == 317_687
    for invalid in (False, 0, -1, 501, 1.5):
        with pytest.raises(ValueError):
            plan.ceiling(output_tokens=invalid)


@pytest.mark.parametrize("args", [
    (0, 1, 1, 1, 0), (1, 0, 1, 1, 0), (1, 1, 0, 1, 0),
    (1, 1, 1, False, 0), (1, 1, 1, 1, -1), (MAX_MICROS, 1, MAX_MICROS, 1, 1),
])
def test_invalid_inference_tariff(args):
    with pytest.raises(ValueError):
        InferenceTariff(*args)


def test_fixed_hold_only_counts_incremental_hosting_once():
    assert FixedExposure(300, 0, 10).total == 310
    assert FixedExposure(300, 20, 10).total == 330
    for invalid in (-1, False, 1.5, MAX_MICROS):
        with pytest.raises(ValueError):
            FixedExposure(300, invalid, 0)


def test_hosting_excludes_only_guaranteed_costs_without_creating_credit():
    costs = dict(provider_micros=40, setup_micros=3, combined_max_usd=Decimal("0.000010"))
    assert FixedExposure.from_hosting_costs(**costs, guaranteed_baseline_usd=Decimal("0.000007")).total == 46
    assert FixedExposure.from_hosting_costs(**costs, guaranteed_baseline_usd=Decimal("0.000012")).total == 43
    with pytest.raises(ValueError):
        FixedExposure.from_hosting_costs(**costs, guaranteed_baseline_usd=True)

    with localcontext() as ctx:
        ctx.prec = 3
        exposure = FixedExposure.from_hosting_costs(
            provider_micros=0, setup_micros=0,
            combined_max_usd=Decimal("50"), guaranteed_baseline_usd=Decimal("40.0000001"),
        )
        assert exposure.incremental_hosting_micros == 10_000_000


def test_multiple_choices_and_cache_write_ceiling():
    # One shared input at the maximum write rate, nine billed completions.
    plan = InferenceTariff(
        context_tokens=128_000, output_tokens=9 * 16_000, max_input_rate=6_000_000,
        max_output_rate=15_000_000, surcharge_bps=0, output_lines=9,
    )
    assert plan.ceiling() == 2_928_008


def test_batched_inference_reserves_each_billed_input_and_candidate():
    plan = InferenceTariff(3 * 128_000, 3 * 2 * 1_000, 750_000, 4_500_000, 0, input_lines=3, output_lines=6)
    assert plan.ceiling() == 315_007


def test_independent_rounding_cannot_undercut_sum_of_lines():
    plan = InferenceTariff(1, 202, 1, 4_500_000, 0, output_lines=2)
    assert plan.ceiling() == 1 + 2 * 455
    with pytest.raises(ValueError):
        InferenceTariff(1, 1, 1, 1, 0, input_lines=0)
