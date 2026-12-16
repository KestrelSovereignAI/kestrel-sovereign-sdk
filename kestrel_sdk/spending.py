"""Exact, nonrenewing sponsor limits for hosts that authorize paid work."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

MAX_MICROS = 2**63 - 1


def validate_micros(amount: int) -> int:
    if type(amount) is not int or not 0 <= amount <= MAX_MICROS:
        raise ValueError("Expected a nonnegative integer number of USD millionths")
    return amount


def usd_micros(value: Decimal) -> int:
    """Round liabilities up to whole millionths without context-dependent rounding."""
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0 or value > MAX_MICROS:
        raise ValueError("Expected a finite nonnegative USD amount")
    if not value:
        return 0
    if value < Decimal("0.000001"):
        return 1
    numerator, denominator = value.as_integer_ratio()
    return validate_micros((numerator * 1_000_000 + denominator - 1) // denominator)


class Expense(StrEnum):
    MODEL = "model"
    DELIVERY = "delivery"
    OVERHEAD = "overhead"


@dataclass(frozen=True, slots=True)
class CostCeiling:
    """Whole-operation upper bounds, including every split message and tool."""

    model: int
    delivery: int
    overhead: int

    def __post_init__(self):
        if not validate_micros(self.total):
            raise ValueError("Cannot reserve an empty quote")

    @property
    def total(self) -> int:
        return sum(validate_micros(self.amount(item)) for item in Expense)

    def amount(self, item: Expense) -> int:
        return getattr(self, Expense(item).value)


@dataclass(frozen=True, slots=True)
class SpendingWindow:
    sponsor: str
    starts_at: datetime
    ends_at: datetime
    limit_micros: int
    fixed_hold_micros: int = 0

    def __post_init__(self):
        if not isinstance(self.sponsor, str) or not self.sponsor.strip():
            raise ValueError("Sponsor required")
        if not validate_micros(self.limit_micros):
            raise ValueError("Positive sponsor limit required")
        if validate_micros(self.fixed_hold_micros) > self.limit_micros:
            raise ValueError("Fixed exposure exceeds the sponsor limit")
        for stamp in (self.starts_at, self.ends_at):
            if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
                raise ValueError("Spending timestamps must include an offset")
        if self.starts_at >= self.ends_at:
            raise ValueError("Invalid spending period")


@dataclass(frozen=True, slots=True)
class BudgetSnapshot:
    window: SpendingWindow
    committed: int
    held: int
    paused: bool

    def __post_init__(self):
        validate_micros(self.committed)
        validate_micros(self.held)
        if self.held < self.window.fixed_hold_micros:
            raise ValueError("Fixed exposure must remain reserved")
        validate_micros(self.remaining)

    @property
    def remaining(self) -> int:
        return self.window.limit_micros - self.committed - self.held

    def permits(self, now: datetime, additional: int) -> bool:
        return (
            not self.paused
            and self.window.starts_at <= now < self.window.ends_at
            and validate_micros(additional) <= self.remaining
        )
