"""Quarterly contract months for MES and ES.

A zone is a price level on one contract. The next contract trades at a
different price, so a zone does not carry across a roll. This module knows
when each contract stops trading and which one is current.

A contract month is held as "YYYY-MM" ("2027-03") and shown with its exchange
code ("MESH7").
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Tuple

from .config import CONTRACT_MONTH_CODES, EXPIRY_TIME, ROLL_WINDOW_DAYS
from .market_calendar import ET, FRI, _nth_weekday, is_session_day

_LETTER_MONTH = {letter: month for month, letter in CONTRACT_MONTH_CODES.items()}
_MONTH_NAMES = {3: "March", 6: "June", 9: "September", 12: "December"}


class ContractError(ValueError):
    """A contract month that cannot be read or used."""


def split(contract: str) -> Tuple[int, int]:
    year, month = contract.split("-")
    return int(year), int(month)


def _key(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def code(symbol: str, contract: str) -> str:
    """The exchange code, e.g. MESH7 for the March 2027 micro contract."""
    year, month = split(contract)
    return f"{symbol}{CONTRACT_MONTH_CODES[month]}{year % 10}"


def month_name(contract: str) -> str:
    year, month = split(contract)
    return f"{_MONTH_NAMES[month]} {year}"


def expiry_day(contract: str) -> date:
    """The last day the contract trades: the third Friday of its month, or the
    business day before when the exchange is closed that Friday."""
    year, month = split(contract)
    day = _nth_weekday(year, month, FRI, 3)
    while not is_session_day(day):
        day -= timedelta(days=1)
    return day


def expiry_moment(contract: str) -> datetime:
    """When the contract stops trading (09:30 New York time on its last day)."""
    return datetime.combine(expiry_day(contract), EXPIRY_TIME, tzinfo=ET)


def next_after(contract: str) -> str:
    year, month = split(contract)
    return _key(year + 1, 3) if month == 12 else _key(year, month + 3)


def front(day: date) -> str:
    """The nearest contract still trading through that day's window. On its
    last day a contract stops at 09:30, the minute the window opens, so that
    day already belongs to the next one."""
    contract = _key(day.year, ((day.month - 1) // 3 + 1) * 3)
    while expiry_day(contract) <= day:
        contract = next_after(contract)
    return contract


def in_roll_window(contract: str, day: date) -> bool:
    last = expiry_day(contract)
    return last - timedelta(days=ROLL_WINDOW_DAYS) <= day <= last


def parse(text: str, today: date) -> str:
    """Read a contract month as the trader writes it: MESH7, ESH7, H7, H27,
    MESH2027 or 2027-03. A one-digit year means the year ending in that digit
    from last year onward."""
    cleaned = re.sub(r"[\s!]", "", str(text).upper())
    dated = re.fullmatch(r"(\d{4})-(\d{1,2})", cleaned)
    if dated:
        year, month = int(dated.group(1)), int(dated.group(2))
    else:
        coded = re.fullmatch(r"(?:MES|ES)?([HMUZ])(\d{4}|\d{1,2})", cleaned)
        if not coded:
            raise ContractError(
                f"cannot read the contract {text!r}; write it like MESH7 or 2027-03 "
                "(H March, M June, U September, Z December)")
        month = _LETTER_MONTH[coded.group(1)]
        digits = coded.group(2)
        if len(digits) == 4:
            year = int(digits)
        elif len(digits) == 2:
            year = 2000 + int(digits)
        else:
            year = next(y for y in range(today.year - 1, today.year + 9) if y % 10 == int(digits))
    if month not in CONTRACT_MONTH_CODES:
        raise ContractError("MES and ES contracts are quarterly: March (H), June (M), September (U), December (Z)")
    if not 2000 <= year <= 2100:
        raise ContractError(f"the contract year {year} is not usable")
    return _key(year, month)
