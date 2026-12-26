"""The everyday commands: status, zones, releases, the calculator, notes."""

import re

import pytest

from .conftest import SHORT


# --- status ---------------------------------------------------------------------


def test_status_before_anything_is_set(desk):
    lines = desk.at("08:00").run("status").text.splitlines()
    assert lines[0] == "Mon 2026-12-21 08:00 ET (05:00 PT)"
    assert lines[1] == "Window: NOT OPEN YET. Opens 09:30 ET, in 1h 30m. No trading before then."
    assert lines[2] == "Phase DEMO | instrument MES | risk cap not set | stop beyond the swing"
    assert lines[3] == "RISK CAP NOT SET: nothing can be sized until it is (config set max_risk AMOUNT)."
    assert lines[4].startswith("Contract month not set (the front month is MESH7).")
    assert lines[5] == "Day: 0 of 2 trades | realized $0.00 | consecutive losses 0 | this week 0"
    assert lines[6] == "Zones: none marked. Criterion 2 cannot pass without a zone marked before the open."
    assert lines[7] == "Journal: empty"


@pytest.mark.parametrize("day, clock, expected", [
    ("2026-12-21", "09:30", "Window: OPEN, 2h 00m left (closes 11:30 ET)"),
    ("2026-12-21", "11:29", "Window: OPEN, 1 min left (closes 11:30 ET)"),
    ("2026-12-21", "11:30", "Window: CLOSED at 11:30 ET. Stop trading. Next session Tue 2026-12-22 09:30 ET, in 22h 00m."),
    ("2026-12-26", "10:00", "Window: NO SESSION TODAY (weekend). Next session Mon 2026-12-28 09:30 ET, in 1d 23h."),
    ("2026-12-25", "10:00", "Window: NO SESSION TODAY (NYSE closed: Christmas Day). "
                            "Next session Mon 2026-12-28 09:30 ET, in 2d 23h."),
])
def test_status_tells_the_trader_when_to_stop(desk, day, clock, expected):
    assert desk.at(clock, day=day).run("status").text.splitlines()[1] == expected


def test_status_on_an_early_close_day(desk):
    text = desk.at("10:00", day="2026-12-24").run("status").text
    assert "Window: OPEN, 1h 30m left" in text
    assert "NYSE closes early today (Christmas Eve): thin session." in text


def test_the_clock_follows_daylight_saving(desk):
    summer = desk.at("09:30", day="2027-07-06").run("status").text.splitlines()
    assert summer[0] == "Tue 2027-07-06 09:30 ET (06:30 PT)"
    assert summer[1].startswith("Window: OPEN, 2h 00m left")


def test_status_shows_options_and_what_is_waiting(ready):
    ready.at("08:10").run("config set news_blackout on")
    ready.run("config set last_entry_minutes 20")
    ready.run("config set one_position off")
    ready.at("10:00").run("config set max_risk 75")
    text = ready.run("status").text
    assert "Options on: news_blackout, last_entry_minutes 20" in text
    assert "Switched OFF: one_position" in text
    assert "Waiting for the next session: max_risk -> $75.00" in text
    assert "risk cap $50.00" in text


def test_config_show_lists_every_setting(ready):
    text = ready.run("config show").text
    for line in ("  phase: DEMO", "  max_risk: $50.00", "  balance: not set", "  commission_mes: $1.25",
                 "  slippage_ticks: 1", "  require_premarked_zone: on", "  one_position: on",
                 "  size_includes_costs: off", "  stop_anchor: swing", "  size_to_daily_limit: on",
                 "  contract: not set", "  news_blackout: off", "  flat_at_close: off",
                 "  last_entry_minutes: off", "  weekly_trade_cap: off", "  min_stop_ticks: off",
                 "  max_contracts: off"):
        assert line in text.splitlines()
    assert "unknown setting" in ready.run("config set leverage 10", code=2).text
    assert "needs a value" in ready.run("config set max_risk", code=2).text


# --- zones ------------------------------------------------------------------------


AUTO_ZONE_ID = re.compile(r"Z-[0-9a-f]{6}")


def test_marking_zones(desk):
    desk.at("08:00")
    first = desk.run("zone add 7010 7013")
    # A zone given no id gets a random one, like every record: a zone marked
    # before a restore cannot take the id of one the restored rows hold.
    one = first.record["zone_id"]
    assert AUTO_ZONE_ID.fullmatch(one)
    assert first.text == f"{one} 7010.00-7013.00 marked at 08:00 ET: pre-marked for today's session."
    assert first.record["low"] == "7010.00" and first.record["contract"] is None
    wide = desk.run("zone add 6990 6976 --label wide")  # edges in either order
    two = wide.record["zone_id"]
    assert AUTO_ZONE_ID.fullmatch(two) and two != one
    assert wide.text.splitlines()[0] == f"{two} 6976.00-6990.00 marked at 08:00 ET: pre-marked for today's session."
    assert wide.text.splitlines()[1] == "Note: this zone is 14.00 pts tall. A zone that wide is hard to call a level."
    assert desk.run("zone list").text.splitlines() == [
        f"{one} 7010.00-7013.00 (pre-marked, marked Dec 21 08:00 ET)",
        f"{two} 6976.00-6990.00 wide (pre-marked, marked Dec 21 08:00 ET)",
    ]


def test_zone_ids_are_never_reused(desk):
    desk.at("08:00").run("zone add 7010 7013 --id R1")
    assert "has been used before" in desk.run("zone add 7000 7001 --id r1", code=2).text
    desk.run("zone remove --id R1")
    assert "has been used before" in desk.run("zone add 7000 7001 --id R1", code=2).text  # even once removed
    assert "1 to 12 letters" in desk.run("zone add 7000 7001 --id 'bad id!'", code=2).text
    assert "needs the two edges" in desk.run("zone add 7000", code=2).text
    assert "tick" in desk.run("zone add 7000.10 7001", code=2).text
    assert "no active zone" in desk.run("zone remove --id R1", code=2).text
    assert desk.run("zone list").text == "No zones marked."


def test_a_zone_marked_after_the_close_is_for_the_next_session(desk):
    marked = desk.at("15:00").run("zone add 7010 7013 --id R1").text
    assert marked == "R1 7010.00-7013.00 marked at 15:00 ET, after the open. It counts as a level in the path " \
                     "today and becomes usable as an entry zone from the next session."
    weekend = desk.at("10:00", day="2026-12-26").run("zone add 6976 6980 --id S1").text
    assert weekend == "S1 6976.00-6980.00 marked at 10:00 ET: pre-marked for the next session."
    monday = desk.at("09:00", day="2026-12-28").run("zone list").text
    assert monday.count("pre-marked") == 2


def test_too_many_zones_is_flagged(desk):
    desk.at("08:00")
    for number in range(6):
        added = desk.run(f"zone add {7000 + 10 * number} {7001 + 10 * number}")
        assert "Note:" not in added.text
    seventh = desk.run("zone add 7100 7101").text
    assert "Note: 7 zones are now marked. With this many levels price is always near one." in seventh
    assert "7 zones are marked" in desk.run("status").text


# --- scheduled releases ----------------------------------------------------------------


def test_registering_and_removing_releases(desk):
    desk.at("08:00")
    added = desk.run('event add 10:00 "ISM Manufacturing"')
    event_id = added.record["event_id"]
    assert added.text == (f"{event_id} registered: 2026-12-21 10:00 ET ISM Manufacturing (tier 1): "
                          "proposed no-entry window 09:50-10:15 ET.")
    desk.run('event add 10:00 "Consumer Confidence" --tier 2 --date 2026-12-22')
    desk.run('event add 10:30 "EIA crude" --tier 3 --date 2026-12-23')
    listed = desk.run("event list").text.splitlines()
    assert listed[0] == f"{event_id} 2026-12-21 10:00 ET ISM Manufacturing (tier 1)"
    assert listed[1].endswith("2026-12-22 10:00 ET Consumer Confidence (tier 2)")
    assert listed[2].endswith("2026-12-23 10:30 ET EIA crude (tier 3)")
    assert "Release today: 10:00 ET ISM Manufacturing (tier 1): proposed no-entry window 09:50-10:15 ET" \
        in desk.run("status").text
    tier3 = desk.at("08:00", day="2026-12-23").run("status").text
    assert "Release today: 10:30 ET EIA crude (tier 3)" in tier3 and "no-entry window 10:30" not in tier3

    assert desk.run(f"event remove --id {event_id}").text == f"{event_id} removed."
    assert "no event" in desk.run(f"event remove --id {event_id}", code=2).text
    assert len(desk.run("event list").text.splitlines()) == 2


def test_a_release_needs_a_real_time_and_date(desk):
    assert "HH:MM" in desk.run('event add 25:00 "x"', code=2).text
    assert "HH:MM" in desk.run('event add 10am "x"', code=2).text
    assert "YYYY-MM-DD" in desk.run('event add 10:00 "x" --date 12/22', code=2).text
    assert "needs a time and a name" in desk.run("event add 10:00", code=2).text
    assert desk.run("event list").text == "No releases registered."


def test_with_the_blackout_on_status_names_the_rule(ready):
    ready.at("08:10").run("config set news_blackout on")
    ready.run('event add 10:00 "ISM Manufacturing"')
    assert "Release today: 10:00 ET ISM Manufacturing (tier 1): no new entry 09:50-10:15 ET" in ready.run("status").text


# --- the calculator ------------------------------------------------------------------------


def test_the_calculator_is_arithmetic_not_approval(ready):
    lines = ready.run("size --entry 7003.75 --stop 7008.50 --target 6980").text.splitlines()
    assert lines == [
        "CALCULATOR ONLY. This is arithmetic, not a trade approval.",
        "SHORT MES: entry 7003.75, stop 7008.50 = 4.75 pts = $23.75 per contract",
        "2 contract(s) risk $47.50 of $50.00",
        "+1R 6999.00 | +2R 6994.25 | +3R 6989.50 (the nearest zone in the way must be at or beyond +3R)",
        "Target 6980.00: 1:5.00, which meets 1:3",
        "Estimated cost per contract: $3.75 on a win, $5.00 on a loss (21% of 1R)",
    ]
    assert ready.run("size --entry 7003.75 --stop 7008.50").written == []  # nothing is journalled


def test_the_calculator_reads_the_side_from_the_stop(desk):
    text = desk.run("size --entry 6985.25 --stop 6980.50").text
    assert "LONG MES: entry 6985.25, stop 6980.50 = 4.75 pts = $23.75 per contract" in text
    assert "Risk cap not set: no contract count." in text
    assert "+1R 6990.00 | +2R 6994.75 | +3R 6999.50" in text


def test_the_calculator_says_when_the_stop_is_too_wide(desk):
    wide = desk.run("size --entry 7003.75 --stop 7020 --risk 50").text
    assert "NO TRADE — STOP TOO WIDE FOR RISK CAP ($50.00)." in wide
    emini = desk.run("size --entry 7003.75 --stop 7008.50 --risk 50 --instrument ES").text
    assert "4.75 pts = $237.50 per contract" in emini and "NO TRADE — STOP TOO WIDE FOR RISK CAP ($50.00)." in emini
    short_of_three = desk.run("size --entry 7003.75 --stop 7008.50 --target 6995 --risk 50").text
    assert "Target 6995.00: 1:1.84, which is below 1:3" in short_of_three
    assert "same price" in desk.run("size --entry 7003.75 --stop 7003.75", code=2).text
    assert "tick" in desk.run("size --entry 7003.70 --stop 7008.50", code=2).text


# --- notes and the per-phase record ------------------------------------------------------------


def test_a_note_goes_in_the_journal(ready):
    noted = ready.run("note felt rushed at the open")
    assert noted.text == "Noted." and noted.record["text"] == "felt rushed at the open"
    assert "note: felt rushed at the open" in ready.run("journal tail -n 1").text


def test_statistics_are_kept_per_phase(ready):
    ready.lose("10:14", "10:20")
    ready.at("08:00", day="2026-12-22").run("config set phase LIVE_MICRO")
    ready.at("10:14", day="2026-12-22")
    checked = ready.check(SHORT)
    ready.run(f"enter --check {checked.record['id']} --fill 7003.75")
    ready.at("10:30", day="2026-12-22").run("exit --price 6980 --reason target")
    text = ready.run("stats").text
    assert "REAL CLOCK (all phases): INSUFFICIENT SAMPLE: 2 of the 30" in text
    assert "Phase DEMO: INSUFFICIENT SAMPLE: 1 of the 30" in text
    assert "Phase LIVE_MICRO: INSUFFICIENT SAMPLE: 1 of the 30" in text
    assert "Phase LIVE_MICRO -> LIVE_EMINI: NOT ELIGIBLE" in text
    assert "  [not met] closed trades in this phase: 1 of 100" in text
    assert "Weeks traded 1; weeks above 3 trades: 0" in text


def test_statistics_on_an_empty_journal(desk):
    lines = desk.run("stats").text.splitlines()
    assert lines[0] == "REAL CLOCK (all phases): NO CLOSED TRADES"
    assert lines[1].startswith("Phase DEMO -> LIVE_MICRO: NOT ELIGIBLE for the move (proposed milestones;")
    assert "  [not met] closed trades in this phase: 0 of 30" in lines
    assert "  [not met] replay sample: 0 of 100 closed trades, 95% lower bound on expectancy above zero: n/a" in lines
