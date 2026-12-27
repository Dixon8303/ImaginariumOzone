"""The trading window and the days it exists on.

The plan trades 09:30-11:30 New York time and is anchored on the NYSE cash
open. On a day the NYSE is closed there is no 09:30 open, so there is no
session, even though the futures trade.

NYSE holidays are computed from the exchange's rules rather than kept as a
list, so the calendar does not run out. Closures nobody can compute (a day of
mourning, a storm) are listed in SPECIAL_CLOSURES and need a code change.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from datetime import date, datetime, timedelta, timezone
from typing import Dict, Optional
from zoneinfo import ZoneInfo

from .config import OPERATOR_TZ, SESSION_TZ, WINDOW_CLOSE, WINDOW_OPEN

ET = ZoneInfo(SESSION_TZ)
PT = ZoneInfo(OPERATOR_TZ)

MON, TUE, WED, THU, FRI, SAT, SUN = range(7)

# Unscheduled full-day NYSE closures. Add to this when one is announced.
SPECIAL_CLOSURES: Dict[date, str] = {
    date(2018, 12, 5): "National Day of Mourning",
    date(2025, 1, 9): "National Day of Mourning",
}

JUNETEENTH_FIRST_YEAR = 2022


def easter(year: int) -> date:
    """Easter Sunday in the Gregorian calendar (anonymous algorithm)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * el) // 451
    month = (h + el - 7 * m + 114) // 31
    day = (h + el - 7 * m + 114) % 31 + 1
    return date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    last = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(day: date, saturday_to_friday: bool = True) -> Optional[date]:
    """Where a fixed-date holiday is observed. None means it is not observed."""
    if day.weekday() == SAT:
        return day - timedelta(days=1) if saturday_to_friday else None
    if day.weekday() == SUN:
        return day + timedelta(days=1)
    return day


def nyse_closures(year: int) -> Dict[date, str]:
    """Full-day NYSE closures in a year."""
    return dict(_closures(year))


@lru_cache(maxsize=None)
def _closures(year: int) -> Dict[date, str]:
    # Kept per year: every command asks about the same few years many times.
    # Never handed out as it is, so no caller can change it.
    out: Dict[date, str] = {}

    def add(day: Optional[date], name: str) -> None:
        if day is not None:
            out[day] = name

    # New Year's Day on a Saturday is not observed: the Friday before is the
    # last business day of the accounting year and the exchange stays open.
    add(_observed(date(year, 1, 1), saturday_to_friday=False), "New Year's Day")
    add(_nth_weekday(year, 1, MON, 3), "Martin Luther King Jr. Day")
    add(_nth_weekday(year, 2, MON, 3), "Washington's Birthday")
    add(easter(year) - timedelta(days=2), "Good Friday")
    add(_last_weekday(year, 5, MON), "Memorial Day")
    if year >= JUNETEENTH_FIRST_YEAR:
        add(_observed(date(year, 6, 19)), "Juneteenth")
    add(_observed(date(year, 7, 4)), "Independence Day")
    add(_nth_weekday(year, 9, MON, 1), "Labor Day")
    add(_nth_weekday(year, 11, THU, 4), "Thanksgiving Day")
    add(_observed(date(year, 12, 25)), "Christmas Day")
    for day, name in SPECIAL_CLOSURES.items():
        if day.year == year:
            out[day] = name
    return out


def nyse_early_closes(year: int) -> Dict[date, str]:
    """Days the NYSE closes at 13:00 New York time.

    The plan's window ends at 11:30, so an early close never cuts it short.
    It is reported because those sessions are thin.
    """
    return dict(_early_closes(year))


@lru_cache(maxsize=None)
def _early_closes(year: int) -> Dict[date, str]:
    out: Dict[date, str] = {}
    out[_nth_weekday(year, 11, THU, 4) + timedelta(days=1)] = "day after Thanksgiving"
    eve = date(year, 12, 24)
    if eve.weekday() in (MON, TUE, WED, THU):
        out[eve] = "Christmas Eve"
    third = date(year, 7, 3)
    if third.weekday() in (MON, TUE, WED, THU):
        out[third] = "day before Independence Day"
    closures = _closures(year)
    return {day: name for day, name in out.items() if day not in closures}


def closure_name(day: date) -> Optional[str]:
    if day.weekday() >= SAT:
        return "weekend"
    return _closures(day.year).get(day)


def is_session_day(day: date) -> bool:
    return closure_name(day) is None


def window_bounds(day: date) -> "tuple[datetime, datetime]":
    return (
        datetime.combine(day, WINDOW_OPEN, tzinfo=ET),
        datetime.combine(day, WINDOW_CLOSE, tzinfo=ET),
    )


def next_session_day(after: date) -> date:
    day = after + timedelta(days=1)
    while not is_session_day(day):
        day += timedelta(days=1)
    return day


def previous_session_day(before: date) -> date:
    day = before - timedelta(days=1)
    while not is_session_day(day):
        day -= timedelta(days=1)
    return day


OPEN = "OPEN"
PRE_OPEN = "PRE_OPEN"
CLOSED = "CLOSED"
NO_SESSION = "NO_SESSION"


@dataclass(frozen=True)
class Session:
    """Where a moment sits relative to the trading window."""

    now: datetime  # New York time
    session_date: date
    status: str  # OPEN, PRE_OPEN, CLOSED or NO_SESSION
    reason: str
    open_at: Optional[datetime]  # this date's window, None when there is none
    close_at: Optional[datetime]
    next_open: datetime  # the next window open at or after this moment
    early_close: Optional[str]

    @property
    def is_open(self) -> bool:
        return self.status == OPEN

    # Both moments are turned into UTC before they are subtracted: Python
    # subtracts two times of the same zone by their wall clocks, which is an
    # hour wrong across a change of clocks.

    @property
    def minutes_left(self) -> Optional[int]:
        if not self.is_open or self.close_at is None:
            return None
        return int((to_utc(self.close_at) - to_utc(self.now)).total_seconds() // 60)

    def in_last_minutes(self, minutes: int) -> bool:
        """Whether the moment is inside the last `minutes` of an open window:
        from that many whole minutes before the close, as the window itself
        runs from a whole minute to a whole minute."""
        if not self.is_open or self.close_at is None:
            return False
        return (to_utc(self.close_at) - to_utc(self.now)).total_seconds() <= minutes * 60

    @property
    def minutes_to_open(self) -> int:
        seconds = (to_utc(self.next_open) - to_utc(self.now)).total_seconds()
        return max(0, int(-(-seconds // 60)))


def session_at(moment: datetime) -> Session:
    """The session state at an aware datetime."""
    if moment.tzinfo is None:
        raise ValueError("session_at needs a timezone-aware datetime")
    now = moment.astimezone(ET)
    day = now.date()
    closed_for = closure_name(day)
    early = _early_closes(day.year).get(day)

    if closed_for is not None:
        nxt = next_session_day(day)
        reason = "weekend" if closed_for == "weekend" else f"NYSE closed: {closed_for}"
        return Session(now, day, NO_SESSION, reason, None, None, window_bounds(nxt)[0], None)

    open_at, close_at = window_bounds(day)
    if now < open_at:
        return Session(now, day, PRE_OPEN, "before the 09:30 open", open_at, close_at, open_at, early)
    if now < close_at:
        return Session(now, day, OPEN, "inside the trading window", open_at, close_at, open_at, early)
    nxt_open = window_bounds(next_session_day(day))[0]
    return Session(now, day, CLOSED, "after the 11:30 close", open_at, close_at, nxt_open, early)


def to_utc(moment: datetime) -> datetime:
    return moment.astimezone(timezone.utc)


def clock_str(moment: datetime) -> str:
    """The same moment in New York and Pacific time, for the operator."""
    et = moment.astimezone(ET)
    pt = moment.astimezone(PT)
    return f"{et:%a %Y-%m-%d %H:%M} ET ({pt:%H:%M} PT)"
