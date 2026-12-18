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
    return _convert_micros(value, round_up=True)


def _convert_micros(value: Decimal, *, round_up: bool) -> int:
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0 or value > MAX_MICROS:
        raise ValueError("Expected a finite nonnegative USD amount")
    if not value:
        return 0
    if value < Decimal("0.000001"):
        return int(round_up)
    numerator, denominator = value.as_integer_ratio()
    offset = denominator - 1 if round_up else 0
    return validate_micros((numerator * 1_000_000 + offset) // denominator)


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


@dataclass(frozen=True, slots=True)
class InferenceTariff:
    """Prepaid exposure for ONE physical request. Rates are USD micros per million tokens.

    context_tokens bounds ALL input billed for the physical request, including
    hidden framing, history and tools. Sum the enforced context maxima for
    every independently billed prompt or repeated input. Do not use a single
    context for a batch. An estimate is not an upper bound.
    Rates must cover the highest applicable price across all enabled billing
    classes, including cache writes, reasoning, priority and long contexts.
    Output covers every prompt, choice and candidate. The default contract is
    one input charge, one output charge and one pooled fee, each rounded up
    to a microdollar. For independently rounded token lines, supply their
    maximum counts. Include all other charges in request_micros, including
    add-ons, minimum fees and any coarser or separate rounding of fees.
    Hosts must enforce these bounds on the wire and refuse unknown charges.
    """

    context_tokens: int
    output_tokens: int
    max_input_rate: int
    max_output_rate: int
    surcharge_bps: int
    request_micros: int = 0
    input_lines: int = 1
    output_lines: int = 1

    def __post_init__(self):
        for value in (self.context_tokens, self.output_tokens, self.max_input_rate, self.max_output_rate):
            if not validate_micros(value):
                raise ValueError("A paid inference tariff requires positive rates and limits")
        if not validate_micros(self.input_lines) or not validate_micros(self.output_lines):
            raise ValueError("Require positive upper bounds on billing lines")
        validate_micros(self.surcharge_bps)
        validate_micros(self.request_micros)
        self.ceiling()

    def ceiling(self, *, output_tokens: int | None = None) -> int:
        """Round each line and the combined surcharge upward, using only integers."""
        output = self.output_tokens if output_tokens is None else output_tokens
        if not validate_micros(output) or output > self.output_tokens:
            raise ValueError("Output is outside the approved range")
        # sum(ceil(line)) <= ceil(sum(lines)) + count - 1 per token class.
        base = (
            (self.max_input_rate * self.context_tokens + 999_999) // 1_000_000
            + (self.max_output_rate * output + 999_999) // 1_000_000
            + self.input_lines - 1 + self.output_lines - 1
            + self.request_micros
        )
        return validate_micros((base * (10_000 + self.surcharge_bps) + 9_999) // 10_000)


@dataclass(frozen=True, slots=True)
class FixedExposure:
    """One window. Shared capacity already paid for is outside the incremental ceiling."""

    provider_micros: int
    incremental_hosting_micros: int
    setup_micros: int

    def __post_init__(self):
        validate_micros(self.total)

    @classmethod
    def from_hosting_costs(
        cls, *, provider_micros: int, setup_micros: int,
        combined_max_usd: Decimal, guaranteed_baseline_usd: Decimal,
    ) -> "FixedExposure":
        """Subtract only costs guaranteed without the campaign for the identical period.

        Shared grants, expected traffic and unused capacity are not guaranteed
        baseline spend. Never use a saving to offset other pilot expenses.
        """
        combined = usd_micros(combined_max_usd)
        # An offset is the reverse of a liability. Validate both inputs, but
        # deduct only complete, guaranteed microdollars, even at low precision.
        baseline = _convert_micros(guaranteed_baseline_usd, round_up=False)
        incremental = max(0, combined - baseline)
        return cls(provider_micros, incremental, setup_micros)

    @property
    def total(self) -> int:
        return sum(validate_micros(v) for v in (
            self.provider_micros, self.incremental_hosting_micros, self.setup_micros
        ))
