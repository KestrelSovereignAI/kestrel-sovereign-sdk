from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext

import pytest

from kestrel_sdk.spending import (
    MAX_MICROS,
    BudgetSnapshot,
    CostCeiling,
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
