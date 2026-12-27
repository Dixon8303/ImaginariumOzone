"""Regression tests for the ninth adversarial review: the round-8 changes
checked for what they broke, and the corners the review found around them.

Each test names the finding it covers. Every one fails on the round-8 code.
"""
import json
import shutil
from pathlib import Path

from .conftest import SHORT, Desk, check_cmd, et
from .test_round2 import export_file
from .test_round5 import UNAPPROVED, broken_day, damage
from .test_round7 import WIDE, at_second, records, two_positions
from .test_round8 import BACK, SKILL, write

ROOT = Path(__file__).resolve().parents[1]


def fork(desk, name):
    """A copy of the desk, at the same clock, to try a command on."""
    copy = Desk(desk.home.parent / name)
    shutil.copytree(desk.home, copy.home)
    copy.now = desk.now
    return copy


def lost_trade(tmp_path, name, change):
    """X (on its check, 10:05, a loss) is not in the 09:00 copy. Its entry
    line is changed as given, the journal is damaged and set aside at
    10:30:20. Returns (desk, the copy, the set-aside record)."""
    desk = Desk(tmp_path / name).prepare("50")
    early = export_file(desk.at("09:00"), tmp_path, f"{name}-early.jsonl")
    check = desk.at("10:01").check().record["id"]
    desk.at("10:05").run(f"enter --check {check} --fill 7003.75")
    desk.at("10:10").run("exit --price 7008.50 --reason stop")
    rows = records(desk)
    for row in rows:
        if row["type"] == "entry":
            change(row)
    write(desk, rows)
    damage(desk)
    at_second(desk, "10:30", 20)
    moved = desk.run("journal set-aside").record
    return desk, early, moved


# --- the set-aside count (R9-JOURNAL-1, 2) ----------------------------------


def test_a_damaged_session_date_does_not_drop_a_trade_from_the_count(tmp_path):
    """R9-JOURNAL-1: an entry line whose session_date alone was damaged was
    left out of the set-aside count, so the restore from an older copy was
    confirmed and the lost trade never counted."""
    for name, date in (("back", "2026-12-20"), ("ahead", "2026-12-27")):
        desk, early, moved = lost_trade(tmp_path, name, lambda row: row.update(session_date=date))
        assert moved["day_trades"] == 1
        desk.at("10:31").run(f"journal import {early}")
        refused = desk.at("10:32").run("journal confirm --note 'broker checked'", code=2).text
        assert "showed 1 trade(s) opened by 10:30 ET" in refused and "accounts for 0 of them" in refused


def test_a_second_set_aside_does_not_count_a_trade_twice(tmp_path):
    """R9-JOURNAL-2: a forward-dated damaged entry, counted by the first
    set-aside, was counted again by the second, and the day locked on a
    trade that was not missing."""
    for name, change in (("date", lambda at: at.replace("2026-12-21", "2026-12-27")),
                         ("evening", lambda at: "2026-12-21T23:30:20Z")):
        desk = Desk(tmp_path / name).prepare("40")
        check = desk.at("10:00").check().record["id"]
        desk.at("10:05").run(f"enter --check {check} --fill 7003.75")
        desk.at("10:10").run("exit --price 7008.50 --reason stop")
        first = export_file(desk, tmp_path, f"{name}-first.jsonl")
        damage(desk)
        assert desk.at("10:20").run("journal set-aside").record["day_trades"] == 1
        desk.at("10:21").run(f"journal import {first}")
        desk.at("10:22").run("journal confirm --note 'broker shows the 10:05 short'")
        second = export_file(desk.at("10:30"), tmp_path, f"{name}-second.jsonl")
        rows = records(desk)
        for row in rows:
            if row["type"] == "entry":
                row["at"] = change(row["at"])
        write(desk, rows)
        damage(desk)
        assert desk.at("10:40").run("journal set-aside").record["day_trades"] == 1
        desk.at("10:41").run(f"journal import {second}")
        assert "DAY LOCKED" not in desk.at("10:42").run("status").text
        desk.at("10:43").run("journal confirm --note 'broker shows the 10:05 short only'")
        assert desk.at("10:44").check().headline.startswith("TRADE VALID")


# --- an import that logs a trade twice (R9-JOURNAL-3) -----------------------


def test_an_import_cannot_log_a_trade_the_journal_holds(tmp_path):
    """R9-JOURNAL-3: a trade put back by hand after a restore, then found in
    a newer copy, was imported again: one trade counted twice and locked the
    day. The import refuses it, the confirm refusal stops offering it, and
    the route it gives works."""
    desk = Desk(tmp_path / "desk").prepare("50")
    check = desk.at("10:01").check().record["id"]
    old = export_file(desk.at("10:02"), tmp_path, "old.jsonl")
    desk.at("10:05").run(f"enter --check {check} --fill 7003.75")
    desk.at("10:10").run("exit --price 7008.50 --reason stop")
    mirror = export_file(desk.at("10:12"), tmp_path, "mirror.jsonl")
    damage(desk)
    desk.at("10:30").run("journal set-aside")
    desk.at("10:31").run(f"journal import {old}")
    again = desk.at("10:32").run(f"enter --check {check} --fill 7003.75 {BACK.format('10:05:00')}").record
    desk.run(f"exit --price 7008.50 --reason stop {BACK.format('10:10:00')}")
    desk.at("10:33").run("journal confirm --note 'broker shows one MES short, stopped'")
    refused = desk.at("10:36").run(f"journal import {mirror}", code=2).text
    assert "nothing was imported" in refused and f"would stand in one chain with {again['trade_id']}" in refused
    assert "journal set-aside --readable" in refused
    assert "Day: 1 of 2 trades" in desk.at("10:37").run("status").text
    # The same trade put back on no check is a pair all the same.
    twin = Desk(tmp_path / "twin").prepare("50")
    older = export_file(twin.at("09:00"), tmp_path, "older.jsonl")
    twin.at("10:05").run(f"enter --unapproved --fill 7003.75 {UNAPPROVED}")
    newer = export_file(twin.at("10:12"), tmp_path, "newer.jsonl")
    damage(twin)
    twin.at("10:30").run("journal set-aside")
    twin.at("10:31").run(f"journal import {older}")
    twin.at("10:32").run(f"enter --unapproved --fill 7003.75 {UNAPPROVED} {BACK.format('10:05:00')}")
    assert "may be one trade logged twice" in twin.at("10:36").run(f"journal import {newer}", code=2).text
    # The way out it names: keep one copy.
    desk.at("10:40").run("journal set-aside --readable")
    desk.at("10:41").run(f"journal import {mirror}")
    assert desk.at("10:42").run("status").text.count("Day: 1 of 2 trades") == 1


def test_the_confirm_refusal_does_not_offer_an_import_that_would_double_a_trade(tmp_path):
    """R9-JOURNAL-3: the confirm refusal offered to import the set-aside
    file though it holds the trade already logged by hand again."""
    desk = Desk(tmp_path / "desk").prepare("50")
    check = desk.at("10:01").check().record["id"]
    copy = export_file(desk.at("10:02"), tmp_path, "copy.jsonl")
    desk.at("10:05").run(f"enter --check {check} --fill 7003.75")
    desk.at("10:10").run("exit --price 7008.50 --reason stop")
    desk.at("10:15").run(f"enter --unapproved --fill 7003.75 {UNAPPROVED}")
    desk.at("10:20").run("exit --price 7008.50 --reason stop")
    assert desk.at("10:30").run("journal set-aside --readable").record["day_trades"] == 2
    desk.at("10:31").run(f"journal import {copy}")
    desk.at("10:32").run(f"enter --check {check} --fill 7003.75 {BACK.format('10:05:00')}")
    refused = desk.at("10:33").run("journal confirm --note x", code=2).text
    assert "or import that file with journal import" not in refused
    assert "Importing that file would log a trade twice" in refused and "Keep one copy" in refused


# --- the gap lock (R9-JOURNAL-4, 5, R9-APPROVALS-3) -------------------------


def test_a_gap_lock_says_it_clears_once_the_trades_are_logged(tmp_path):
    """R9-JOURNAL-4: the lock by trades missing from a restore said 'Done
    for the day. Walk away.', though logging them clears it."""
    desk = broken_day(tmp_path)
    status = desk.at("10:31").run("status").text
    assert "No new trade until each one is logged." in status and "Walk away" not in status
    brief = desk.at("10:32").check().brief
    assert "No new trade until each one is logged" in brief and "Done for the day" not in brief


def test_a_gap_that_fills_the_day_is_done_for_the_day(tmp_path):
    """R9-JOURNAL-5, R9-APPROVALS-3: when the trades missing make the day's
    2, the day is done. The brief, the restore line and the held refusal
    said a fill after the restore goes on its check."""
    desk = Desk(tmp_path / "desk").prepare("50")
    check = desk.at("10:14").check().record["id"]
    mirror = export_file(at_second(desk, "10:14", 30), tmp_path, "mirror.jsonl")
    one = "--direction short --fill 7003.75 --contracts 1 --stop 7008.50"
    for opened, closed in (("10:16", "10:18"), ("10:20", "10:22")):
        desk.at(opened).run(f"enter --unapproved {one}")
        desk.at(closed).run("exit --price 7001 --reason manual")
    damage(desk)
    moved = at_second(desk, "10:30", 20).run("journal set-aside")
    assert moved.record["day_trades"] == 2
    assert "or with --unapproved once made after the day locked" in moved.text
    at_second(desk, "10:30", 30).run(f"journal import {mirror}")
    status = desk.at("10:31").run("status").text
    assert "Done for the day. Walk away." in status
    assert "or with --unapproved once made after the day locked" in status
    refused = desk.at("10:32").run(f"enter --check {check} --fill 7003.75", code=2).text
    assert ("Even then, the day locked before this fill (logged, they make 2 of 2 trades, all opened before the "
            "move): log it with --unapproved.") in refused


def test_a_held_fill_on_a_gap_day_is_told_what_the_missing_trades_change(tmp_path):
    """R9-APPROVALS-3: the held refusal on a day with trades missing gave
    the route without saying that a missing trade opened after the check
    turns it."""
    desk = Desk(tmp_path / "desk").prepare("50")
    check = desk.at("10:20").check().record["id"]
    copy = export_file(desk.at("10:21"), tmp_path, "copy.jsonl")
    desk.at("10:22").run(f"enter --unapproved --fill 7003.75 {UNAPPROVED} {BACK.format('09:45:00')}")
    desk.run(f"exit --price 7008.50 --reason stop {BACK.format('09:50:00')}")
    damage(desk)
    assert at_second(desk, "10:30", 20).run("journal set-aside").record["day_trades"] == 1
    desk.at("10:31").run(f"journal import {copy}")
    refused = desk.at("10:37").run(f"enter --check {check} --fill 7003.75 {BACK.format('10:35:00')}", code=2).text
    assert "If this fill is one of them, log it with --unapproved" in refused
    assert ("Logged, they turn the check if one of them opened or closed after it or what they leave of the daily "
            "limit sizes it otherwise, or they lock the day: the fill then goes in with --unapproved.") in refused


# --- the clock-ahead route (R9-JOURNAL-6) -----------------------------------


def test_a_clock_a_day_ahead_names_the_day_to_wait_for(tmp_path):
    """R9-JOURNAL-6: the route for an entry written by a clock ahead of this
    one gave a time without its date, though the clock was a day ahead."""
    desk = Desk(tmp_path / "desk").prepare("50")
    desk.at("08:05").run("config set one_position off")
    c1 = desk.at("10:14").check().record["id"]
    c2 = desk.at("10:40").run(check_cmd(SHORT, entry="7003.50", trigger_low="7003.75", trigger_close="7004.00",
                                        trigger_open="7007.25")).record["id"]
    first = desk.at("10:41").run(f"enter --check {c1} --fill 7003.25").record
    desk.at("10:50").run(f"exit --trade {first['trade_id']} --price 7008.50 --reason stop")
    desk.at("11:45").run(f'void {first["id"]} --reason "logged on the wrong check"')
    desk.now = et("2026-12-22 11:47")
    desk.run(f"enter --check {c2} --fill 7003.50 --relogs {first['trade_id']} {BACK.format('10:41')}")
    desk.now = et("2026-12-21 11:46")
    refused = desk.run(f"enter --check {c1} --fill 7003.75 {BACK.format('10:15')}", code=2).text
    assert "Try again after Tue 2026-12-22 11:47:00 ET" in refused


# --- an unapproved fill typed to the minute (R9-MINUTE-1) -------------------


def test_an_unapproved_fill_typed_to_the_minute_of_a_lowered_cap_gives_its_seconds(tmp_path):
    """R9-MINUTE-1: an unapproved fill typed to the minute in which the cap
    was lowered was logged without over_risk_cap, though from that second
    its risk was past the cap."""
    desk = Desk(tmp_path / "desk").prepare("50")
    at_second(desk, "10:16", 30).run("config set max_risk 30")
    desk.at("10:20")
    entry = "enter --unapproved --direction short --fill 7003.75 --contracts 2 --stop 7008.50"
    refused = fork(desk, "typed").run(f'{entry} {BACK.format("10:16")}', code=2).text
    assert "(setting max_risk = $30.00) puts it under over_risk_cap" in refused and "with seconds" in refused
    early = fork(desk, "early").run(f'{entry} {BACK.format("10:16:10")}').record
    late = fork(desk, "late").run(f'{entry} {BACK.format("10:16:45")}').record
    assert "over_risk_cap" not in early["flags"] and "over_risk_cap" in late["flags"]


# --- the minute refusals (R9-MINUTE-2, 3, 4, R9-DOCS-3, 6) ------------------


def test_the_check_turn_speaks_before_a_rule_change_in_the_same_minute(tmp_path):
    """R9-MINUTE-2: a release marked after the cap turned the check, in the
    same minute, was named alone, and the change that decides was left out."""
    desk = Desk(tmp_path / "desk").prepare("50")
    desk.at("08:05").run("config set one_position off")
    desk.at("08:06").run("config set news_blackout on")
    check = desk.at("11:00").check().record["id"]
    at_second(desk, "11:05", 12).run("config set max_risk 45")
    at_second(desk, "11:05", 24).run('event add 11:10 "Release" --date 2026-12-21 --tier 1')
    refused = desk.at("11:40").run(f'enter --check {check} --fill 7003.75 {BACK.format("11:05")}', code=2).text
    assert "the change logged at 11:05:12 ET (setting max_risk = $45.00) makes check" in refused
    assert "news_blackout" not in refused


def test_a_refusal_asks_for_seconds_only_when_some_second_is_approved(tmp_path):
    """R9-MINUTE-3, R9-DOCS-3: a check turned before the minute, refused at
    every second of it, still drew a request for the fill's seconds."""
    desk, t1, check = two_positions(tmp_path, "turned")
    assert "no longer approves" in desk.at("10:15").run("config set max_risk 40").text
    at_second(desk, "10:16", 30).run(f"exit --trade {t1} --price 7000 --reason target")
    refused = desk.at("10:20").run(f'enter --check {check["id"]} --fill 7003.75 {BACK.format("10:16")}',
                                   code=2).text
    assert "no longer describes the day" in refused and "seconds" not in refused
    # A restore in the minute, the day unconfirmed: confirming would not help.
    one, _, held = two_positions(tmp_path, "held_one")
    one.at("10:15").run("config set max_risk 40")
    mirror = export_file(one, tmp_path, "held.jsonl")
    two = Desk(tmp_path / "held_two")
    at_second(two, "10:16", 30).run(f"journal import {mirror}")
    refused = two.at("10:20").run(f'enter --check {held["id"]} --fill 7003.75 {BACK.format("10:16")}', code=2).text
    assert f"Confirming today would not let check {held['id']} approve it" in refused and "seconds" not in refused
    # The moved refusal names the second the trade changed at, when it helps.
    open_desk, t1, check = two_positions(tmp_path, "moved")
    at_second(open_desk, "10:16", 30).run(f"exit --trade {t1} --price 7004.00 --reason manual")
    refused = open_desk.at("10:18").run(f'enter --check {check["id"]} --fill 7003.75 {BACK.format("10:16")}',
                                        code=2).text
    assert 'If the fill came before 10:16:30 ET, give its time with seconds ("YYYY-MM-DD HH:MM:SS").' in refused


def test_a_check_imported_inside_the_typed_minute_asks_for_the_seconds(tmp_path):
    """R9-MINUTE-4: a check that came in with an import no digest vouched
    for, inside the minute a fill is typed to, refused the fill outright to
    --unapproved, though a fill after the import is approved."""
    one = Desk(tmp_path / "one").prepare("50")
    rows = [json.loads(line) for line in one.at("08:30").run("journal export").text.splitlines() if line.strip()]
    check = one.at("10:14").check().record["id"]
    from futures_copilot.cli import mirror_row
    rows.append(mirror_row(records(one)[-1])[:-1] + [""])
    path = tmp_path / "rows.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    two = Desk(tmp_path / "two")
    # After the close, so that the import does not lock the day.
    at_second(two, "11:45", 30).run(f"journal import {path}")
    two.at("11:50")
    refused = fork(two, "typed").run(f'enter --check {check} --fill 7003.75 {BACK.format("11:45")}', code=2).text
    assert "came in at 11:45:30 ET, with an import no digest vouched for, in the minute this fill is typed to" in refused
    assert "with seconds" in refused
    assert fork(two, "after").run(f'enter --check {check} --fill 7003.75 {BACK.format("11:45:45")}').record["approved"]


def test_a_change_that_brings_a_check_back_past_its_risk_is_called_that(tmp_path):
    """R9-DOCS-6: a change that brought the check back with its risk past
    what the check allows was called 'approve it again'."""
    desk, t1, check = two_positions(tmp_path, "two")
    at_second(desk, "10:15", 30).run(f"stop --trade {t1} --price 7015.00 --reason widen")
    at_second(desk, "10:16", 20).run(f"stop --trade {t1} --price 7011.25 --reason tighten")
    at_second(desk, "10:16", 40).run(f"stop --trade {t1} --price 7005.75 --reason tighten")
    refused = desk.at("10:18").run(f'enter --check {check["id"]} --fill 7003.50 {BACK.format("10:16")}', code=2).text
    assert f"makes check {check['id']} approve it again, past the risk it allows" in refused


# --- a held day and a fill typed to the minute (R9-DOCS-1, R9-APPROVALS-2) --


def test_a_held_fill_typed_to_the_minute_is_judged_at_every_second(tmp_path):
    """R9-DOCS-1, R9-APPROVALS-2: on a held day, a fill typed to a minute in
    which the check turned was told confirming would not help, though a fill
    made before the turn is approved once the day is confirmed."""
    one, t1, check = two_positions(tmp_path, "one")
    mirror = export_file(at_second(one, "10:14", 30), tmp_path, "mirror.jsonl")
    two = Desk(tmp_path / "two")
    two.at("10:15").run(f"journal import {mirror}")
    at_second(two, "10:16", 30).run(f"stop --trade {t1} --price 7015.00 --reason widen")
    refused = two.at("10:18").run(f'enter --check {check["id"]} --fill 7003.75 {BACK.format("10:16")}', code=2).text
    assert "Confirming today would not let" not in refused
    assert ("then journal confirm, then log this fill on its check, with its seconds: a change logged in the minute "
            "it is typed to decides whether the check approves it.") in refused
    two.at("10:19").run("journal confirm --note 'broker shows T1 and the 10:16:10 short'")
    assert two.at("10:20").run(f'enter --check {check["id"]} --fill 7003.75 {BACK.format("10:16:10")}').record[
        "approved"]


# --- approves again (R9-DOCS-2, R9-APPROVALS-4) -----------------------------


def test_approves_again_is_said_only_while_a_new_entry_can_be_approved(tmp_path):
    """R9-DOCS-2: 'approves its trade again' was printed after 11:30 and
    inside the entry cut-off, where an unfilled entry order is cancelled."""
    late, t1, check = two_positions(tmp_path, "late")
    late.at("11:20").run(f"stop --trade {t1} --price 7015.00 --reason widen")
    assert "approves its trade again" not in late.at("11:35").run(f"stop --trade {t1} --price 7005.75 --reason back").text
    cut, t1, check = two_positions(tmp_path, "cut")
    cut.at("08:06").run("config set last_entry_minutes 20")
    cut.at("11:05").run(f"stop --trade {t1} --price 7015.00 --reason widen")
    assert "approves its trade again" not in cut.at("11:12").run(f"stop --trade {t1} --price 7005.75 --reason back").text


def test_a_held_day_says_the_check_waits_for_the_confirmation(tmp_path):
    """R9-APPROVALS-4: on a day an unconfirmed restore holds, 'approves its
    trade again' and 'still approves' said nothing of the confirmation."""
    one, t1, check = two_positions(tmp_path, "one")
    mirror = export_file(at_second(one, "10:14", 30), tmp_path, "mirror.jsonl")
    two = Desk(tmp_path / "two")
    two.at("10:15").run(f"journal import {mirror}")
    two.at("10:16").run(f"stop --trade {t1} --price 7015.00 --reason widen")
    back = two.at("10:17").run(f"stop --trade {t1} --price 7005.75 --reason back").text
    assert (f"Check {check['id']} approves its trade again from 10:17:00 ET, once today is confirmed with the broker "
            "(journal confirm).") in back
    worst = Desk(tmp_path / "worst").prepare("50")
    held = worst.at("10:14").check().record["id"]
    copy = export_file(at_second(worst, "10:14", 30), tmp_path, "worst.jsonl")
    restored = Desk(tmp_path / "restored")
    restored.at("10:15").run(f"journal import {copy}")
    said = restored.at("10:16").run("config set max_risk 49").text
    assert f"Check {held} still approves 2 MES, once today is confirmed with the broker (journal confirm), but" in said


# --- the new-check route (R9-DOCS-4) ----------------------------------------


def test_a_new_check_is_offered_only_as_one_that_can_approve(tmp_path):
    """R9-DOCS-4: 'run a new check' was offered while a check made then
    answers NO TRADE: a position open with one_position on, or a held day."""
    desk = Desk(tmp_path / "open").prepare("50")
    first = desk.at("10:10").check().record["id"]
    second = desk.at("10:14").check().record["id"]
    entered = desk.at("10:20").run(f"enter --check {first} --fill 7003.75")
    trade = entered.record["trade_id"]
    assert f"run a new check once {trade} has closed" in entered.text
    refused = desk.at("10:21").run(f"enter --check {second} --fill 7003.75", code=2).text
    assert f"Run a new check once {trade} has closed, or log the trade with --unapproved." in refused
    one = Desk(tmp_path / "one").prepare("50")
    held = one.at("10:14").check().record["id"]
    mirror = export_file(one, tmp_path, "mirror.jsonl")
    two = Desk(tmp_path / "two")
    two.at("10:15").run(f"journal import {mirror}")
    said = two.at("10:20").run("config set max_risk 40").text
    assert f"Check {held} no longer approves" in said
    assert "refused: confirm today with the broker (journal confirm), then run a new check." in said


# --- a void of a stop move (R9-APPROVALS-1) ---------------------------------


def test_a_void_of_a_stop_move_names_the_checks_it_changes(tmp_path):
    """R9-APPROVALS-1: voiding a stop move undoes it from its own time, yet
    the void named no check it turned or brought back."""
    desk, t1, check = two_positions(tmp_path, "widen")
    move = desk.at("10:15").run(f"stop --trade {t1} --price 7015.00 --reason typo").record
    said = desk.at("10:16").run(f'void {move["id"]} --reason "typed the wrong stop"').text
    assert (f"Check {check['id']} approves its trade again: with {move['id']} void, the stop move that turned it no "
            "longer counts.") in said
    assert fork(desk.at("10:20"), "after").run(
        f'enter --check {check["id"]} --fill 7003.75 {BACK.format("10:15:30")}').record["approved"]
    tight = Desk(tmp_path / "tight").prepare("50")
    tight.at("08:05").run("config set one_position off")
    t1 = tight.at("10:00").run(f"enter --unapproved {WIDE} --stop 7015.00").record["trade_id"]
    move = tight.at("10:10").run(f"stop --trade {t1} --price 7005.75 --reason tighten").record
    check = tight.at("10:14").check().record["id"]
    said = tight.at("10:15").run(f'void {move["id"]} --reason "the tightening was never placed"').text
    assert f"Check {check} no longer approves its trade" in said and "run a new check" in said


# --- a replay check and the real clock (R9-APPROVALS-5) ---------------------


def test_a_replay_line_matches_what_enter_does(tmp_path):
    """R9-APPROVALS-5: in replay, a rule tightened on the real clock after a
    replay check turned it from the check's next second, yet the line gave
    a later time."""
    replay = '--replay --at "2026-12-14 {}"'
    desk = Desk(tmp_path / "desk")
    desk.at("12:00")
    desk.run("config set max_risk 50")
    desk.run("config set one_position off")
    desk.run(f"zone add 7010 7013 --id R1 --label resistance {replay.format('08:00')}")
    desk.run(f"zone add 6976 6980 --id S1 --label support {replay.format('08:00')}")
    check = desk.run(f"{check_cmd(SHORT)} {replay.format('10:14')}").record["id"]
    desk.at("12:01").run("config set max_risk 40")
    said = desk.at("12:02").run(f"zone add 7100 7105 --id R9 --label far {replay.format('10:20')}").text
    assert "A fill on it made at 10:14:01 ET or later is refused" in said
    desk.at("12:03")
    assert fork(desk, "at").run(f"enter --check {check} --fill 7003.75 {replay.format('10:14:00')}").record[
        "approved"]
    fork(desk, "after").run(f"enter --check {check} --fill 7003.75 {replay.format('10:14:30')}", code=2)


# --- a stop backfilled into an earlier session (R9-APPROVALS-6) -------------


def test_a_stop_backfilled_the_next_day_names_that_sessions_checks(tmp_path):
    """R9-APPROVALS-6: a stop widening logged the next day, into the session
    it happened in, named none of that session's checks."""
    desk, t1, check = two_positions(tmp_path, "desk")
    desk.at("10:40").run(f"exit --trade {t1} --price 7001 --reason manual")
    desk.at("08:30", "2026-12-22")
    said = desk.run(f'stop --trade {t1} --price 7015.00 --reason late --backfill --at "2026-12-21 10:15:00"').text
    assert f"Check {check['id']} no longer approves its trade" in said
    assert "A fill on it made at Mon 2026-12-21 10:15:00 ET or later is refused." in said  # R10-DOCS-5: dated
    assert fork(desk, "before").run(f'enter --check {check["id"]} --fill 7003.75 {BACK.format("10:14:30")}').record[
        "approved"]
    fork(desk, "after").run(f'enter --check {check["id"]} --fill 7003.75 {BACK.format("10:20:00")}', code=2)


# --- the contract message (R9-DOCS-5) ---------------------------------------


def test_the_contract_message_does_not_bring_back_a_removed_zone(tmp_path):
    """R9-DOCS-5: the message said a zone removed in the window stays out
    'until the next open', and asked to remove zones already removed."""
    day = "2027-03-15"
    desk = Desk(tmp_path / "desk")
    desk.at("08:00", day)
    for command in ("config set max_risk 50", "config set contract MESH7",
                    "zone add 7010 7013 --id R1 --label resistance", "zone add 6976 6980 --id S1 --label support"):
        desk.run(command)
    desk.at("10:00", day).run('zone remove --id S1 --reason "old month"')
    said = desk.at("10:05", day).run("config set contract MESM7").text
    assert "until the next open" not in said.split("Setting the month back")[1]
    assert "S1 was removed and is not usable again" in said and "remove R1 and mark the levels again" in said
    desk.at("10:06", day).run('zone remove --id R1 --reason "old month"')
    both = desk.at("10:07", day).run("config set contract MESM7").text
    assert "Before the next open, mark the levels again on the contract being traded." in both
    assert "remove the zones" not in both


# --- documents ---------------------------------------------------------------


def test_the_documents_say_what_round_9_changed():
    """The playbook, README and skill file describe the gap lock, the
    doubled import, the new-check route and the held minute."""
    playbook = (ROOT / "PLAYBOOK.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    skill = SKILL.read_text(encoding="utf-8")
    assert "a zone removed during the window is not made usable again" in playbook
    assert "Nor does it write an entry that may log a trade the journal already holds" in playbook
    assert "If logging them makes the day's 2 trades, the day is done from the moment its second trade opened" in (
        playbook)
    assert "or the stop move is voided" in playbook and "past the weekly cap" in readme
    assert "The lock clears once each is logged, unless they bring the day to 2 trades" in readme
    assert "it may be the same trade, logged twice" in readme
    assert "with `one_position` on once the open position has closed" in skill
