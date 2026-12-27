"""Regression tests for the eighth adversarial review: the round-7 changes
checked for what they broke, and the corners the review found around them.

Each test names the finding it covers. Every one fails on the round-7 code.
"""
import json
from pathlib import Path

from futures_copilot import cli
from futures_copilot.cli import mirror_row

from .conftest import SHORT, Desk, check_cmd, et
from .test_round2 import export_file
from .test_round5 import broken_day, damage, restored
from .test_round7 import WIDE, at_second, records, two_positions

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT.parent / ".claude" / "skills" / "futures-copilot" / "SKILL.md"
BACK = '--backfill --at "2026-12-21 {}"'


def write(desk, rows):
    with open(desk.home / "journal.jsonl", "w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


def turned_and_back(tmp_path, name, *moves):
    """two_positions, with T1's stop widened to 7015.00 at 10:15 (a check
    run then sizes 1 MES, not 2) and then moved as given: (clock, second,
    price). Returns (desk, T1, check id, the text of each move)."""
    desk, t1, check = two_positions(tmp_path, name)
    said = [desk.at("10:15").run(f"stop --trade {t1} --price 7015.00 --reason test").text]
    for clock, second, price in moves:
        said.append(at_second(desk, clock, second).run(f"stop --trade {t1} --price {price} --reason move").text)
    return desk, t1, check["id"], said


# --- the set-aside and a damaged entry time (R8-JOURNAL-1) ------------------


def test_an_entry_dated_past_its_day_does_not_hold_back_the_set_aside(tmp_path):
    """R8-JOURNAL-1: an entry whose time was damaged to a later date, or to
    a time after it was written, kept the set-aside waiting for that time,
    until midnight, so the damaged journal could not be replaced."""
    damages = (("date", lambda at: at.replace("2026-12-21", "2026-12-27")),
               ("year", lambda at: at.replace("2026", "2099", 1)),
               ("evening", lambda at: "2026-12-21T23:30:20Z"))
    for name, change in damages:
        desk = Desk(tmp_path / name).prepare("40")
        check = desk.at("10:14").check().record["id"]
        at_second(desk, "10:30", 20).run(f"enter --check {check} --fill 7003.75")
        desk.at("10:40").run("exit --price 7008.50 --reason stop")
        copy = export_file(desk, tmp_path, f"{name}.jsonl")
        rows = records(desk)
        for row in rows:
            if row["type"] == "entry":
                row["at"] = change(row["at"])
        write(desk, rows)
        damage(desk)
        moved = desk.at("10:45").run("journal set-aside").record
        assert moved["type"] == "set_aside" and moved["day_trades"] == 1, name
        desk.run(f"journal import {copy}")
        assert "1 of 2 trades" in desk.at("10:46").run("status").text, name


# --- the approval lines (R8-APPROVALS-1 to 5, R8-DOCS-6, 7) ----------------


def test_a_check_that_approves_again_says_so_and_gives_its_stretches(tmp_path):
    """R8-APPROVALS-1, R8-DOCS-6: a check turned by a widened stop and
    approved again when it moved back was still called refused from the
    first turn, though enter logged fills on it in the gap."""
    desk, t1, check, said = turned_and_back(tmp_path, "back", ("10:16", 0, "7005.75"), ("10:20", 0, "7015.00"))
    assert f"Check {check} no longer approves its trade" in said[0]
    assert "A fill on it made at 10:15:00 ET or later is refused: run a new check." in said[0]
    assert (f"Check {check} approves its trade again from 10:16:00 ET. A fill on it made from 10:15:00 to "
            "10:15:59 ET is refused.") in said[1]
    assert ("A fill on it is refused, except one made from 10:14:00 to 10:14:59 ET, or from 10:16:00 to 10:19:59 "
            "ET, which is logged on its check with --backfill --at its time, with seconds. For a fill still to "
            "come, run a new check.") in said[2]
    desk.at("10:25")
    assert "does not hold" in desk.run(f"enter --check {check} --fill 7003.75 {BACK.format('10:15:30')}",
                                       code=2).text
    assert "does not hold" in desk.run(f"enter --check {check} --fill 7003.75 {BACK.format('10:20:00')}",
                                       code=2).text
    entered = desk.run(f"enter --check {check} --fill 7003.75 {BACK.format('10:17:00')}").record
    assert entered["approved"] is True and entered["flags"] == []


def test_a_check_that_came_in_late_is_logged_on_only_from_its_import(tmp_path):
    """R8-APPROVALS-2: a check that reached the mirror below its digest was
    named as logged on for any fill before the turn, though enter refuses
    every fill on it made before the import that brought it."""
    one = Desk(tmp_path / "one").prepare("50")
    rows = [json.loads(line) for line in one.at("08:30").run("journal export").text.splitlines() if line.strip()]
    check = one.at("10:14").check().record["id"]
    rows.append(mirror_row(records(one)[-1])[:-1] + [""])
    path = tmp_path / "rows.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    two = Desk(tmp_path / "two")
    two.at("11:45").run(f"journal import {path}")
    line = two.at("11:50").run("config set max_risk 40").text
    assert (f"Check {check} no longer approves its trade" in line and "A fill on it is refused, except one made "
            "from 11:45:00 to 11:49:59 ET, which is logged on its check with --backfill --at its time") in line
    assert "run a new check" not in line
    two.at("11:55")
    assert "no digest vouched for" in two.run(f"enter --check {check} --fill 7003.75 {BACK.format('11:40')}",
                                              code=2).text
    assert two.run(f"enter --check {check} --fill 7003.75 {BACK.format('11:46')}").record["approved"] is True


def test_a_locked_day_offers_no_new_check(tmp_path):
    """R8-APPROVALS-3, R8-DOCS-3: the exit that locked the day named the
    unused checks with 'run a new check', and enter's refusals on a locked
    day said the same, though a new check then is NO TRADE."""
    desk = Desk(tmp_path / "desk").prepare("50")
    unused = desk.at("10:14").check().record["id"]
    second = desk.at("10:15").check().record["id"]
    desk.at("10:16").run(f"enter --check {second} --fill 7003.75")
    desk.at("10:20").run("exit --price 7008.50 --reason stop")
    third = desk.at("10:25").check().record["id"]
    desk.at("10:26").run(f"enter --check {third} --fill 7003.75")
    locked = desk.at("10:30").run("exit --price 7008.50 --reason stop").text
    assert "DAY LOCKED" in locked and unused in locked
    assert "run a new check" not in locked.lower()
    assert "NO TRADE — DAY LOCKED" in desk.at("10:31").check().headline
    refused = desk.at("10:32").run(f"enter --check {unused} --fill 7003.75", code=2).text
    assert "Log the trade with --unapproved." in refused and "Run a new check" not in refused


def test_a_replay_line_gives_the_replay_route_and_the_time_it_turned(tmp_path):
    """R8-APPROVALS-4: in replay the line called every fill refused, and
    after another trade gave --backfill --at as the route, which the replay
    clock cannot use."""
    replay = '--replay --at "2026-12-14 {}"'
    desk = Desk(tmp_path / "desk").at("12:00")
    desk.run("config set max_risk 50")
    desk.run("config set one_position off")
    desk.run(f"zone add 7010 7013 --id R1 --label resistance {replay.format('08:00')}")
    desk.run(f"zone add 6976 6980 --id S1 --label support {replay.format('08:00')}")
    check = desk.run(f"{check_cmd(SHORT)} {replay.format('10:14')}").record["id"]
    line = desk.run(f"zone add 6990 6993 --id S2 --label support {replay.format('10:15')}").text
    assert ("A fill on it made at 10:15:00 ET or later is refused: run a new check. One made before then is logged "
            "on its check with --replay --at its time, with seconds.") in line
    assert "--backfill" not in line
    entered = desk.run(f"enter --check {check} --fill 7003.75 {replay.format('10:14:30')}").record
    assert entered["approved"] is True


def test_the_turned_line_counts_an_unconfirmed_restore(tmp_path):
    """R8-DOCS-7: on a day held by a restore inside the window, the line
    said a fill made before the turn is logged on its check, though one
    made after the restore waits for the day's confirmation."""
    two, check = restored(tmp_path)
    line = two.at("10:20").run(f"enter --unapproved {WIDE} --stop 7008.50").text
    assert f"Check(s) {check} no longer approve their trade" in line
    # R9-DOCS-4: the new check waits for the confirmation and, with
    # one_position on, for the open trade to close.
    opened = line.split()[3]
    assert (f"A fill on them made at 10:20:00 ET or later is refused: confirm today with the broker (journal "
            f"confirm), then run a new check once {opened} has closed. One made before then is logged on its check "
            "with --backfill --at its time, with seconds; one made from 10:15:00 ET, after the restore, only once "
            "today is confirmed with the broker (journal confirm).") in line


def test_a_turned_line_counts_a_restore_that_can_no_longer_be_confirmed(tmp_path):
    """R8-DOCS-7: the next day, when the restore can no longer be confirmed,
    the line gave the later trade's time as the cut-off, though a fill made
    after the restore is refused on its check."""
    two, check = restored(tmp_path)
    two.at("08:30", "2026-12-22")
    line = two.run("enter --unapproved --direction long --fill 6990 --contracts 1 --stop 6985 "
                   f"{BACK.format('10:22:00')}").text
    assert f"Check(s) {check} no longer approve their trade" in line
    # R10-DOCS-5: the line is read on another day, so its times carry their date.
    assert ("A fill on them made at Mon 2026-12-21 10:15:00 ET or later is refused. One made before then is logged on "
            'its check with --backfill --at "2026-12-21 HH:MM:SS" (its time, with seconds).') in line
    refused = two.run(f"enter --check {check} --fill 7003.75 {BACK.format('10:18:00')}", code=2).text
    assert "can no longer be confirmed" in refused


def test_a_turned_line_reruns_a_check_only_where_it_can_turn(tmp_path, monkeypatch):
    """R8-APPROVALS-5: the moment a check turned was found by running it
    again at every record after it, checks and notes included: with forty
    checks in a session one command took most of a second."""
    desk, t1, _ = two_positions(tmp_path, "many")
    for minute in range(15, 55):
        desk.at(f"10:{minute:02d}").check()
    runs = []
    real = cli.evaluate
    monkeypatch.setattr(cli, "evaluate", lambda *args, **kwargs: runs.append(1) or real(*args, **kwargs))
    desk.at("10:56").run(f"stop --trade {t1} --price 7015.00 --reason test")
    assert len(runs) < 400, len(runs)


# --- fills typed to the minute (R8-MINUTE-1 to 4, R8-DOCS-5) ----------------


def test_a_rule_switched_on_inside_a_typed_minute_asks_for_the_seconds(tmp_path):
    """R8-MINUTE-1: a fill typed to a minute in which the entry cut-off was
    switched on, or a release that starts the news blackout was marked, was
    logged clean at the minute's first second."""
    cut = Desk(tmp_path / "cut").prepare("50")
    check = at_second(cut, "11:04", 20).check().record["id"]
    at_second(cut, "11:05", 30).run("config set last_entry_minutes 25")
    cut.at("11:12")
    fill = f'enter --check {check} --fill 7003.75 --backfill --at "2026-12-21 11:05{{}}"'
    refused = cut.run(fill.format(""), code=2).text
    assert ("the change logged at 11:05:30 ET (setting last_entry_minutes = 25) puts it under entry_cutoff" in refused
            and "the rules recorded as broken depend on when it came" in refused)
    assert "entry_cutoff" in cut.run(fill.format(":45")).record["flags"]

    news = Desk(tmp_path / "news").prepare("50")
    news.at("08:10").run("config set news_blackout on")
    check = at_second(news, "10:21", 10).check().record["id"]
    at_second(news, "10:21", 30).run('event add 10:30 "Test release" --date 2026-12-21 --tier 1')
    news.at("10:50")
    fill = f'enter --check {check} --fill 7003.75 --backfill --at "2026-12-21 10:21{{}}"'
    refused = news.run(fill.format(""), code=2).text
    assert "the change logged at 10:21:30 ET (" in refused and "puts it under news_blackout" in refused
    assert news.run(fill.format(":15")).record["flags"] == []


def test_the_entry_cut_off_starts_on_the_whole_minute(tmp_path):
    """R8-MINUTE-1: the cut-off began a second after the whole minute, so a
    fill typed to its first minute was logged clean, whatever its second."""
    desk = Desk(tmp_path / "desk").prepare("50")
    desk.at("08:10").run("config set last_entry_minutes 20")
    check = at_second(desk, "11:09", 30).check().record["id"]
    desk.at("11:15")
    on_check = desk.run(f"enter --check {check} --fill 7003.75 {BACK.format('11:10')}").record
    assert "entry_cutoff" in on_check["flags"]
    other = Desk(tmp_path / "other").prepare("50")
    other.at("08:10").run("config set last_entry_minutes 20")
    unapproved = other.at("11:15").run(f"enter --unapproved {WIDE} --stop 7008.50 {BACK.format('11:10')}").record
    assert "entry_cutoff" in unapproved["flags"]


def test_a_fill_typed_to_the_minute_is_stale_by_the_end_of_it(tmp_path):
    """R8-MINUTE-1: a fill typed to the minute ten minutes after its check
    was judged at the minute's first second, so it was never stale."""
    desk = Desk(tmp_path / "desk").prepare("50")
    check = desk.at("10:20").check().record["id"]
    desk.at("10:35")
    assert "stale_check" in desk.run(f"enter --check {check} --fill 7003.75 {BACK.format('10:30')}").record[
        "fill_notes"]
    other = Desk(tmp_path / "other").prepare("50")
    check = other.at("10:20").check().record["id"]
    other.at("10:35")
    given = other.run(f"enter --check {check} --fill 7003.75 {BACK.format('10:30:00')}").record
    assert "stale_check" not in given["fill_notes"]


def test_a_minute_fill_is_judged_on_whether_its_check_approves_it_at_each_second(tmp_path):
    """R8-MINUTE-2, R8-DOCS-5: the minute scan compared only the fill's risk.
    A fill whose check did not approve it for most of the minute was logged
    approved, and the refusal promised over_risk_cap for fills it refuses."""
    def back_at_40(name):
        desk, _, check, _ = turned_and_back(tmp_path, name, ("10:16", 40, "7005.75"))
        return desk.at("10:25"), f'enter --check {check} --fill {{}} --backfill --at "2026-12-21 10:16{{}}"', check

    desk, fill, check = back_at_40("typed")
    refused = desk.run(fill.format("7003.75", ""), code=2).text
    assert f"stop to 7005.75) makes check {check} approve it again; before then the check does not approve it" in (
        refused)
    assert "a fill made before then is refused on its check and goes in with --unapproved" in refused
    assert "over_risk_cap" not in refused
    # Inside every risk measure all minute, and still refused for its first 40 seconds.
    assert "makes check" in desk.run(fill.format("7004.00", ""), code=2).text
    assert "does not hold" in desk.run(fill.format("7004.00", ":20"), code=2).text
    assert desk.run(fill.format("7004.00", ":50")).record["flags"] == []

    desk, _, check, _ = turned_and_back(tmp_path, "middle", ("10:16", 20, "7005.75"), ("10:16", 40, "7015.00"))
    desk.at("10:25")
    middle = f'enter --check {check} --fill 7003.75 --backfill --at "2026-12-21 10:16{{}}"'
    refused = desk.run(middle.format(""), code=2).text
    assert (f"check {check} does not approve it at the minute's first second; then the change logged at 10:16:20 ET"
            in refused and "Give the fill's time with seconds" in refused)
    assert desk.run(middle.format(":30")).record["approved"] is True


def test_the_minute_refusal_names_only_what_can_move_it(tmp_path):
    """R8-MINUTE-3: the refusal named every record of the turning second, a
    new check and a note included, and said 'the minute's first second' of
    a fill timed at its check."""
    desk, t1, check = two_positions(tmp_path, "names")
    at_second(desk, "10:16", 40).run(f"stop --trade {t1} --price 7011.25 --reason test")
    desk.check()
    desk.run('note "watching the open"')
    refused = desk.at("10:20").run(f"enter --check {check['id']} --fill 7003.50 {BACK.format('10:16')}",
                                   code=2).text
    assert f"the change logged at 10:16:40 ET ({t1} stop to 7011.25 WIDENED) puts its risk past" in refused
    assert "watching the open" not in refused and "TRADE VALID" not in refused

    timed = Desk(tmp_path / "timed").prepare("50")
    timed.at("08:05").run("config set one_position off")
    t1 = timed.at("10:00").run(f"enter --unapproved {WIDE} --stop 7005.75").record["trade_id"]
    check = at_second(timed, "10:14", 20).check().record["id"]
    at_second(timed, "10:14", 30).run(f"stop --trade {t1} --price 7011.25 --reason test")
    at_second(timed, "10:14", 45).run(f"stop --trade {t1} --price 7005.75 --reason back")
    refused = timed.at("10:20").run(f"enter --check {check} --fill 7003.50 {BACK.format('10:14')}", code=2).text
    assert f"its risk fits what check {check} allows at the check's own second (10:14:20)" in refused
    assert "the minute's first second" not in refused


def test_a_set_aside_on_a_minutes_first_second_leaves_that_minute_whole(tmp_path):
    """R8-MINUTE-4: a fill typed to the minute of a set-aside made at its
    first second was refused, though no second of that minute comes before
    the move."""
    desk = Desk(tmp_path / "desk").prepare("50")
    desk.at("08:05").run("config set one_position off")
    desk.at("10:05").run(f"enter --unapproved {WIDE} --stop 7005.75")
    check = desk.at("10:20").check().record["id"]
    copy = export_file(desk, tmp_path, "copy.jsonl")
    assert at_second(desk, "10:30", 0).run("journal set-aside --readable").record["day_trades"] == 1
    desk.run(f"journal import {copy}")
    desk.at("10:33").run("journal confirm --note 'broker shows the 10:05 short only'")
    entered = desk.at("10:35").run(f"enter --check {check} --fill 7003.75 {BACK.format('10:30')}").record
    assert entered["approved"] is True and entered["at"] == "2026-12-21T15:30:00Z"


# --- restores and locked days (R8-DOCS-1, 3, R8-JOURNAL-3) ------------------


def test_the_held_refusal_gives_the_engines_order(tmp_path):
    """R8-DOCS-1: enter's refusal for a fill held by an unconfirmed restore
    said to confirm today first, before logging what came before it."""
    two, check = restored(tmp_path)
    refused = two.at("10:16").run(f"enter --check {check} --fill 7003.75", code=2).text
    assert "confirm today first" not in refused
    before = refused.index("log each one made before the restore (--backfill --at the time it happened)")
    assert before < refused.index("then journal confirm") < refused.index("then log this fill on its check")


def test_a_restore_that_locked_the_day_sends_later_fills_to_unapproved(tmp_path):
    """R8-JOURNAL-3, R8-DOCS-3: on a day an import both held and locked,
    status still said to log a fill made after the restore on its check,
    and enter's refusal said to confirm first and then log it there."""
    one = Desk(tmp_path / "one").prepare()
    check = one.at("10:14").check().record["id"]
    mirror = export_file(one, tmp_path, "mirror.jsonl")
    rows = [json.loads(line) for line in mirror.read_text().splitlines() if line.strip()]
    extra = Desk(tmp_path / "extra")
    extra.at("09:01").run("note 'a row below the digest'")
    rows.append(mirror_row(records(extra)[-1])[:-1] + [""])
    path = tmp_path / "rows.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    two = Desk(tmp_path / "two")
    assert "DAY LOCKED" in two.at("10:15").run(f"journal import {path}").text
    status = two.at("10:16").run("status").text
    assert ("Then log each fill made after the restore on its check, or with --unapproved once made after the day "
            "locked") in status
    refused = two.at("10:17").run(f"enter --check {check} --fill 7003.75 {BACK.format('10:16')}", code=2).text
    assert f"Confirming today would not let check {check} approve it: the day locked after the check" in refused
    assert "confirm today first" not in refused and "Run a new check" not in refused
    assert refused.endswith("Log the trade with --unapproved.")


def test_the_lock_a_set_aside_gap_brings_clears_with_the_trades(tmp_path):
    """R8-JOURNAL-3: the locked-day route is for a lock that stands. The one
    the trades a set-aside file showed bring clears once they are logged, so
    the restore line and the brief keep a later fill on its check."""
    desk = broken_day(tmp_path)
    status = desk.at("10:31").run("status").text
    assert "DAY LOCKED: the journal set aside today" in status
    assert "Then log each fill made after the restore on its check, before any new check" in status
    brief = desk.at("10:32").check().brief
    assert "then each fill made after it on its check, before any new check" in brief
    assert "once made after the day locked" not in status + brief


# --- entries written in one second (R8-JOURNAL-2, 4) ------------------------


def chain_moved_to_c2(tmp_path, name):
    """X on C1 (over_risk_cap), voided after the close, logged again as B on
    C2 and voided again, all by 11:46. Returns (desk, c1, B's trade id)."""
    desk = Desk(tmp_path / name).prepare("50")
    desk.at("08:05").run("config set one_position off")
    c1 = desk.at("10:14").check().record["id"]
    c2 = desk.at("10:40").check(entry="7003.50", trigger_low="7003.75", trigger_close="7004.00",
                                trigger_open="7007.25").record["id"]
    x = desk.at("10:41").run(f"enter --check {c1} --fill 7003.25").record
    desk.at("10:50").run(f"exit --trade {x['trade_id']} --price 7008.50 --reason stop")
    desk.at("11:45").run(f'void {x["id"]} --reason "logged on the wrong check"')
    desk.at("11:46")
    b = desk.run(f"enter --check {c2} --fill 7003.50 --relogs {x['trade_id']} {BACK.format('10:41:30')}").record
    desk.run(f"exit --trade {b['trade_id']} --price 7008.50 --reason stop {BACK.format('10:50')}")
    desk.run(f'void {b["id"]} --reason "it was C1 after all"')
    return desk, c1, b["trade_id"]


def test_an_entry_read_before_one_written_earlier_in_its_second_is_refused(tmp_path):
    """R8-JOURNAL-2: typed in the second of the relog that moved a chain to
    C2, an entry moving it back to C1 was read before that relog, so the
    chain stayed on C2 and C1 lost its trade."""
    desk, c1, b = chain_moved_to_c2(tmp_path, "same")
    a_fill = f"enter --check {c1} --fill 7003.75 --relogs {b} {BACK.format('10:41:00')}"
    refused = desk.run(a_fill, code=2).text
    assert "would be read before one written earlier" in refused and "Wait a second and log it again" in refused
    assert not [r for r in records(desk) if r["type"] == "entry" and r.get("relogs") == b]
    desk.now = desk.now.replace(second=1)
    # A second later it is read last: the chain is back on C1 and keeps X's violation.
    assert "Carried over from the voided trade it logs again: over_risk_cap" in desk.run(a_fill).text


def test_an_entry_read_before_one_from_a_clock_ahead_says_when_to_try_again(tmp_path):
    """R8-JOURNAL-4: the refusal said the other entry was logged in this
    same second and to wait a second, though it was written by a clock an
    hour ahead: waiting a second failed until the clock passed it."""
    desk = Desk(tmp_path / "desk").prepare("50")
    desk.at("08:05").run("config set one_position off")
    c1 = desk.at("10:14").check().record["id"]
    c2 = desk.at("10:40").check(entry="7003.50", trigger_low="7003.75", trigger_close="7004.00",
                                trigger_open="7007.25").record["id"]
    x = desk.at("10:41").run(f"enter --check {c1} --fill 7003.25").record
    desk.at("10:50").run(f"exit --trade {x['trade_id']} --price 7008.50 --reason stop")
    desk.at("11:45").run(f'void {x["id"]} --reason "logged on the wrong check"')
    b = desk.at("11:47").run(f"enter --check {c2} --fill 7003.50 --relogs {x['trade_id']} "
                             f"{BACK.format('10:41')}").record
    desk.run(f"exit --trade {b['trade_id']} --price 7008.50 --reason stop {BACK.format('10:50')}")
    a_fill = f"enter --check {c1} --fill 7003.75 {BACK.format('10:15')}"
    refused = desk.at("11:46").run(a_fill, code=2).text
    assert "written at 11:47:00 ET, by a clock ahead of this one" in refused
    assert "Try again after 11:47:00 ET" in refused and "same second" not in refused
    desk.now = et("2026-12-21 11:47").replace(second=1)
    assert desk.run(a_fill).record["approved"] is True


# --- the contract month offered back (R8-DOCS-4) ----------------------------


def test_the_month_is_offered_back_only_while_a_zone_on_it_stands(tmp_path):
    """R8-DOCS-4: once every zone on the old month was removed inside the
    window, the message still said setting the month back makes them usable
    again; a zone removed during the window stays out until the next open."""
    day = "2027-03-15"
    desk = Desk(tmp_path / "desk")
    desk.at("08:00", day)
    for command in ("config set max_risk 50", "config set contract MESH7",
                    "zone add 7010 7013 --id R1 --label resistance", "zone add 6976 6980 --id S1 --label support"):
        desk.run(command)
    assert "makes them usable again" in desk.at("10:05", day).run("config set contract MESM7").text
    desk.at("10:06", day).run('zone remove --id R1 --reason "old month"')
    one = desk.at("10:07", day).run("config set contract MESM7").text
    # R9-DOCS-5: a zone removed in the window does not come back at the open.
    assert ("makes S1 usable again; R1 was removed and is not usable again (it counts as a level in the path for "
            "the rest of today's session)") in one
    assert "before the next open, remove S1 and mark the levels again" in one
    desk.at("10:08", day).run('zone remove --id S1 --reason "old month"')
    both = desk.at("10:09", day).run("config set contract MESM7").text
    assert "Setting the month back" not in both and "for the rest of this session" in both


# --- documents (R8-DOCS-1, 3, 5, 6, MINUTE-1, 4) ----------------------------


def test_the_documents_say_what_the_engine_now_does():
    """The playbook, README and skill file describe the approval stretches,
    the minute refusal, the whole-minute cut-off and the locked-day route."""
    playbook = (ROOT / "PLAYBOOK.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    skill = SKILL.read_text(encoding="utf-8")
    assert "A check can approve again when a widened stop is moved back" in playbook
    assert "or refused on its check and logged as unapproved" in playbook
    assert "from N minutes before 11:30 on the minute" in playbook
    assert "a fill made after the day locked goes in as unapproved" in playbook
    assert "one typed to a minute that begins at the set-aside is logged as typed" in playbook
    assert "then `journal confirm`, then this fill" in playbook
    assert "A check can approve again" in readme and "or as unapproved once made after the day locked" in readme
    assert "each stretch in which a fill on it is still logged on it" in skill
    assert "A fill made after the day locked goes in with `--unapproved`" in skill
