"""Exact arithmetic for prices and money.

Prices are held as whole ticks and money as whole cents, so nothing in the
engine depends on floating point. A price that is not on the tick grid is
refused: a mistyped or misread price must never be rounded into a verdict.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from fractions import Fraction

from .config import MAX_NUMBER_DIGITS, Instrument


class PriceError(ValueError):
    """A price or amount that cannot be used as given."""


def _decimal(value, what: str) -> Decimal:
    text = str(value).strip().replace(",", "").replace("$", "")
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise PriceError(f"{what} {value!r} is not a number") from None
    if not number.is_finite():
        raise PriceError(f"{what} {value!r} is not a number")
    if number and number.adjusted() + 1 >= MAX_NUMBER_DIGITS:
        raise PriceError(f"{what} {value!r} is out of range")
    return number


def to_ticks(price, inst: Instrument) -> int:
    """A price as a whole number of ticks. Refuses anything off the grid."""
    number = _decimal(price, "price")
    if number <= 0:
        raise PriceError(f"price {price} must be above zero")
    ticks = number / inst.tick_size
    if ticks != ticks.to_integral_value():
        raise PriceError(f"price {price} is not on the {inst.tick_size} tick grid")
    return int(ticks)


def price_str(ticks: int, inst: Instrument) -> str:
    return f"{Decimal(ticks) * inst.tick_size:.2f}"


def points_str(ticks: int, inst: Instrument) -> str:
    return f"{Decimal(ticks) * inst.tick_size:.2f}"


def usd_to_cents(value, what: str = "amount") -> int:
    """A dollar amount as whole cents. Refuses fractions of a cent."""
    number = _decimal(value, what)
    cents = number * 100
    if cents != cents.to_integral_value():
        raise PriceError(f"{what} {value} has a fraction of a cent")
    return int(cents)


def usd_str(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    dollars, rest = divmod(abs(cents), 100)
    return f"{sign}${dollars:,}.{rest:02d}"


def ratio_floor(value: Fraction, places: int = 2) -> str:
    """A ratio cut down, never rounded up, so 2.999 is never shown as 3.00."""
    scale = 10**places
    scaled = (value * scale).__floor__()
    sign = "-" if scaled < 0 else ""
    whole, rest = divmod(abs(scaled), scale)
    return f"{sign}{whole}.{rest:0{places}d}"


def r_str(value: Fraction) -> str:
    """An R multiple to two places, rounded half away from zero, with a sign."""
    scaled = (abs(value) * 100 + Fraction(1, 2)).__floor__()
    whole, rest = divmod(scaled, 100)
    sign = "-" if value < 0 and scaled else "+"
    return f"{sign}{whole}.{rest:02d}R"
