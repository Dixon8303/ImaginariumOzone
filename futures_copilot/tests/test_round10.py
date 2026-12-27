"""Regression tests for the tenth adversarial review: the round-9 changes
checked for what they broke, and the corners the review found around them.

Each test names the finding it covers. Every one fails on the round-9 code.
"""
import json
from pathlib import Path

from .conftest import SHORT, Desk, check_cmd
from .test_round2 import export_file
from .test_round5 import UNAPPROVED, damage
from .test_round7 import WIDE, at_second, two_positions
from .test_round8 import BACK, SKILL
from .test_round9 import fork, lost_trade

ROOT = Path(__file__).resolve().parents[1]
REPLAY = '--replay --at "2026-12-14 {}"'
PUT_BACK = "enter --unapproved --direction short --contracts 2 --stop 7008.50 --fill {} " + BACK


def about(text, check_id):
    """The lines of an answer that name a check."""
    return [line for line in text.splitlines() if f"Check {check_id} " in line or f"Check(s) {check_id} " in line]


# --- the set-aside count (R10-JOURNAL-1) ------------------------------------


def test_a_damaged_mode_or_type_does_not_drop_a_trade_from_the_count(tmp_path):
    """R10-JOURNAL-1: one character of damage to the lost entry's mode or
    type left it out of the set-aside count, so the restore from an older
    copy was confirmed without it and checks approved again."""
    for name, field, value in (("mode", "mode", "livf"), ("type", "type", "entrg")):
        desk, early, moved = lost_trade(tmp_path, name, lambda row: row.update({field: value}))
        assert moved["day_trades"] == 1, name
        desk.at("10:31").run(f"journal import {early}")
        refused = desk.at("10:32").run("journal confirm --note 'broker checked'", code=2).text
        assert "showed 1 trade(s) opened by 10:30 ET" in refused and "accounts for 0 of them" in refused


def test_an_entry_line_cut_short_still_counts(tmp_path):
    """R10-JOURNAL-1: an entry line that no longer reads (a brace lost, or
    the write cut off mid-line, with its exit kept or lost too) still counts
    in the set-aside."""
    cases = (("brace", lambda line: line[1:], True),
             ("half", lambda line: line[: len(line) // 2], True),
             ("last", lambda line: line[: len(line) // 2], False),
             ("both", lambda line: line[1:].replace('"type":"entry"', '"type":"entrg"'), True))
    for name, cut, exits in cases:
        desk = Desk(tmp_path / name).prepare("50")
        early = export_file(desk.at("09:00"), tmp_path, f"{name}-early.jsonl")
        check = desk.at("10:01").check().record["id"]
        desk.at("10:05").run(f"enter --check {check} --fill 7003.75")
        if exits:
            desk.at("10:10").run("exit --price 7008.50 --reason stop")
        path = desk.home / "journal.jsonl"
        lines = [cut(line) if json.loads(line)["type"] == "entry" else line for line in path.read_text().splitlines()]
        path.write_text("\n".join(lines) + "\n")
        assert at_second(desk, "10:30", 20).run("journal set-aside").record["day_trades"] == 1, name
        desk.at("10:31").run(f"journal import {early}")
        refused = desk.at("10:32").run("journal confirm --note 'broker checked'", code=2).text
        assert "accounts for 0 of them" in refused, name


# --- an import that may log a trade twice (R10-JOURNAL-2, 3, 4, R10-DOCS-1) -


def put_back(tmp_path, name, live, broker):
    """X, on check C1, is logged live at `live` (clock, second, fill) and is
    in the 10:12 mirror; the journal is set aside at 10:30:20 and restored
    from the 09:00 copy, which predates C1, and X is put back by hand from
    the broker (time, fill) as unapproved. Returns (desk, the mirror)."""
    desk = Desk(tmp_path / name).prepare("50")
    early = export_file(desk.at("09:00"), tmp_path, f"{name}-early.jsonl")
    check = desk.at("10:01").check().record["id"]
    clock, second, fill = live
    at_second(desk, clock, second).run(f"enter --check {check} --fill {fill}")
    desk.at("10:10").run("exit --price 7008.50 --reason stop")
    mirror = export_file(desk.at("10:12"), tmp_path, f"{name}-mirror.jsonl")
    damage(desk)
    at_second(desk, "10:30", 20).run("journal set-aside")
    desk.at("10:31").run(f"journal import {early}")
    desk.at("10:32").run(PUT_BACK.format(broker[1], broker[0]))
    desk.run(f"exit --price 7008.50 --reason stop {BACK.format('10:10:00')}")
    return desk, mirror


def test_a_newer_copy_cannot_log_a_trade_put_back_a_minute_or_a_tick_apart(tmp_path):
    """R10-JOURNAL-2: a trade put back by hand from the broker, a minute or a
    tick off the time and price logged live, was not seen as the same fill:
    the newer copy imported and the day counted the trade twice."""
    for name, live, broker in (("minute", ("10:06", 2, "7003.75"), ("10:05:55", "7003.75")),
                               ("tick", ("10:05", 30, "7003.75"), ("10:05:20", "7003.50"))):
        desk, mirror = put_back(tmp_path, name, live, broker)
        desk.at("10:33").run("journal confirm --note 'broker shows one MES short, stopped'")
        refused = desk.at("10:36").run(f"journal import {mirror}", code=2).text
        assert "may be one trade logged twice" in refused, name
        assert "Ask the broker. One trade:" in refused and "Two trades:" in refused
        assert "Day: 1 of 2 trades" in desk.at("10:37").run("status").text


def test_the_confirm_refusal_does_not_offer_a_file_that_may_double_a_trade(tmp_path):
    """R10-JOURNAL-2: the confirm refusal offered to import the set-aside
    file when a trade in it had been put back by hand a minute apart; the
    import then counted the trade twice."""
    desk = Desk(tmp_path / "desk").prepare("50")
    early = export_file(desk.at("09:00"), tmp_path, "early.jsonl")
    check = desk.at("10:01").check().record["id"]
    at_second(desk, "10:06", 2).run(f"enter --check {check} --fill 7003.75")
    desk.at("10:10").run("exit --price 7008.50 --reason stop")
    desk.at("10:15").run(f"enter --unapproved --fill 7003.75 {UNAPPROVED}")
    desk.at("10:20").run("exit --price 7008.50 --reason stop")
    desk.at("10:30").run("journal set-aside --readable")
    desk.at("10:31").run(f"journal import {early}")
    desk.at("10:32").run(PUT_BACK.format("7003.75", "10:05:55"))
    desk.run(f"exit --price 7008.50 --reason stop {BACK.format('10:10:00')}")
    refused = desk.at("10:33").run("journal confirm --note x", code=2).text
    assert "Importing that file may log a trade twice" in refused
    moved = sorted(desk.home.glob("journal.set-aside-*.jsonl"))[0]
    assert "may be one trade logged twice" in desk.at("10:34").run(f"journal import {moved}", code=2).text


def test_a_newer_copy_holding_a_trade_put_back_in_another_minute_is_refused(tmp_path):
    """R10-DOCS-1: on a new disk, a newer copy holding a trade put back by
    hand a minute away from its live log imported cleanly and counted the
    trade twice, though the README and the skill say it is refused."""
    desk = Desk(tmp_path / "desk").prepare("50")
    old = export_file(desk.at("10:02"), tmp_path, "old.jsonl")
    check = desk.at("10:04").check().record["id"]
    at_second(desk, "10:05", 10).run(f"enter --check {check} --fill 7003.75")
    desk.at("10:10").run("exit --price 7008.50 --reason stop")
    newer = export_file(desk.at("10:12"), tmp_path, "newer.jsonl")
    two = Desk(tmp_path / "two")
    two.at("10:30").run(f"journal import {old}")
    two.at("10:32").run(PUT_BACK.format("7003.75", "10:04:40"))
    two.run(f"exit --price 7008.50 --reason stop {BACK.format('10:10:00')}")
    two.at("10:33").run("journal confirm --note 'broker shows one MES short, stopped'")
    refused = two.at("10:36").run(f"journal import {newer}", code=2).text
    assert "may be one trade logged twice" in refused
    assert "Day: 1 of 2 trades" in two.at("10:37").run("status").text


def test_two_trades_at_one_price_in_one_minute_import(tmp_path):
    """R10-JOURNAL-3: a trade scratched and re-entered on a new check at the
    same price in the same minute made a later, fuller read of the mirror be
    refused as the same fill."""
    one = Desk(tmp_path / "one").prepare("50")
    first = one.at("10:01").check().record["id"]
    at_second(one, "10:05", 5).run(f"enter --check {first} --fill 7003.75")
    at_second(one, "10:05", 20).run("exit --price 7003.75 --reason manual")
    partial = export_file(at_second(one, "10:05", 25), tmp_path, "partial.jsonl")
    second = at_second(one, "10:05", 30).check().record["id"]
    at_second(one, "10:05", 50).run(f"enter --check {second} --fill 7003.75")
    full = export_file(one.at("10:12"), tmp_path, "full.jsonl")
    two = Desk(tmp_path / "two")
    two.at("10:20").run(f"journal import {partial}")
    assert "2 record(s) added" in two.at("10:21").run(f"journal import {full}").text
    assert "Day: 2 of 2 trades" in two.at("10:22").run("status").text


def test_the_doubled_import_route_can_keep_this_journal(tmp_path):
    """R10-JOURNAL-4: the refusal's only route set aside a correct journal,
    so a trade approved after the restore had to be logged again as
    unapproved, a violation it never was."""
    desk = Desk(tmp_path / "desk").prepare("50")
    first = desk.at("10:01").check().record["id"]
    old = export_file(desk.at("10:02"), tmp_path, "old.jsonl")
    desk.at("10:05").run(f"enter --check {first} --fill 7003.75")
    desk.at("10:10").run("exit --price 7008.50 --reason stop")
    mirror = export_file(desk.at("10:12"), tmp_path, "mirror.jsonl")
    damage(desk)
    desk.at("10:30").run("journal set-aside")
    desk.at("10:31").run(f"journal import {old}")
    desk.at("10:32").run(f"enter --check {first} --fill 7003.75 {BACK.format('10:05:00')}")
    desk.run(f"exit --price 7008.50 --reason stop {BACK.format('10:10:00')}")
    desk.at("10:33").run("journal confirm --note 'broker shows one MES short, stopped'")
    third = desk.at("10:35").check().record["id"]
    assert desk.at("10:36").run(f"enter --check {third} --fill 7003.75").record["approved"]
    desk.at("10:40").run("exit --price 7000.00 --reason manual")
    refused = desk.at("10:45").run(f"journal import {mirror}", code=2).text
    assert "To keep this journal, leave these rows out." in refused
    assert "To keep these rows instead: journal set-aside --readable, import them alone" in refused


# --- a day a set-aside journal still lacks trades (R10-JOURNAL-5, 6, R10-DOCS-2, R10-APPROVALS-1)


def gap_day(tmp_path, name, cap="50", missing=("09:45:00", "09:50:00")):
    """Check C at 10:20 and a copy at 10:21; X (unapproved, a loss, at the
    times given) is missing from it; the journal is damaged, set aside at
    10:30:20 and restored from the copy at 10:31. Returns (desk, C)."""
    desk = Desk(tmp_path / name).prepare(cap)
    check = desk.at("10:20").check().record["id"]
    copy = export_file(desk.at("10:21"), tmp_path, f"{name}-copy.jsonl")
    desk.at("10:22").run(f"enter --unapproved --fill 7003.75 {UNAPPROVED} {BACK.format(missing[0])}")
    desk.run(f"exit --price 7008.50 --reason stop {BACK.format(missing[1])}")
    damage(desk)
    at_second(desk, "10:30", 20).run("journal set-aside")
    desk.at("10:31").run(f"journal import {copy}")
    return desk, check


def log_missing(desk, missing=("09:45:00", "09:50:00")):
    desk.run(f"enter --unapproved --fill 7003.75 {UNAPPROVED} {BACK.format(missing[0])}")
    desk.run(f"exit --price 7008.50 --reason stop {BACK.format(missing[1])}")
    return desk


def test_a_gap_day_minute_gives_the_second_the_day_fills(tmp_path):
    """R10-DOCS-2: the held refusal judged a typed minute at its last second:
    it said the day locked before the fill and to log it unapproved, though
    the fill made before T2 opened in that minute is the day's second trade
    and is logged on its check once the route is followed."""
    desk, check = gap_day(tmp_path, "desk")
    t2 = at_second(desk, "10:35", 30).run(f"enter --unapproved --fill 7003.75 {UNAPPROVED}").record["trade_id"]
    desk.at("10:36").run("exit --price 7008.50 --reason stop")
    refused = desk.at("10:37").run(f"enter --check {check} --fill 7003.75 {BACK.format('10:35')}", code=2).text
    assert "the day locked before this fill" not in refused
    assert (f"with its seconds: from 10:35:30 ET it is refused even then (logged, they and {t2}, opened at "
            "10:35:30 ET, make 2 of 2 trades).") in refused
    log_missing(desk.at("10:39")).at("10:40").run("journal confirm --note 'broker shows X, the short on C and T2'")
    assert desk.at("10:41").run(f"enter --check {check} --fill 7003.75 {BACK.format('10:35:10')}").record["approved"]


def test_a_gap_day_lock_names_a_trade_taken_after_the_move(tmp_path):
    """R10-JOURNAL-6: the reason said the day's trades 'all opened before the
    move' when one of them opened after it."""
    desk = Desk(tmp_path / "desk").prepare("40")
    check = desk.at("10:12").check().record["id"]
    copy = export_file(desk.at("10:13"), tmp_path, "copy.jsonl")
    desk.at("10:14").run(f"enter --unapproved --fill 7003.75 {UNAPPROVED}")
    desk.at("10:20").run("exit --price 7008.50 --reason stop")
    damage(desk)
    at_second(desk, "10:30", 20).run("journal set-aside")
    at_second(desk, "10:30", 40).run(f"journal import {copy}")
    t2 = desk.at("10:40").run(f"enter --unapproved --fill 7003.75 {UNAPPROVED}").record["trade_id"]
    desk.at("10:45").run("exit --price 7001.00 --reason manual")
    refused = desk.at("10:47").run(f"enter --check {check} --fill 7003.75 {BACK.format('10:42:00')}", code=2).text
    assert (f"Even then, the day locked before this fill (logged, they and {t2}, opened at 10:40:00 ET, make 2 of 2 "
            "trades): log it with --unapproved.") in refused
    assert "all opened before the move" not in refused


def test_a_gap_day_route_says_when_a_rerun_already_refuses(tmp_path):
    """R10-APPROVALS-1: with a rule tightened or a zone marked after the
    check, the gap route still said to log the missing trades, confirm and
    log the fill on its check, which then refused it."""
    for name, change, why in (("cap", "config set max_risk 30", "sizes it 1 MES to 6980.00, not 2"),
                              ("zone", "zone add 6995 6997 --label closer", "1:3 R:R and size: FAIL")):
        desk, check = gap_day(tmp_path, name)
        desk.at("10:32").run(change)
        refused = desk.at("10:37").run(f"enter --check {check} --fill 7003.75 {BACK.format('10:35:00')}", code=2).text
        assert f"Even then, check {check} would not approve this fill: " in refused and why in refused, name
        assert "otherwise log those first" not in refused
        follow = log_missing(fork(desk, f"{name}-route").at("10:38"))
        follow.at("10:39").run("journal confirm --note route")
        follow.at("10:40").run(f"enter --check {check} --fill 7003.75 {BACK.format('10:35:00')}", code=2)


def test_a_gap_day_turned_line_says_the_refusal_lasts_until_the_trades_are_logged(tmp_path):
    """R10-JOURNAL-5: the turned-check line on a gap day said a fill on the
    check made from the move on 'is refused', though once the missing trade
    is logged and the day confirmed such a fill is logged on its check."""
    desk = Desk(tmp_path / "desk").prepare("50")
    check = desk.at("10:12").check().record["id"]
    copy = export_file(desk.at("10:13"), tmp_path, "copy.jsonl")
    desk.at("10:15").run(f"enter --unapproved --fill 7003.75 {UNAPPROVED} {BACK.format('10:05:00')}")
    desk.run(f"exit --price 7003.75 --reason manual {BACK.format('10:08:00')}")
    damage(desk)
    at_second(desk, "10:30", 20).run("journal set-aside")
    at_second(desk, "10:30", 40).run(f"journal import {copy}")
    wait = ("until each missing trade is logged; then, once today is confirmed with the broker (journal confirm), it "
            "goes on its check if they leave the check approving it.")
    line = about(at_second(desk, "10:31", 30).run("zone add 7100 7105 --id R9 --label far").text, check)[0]
    assert f"A fill on it made at 10:30:20 ET or later is refused {wait}" in line
    line = about(desk.at("10:32").run("config set max_risk 30").text, check)[0]
    assert f"A fill on it made at 10:30:20 ET or later is refused: one made before 10:32:00 ET only {wait}" in line
    log_missing(desk.at("10:35"), ("10:05:00", "10:08:00"))
    desk.at("10:36").run("journal confirm --note 'broker shows T1 and the 10:31 short'")
    assert fork(desk.at("10:37"), "fill").run(
        f"enter --check {check} --fill 7003.75 {BACK.format('10:31:00')}").record["approved"]
    desk.at("10:38").run(f"enter --check {check} --fill 7003.75 {BACK.format('10:33:00')}", code=2)


# --- typed minutes (R10-MINUTE-1, 2, 3, R10-DOCS-4) -------------------------


def test_a_replay_fill_names_the_second_after_its_check(tmp_path):
    """R10-MINUTE-1: a replay fill typed to its check's minute was refused
    over a change 'logged at 10:14:21 ET ()', and nothing was logged then:
    the rules in force now apply from the second after the check."""
    desk = Desk(tmp_path / "desk").at("12:00")
    desk.run("config set max_risk 50")
    desk.run("config set one_position off")
    desk.run(f"zone add 7010 7013 --id R1 --label resistance {REPLAY.format('08:00')}")
    desk.run(f"zone add 6976 6980 --id S1 --label support {REPLAY.format('08:00')}")
    check = desk.run(f"{check_cmd(SHORT)} {REPLAY.format('10:14:20')}").record["id"]
    desk.at("12:01").run("config set max_risk 40")
    refused = desk.at("12:03").run(f"enter --check {check} --fill 7003.75 {REPLAY.format('10:14')}", code=2).text
    assert ("from 10:14:21 ET, the second after the check, a replay fill is held to the rules in force now (setting "
            "max_risk = $40.00, set since the check)") in refused
    assert "()" not in refused


def test_the_seconds_hint_gives_the_first_second_the_check_stops_approving(tmp_path):
    """R10-MINUTE-2: a trade-changed refusal gave the trade's second as the
    boundary, though a stop widened earlier in the minute had turned the
    check already."""
    desk, t1, check = two_positions(tmp_path, "desk")
    at_second(desk, "10:16", 20).run(f"stop --trade {t1} --price 7015.00 --reason widen")
    at_second(desk, "10:16", 40).run(f"exit --trade {t1} --price 7000 --reason target")
    refused = desk.at("10:20").run(f'enter --check {check["id"]} --fill 7003.75 {BACK.format("10:16")}',
                                   code=2).text
    assert (f"If the fill came before 10:16:20 ET, when {t1} stop to 7015.00 WIDENED was logged, give its time with "
            "seconds") in refused


def test_the_held_hint_gives_a_change_before_the_restore(tmp_path):
    """R10-DOCS-4: the held refusal's seconds hint gave the restore's second,
    though the check turned earlier in that minute."""
    one, t1, check = two_positions(tmp_path, "one")
    at_second(one, "10:16", 20).run(f"stop --trade {t1} --price 7015.00 --reason widen")
    mirror = export_file(at_second(one, "10:16", 30), tmp_path, "mirror.jsonl")
    two = Desk(tmp_path / "two")
    at_second(two, "10:16", 40).run(f"journal import {mirror}")
    refused = two.at("10:18").run(f'enter --check {check["id"]} --fill 7003.75 {BACK.format("10:16")}',
                                  code=2).text
    assert (f"If the fill came before 10:16:20 ET, when {t1} stop to 7015.00 WIDENED was logged, give its time with "
            "seconds") in refused
    assert "before 10:16:40 ET" not in refused


def test_the_held_route_asks_for_seconds_when_the_minute_decides_the_record(tmp_path):
    """R10-MINUTE-3: on a held day the route asked for no seconds when a
    change in the minute after the restore decided only the fill's risk or
    the rules it breaks."""
    one, t1, check = two_positions(tmp_path, "one")
    mirror = export_file(at_second(one, "10:14", 40), tmp_path, "mirror.jsonl")
    two = Desk(tmp_path / "two")
    two.at("10:15").run(f"journal import {mirror}")
    at_second(two, "10:16", 30).run("config set max_risk 48")
    refused = two.at("10:18").run(f'enter --check {check["id"]} --fill 7003.50 {BACK.format("10:16")}',
                                  code=2).text
    assert ("then log this fill on its check, with its seconds: a change logged in the minute it is typed to decides "
            "what the fill is recorded with.") in refused


# --- the lines that name a check (R10-APPROVALS-2 .. 6, R10-DOCS-3, 5) ------


def test_a_void_that_moves_a_checks_stretches_names_them(tmp_path):
    """R10-APPROVALS-2: a void that changed a check's refused stretches
    without clearing them all named nothing, in either direction."""
    desk, t1, check = two_positions(tmp_path, "grows")
    moves = {}
    for clock, price in (("10:15", "7015.00"), ("10:16", "7005.75"), ("10:20", "7015.00"), ("10:22", "7005.75")):
        moves[clock] = desk.at(clock).run(f"stop --trade {t1} --price {price} --reason move").record["id"]
    line = about(desk.at("10:23").run(f'void {moves["10:16"]} --reason "never placed"').text, check["id"])
    assert line == [f"Check {check['id']} approves its trade again from 10:22:00 ET, with {moves['10:16']} void. A fill "
                    "on it made from 10:15:00 to 10:21:59 ET is refused."]
    desk, t1, check = two_positions(tmp_path, "shrinks")
    for clock, price in (("10:15", "7015.00"), ("10:16", "7005.75"), ("10:20", "7015.00")):
        moves[clock] = desk.at(clock).run(f"stop --trade {t1} --price {price} --reason move").record["id"]
    line = about(desk.at("10:21").run(f'void {moves["10:20"]} --reason "typed the wrong stop"').text, check["id"])
    assert line == [f"Check {check['id']} approves its trade again from 10:16:00 ET, with {moves['10:20']} void. A fill "
                    "on it made from 10:15:00 to 10:15:59 ET is refused."]
    assert fork(desk, "after").run(f'enter --check {check["id"]} --fill 7003.75 {BACK.format("10:20:30")}').record[
        "approved"]


def test_a_void_on_a_held_day_holds_only_fills_after_the_restore(tmp_path):
    """R10-APPROVALS-3: on a held day the void's approves-again line put a
    fill made before the restore behind the confirmation too."""
    one = Desk(tmp_path / "one").prepare("50")
    one.at("08:05").run("config set one_position off")
    t1 = one.at("10:00").run(f"enter --unapproved {WIDE} --stop 7005.75").record["trade_id"]
    check = one.at("10:14").check().record["id"]
    mirror = export_file(one.at("10:19"), tmp_path, "mirror.jsonl")
    two = Desk(tmp_path / "two")
    two.at("10:20").run(f"journal import {mirror}")
    move = two.at("10:25").run(f"stop --trade {t1} --price 7015.00 --reason widen").record["id"]
    line = about(two.at("10:26").run(f'void {move} --reason "typed the wrong stop"').text, check)
    assert line == [f"Check {check} approves its trade again: with {move} void, the stop move that turned it no longer "
                    "counts. A fill on it made from 10:20:00 ET, after the restore, is logged on it only once today is "
                    "confirmed with the broker (journal confirm)."]
    assert fork(two, "before").run(f"enter --check {check} --fill 7003.75 {BACK.format('10:15:00')}").record["approved"]


def test_a_move_back_backfilled_before_a_restore_says_the_check_approves_again(tmp_path):
    """R10-APPROVALS-4: a widened stop moved back with --backfill to before
    an in-window restore brought its check back without saying so."""
    one = Desk(tmp_path / "one").prepare("50")
    one.at("08:05").run("config set one_position off")
    t1 = one.at("10:00").run(f"enter --unapproved {WIDE} --stop 7005.75").record["trade_id"]
    check = one.at("10:14").check().record["id"]
    one.at("10:15").run(f"stop --trade {t1} --price 7015.00 --reason widen")
    mirror = export_file(one, tmp_path, "mirror.jsonl")
    two = Desk(tmp_path / "two")
    two.at("10:20").run(f"journal import {mirror}")
    said = two.at("10:22").run(f'stop --trade {t1} --price 7005.75 --reason back {BACK.format("10:16")}').text
    assert about(said, check) == [
        f"Check {check} approves its trade again from 10:16:00 ET; a fill on it made from 10:20:00 ET, after the "
        "restore, only once today is confirmed with the broker (journal confirm). A fill on it made from 10:15:00 to "
        "10:15:59 ET is refused."]
    assert fork(two, "fill").run(f"enter --check {check} --fill 7003.75 {BACK.format('10:17:00')}").record["approved"]


def test_a_void_of_another_sessions_or_a_replay_move_names_its_checks(tmp_path):
    """R10-APPROVALS-5: a void of a stop move made in an earlier session, or
    of a replay move given on the live clock, named none of the checks it
    turned."""
    desk = Desk(tmp_path / "desk").prepare("50")
    desk.at("08:05").run("config set one_position off")
    t1 = desk.at("10:00").run(f"enter --unapproved {WIDE} --stop 7015.00").record["trade_id"]
    move = desk.at("10:10").run(f"stop --trade {t1} --price 7005.75 --reason tighten").record["id"]
    check = desk.at("10:14").check().record["id"]
    desk.at("10:40").run(f"exit --trade {t1} --price 7001 --reason manual")
    said = desk.at("08:30", "2026-12-22").run(f'void {move} --reason "never placed"').text
    assert about(said, check) == [f"Check {check} no longer approves its trade: it would now size 1 MES to 6980.00, "
                                  "not 2 to 6980.00. A fill on it is refused."]
    replay = Desk(tmp_path / "replay").at("12:00")
    replay.run("config set max_risk 50")
    replay.run("config set one_position off")
    replay.run(f"zone add 7010 7013 --id R1 --label resistance {REPLAY.format('08:00')}")
    replay.run(f"zone add 6976 6980 --id S1 --label support {REPLAY.format('08:00')}")
    t1 = replay.run(f"enter --unapproved {WIDE} --stop 7005.75 {REPLAY.format('10:00')}").record["trade_id"]
    check = replay.run(f"{check_cmd(SHORT)} {REPLAY.format('10:14')}").record["id"]
    replay.at("12:01").run(f"stop --trade {t1} --price 7015.00 --reason move {REPLAY.format('10:15')}")
    back = replay.at("12:02").run(f"stop --trade {t1} --price 7005.75 --reason move {REPLAY.format('10:16')}")
    said = replay.at("12:06").run(f'void {back.record["id"]} --reason typo').text
    assert about(said, check) == [
        f"Check {check} no longer approves its trade: a zone marked, a rule tightened or a stop moved since the check "
        "sizes it 1 MES to 6980.00, not 2 to 6980.00. A fill on it made at 10:15:00 ET or later is refused. One made "
        "before then is logged on its check with --replay --at its time, with seconds."]


def test_the_new_check_route_waits_for_the_month_or_the_blackout(tmp_path):
    """R10-APPROVALS-6, R10-DOCS-3: the line offered 'run a new check' while
    every check made now is NO TRADE: with zones on the month set back from,
    inside a news blackout, and in one that runs past the close."""
    desk = Desk(tmp_path / "month").prepare("50")
    check = desk.at("10:14").check().record["id"]
    line = about(desk.at("10:20").run("config set contract MESM7").text, check)[0]
    assert ("A fill on it made at 10:20:00 ET or later is refused: set the month back (config set contract MESH7), "
            "then run a new check.") in line
    ends = ": run a new check from 10:45 ET, when the blackout ends."
    for name, release, checked, at, cut in (("blackout", "10:30", "10:14", "10:22", ends),
                                            ("close", "11:20", "11:08", "11:12", ".")):
        desk = Desk(tmp_path / name).prepare("50")
        desk.at("08:05").run("config set news_blackout on")
        desk.at("08:06").run(f'event add {release} "Release" --tier 1')
        check = desk.at(checked).check().record["id"]
        line = about(desk.at(at).run("config set max_risk 40").text, check)[0]
        assert f"A fill on it made at {at}:00 ET or later is refused{cut} One made before then" in line, name


def test_a_line_about_another_days_check_dates_its_times(tmp_path):
    """R10-DOCS-5: a stop backfilled into an earlier session named that
    session's checks with times that carried no date."""
    desk, t1, check = two_positions(tmp_path, "desk")
    said = desk.at("09:00", "2026-12-22").run(
        f'stop --trade {t1} --price 7015.00 --reason widen --backfill --at "2026-12-21 10:16:00"').text
    assert about(said, check["id"])[0].endswith(
        "A fill on it made at Mon 2026-12-21 10:16:00 ET or later is refused. One made before then is logged on its "
        'check with --backfill --at "2026-12-21 HH:MM:SS" (its time, with seconds).')


# --- the documents ----------------------------------------------------------


def test_the_documents_say_what_round_10_changed():
    playbook = (ROOT / "PLAYBOOK.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    skill = SKILL.read_text(encoding="utf-8")
    assert "nor in a news blackout that lasts to the cut-off or the close" in playbook
    assert "A line about a check of another session gives its times with their date" in playbook
    assert "A void is judged on the voided move's own clock and session" in playbook
    assert "the day is done from the moment its second trade opened" in playbook
    assert "**Writing the mirror again.**" in playbook
    assert "in a news blackout that lasts to the cut-off or the close" in readme
    assert "A line about a check of another day gives its times with their date." in readme
    assert "the day is done from the moment its second trade opened" in readme
    assert "after a news blackout once it ends" in skill
    assert "write the mirror again (PLAYBOOK section 11)" in skill
