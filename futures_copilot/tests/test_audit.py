"""The rules a trade is held to once the whole journal is known.

Each test here replays a way around a guardrail that an adversarial review
found: an approval reused after the day changed, a trade logged late with an
earlier time, a release or a stop move removed to make a rule go away, a loss
carried overnight. The engine must refuse it or record the violation.
"""

import json

import pytest

from futures_copilot.journal import Journal, make_record

from .conftest import et

UNAPPROVED = "enter --unapproved --direction short --fill 7003.75 --contracts 2 --stop 7008.50"


def journal_of(desk) -> Journal:
    return Journal(desk.home)


# --- an approval is only as good as the day it was given on ---------------------


def test_an_approval_from_before_a_loss_cannot_be_used_after_it(ready):
    first = ready.at("10:14").check()
    spare = ready.at("10:15").check()
    ready.at("10:16").run(f"enter --check {first.record['id']} --fill 7003.75")
    ready.at("10:18").run("exit --price 7009.50 --reason stop --fees 5")  # -$62.50: $37.50 left
    refused = ready.at("10:20").run(f"enter --check {spare.record['id']} --fill 7003.75", code=2)
    assert f"check {spare.record['id']} no longer describes the day" in refused.text
    assert "Run a new check, or log the trade with --unapproved." in refused.text
    fresh = ready.at("10:20").check()
    assert fresh.record["sizing"]["contracts"] == 1  # what is left of the day's limit sizes the next one


def test_a_check_record_that_the_check_command_did_not_write_approves_nothing(ready):
    honest = ready.at("10:14").check().record
    forged = make_record("check", {key: value for key, value in honest.items()
                                   if key not in ("v", "id", "type", "mode", "at", "wall", "session_date")},
                         at=et("2026-12-21 10:15"), wall=et("2026-12-21 10:15"), mode="live",
                         record_id="C-f00001")
    forged["sizing"] = dict(forged["sizing"], contracts=40, total_risk=95000)
    journal_of(ready).append(forged)
    refused = ready.at("10:16").run("enter --check C-f00001 --fill 7003.75", code=2)
    assert "check C-f00001 does not hold on the journal as it stands now" in refused.text
    assert "it would now size 2 MES to 6980.00, not 40 to 6980.00" in refused.text
    assert refused.written == []


def test_a_check_that_no_longer_passes_on_the_journal_approves_nothing(ready):
    checked = ready.at("10:14").check().record
    # A zone written later with an earlier time puts a level in the trade's path.
    late = make_record("zone", {"zone_id": "MID", "low": "6992.00", "high": "6994.00", "label": "",
                                "contract": None},
                       at=et("2026-12-21 08:30"), wall=et("2026-12-21 10:15"), mode="live", record_id="Z-f00001")
    journal_of(ready).append(late)
    refused = ready.at("10:16").run(f"enter --check {checked['id']} --fill 7003.75", code=2)
    assert "does not hold on the journal as it stands now: NO TRADE" in refused.text


# --- the day's count and losses follow the clock, not the order of typing --------


def test_a_trade_logged_late_with_an_earlier_time_makes_a_later_one_the_third(ready):
    first = ready.at("10:14").check()
    ready.at("10:15").check()
    stock = ready.at("10:16").check()
    ready.at("10:20").run(f"enter --check {first.record['id']} --fill 7003.75")
    ready.at("10:25").run("exit --price 7008.50 --reason stop")
    second = ready.at("10:30").check()
    assert second.record["verdict"] == "TRADE"  # one trade, one loss: the day is still open
    entered = ready.run(f"enter --check {second.record['id']} --fill 7003.75").record
    ready.at("10:35").run("exit --price 7008.50 --reason stop")
    # The stockpiled approval, logged after the fact a minute after it was given.
    late = ready.at("10:40").run(f'enter --check {stock.record["id"]} --fill 7003.75 '
                                 '--backfill --at "2026-12-21 10:17"').record
    ready.at("10:41").run(f'exit --trade {late["trade_id"]} --price 7008.50 --reason stop '
                          '--backfill --at "2026-12-21 10:19"')
    debrief = ready.at("11:45").run("debrief").text
    assert "Trades: 3" in debrief and "Rule violations: day_locked" in debrief
    third = next(line for line in debrief.splitlines() if line.strip().startswith(entered["trade_id"]))
    assert "VIOLATIONS: day_locked" in third
    review = ready.run(f'review --trade {entered["trade_id"]} --grade A --adherence Y --note "x"').text
    assert "Rule adherence: N" in review


def test_a_trade_opened_while_another_was_open_is_flagged_whichever_was_typed_first(ready):
    stock = ready.at("10:14").check()
    first = ready.at("10:16").check()
    trade = ready.at("10:20").run(f"enter --check {first.record['id']} --fill 7003.75").record
    ready.at("10:25").run("exit --price 6999 --reason manual")
    ready.at("10:40").run(f'enter --check {stock.record["id"]} --fill 7003.75 --backfill --at "2026-12-21 10:15"')
    status = ready.run("status").text
    assert "Open: " in status  # the late trade has no exit yet: it was open at 10:20
    debrief = ready.at("11:45").run("debrief").text
    line = next(line for line in debrief.splitlines() if line.strip().startswith(trade["trade_id"]))
    assert "VIOLATIONS: position_already_open" in line


def test_a_loss_held_overnight_counts_against_the_morning_it_was_taken(ready):
    ready.take("10:14")  # held: no exit on Monday
    ready.at("09:40", "2026-12-22").run("exit --price 7008.50 --reason stop")
    status = ready.run("status").text
    assert "Day: 0 of 2 trades | realized -$47.50 | consecutive losses 1" in status
    ready.at("10:14", "2026-12-22").run(UNAPPROVED)
    locked = ready.at("10:20", "2026-12-22").run("exit --price 7008.50 --reason stop").text
    assert "DAY LOCKED: 2 consecutive losses" in locked
    assert ready.at("10:25", "2026-12-22").check().headline == "NO TRADE — DAY LOCKED"
    debrief = ready.at("11:45", "2026-12-22").run("debrief").text
    assert "closed on this day: -$47.50. It counts against this day's loss limit." in debrief


def test_flat_at_close_is_judged_by_the_setting_at_that_close(ready):
    ready.at("08:30").run("config set flat_at_close on")
    _, entered = ready.take("10:14")
    ready.at("11:41").run("config set flat_at_close off")  # waits for the next session
    closed = ready.at("08:00", "2026-12-22").run("exit --price 7001 --reason manual")
    assert closed.record["flags"] == ["held_past_close"]
    assert "Violations on this trade: held_past_close" in closed.text


# --- what is removed during a session still counts for it ------------------------


@pytest.mark.parametrize("how", ["remove", "void"])
def test_a_release_removed_during_its_session_still_blocks_it(ready, how):
    ready.at("08:30").run("config set news_blackout on")
    added = ready.run('event add 10:00 "ISM Manufacturing" --tier 1')
    assert ready.at("09:55").check().headline == "NO TRADE — NEWS BLACKOUT"
    if how == "remove":
        removed = ready.run(f"event remove --id {added.record['event_id']}").text
        assert "still counts for the rest of today's session" in removed
    else:
        ready.run(f"void {added.record['id']} --reason mistake")
    assert ready.at("09:56").check().headline == "NO TRADE — NEWS BLACKOUT"
    assert "removed during the session: still counts today" in ready.run("event list").text
    assert ready.at("10:16").check().record["verdict"] == "TRADE"  # the window itself still ends at 10:15


def test_a_release_removed_before_the_open_is_gone(ready):
    ready.at("08:30").run("config set news_blackout on")
    added = ready.run('event add 10:00 "ISM Manufacturing" --tier 1')
    assert ready.run(f"event remove --id {added.record['event_id']}").text.endswith("removed.")
    assert ready.at("09:55").check().record["verdict"] == "TRADE"
    assert ready.run("event list").text == "No releases registered."


def test_a_widened_stop_stays_a_violation_when_its_move_is_voided(ready):
    _, entered = ready.take("10:14")
    moved = ready.at("10:16").run("stop --price 7012")
    ready.run(f"void {moved.record['id']} --reason typo")
    closed = ready.at("10:30").run("exit --price 7012 --reason stop").text
    assert "Violations on this trade: stop_widened" in closed
    review = ready.at("11:45").run('review --grade A --adherence Y --note "none"').text
    assert "Rule adherence: N" in review


def test_a_stop_move_can_be_logged_after_the_trade_has_closed(ready):
    _, entered = ready.take("10:14")
    ready.at("10:30").run("exit --price 7012 --reason stop")
    trade = entered.record["trade_id"]
    moved = ready.at("11:45").run(f'stop --trade {trade} --price 7012 --backfill --at "2026-12-21 10:16"')
    assert "RULE VIOLATION RECORDED: the stop was moved away from the entry" in moved.text
    assert "stop_widened" in ready.run("debrief").text
    late = ready.run(f'stop --trade {trade} --price 7012 --backfill --at "2026-12-21 10:31"', code=2)
    assert "was already closed at that time" in late.text


def test_a_void_and_relog_keeps_the_violations_of_the_voided_entry(ready):
    checked = ready.at("10:14").check()
    oversized = ready.run(f"enter --check {checked.record['id']} --fill 7003.75 --contracts 3").record
    assert oversized["flags"] == ["over_risk_cap", "size_exceeds_approval"]
    ready.at("11:30").run(f"void {oversized['id']} --reason typo")
    relogged = ready.run(f'enter --check {checked.record["id"]} --fill 7003.75 '
                         '--backfill --at "2026-12-21 10:14"').record
    assert relogged["flags"] == ["over_risk_cap", "size_exceeds_approval"]
    assert relogged["fill_notes"] == ["relogged"]
    debrief = ready.at("11:45").run("debrief").text
    assert "Rule violations: over_risk_cap, size_exceeds_approval" in debrief
    assert f"Voided records for this day: {oversized['id']} (entry): typo" in debrief


def test_a_voided_exit_is_shown_in_the_debrief(ready):
    ready.take("10:14")
    lost = ready.at("10:20").run("exit --price 7008.50 --reason stop").record
    ready.at("11:31").run(f"void {lost['id']} --reason typo")
    ready.run('exit --price 6980 --reason target --backfill --at "2026-12-21 10:20"')
    debrief = ready.at("11:45").run("debrief").text
    assert f"Voided records for this day: {lost['id']} (exit): typo" in debrief
    assert "Voided records: 1 exit" in ready.run("stats").text


# --- management and the record -----------------------------------------------------


def test_a_trail_is_never_looser_than_breakeven(ready):
    ready.take("10:14")
    looser = ready.at("10:18").run("manage --price 6999 --behind 7006").text
    assert "MOVE THE STOP TO ENTRY (7003.75) NOW." in looser
    assert "TRAIL" not in looser
    assert "One tick beyond 7006.00 is 7006.25, behind the entry: the stop goes to the entry (7003.75)" in looser
    assert "Then log it: stop --price 7003.75 --reason breakeven" in looser
    tighter = ready.run("manage --price 6994 --behind 7001").text
    assert "TRAIL: move the stop to 7001.25, one tick beyond 7001.00. That locks in +0.53R." in tighter


def test_fees_on_an_earlier_partial_exit_are_counted_and_said(ready):
    ready.take("10:14")
    ready.at("10:20").run("exit --price 7008.50 --contracts 1 --reason stop --fees 20")
    closed = ready.at("10:21").run("exit --price 7008.50 --reason stop").text
    assert "CLOSED: LOSS -1.42R, -$67.50 after recorded fees" in closed


def test_a_later_mismatch_or_a_later_change_undoes_a_reconciliation(ready):
    trade = ready.lose("10:14", "10:20")
    ready.at("12:00").run("debrief --reconciled yes")
    assert "reconciled against the broker: 1 of 1" in ready.run("stats").text
    ready.at("12:30").run("debrief --reconciled no")
    assert "reconciled against the broker: 0 of 1" in ready.run("stats").text
    ready.at("12:31").run("debrief --reconciled yes")
    ready.at("12:40").run('note "found a fill" --backfill --at "2026-12-21 10:40"')  # a note changes no trade
    assert "reconciled against the broker: 1 of 1" in ready.run("stats").text
    ready.at("12:45").run(UNAPPROVED + ' --backfill --at "2026-12-21 10:40"')
    debrief = ready.run("debrief").text
    assert "The journal for this day has changed since" in debrief
    assert "reconciled against the broker: 0 of 1" in ready.run("stats").text
    assert trade in debrief


# --- days without a session ------------------------------------------------------------


def test_a_trade_on_a_holiday_is_debriefed_and_can_be_reconciled(desk):
    desk.at("08:00", "2027-01-15").run("config set max_risk 50")
    holiday = "2027-01-18"  # Martin Luther King Jr. Day: NYSE closed, futures trade
    desk.at("10:05", holiday).run("enter --unapproved --direction short --contracts 5 --fill 7003.75 --stop 7013.75")
    desk.at("10:40", holiday).run("exit --price 7013.75 --reason stop")
    debrief = desk.at("12:00", holiday).run("debrief").text
    assert debrief.startswith("DEBRIEF Mon 2027-01-18")
    assert "Review owed: review --trade" in debrief
    assert "Reconcile: compare the 1 trade(s)" in debrief
    morning = desk.at("08:00", "2027-01-19").run("debrief").text
    assert morning.startswith("DEBRIEF Mon 2027-01-18")
    desk.run(f"debrief --date {holiday} --reconciled yes")
    assert "reconciled against the broker: 1 of 1" in desk.run("stats").text
    refused = desk.at("12:00", "2027-01-16").run("debrief --date 2027-01-16 --reconciled yes", code=2)
    assert "there was no session that day, and no fill or stop move is logged for it" in refused.text


def test_the_countdown_to_the_next_open_is_right_across_a_change_of_clocks(desk):
    friday = desk.at("12:00", "2026-03-06").run("status").text  # clocks go forward on Sunday 03-08
    assert "Next session Mon 2026-03-09 09:30 ET" in friday and "in 2d 20h" in friday
    autumn = desk.at("12:00", "2026-10-30").run("status").text  # clocks go back on Sunday 11-01
    assert "in 2d 22h" in autumn


# --- the order of the lines decides nothing -----------------------------------------


def test_two_changes_in_the_same_second_leave_the_stricter_standing(desk):
    when = et("2026-12-21 08:00")
    looser = make_record("config", {"key": "max_risk", "value": 5000}, at=when, wall=when, mode="live",
                         record_id="S-a00001")
    stricter = make_record("config", {"key": "max_risk", "value": 4000}, at=when, wall=when, mode="live",
                           record_id="S-a00002")
    for order in ([looser, stricter], [stricter, looser]):
        path = desk.home / "journal.jsonl"
        desk.home.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(record) + "\n" for record in order))
        assert "risk cap $40.00" in desk.at("08:01").run("status").text


def test_no_shuffle_of_the_lines_changes_any_answer(ready, tmp_path):
    import random

    from .conftest import Desk

    ready.at("08:30").run('event add 10:00 "ISM Manufacturing" --tier 1')
    ready.run("config set max_risk 55")
    ready.run("config set max_risk 50")  # the same second as the line before: the stricter one stands
    ready.take("10:14")
    ready.at("10:16").run("stop --price 7012")
    ready.at("10:17").run("stop --price 7008")
    ready.at("10:20").run("exit --price 6999 --contracts 1 --reason manual --fees 1.50")
    ready.at("10:25").run("exit --price 7003.75 --reason breakeven")
    ready.at("10:40").run(UNAPPROVED)
    ready.at("10:45").run("exit --price 7008.50 --reason stop")
    ready.at("12:00").run('review --trade ' + ready.run("debrief").text.split("Review owed: review --trade ")[1].split()[0]
                          + ' --grade B --adherence Y --note "x"')
    ready.run("debrief --reconciled yes")
    ready.run("debrief --reconciled no")
    lines = (ready.home / "journal.jsonl").read_text().splitlines()
    commands = ("status", "debrief", "stats", "zone list", "event list", "journal verify")
    expected = {command: ready.run(command).text for command in commands}
    rng = random.Random(2026)
    for attempt in range(6):
        shuffled = list(lines)
        rng.shuffle(shuffled)
        other = Desk(tmp_path / f"shuffled-{attempt}").at("12:00")
        other.home.mkdir(parents=True)
        (other.home / "journal.jsonl").write_text("\n".join(shuffled) + "\n")
        for command in commands:
            got, want = other.run(command).text, expected[command]
            if command == "journal verify":  # the folder differs; the fingerprint must not
                got, want = got.splitlines()[-1], want.splitlines()[-1]
            assert got == want, (attempt, command)
