"""
Decimal-only money helpers.

Every monetary value in CASHGUARD MUST be represented as Decimal.
Floats are never used for money because they introduce rounding
errors that are unacceptable in a financial reconciliation system.
"""
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from typing import Union

TWO_PLACES = Decimal("0.01")

NumberLike = Union[str, int, float, Decimal]


def to_money(value: NumberLike) -> Decimal:
    """Convert any numeric-like input into a 2-decimal-place Decimal.

    Raises ValueError on invalid input instead of silently coercing,
    since a bad amount must never enter the ledger unnoticed.
    """
    if value is None:
        raise ValueError("Monetary value cannot be None")
    try:
        # Route through str() for float inputs to avoid binary-float noise
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid monetary value: {value!r}") from exc
    return dec.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def zero() -> Decimal:
    return Decimal("0.00")


def add(*values: NumberLike) -> Decimal:
    total = zero()
    for v in values:
        total += to_money(v)
    return total.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def subtract(a: NumberLike, b: NumberLike) -> Decimal:
    return (to_money(a) - to_money(b)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def is_positive(value: NumberLike) -> bool:
    return to_money(value) > zero()


def min_money(a: NumberLike, b: NumberLike) -> Decimal:
    a_d, b_d = to_money(a), to_money(b)
    return a_d if a_d <= b_d else b_d
