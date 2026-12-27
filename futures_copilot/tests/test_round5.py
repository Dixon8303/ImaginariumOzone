"""Regression tests for the fifth adversarial review: the round-4 changes
checked for what they broke.

Each test names the finding it closes. The scenarios are the reviewers'
reproductions, cut down to what shows the defect.
"""

import json

from futures_copilot.cli import mirror_row
from futures_copilot.journal import digest, make_record

from .conftest import Desk, et
from .test_round2 import export_file
from .test_round3 import stats_line
from .test_round4 import short_with_stop

UNAPPROVED = "--direction short --contracts 1 --stop 7008.50"


def lines(text, words):
    return [line for line in text.splitlines() if words in line]


def damage(desk):
    with open(desk.home / "journal.jsonl", "a", encoding="utf-8") as handle:
        handle.write("{damaged\n")


def restored(tmp_path, clock="10:15"):
    """A check made at 10:14 on one desk, and a second desk restored from
    its mirror inside the window. Returns (second desk, check id)."""
    one = Desk(tmp_path / "one").prepare()
    check_id = one.at("10:14").check().record["id"]
    mirror = export_file(one, tmp_path, "mirror.jsonl")
    two = Desk(tmp_path / "two")
    two.at(clock).run(f"journal import {mirror}")
    return two, check_id


def mirror_file(tmp_path, name, records):
    """Mirror rows for these records, ending with their digest."""
    rows = [mirror_row(record) for record in records]
    rows[-1][-1] = f"digest {digest(records)}"
    path = tmp_path / name
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    return path


# --- restores (R5-RESTORE-1 .. 5, R5-SIZING-3, R5-DOCS-1, 4, 8) -------------


def test_a_check_held_by_a_restore_is_not_called_turned(tmp_path):
    """R5-RESTORE-1, R5-SIZING-3: while an in-window restore was unconfirmed,
    zone add and config set named every pre-restore check as one a fill on
    would be refused, though the fill on it is approved once the day is
    confirmed."""
    two, check_id = restored(tmp_path)
    two.now = et("2026-12-21 10:16").replace(second=20)
    marked = two.run("zone add 7100 7105 --id R9 --label resistance")
    assert not lines(marked.text, "no longer approves")
    two.now = et("2026-12-21 10:16").replace(second=25)
    assert not lines(two.run("config set news_blackout on").text, "no longer approves")
    assert two.at("10:16").check().headline == "NO TRADE — RESTORED: CONFIRM TODAY WITH THE BROKER"
    two.now = et("2026-12-21 10:17").replace(second=5)
    two.run("journal confirm --note 'broker shows one MES short filled at 10:16'")
    entered = two.at("10:18").run(f'enter --check {check_id} --fill 7003.75 --backfill --at "2026-12-21 10:16"')
    assert entered.record["approved"] is True and entered.record["flags"] == []


def test_a_confirmation_lost_with_a_set_aside_file_still_counts(tmp_path):
    """R5-RESTORE-2: the confirm refusal sent the trader to log the missing
    trade on its check, and the entry refusal sent them back to confirm."""
    one = Desk(tmp_path / "one").prepare()
    check_id = one.at("10:14").check().record["id"]
    mirror = export_file(one, tmp_path, "mirror.jsonl")
    box = Desk(tmp_path / "box")
    box.at("10:15").run(f"journal import {mirror}")
    copied = export_file(box, tmp_path, "after_restore.jsonl")
    box.at("10:17").run("journal confirm --note 'broker shows nothing new'")
    box.at("10:20").run(f"enter --check {check_id} --fill 7003.75")
    damage(box)
    moved = box.at("10:30").run("journal set-aside")
    assert moved.record["day_trades"] == 1 and moved.record["confirmed"] == ["2026-12-21T15:17:00Z"]
    box.run(f"journal import {copied}")
    box.at("10:31").run("journal confirm --note x", code=2)
    entered = box.at("10:32").run(f'enter --check {check_id} --fill 7003.75 --backfill --at "2026-12-21 10:20"')
    assert entered.record["approved"] is True and entered.record["flags"] == []
    assert box.at("10:33").run("journal confirm --note 'broker shows the 10:20 short'").text.startswith("Confirmed")


def test_a_held_fill_with_trades_missing_is_given_a_route_that_works(tmp_path):
    """R5-RESTORE-2: with the confirmation gone from the damaged file too, the
    refusal still said to confirm today first, which the missing trades bar."""
    one = Desk(tmp_path / "one").prepare()
    check_id = one.at("10:14").check().record["id"]
    mirror = export_file(one, tmp_path, "mirror.jsonl")
    box = Desk(tmp_path / "box")
    box.at("10:15").run(f"journal import {mirror}")
    copied = export_file(box, tmp_path, "after_restore.jsonl")
    box.at("10:17").run("journal confirm --note 'broker shows nothing new'")
    box.at("10:20").run(f"enter --check {check_id} --fill 7003.75")
    path = box.home / "journal.jsonl"
    kept = [line for line in path.read_text().splitlines() if '"type":"confirm"' not in line]
    path.write_text("\n".join(kept) + "\n{damaged\n")
    assert "confirmed" not in box.at("10:30").run("journal set-aside").record
    box.run(f"journal import {copied}")
    refused = box.at("10:32").run(f'enter --check {check_id} --fill 7003.75 --backfill --at "2026-12-21 10:20"', code=2)
    assert "Today cannot be confirmed until this journal accounts for the trades the file set aside" in refused.text
    assert "If this fill is one of them, log it with --unapproved" in refused.text
    assert "Otherwise confirm today first" not in refused.text


def test_a_day_left_unconfirmed_says_it_can_no_longer_be_confirmed(tmp_path):
    """R5-RESTORE-3: on a later day the refusal still said 'confirm today
    first', and journal confirm answered that nothing was waiting."""
    two, check_id = restored(tmp_path)
    owed = lines(two.at("12:00").run("debrief").text, "RESTORED AT 10:15 ET")
    assert owed and "NOT YET CONFIRMED" in owed[0] and "before midnight New York time" in owed[0]
    refused = two.at("08:30", "2026-12-22").run(
        f'enter --check {check_id} --fill 7003.75 --backfill --at "2026-12-21 10:16:00"', code=2)
    assert "That day is over and can no longer be confirmed" in refused.text
    assert "confirm today first" not in refused.text and "Log the trade with --unapproved." in refused.text
    later = two.run("debrief --date 2026-12-21").text
    # R6-DOCS-4: the past day's line also says how such a fill is logged.
    assert ("RESTORED AT 10:15 ET, INSIDE THE WINDOW, and never confirmed with the broker: a fill made after "
            "10:15 ET, on a check made before it, is logged with --unapproved.") in later


def test_the_confirm_refusal_says_why_a_set_aside_file_cannot_be_imported(tmp_path):
    """R5-RESTORE-4, R5-IMPORTS-5, R5-DOCS-8: a damaged file sitting in the
    journal folder was said not to be on this disk, and the sentence ran on
    into ', then confirm'."""
    desk = Desk(tmp_path / "desk").prepare()
    backup = export_file(desk.at("09:00"), tmp_path, "backup.jsonl")
    desk.lose("10:14", "10:20")
    damage(desk)
    moved = desk.at("10:22").run("journal set-aside")
    assert (desk.home / moved.record["file"]).is_file()
    desk.run(f"journal import {backup}")
    refused = desk.at("10:23").run("journal confirm", code=2).text
    # R6-RESTORE-4: such a file can still import (a blank line does not stop
    # it), so the refusal says only that it did not read.
    assert "That file did not read when it was set aside: the broker's fills are the record. Then" in refused
    assert "cannot be imported" not in refused
    assert "not on this disk" not in refused and refused.endswith(". Then: journal confirm")


def test_the_seconds_hint_comes_only_when_seconds_can_help(tmp_path):
    """R5-RESTORE-5, R5-DOCS-4: every refusal of a minute-typed fill ended by
    asking for its seconds, also when what refused it came in an earlier
    minute."""
    desk = Desk(tmp_path / "zone").prepare()
    check_id = desk.at("10:14").check().record["id"]
    desk.now = et("2026-12-21 10:15").replace(second=30)
    desk.run("zone add 6990 6992 --id M1 --label support")
    enter = f"enter --check {check_id} --fill 7003.75 --backfill --at"
    earlier = desk.at("10:20").run(f'{enter} "2026-12-21 10:18"', code=2)
    assert "does not hold" in earlier.text and "seconds" not in earlier.text
    same = desk.run(f'{enter} "2026-12-21 10:15"', code=2)
    # R8-MINUTE-2: the refusal names the change inside the minute.
    assert ("the change logged at 10:15:30 ET (zone M1 6990.00-6992.00 support) makes check "
            f"{check_id} no longer approve it; before then the check approves it") in same.text
    assert "Give the fill's time with seconds" in same.text
    assert desk.run(f'{enter} "2026-12-21 10:15:10"').record["approved"] is True

    two, check_id = restored(tmp_path / "restore")
    held = two.at("10:20").run(f'enter --check {check_id} --fill 7003.75 --backfill --at "2026-12-21 10:18"', code=2)
    assert "has not been confirmed" in held.text and "seconds" not in held.text


def test_the_restore_line_and_the_confirmation_give_the_engines_order(tmp_path):
    """R5-DOCS-1: the documents asked for every fill since the mirror's last
    row before the confirmation, while the engine holds a fill made after the
    restore until it."""
    two, _ = restored(tmp_path)
    status = two.at("10:16").run("status").text
    assert "log each one made before the restore (--backfill --at the time it happened), then: journal confirm" in status
    assert "Then log each fill made after the restore on its check, before any new check" in status
    confirmed = two.at("10:17").run("journal confirm --note 'broker shows nothing new'").text
    assert "holds every fill the broker shows for 2026-12-21 up to the restore at 10:15 ET" in confirmed
    assert "Log each fill made after the restore on its check now, before any new check." in confirmed


# --- set-asides and imports (R5-IMPORTS-1 .. 6) -----------------------------


def broken_day(tmp_path):
    """T1 (10:14) is lost: the journal is damaged, set aside at 10:30:20 and
    restored from the 09:00 mirror."""
    desk = Desk(tmp_path / "desk").prepare("40")
    early = export_file(desk.at("09:00"), tmp_path, "early.jsonl")
    desk.at("10:14").run(f"enter --unapproved --fill 7003.75 {UNAPPROVED}")
    desk.at("10:20").run("exit --price 7008.50 --reason stop")
    damage(desk)
    desk.now = et("2026-12-21 10:30").replace(second=20)
    assert desk.run("journal set-aside").record["day_trades"] == 1
    desk.run(f"journal import {early}")
    return desk


def test_a_fill_typed_to_the_minute_of_a_set_aside_must_give_its_seconds(tmp_path):
    """R5-IMPORTS-1: a trade opened after the set-aside and typed to its
    minute was stored at HH:MM:00 and counted as one of the trades the file
    held, so the lock cleared with T1 still missing."""
    desk = broken_day(tmp_path)
    refused = desk.at("10:33").run(
        f'enter --unapproved --backfill --at "2026-12-21 10:30" --fill 7003.75 {UNAPPROVED}', code=2)
    assert "in the minute this fill is typed to" in refused.text and refused.written == []
    desk.run(f'enter --unapproved --backfill --at "2026-12-21 10:30:45" --fill 7003.75 {UNAPPROVED}')
    desk.at("10:34").run('exit --backfill --at "2026-12-21 10:32" --price 7008.50 --reason stop')
    assert lines(desk.at("10:35").run("status").text, "DAY LOCKED: the journal set aside today")
    assert "accounts for 0 of them" in desk.at("10:36").run("journal confirm --note x", code=2).text


def test_the_check_path_refuses_a_fill_typed_to_a_set_aside_minute_too(tmp_path):
    """R5-IMPORTS-1: the same refusal on an entry logged on its check."""
    desk = Desk(tmp_path / "desk").prepare()
    early = export_file(desk.at("09:00"), tmp_path, "early.jsonl")
    check_id = desk.at("10:28").check().record["id"]
    copied = export_file(desk, tmp_path, "with_check.jsonl")
    desk.at("10:29").run(f"enter --unapproved --fill 7003.75 {UNAPPROVED}")
    damage(desk)
    desk.now = et("2026-12-21 10:30").replace(second=20)
    desk.run("journal set-aside")
    desk.run(f"journal import {copied}")
    refused = desk.at("10:33").run(
        f'enter --check {check_id} --fill 7003.75 --backfill --at "2026-12-21 10:30"', code=2)
    assert "in the minute this fill is typed to" in refused.text
    assert early.is_file()


def test_an_entry_voided_before_the_move_does_not_stand_for_a_lost_trade(tmp_path):
    """R5-IMPORTS-3: an entry the old file already held voided was not in its
    count, yet once restored it filled a place, and the debrief lost its
    MISSING TRADES line."""
    desk = Desk(tmp_path / "desk").prepare("40")
    mistake = desk.at("10:05").run(f"enter --unapproved --fill 7003.75 {UNAPPROVED}").record
    desk.at("10:10").run("exit --price 7008.50 --reason stop")
    desk.at("12:00").run(f"void {mistake['id']} --reason 'logged by mistake: no such fill at the broker'")
    mirror = export_file(desk.at("12:05"), tmp_path, "mirror.jsonl")
    desk.at("12:30").run(f'enter --unapproved --backfill --at "2026-12-21 10:14" --fill 7003.75 {UNAPPROVED}')
    desk.at("12:31").run('exit --backfill --at "2026-12-21 10:20" --price 7008.50 --reason stop')
    damage(desk)
    assert desk.at("13:00").run("journal set-aside").record["day_trades"] == 1
    desk.run(f"journal import {mirror}")
    assert lines(desk.at("13:05").run("status").text, "DAY LOCKED")
    assert lines(desk.run("debrief").text, "MISSING TRADES: the journal set aside that day")


def test_real_clock_records_from_a_replay_must_not_be_dated_after_now(tmp_path):
    """R5-IMPORTS-4: a hand-made replay confirm or import row dated after the
    import passed the future check and acted on the live day."""
    mac = Desk(tmp_path / "mac").prepare()
    records = [json.loads(json.loads(line)[5]) for line in mac.at("09:00").run("journal export").text.splitlines()]
    confirm = make_record("confirm", {"note": "x"}, at=et("2026-12-21 10:42"), wall=et("2026-12-21 10:39"),
                          mode="replay", record_id="CF-abc123")
    path = mirror_file(tmp_path, "confirm.jsonl", records + [confirm])
    refused = Desk(tmp_path / "cloud").at("10:40").run(f"journal import {path}", code=2)
    assert "CF-abc123 is dated 2026-12-21T15:42:00Z, after now" in refused.text

    tight = mac.at("09:05").run("config set max_risk 30").record
    records = [json.loads(json.loads(line)[5]) for line in mac.at("09:06").run("journal export").text.splitlines()]
    fake = make_record("import", {"added": 1, "checked": "none", "digest": "0" * 12, "note": "",
                                  "late": [tight["id"]]},
                       at=et("2026-12-22 09:00"), wall=et("2026-12-21 09:06"), mode="replay", record_id="IM-abc123")
    path = mirror_file(tmp_path, "import.jsonl", records + [fake])
    refused = Desk(tmp_path / "other").at("09:20").run(f"journal import {path}", code=2)
    assert "IM-abc123 is dated 2026-12-22T14:00:00Z, after now" in refused.text


def test_the_set_aside_count_says_what_it_compares(tmp_path):
    """R5-IMPORTS-6: 'this journal holds 0' sat next to 'Day: 1 of 2 trades'
    when a trade was opened after the set-aside."""
    desk = broken_day(tmp_path)
    desk.at("10:40").run(f"enter --unapproved --fill 7003.75 {UNAPPROVED}")
    status = desk.at("10:41").run("status").text
    assert "Day: 1 of 2 trades" in status
    assert "showed 1 trade(s), opened before it was moved, that this one does not account for" in status
    refused = desk.run("journal confirm --note x", code=2).text
    assert "showed 1 trade(s) opened by 10:30 ET, when it was moved; this journal accounts for 0 of them" in refused


# --- sizing at the fill (R5-SIZING-1, 2, 4, 5) ------------------------------


def test_a_fill_typed_in_its_checks_minute_is_held_to_the_cap_in_force_then(tmp_path):
    """R5-SIZING-1: a fill typed HH:MM in its check's minute was measured with
    the settings of HH:MM:00, so a cap lowered earlier in that minute was
    missing and a fill past the worst acceptable fill passed clean."""
    desk = Desk(tmp_path / "desk").prepare("50")
    desk.at("10:00").run("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7013.50")
    desk.at("10:05").run("exit --price 7011.25 --reason manual --fees 2.50")
    desk.now = et("2026-12-21 10:14").replace(second=10)
    desk.run("config set max_risk 40")
    desk.now = et("2026-12-21 10:14").replace(second=20)
    check = desk.check(short_with_stop(10)).record
    assert check["sizing"]["worst_fill"] == "7005.50"
    entered = desk.at("10:20").run(f'enter --check {check["id"]} --fill 7005.00 --backfill --at "2026-12-21 10:14"')
    assert entered.record["flags"] == ["over_risk_cap"] and entered.record["fill_notes"] == ["timed_at_check"]
    assert "loses $45.00 of the $40.00 left under the daily limit" in entered.text


def test_a_fill_is_held_to_the_day_as_it_stands_at_the_fill(tmp_path):
    """R5-SIZING-2: the day-room test ran only when the stored check had
    measured it, so a loss logged late, or size_to_daily_limit turned on after
    the check, let a fill past the worst acceptable fill pass clean."""
    first = "enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7013.50"
    loss = "exit --price 7011.50 --reason manual --fees 2.50"

    late = Desk(tmp_path / "late").prepare("50")
    check = late.at("10:14").check().record
    late.at("10:16").run(first + ' --backfill --at "2026-12-21 10:00"')
    late.run(loss + ' --backfill --at "2026-12-21 10:05"')
    past = late.at("10:17").run(f"enter --check {check['id']} --fill 7003.50")
    assert past.record["approved"] is True and past.record["flags"] == ["over_risk_cap"]
    assert "loses $60.00 of the $58.75 left under the daily limit" in past.text

    turned = Desk(tmp_path / "turned").prepare("50")
    turned.at("08:05").run("config set size_to_daily_limit off")
    turned.at("10:00").run(first)
    turned.at("10:05").run(loss)
    check = turned.at("10:14").check().record
    turned.at("10:15").run("config set size_to_daily_limit on")
    past = turned.at("10:17").run(f"enter --check {check['id']} --fill 7003.50")
    assert past.record["flags"] == ["over_risk_cap"]

    inside = Desk(tmp_path / "inside").prepare("50")
    check = inside.at("10:14").check().record
    inside.at("10:16").run(first + ' --backfill --at "2026-12-21 10:00"')
    inside.run(loss + ' --backfill --at "2026-12-21 10:05"')
    clean = inside.at("10:17").run(f"enter --check {check['id']} --fill 7003.75")
    assert clean.record["flags"] == []


class Chain:
    """One real trade logged several times, voided and logged again."""

    AT = '--backfill --at "2026-12-21 10:14"'
    EXIT = 'exit --backfill --at "2026-12-21 10:20" --price 7008.50 --reason stop'

    def __init__(self, home):
        self.desk = Desk(home).prepare()
        self.check_id = self.desk.at("10:14").check().record["id"]
        self.desk.at("10:25")

    def unapproved(self, relogs=None, fill="7003.75"):
        extra = f" --relogs {relogs['trade_id']}" if relogs else ""
        entered = self.desk.run(f"enter --unapproved{extra} --fill {fill} {UNAPPROVED} {self.AT}").record
        self.desk.run(self.EXIT)
        return entered

    def on_check(self, fill="7003.75"):
        entered = self.desk.run(f"enter --check {self.check_id} --fill {fill} {self.AT}").record
        self.desk.run(self.EXIT)
        return entered

    def void(self, entry, clock):
        self.desk.at(clock).run(f'void {entry["id"]} --reason "wrong fill"')

    def counts(self):
        self.desk.at("12:30")
        debrief = self.desk.run("debrief").text
        assert not lines(debrief, "entry voided"), debrief
        return (lines(debrief, "Trades:")[0], stats_line(self.desk, "Rule adherence"),
                stats_line(self.desk, "Recorded violations"))


def test_a_chain_of_voids_and_relogs_is_one_trade(tmp_path):
    """R5-SIZING-4: chains longer than one link, or mixing a check with
    --relogs, counted one trade as two."""
    deep = Chain(tmp_path / "deep")
    t1 = deep.unapproved()
    deep.void(t1, "11:45")
    t2 = deep.unapproved(t1, "7003.50")
    deep.void(t2, "11:50")
    t3 = deep.unapproved(t2, "7003.25")
    deep.void(t3, "11:55")
    deep.unapproved(t1)
    trades, adherence, violations = deep.counts()
    assert trades.startswith("Trades: 1 ") and "(0 yes, 1 no, 0 not reviewed)" in adherence
    assert violations == "Recorded violations: unapproved x1"

    mixed = Chain(tmp_path / "mixed")
    t1 = mixed.on_check()
    mixed.void(t1, "11:45")
    t2 = mixed.unapproved(t1, "7003.50")
    mixed.void(t2, "11:50")
    mixed.on_check()
    trades, adherence, violations = mixed.counts()
    assert trades.startswith("Trades: 1 ") and "(0 yes, 1 no, 0 not reviewed)" in adherence
    assert violations == "Recorded violations: unapproved x1"

    early = Chain(tmp_path / "early")
    t1 = early.on_check("7008.00")
    assert t1["flags"] == ["entry_before_break"]
    early.void(t1, "11:45")
    t2 = early.on_check("7008.00")
    early.void(t2, "11:50")
    early.unapproved(t1, "7008.00")
    trades, adherence, violations = early.counts()
    assert "(0 yes, 1 no, 0 not reviewed)" in adherence
    assert violations == "Recorded violations: entry_before_break x1, unapproved x1"


def test_a_chain_holds_one_standing_trade(tmp_path):
    """R5-SIZING-4: a trade logged again could be logged a second time, on
    its check or with --relogs naming an earlier link, and count twice."""
    later = '--backfill --at "2026-12-21 10:40"'
    chain = Chain(tmp_path / "check")
    t1 = chain.on_check()
    chain.void(t1, "11:45")
    t2 = chain.desk.run(f"enter --unapproved --relogs {t1['trade_id']} --fill 7003.50 {UNAPPROVED} {later}").record
    again = chain.desk.run(f"enter --check {chain.check_id} --fill 7003.75 {Chain.AT}", code=2)
    assert f"is logged again as {t2['trade_id']}; a second entry needs its own check" in again.text

    chain = Chain(tmp_path / "relogs")
    t1 = chain.unapproved()
    chain.void(t1, "11:45")
    t2 = chain.unapproved(t1, "7003.50")
    chain.void(t2, "11:50")
    t3 = chain.desk.run(f"enter --unapproved --relogs {t2['trade_id']} --fill 7003.25 {UNAPPROVED} {later}").record
    twice = chain.desk.run(f"enter --unapproved --relogs {t1['trade_id']} --fill 7003.75 {UNAPPROVED} {Chain.AT}",
                           code=2)
    assert f"{t3['trade_id']} already logs {t1['trade_id']} again" in twice.text


def test_a_stop_logged_late_names_the_checks_it_turns(tmp_path):
    """R5-SIZING-5: a breakeven move logged late turned a check, and `stop`
    said nothing because it named turned checks only for a widening."""
    def open_day(name):
        desk = Desk(tmp_path / name).prepare("50")
        desk.at("08:05").run("config set one_position off")
        opened = desk.at("10:10").run("enter --unapproved --direction short --fill 7003.75 --contracts 2 --stop 7008.75")
        return desk, opened.record["trade_id"]

    desk, trade = open_day("late")
    check = desk.at("10:14").check(short_with_stop(19)).record
    assert check["sizing"]["contracts"] == 1
    moved = desk.at("10:16").run(
        f'stop --trade {trade} --price 7003.75 --reason breakeven --backfill --at "2026-12-21 10:12"')
    assert f"Check {check['id']} no longer approves its trade: it would now size 2 MES" in moved.text

    desk, trade = open_day("now")
    check = desk.at("10:14").check(short_with_stop(19)).record
    moved = desk.at("10:15").run(f"stop --trade {trade} --price 7003.75 --reason breakeven")
    assert not lines(moved.text, "no longer approves")
    entered = desk.at("10:16").run(f"enter --check {check['id']} --fill {check['sizing']['entry']}")
    assert entered.record["approved"] is True and entered.record["flags"] == []


# --- documents and texts (R5-DOCS-3, 5, 7, 9) -------------------------------


def test_the_reconcile_line_routes_a_missing_fill_on_its_check(ready):
    """R5-DOCS-3, R5-DOCS-5: the reconcile line sent every missing fill to
    --unapproved, and the missing-trade route left out --fill."""
    reconcile = lines(ready.at("11:45").run("debrief").text, "Reconcile:")[0]
    assert 'enter --check ID --fill PRICE --backfill --at "2026-12-21 HH:MM"' in reconcile
    assert 'otherwise enter --unapproved --backfill --at "2026-12-21 HH:MM"' in reconcile


def test_a_day_spent_holding_a_trade_names_it(desk):
    """R5-DOCS-7: the debrief kept the success line off a day spent holding a
    carried trade without saying why."""
    desk.DAY = "2026-12-18"
    desk.prepare()
    _, entered = desk.take("10:14")
    debrief = desk.at("12:00", "2026-12-21").run("debrief").text
    held = f"Held into this day: {entered.record['trade_id']}, opened 2026-12-18, still open at 09:30 ET."
    assert held in debrief and "successful session" not in debrief


def test_a_zone_on_another_month_is_to_be_removed_not_only_marked_again(desk):
    """R5-DOCS-9: the hint offered re-marking instead of removal; zone ids
    cannot be reused, so new zones alone left every check UNCLEAR."""
    desk.at("08:00")
    desk.run("config set max_risk 50")
    desk.run("config set contract MESH7")
    desk.run("zone add 6976 6980 --id S1")
    desk.run("config set contract MESM7")
    desk.run("zone add 7010 7013 --id R1")
    result = desk.at("10:14").check()
    assert "S1 marked on another contract month: remove each before the open (and mark its level again on this " \
           "contract)" in result.detail(5)
    desk.at("08:00", "2026-12-22").run("config set contract MESU7")
    stale = desk.at("10:14", "2026-12-22").check()
    assert stale.grades[2] == "FAIL"
    assert "remove it before an open and mark the level again on this contract" in stale.detail(2)
