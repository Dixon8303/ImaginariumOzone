"""Exact arithmetic for prices and money.

Prices are held as whole ticks and money as whole cents, so nothing in the
engine depends on floating point. A price that is not on the tick grid is
refused: a mistyped or misread price must never be rounded into a verdict.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Optional

from .config import MAX_NUMBER_DIGITS, Instrument


class PriceError(ValueError):
    """A price or amount that cannot be used as given."""


# Commas are read only as thousands separators: 7,003.75. A decimal comma
# (7003,75) or a comma struck for the point would otherwise make a number a
# hundred times too large, so anything else with a comma in it is refused.
THOUSANDS = re.compile(r"[+-]?[1-9]\d{0,2}(?:,\d{3})+(?:\.\d*)?")  # no group of thousands starts with 0
LONGEST_NUMBER = 40  # characters; far more than any price or amount needs


def _decimal(value, what: str) -> Decimal:
    text = str(value).strip().replace("$", "")
    if len(text) > LONGEST_NUMBER or "_" in text:
        raise PriceError(f"{what} {value!r} is not a number")
    if "," in text:
        if not THOUSANDS.fullmatch(text):
            raise PriceError(f"{what} {value!r} is not a number: write the decimals with a point, "
                             "and commas only between thousands (7,003.75)")
        text = text.replace(",", "")
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise PriceError(f"{what} {value!r} is not a number") from None
    if not number.is_finite():
        raise PriceError(f"{what} {value!r} is not a number")
    if number and number.adjusted() + 1 >= MAX_NUMBER_DIGITS:
        raise PriceError(f"{what} {value!r} is out of range")
    return number


def _hundredths(number: Decimal) -> Optional[Fraction]:
    """The number exactly, or None when it has more than two decimal places
    that are not zero. Exact, so no context precision can round a stray digit
    away, and bounded, so a huge exponent cannot stall the arithmetic. The
    digits are read as written: no Decimal context touches them."""
    sign, digits, exponent = number.as_tuple()
    trailing = len(digits) - len("".join(map(str, digits)).rstrip("0"))
    if any(digits) and exponent + trailing < -2:
        return None
    if not any(digits):
        return Fraction(0)
    return Fraction(number)


# The form every price is stored in: whole points, a point, two decimals. At
# most nine digits before the point, which _decimal accepts too, so this path
# only ever answers what the long one would.
STORED_PRICE = re.compile(r"\d{1,9}\.\d\d")
_STEPS = {}  # an instrument's tick size in hundredths of a point


def to_ticks(price, inst: Instrument) -> int:
    """A price as a whole number of ticks. Refuses anything off the grid."""
    if isinstance(price, str) and STORED_PRICE.fullmatch(price):
        step = _STEPS.get(inst.tick_size)
        if step is None:
            step = _STEPS[inst.tick_size] = int(inst.tick_size * 100)
        hundredths = int(price[:-3]) * 100 + int(price[-2:])
        if hundredths > 0 and hundredths % step == 0:
            return hundredths // step
    number = _decimal(price, "price")
    if number <= 0:
        raise PriceError(f"price {price} must be above zero")
    exact = _hundredths(number)
    ticks = exact / Fraction(inst.tick_size) if exact is not None else None
    if ticks is None or ticks.denominator != 1:
        raise PriceError(f"price {price} is not on the {inst.tick_size} tick grid")
    return int(ticks)


def price_str(ticks: int, inst: Instrument) -> str:
    return f"{Decimal(ticks) * inst.tick_size:.2f}"


def points_str(ticks: int, inst: Instrument) -> str:
    return f"{Decimal(ticks) * inst.tick_size:.2f}"


def usd_to_cents(value, what: str = "amount") -> int:
    """A dollar amount as whole cents. Refuses fractions of a cent."""
    number = _decimal(value, what)
    exact = _hundredths(number)
    cents = exact * 100 if exact is not None else None
    if cents is None or cents.denominator != 1:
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
