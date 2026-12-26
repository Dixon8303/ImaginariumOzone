"""The trading window, NYSE holidays, daylight saving and contract months."""

from datetime import date, datetime, timezone

import pytest

from futures_copilot import contracts
from futures_copilot.market_calendar import (
    CLOSED,
    NO_SESSION,
    OPEN,
    PRE_OPEN,
    closure_name,
    is_session_day,
    next_session_day,
    nyse_closures,
    nyse_early_closes,
    previous_session_day,
    session_at,
)

from .conftest import et


def days(mapping):
    return sorted(day.isoformat() for day in mapping)


def test_full_closures_2027():
    assert days(nyse_closures(2027)) == [
        "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
        "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
    ]


def test_full_closures_2028_have_no_new_years_day():
    # 1 January 2028 is a Saturday: the exchange does not close the Friday before.
    assert days(nyse_closures(2028)) == [
        "2028-01-17", "2028-02-21", "2028-04-14", "2028-05-29", "2028-06-19",
        "2028-07-04", "2028-09-04", "2028-11-23", "2028-12-25",
    ]
    assert is_session_day(date(2027, 12, 31))


def test_early_closes():
    assert days(nyse_early_closes(2023)) == ["2023-07-03", "2023-11-24"]
    assert days(nyse_early_closes(2026)) == ["2026-11-27", "2026-12-24"]
    assert days(nyse_early_closes(2027)) == ["2027-11-26"]
    assert days(nyse_early_closes(2028)) == ["2028-07-03", "2028-11-24"]


@pytest.mark.parametrize("year", [2015, 2020, 2026])
def test_no_early_close_on_thursday_the_second_of_july(year):
    # 4 July falls on a Saturday: Friday the 3rd is the holiday, Thursday is a full day.
    assert date(year, 7, 2) not in nyse_early_closes(year)
    assert closure_name(date(year, 7, 3)) == "Independence Day"
    assert is_session_day(date(year, 7, 2))


@pytest.mark.parametrize("day, open_for_business", [
    ("2021-12-24", False),  # Christmas on a Saturday, observed the Friday
    ("2021-12-31", True),   # New Year's Day on a Saturday is not observed
    ("2022-12-26", False),  # Christmas on a Sunday, observed the Monday
    ("2023-01-02", False),  # New Year's Day on a Sunday, observed the Monday
    ("2026-12-24", True),   # early close only
    ("2026-12-25", False),
    ("2026-12-31", True),
    ("2025-01-09", False),  # national day of mourning
    ("2027-03-26", False),  # Good Friday
    ("2021-06-18", True),   # Juneteenth was not an exchange holiday until 2022
    ("2026-12-26", False),  # Saturday
])
def test_session_days(day, open_for_business):
    assert is_session_day(date.fromisoformat(day)) is open_for_business


def test_next_and_previous_session_day_skip_holidays_and_weekends():
    assert next_session_day(date(2026, 12, 24)) == date(2026, 12, 28)
    assert previous_session_day(date(2026, 12, 28)) == date(2026, 12, 24)
    assert previous_session_day(date(2026, 12, 21)) == date(2026, 12, 18)


@pytest.mark.parametrize("clock, status", [
    ("09:29", PRE_OPEN), ("09:30", OPEN), ("11:29", OPEN), ("11:30", CLOSED), ("16:00", CLOSED), ("00:05", PRE_OPEN),
])
def test_window_edges(clock, status):
    assert session_at(et(f"2026-12-21 {clock}")).status == status


def test_minutes_left_and_to_open():
    assert session_at(et("2026-12-21 09:30")).minutes_left == 120
    assert session_at(et("2026-12-21 11:29")).minutes_left == 1
    assert session_at(et("2026-12-21 09:00")).minutes_to_open == 30
    assert session_at(et("2026-12-21 11:30")).minutes_left is None


def test_weekend_and_holiday_have_no_session():
    saturday = session_at(et("2026-12-19 10:00"))
    assert saturday.status == NO_SESSION and saturday.reason == "weekend"
    assert saturday.next_open == et("2026-12-21 09:30")
    christmas = session_at(et("2026-12-25 10:00"))
    assert christmas.status == NO_SESSION and "Christmas" in christmas.reason
    assert christmas.next_open == et("2026-12-28 09:30")


def test_after_the_close_the_next_open_is_the_next_session():
    assert session_at(et("2026-12-24 12:00")).next_open == et("2026-12-28 09:30")
    assert session_at(et("2026-12-24 10:00")).early_close == "Christmas Eve"


def test_the_window_follows_new_york_through_daylight_saving():
    # 09:30 in New York is 14:30 UTC in winter and 13:30 UTC in summer.
    assert session_at(datetime(2027, 3, 12, 14, 30, tzinfo=timezone.utc)).status == OPEN
    assert session_at(datetime(2027, 3, 12, 14, 29, tzinfo=timezone.utc)).status == PRE_OPEN
    assert session_at(datetime(2027, 3, 15, 13, 30, tzinfo=timezone.utc)).status == OPEN
    assert session_at(datetime(2027, 3, 15, 13, 29, tzinfo=timezone.utc)).status == PRE_OPEN
    assert session_at(datetime(2027, 11, 5, 13, 30, tzinfo=timezone.utc)).status == OPEN
    assert session_at(datetime(2027, 11, 8, 13, 30, tzinfo=timezone.utc)).status == PRE_OPEN
    assert session_at(datetime(2027, 11, 8, 14, 30, tzinfo=timezone.utc)).status == OPEN


def test_a_naive_time_is_refused():
    with pytest.raises(ValueError):
        session_at(datetime(2026, 12, 21, 10, 0))


# --- contract months ---------------------------------------------------------


@pytest.mark.parametrize("contract, last_day", [
    ("2026-12", "2026-12-18"),
    ("2027-03", "2027-03-19"),
    ("2027-06", "2027-06-17"),  # Friday the 18th is the Juneteenth holiday
    ("2027-09", "2027-09-17"),
    ("2027-12", "2027-12-17"),
    ("2026-06", "2026-06-18"),  # Juneteenth itself is the third Friday
    ("2008-03", "2008-03-20"),  # Good Friday was the third Friday
])
def test_last_trading_day(contract, last_day):
    assert contracts.expiry_day(contract).isoformat() == last_day


def test_a_contract_stops_at_the_open_on_its_last_day():
    assert contracts.expiry_moment("2027-03") == et("2027-03-19 09:30")


@pytest.mark.parametrize("today, front", [
    ("2026-12-17", "2026-12"), ("2026-12-18", "2027-03"), ("2026-12-21", "2027-03"),
    ("2027-03-18", "2027-03"), ("2027-03-19", "2027-06"), ("2027-01-04", "2027-03"),
])
def test_front_month(today, front):
    assert contracts.front(date.fromisoformat(today)) == front


@pytest.mark.parametrize("text", ["MESH7", "mesh7", "ESH7", "H7", "H27", "MESH27", "MESH2027", "2027-03", " mes h7 "])
def test_contract_spellings(text):
    assert contracts.parse(text, date(2026, 12, 21)) == "2027-03"


def test_a_one_digit_year_means_last_year_onward():
    today = date(2026, 12, 21)
    assert contracts.parse("Z6", today) == "2026-12"
    assert contracts.parse("H5", today) == "2025-03"
    assert contracts.parse("H4", today) == "2034-03"


@pytest.mark.parametrize("bad", ["MESF7", "2027-04", "MES1!", "garbage", "", "H", "MESH777"])
def test_unreadable_contracts_are_refused(bad):
    with pytest.raises(contracts.ContractError):
        contracts.parse(bad, date(2026, 12, 21))


def test_codes_and_order():
    assert contracts.code("MES", "2027-03") == "MESH7"
    assert contracts.code("ES", "2026-12") == "ESZ6"
    assert contracts.next_after("2026-12") == "2027-03"
    assert contracts.next_after("2027-03") == "2027-06"
    assert contracts.month_name("2027-06") == "June 2027"


@pytest.mark.parametrize("day, inside", [
    ("2027-03-10", False), ("2027-03-11", True), ("2027-03-15", True), ("2027-03-19", True), ("2027-03-20", False),
])
def test_roll_window(day, inside):
    assert contracts.in_roll_window("2027-03", date.fromisoformat(day)) is inside
