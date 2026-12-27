"""Regression tests for the eleventh adversarial review: the round-10 changes
checked for what they broke, and the corners the review found around them.

Each test names the finding it covers. Every one fails on the round-10 code.
"""
import json
from pathlib import Path

from .conftest import Desk
from .test_round2 import export_file
from .test_round5 import UNAPPROVED, damage
from .test_round7 import at_second, two_positions
from .test_round8 import BACK, SKILL
from .test_round10 import PUT_BACK, about

ROOT = Path(__file__).resolve().parents[1]
SECOND = dict(entry="7003.50", trigger_low="7003.75", trigger_close="7004.00", trigger_open="7007.25")


# --- a void after a trade change (R11-APPROVALS-1, R11-DOCS-1) --------------


def test_a_void_after_a_trade_change_ends_the_approval_there(tmp_path):
    """R11-DOCS-1: a void that cleared the only refused stretch of a check
    said it approved its trade again, though a trade had closed after the
    check and a fill on it from then on was refused."""
    desk, t1, check = two_positions(tmp_path, "desk")
    move = desk.at("10:15").run(f"stop --trade {t1} --price 7015.00 --reason widen").record
    desk.at("10:20").run(f"exit --trade {t1} --price 7001.00 --reason manual")
    said = about(desk.at("10:25").run(f'void {move["id"]} --reason "never placed"').text, check["id"])
    assert said == [f"Check {check['id']} approves its trade again for a fill made before 10:20:00 ET, when {t1} "
                    f"opened or closed: with {move['id']} void, the stop move that turned it no longer counts. A fill "
                    "on it made at 10:20:00 ET or later is refused: run a new check."]
    fill = f"enter --check {check['id']} --fill 7003.75"
    assert "no longer describes the day" in desk.at("10:26").run(fill, code=2).text
    assert "no longer describes the day" in desk.run(f"{fill} {BACK.format('10:20:00')}", code=2).text
    assert desk.run(f"{fill} {BACK.format('10:19:59')}").record["approved"]


def test_a_void_on_a_held_day_after_a_trade_change_ends_the_approval_there(tmp_path):
    """R11-APPROVALS-1: the same line on a day an unconfirmed restore holds
    gave the stretch held for the confirmation no end."""
    one, t1, check = two_positions(tmp_path, "one")
    move = one.at("10:15").run(f"stop --trade {t1} --price 7015.00 --reason widen").record
    mirror = export_file(one.at("10:16"), tmp_path, "mirror.jsonl")
    two = Desk(tmp_path / "two")
    two.at("10:17").run(f"journal import {mirror}")
    two.at("10:20").run(f"exit --trade {t1} --price 7001.00 --reason manual")
    said = about(two.at("10:25").run(f'void {move["id"]} --reason "never placed"').text, check["id"])
    assert len(said) == 1
    assert "approves its trade again for a fill made before 10:20:00 ET, when" in said[0]
    assert "A fill on it made from 10:17:00 to 10:19:59 ET, after the restore, is logged on it only once" in said[0]
    assert said[0].endswith("A fill on it made at 10:20:00 ET or later is refused: confirm today with the broker "
                            "(journal confirm), then run a new check.")


# --- the blackout and the new-check route (R11-DOCS-2, R11-DOCS-3) ----------


def test_a_blackout_to_the_close_still_moves_the_worst_fill(tmp_path):
    """R11-DOCS-2: inside a news blackout that lasts to the close, a cap
    lowered after a check named no new worst fill, so a fill at the old limit
    was recorded over_risk_cap."""
    desk = Desk(tmp_path / "desk").prepare("50")
    desk.at("08:05").run("config set news_blackout on")
    desk.at("08:06").run('event add 11:20 "Fed speaker" --tier 1')
    check = desk.at("11:05").check().record["id"]
    said = about(desk.at("11:12").run("config set max_risk 48").text, check)
    assert said == [f"Check {check} still approves 2 MES, but its worst acceptable fill is now 7003.75 (was "
                    "7003.50): move the entry order's limit to 7003.75. A fill past it is recorded over_risk_cap."]


def test_the_route_names_the_open_position_and_the_blackout_apart(tmp_path):
    """R11-DOCS-3: with a position open inside a shorter blackout, the route
    read 'from 10:45 ET, when the blackout ends once T-x has closed'."""
    desk = Desk(tmp_path / "desk").prepare("50")
    desk.at("08:05").run("config set news_blackout on")
    desk.at("08:06").run('event add 10:30 "JOLTS" --tier 1')
    first = desk.at("10:05").check().record["id"]
    second = desk.at("10:06").check().record["id"]
    t1 = desk.at("10:15").run(f"enter --check {first} --fill 7003.75").record["trade_id"]
    refused = desk.at("10:25").run(f"enter --check {second} --fill 7003.75", code=2).text
    assert (f"Run a new check once {t1} has closed and the blackout has ended, at 10:45 ET, or log the trade with "
            "--unapproved.") in refused


# --- a gap day whose missing trades may give room back (R11-MINUTE-1) -------


def test_a_gap_day_does_not_call_a_refusal_final_that_a_missing_win_lifts(tmp_path):
    """R11-MINUTE-1: on a gap day, a check sized smaller by what was left of
    the daily limit was refused 'even then', and the trader told to log the
    fill unapproved, though the missing trade was a win that gave the room
    back: following the route, the fill was approved on its check."""
    desk = Desk(tmp_path / "desk").prepare("50")
    desk.at("08:05").run("config set one_position off")
    t1 = desk.at("10:00", "2026-12-18").run(
        "enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7005.75").record["trade_id"]
    check = desk.at("10:20").check().record
    assert check["sizing"]["contracts"] == 2
    copy = export_file(desk.at("10:21"), tmp_path, "copy.jsonl")
    win = f"enter --unapproved --fill 7003.75 {UNAPPROVED} {BACK.format('09:45:00')}"
    x = desk.at("10:27").run(win).record["trade_id"]
    desk.run(f"exit --trade {x} --price 7000.00 --reason target {BACK.format('09:50:00')}")
    damage(desk)
    at_second(desk, "10:30", 20).run("journal set-aside")
    desk.at("10:31").run(f"journal import {copy}")
    desk.at("10:33").run(f"stop --trade {t1} --price 7015.00 --reason widen")
    fill = f"enter --check {check['id']} --fill 7003.75 {BACK.format('10:35:10')}"
    refused = desk.at("10:37").run(fill, code=2).text
    assert "even then" not in refused.lower()
    assert "or what they leave of the daily limit sizes it otherwise, or they lock the day" in refused
    x = desk.at("10:38").run(win).record["trade_id"]
    desk.run(f"exit --trade {x} --price 7000.00 --reason target {BACK.format('09:50:00')}")
    desk.at("10:39").run("journal confirm --note 'broker shows X, T1 and the short on C'")
    assert desk.at("10:40").run(fill).record["approved"]


# --- the seconds hint (R11-MINUTE-2) ----------------------------------------


def test_the_seconds_hint_names_a_later_stretch_that_approves_again(tmp_path):
    """R11-MINUTE-2: the hint ended at the first refused second, leaving out
    a later stretch of the same minute in which the check approved again."""
    hint = "If the fill came before 10:16:20 ET, when {} stop to 7015.00 WIDENED was logged, or from 10:16:30 to "
    desk, t1, check = two_positions(tmp_path, "desk")
    at_second(desk, "10:16", 20).run(f"stop --trade {t1} --price 7015.00 --reason widen")
    at_second(desk, "10:16", 30).run(f"stop --trade {t1} --price 7005.75 --reason back")
    at_second(desk, "10:16", 40).run(f"exit --trade {t1} --price 7000 --reason target")
    fill = f"enter --check {check['id']} --fill 7003.75 " + BACK
    refused = desk.at("10:20").run(fill.format("10:16"), code=2).text
    assert hint.format(t1) + '10:16:39 ET, give its time with seconds ("YYYY-MM-DD HH:MM:SS").' in refused
    assert desk.run(fill.format("10:16:35")).record["approved"]
    one, t1, check = two_positions(tmp_path, "one")
    at_second(one, "10:16", 20).run(f"stop --trade {t1} --price 7015.00 --reason widen")
    at_second(one, "10:16", 30).run(f"stop --trade {t1} --price 7005.75 --reason back")
    mirror = export_file(at_second(one, "10:16", 35), tmp_path, "mirror.jsonl")
    two = Desk(tmp_path / "two")
    at_second(two, "10:16", 40).run(f"journal import {mirror}")
    held = two.at("10:20").run(f"enter --check {check['id']} --fill 7003.75 {BACK.format('10:16')}", code=2).text
    assert hint.format(t1) + "10:16:39 ET, give its time with seconds" in held


# --- the set-aside count (R11-JOURNAL-1, 2) ---------------------------------


def counted(tmp_path, name, change, closed=True):
    """X (on its check, 10:05, stopped at 10:10 when `closed`) is in the
    10:12 mirror. Each of the journal's lines goes through change(type,
    line), the journal is damaged and set aside at 10:30:20, and the mirror
    restored at 10:31. Returns (desk, the set-aside record)."""
    desk = Desk(tmp_path / name).prepare("50")
    check = desk.at("10:01").check().record["id"]
    desk.at("10:05").run(f"enter --check {check} --fill 7003.75")
    if closed:
        desk.at("10:10").run("exit --price 7008.50 --reason stop")
    mirror = export_file(desk.at("10:12"), tmp_path, f"{name}-mirror.jsonl")
    path = desk.home / "journal.jsonl"
    path.write_text("\n".join(change(json.loads(line)["type"], line) for line in path.read_text().splitlines()) + "\n")
    damage(desk)
    moved = at_second(desk, "10:30", 20).run("journal set-aside").record
    desk.at("10:31").run(f"journal import {mirror}")
    return desk, moved


def one_off(line):
    """The line with the last character of its trade id changed."""
    head, tail = line.split('"trade_id":"', 1)
    return head + '"trade_id":"' + tail[:7] + ("0" if tail[7] != "0" else "1") + tail[8:]


def lose_quote(line):
    """The line without the quote that closes its trade id."""
    at = line.index('"trade_id":"') + len('"trade_id":"T-123456')
    return line[:at] + line[at + 1:]


def test_one_damaged_character_of_a_trade_id_does_not_count_a_trade_twice(tmp_path):
    """R11-JOURNAL-1: a trade id or its key damaged by one character on the
    entry or the exit made the set-aside count the exit as a second trade:
    a one-trade day locked as done, and the confirmation was refused."""
    cases = (("entry_id", "entry", one_off), ("exit_id", "exit", one_off),
             ("entry_key", "entry", lambda line: line.replace('"trade_id":', '"trade_ie":', 1)),
             ("exit_key", "exit", lambda line: line.replace('"trade_id":', '"trade_ie":', 1)),
             ("quote", "entry", lose_quote))
    for name, kind, change in cases:
        desk, moved = counted(tmp_path, name, lambda which, line: change(line) if which == kind else line)
        assert moved["day_trades"] == 1, name
        confirmed = at_second(desk, "10:32", 30).run("journal confirm --note 'broker shows one MES short, stopped'")
        assert "Confirmed at" in confirmed.text, name


def test_an_exit_known_alone_after_a_second_move_counts_once(tmp_path):
    """R11-JOURNAL-1: after a second set-aside, an exit whose entry line no
    longer read counted its trade again, on top of the first move's count."""
    desk = Desk(tmp_path / "desk").prepare("50")
    check = desk.at("10:01").check().record["id"]
    desk.at("10:05").run(f"enter --check {check} --fill 7003.75")
    mirror = export_file(desk.at("10:12"), tmp_path, "mirror.jsonl")
    damage(desk)
    assert at_second(desk, "10:30", 20).run("journal set-aside").record["day_trades"] == 1
    desk.at("10:31").run(f"journal import {mirror}")
    desk.at("10:32").run("journal confirm --note 'broker shows one MES short, open'")
    desk.at("10:40").run("exit --price 7008.50 --reason stop")
    later = export_file(desk.at("10:45"), tmp_path, "later.jsonl")
    path = desk.home / "journal.jsonl"
    rows = [line[:5] if json.loads(line)["type"] == "entry" else line for line in path.read_text().splitlines()]
    path.write_text("\n".join(rows) + "\n")
    assert at_second(desk, "10:50", 20).run("journal set-aside").record["day_trades"] == 1
    desk.at("10:51").run(f"journal import {later}")
    confirmed = at_second(desk, "10:52", 30).run("journal confirm --note 'broker shows one MES short, stopped'")
    assert "Confirmed at" in confirmed.text


def test_one_damaged_character_of_an_open_trades_first_field_still_counts(tmp_path):
    """R11-JOURNAL-2: one character lost from an open trade's '"approved":'
    dropped it from the count: the restore was confirmed without it, and the
    next check approved a trade while a position was open."""
    cases = (("opening_quote", lambda line: "{" + line[2:]),
             ("closing_quote", lambda line: line.replace('"approved":', '"approved:', 1)),
             ("colon", lambda line: line.replace('"approved":', '"approved"', 1)))
    for name, cut in cases:
        desk = Desk(tmp_path / name).prepare("50")
        early = export_file(desk.at("09:00"), tmp_path, f"{name}-early.jsonl")
        check = desk.at("10:01").check().record["id"]
        desk.at("10:05").run(f"enter --check {check} --fill 7003.75")
        path = desk.home / "journal.jsonl"
        rows = [cut(line) if json.loads(line)["type"] == "entry" else line for line in path.read_text().splitlines()]
        path.write_text("\n".join(rows) + "\n")
        assert at_second(desk, "10:30", 20).run("journal set-aside").record["day_trades"] == 1, name
        desk.at("10:31").run(f"journal import {early}")
        refused = desk.at("10:32").run("journal confirm --note 'broker checked'", code=2).text
        assert "accounts for 0 of them" in refused, name


# --- a trade put back by hand in another journal (R11-JOURNAL-3, 4, 5) ------


def test_a_file_that_put_back_a_trade_this_journal_holds_is_not_offered(tmp_path):
    """R11-JOURNAL-3: the rows kept by the refusal's route, then the file set
    aside, which held the trade put back by hand: the confirm refusal offered
    to import it, and the import counted the trade twice."""
    desk = Desk(tmp_path / "desk").prepare("50")
    early = export_file(desk.at("09:00"), tmp_path, "early.jsonl")
    first = desk.at("10:01").check().record["id"]
    desk.at("10:05").run(f"enter --check {first} --fill 7003.75")
    desk.at("10:10").run("exit --price 7008.50 --reason stop")
    mirror = export_file(desk.at("10:12"), tmp_path, "mirror.jsonl")
    damage(desk)
    desk.at("10:30").run("journal set-aside")
    desk.at("10:31").run(f"journal import {early}")
    desk.at("10:32").run(PUT_BACK.format("7003.75", "10:05:00"))
    desk.run(f"exit --price 7008.50 --reason stop {BACK.format('10:10:00')}")
    desk.at("10:33").run("journal confirm --note 'broker shows one MES short, stopped'")
    third = desk.at("10:35").check().record["id"]
    desk.at("10:36").run(f"enter --check {third} --fill 7003.75")
    desk.at("10:40").run("exit --price 7000.00 --reason manual")
    desk.at("10:45").run(f"journal import {mirror}", code=2)
    desk.at("10:46").run("journal set-aside --readable")
    desk.at("10:47").run(f"journal import {mirror}")
    refused = desk.at("10:48").run("journal confirm --note 'broker shows X and Z'", code=2).text
    assert "Importing that file may log a trade twice" in refused
    assert "or import that file with journal import" not in refused
    moved = sorted(desk.home.glob("journal.set-aside-*.jsonl"))[-1]
    assert "was put back after the restore at" in desk.at("10:49").run(f"journal import {moved}", code=2).text
    assert "Day: 1 of 2 trades" in desk.at("10:50").run("status").text


def test_a_trade_logged_by_hand_before_the_first_restore_is_not_imported_twice(tmp_path):
    """R11-JOURNAL-5: a trade logged by hand on an empty journal, before the
    first restore, was not seen as put back: the newer copy logged it again,
    and the day locked on two losses with one trade."""
    one = Desk(tmp_path / "one").prepare("50")
    first = one.at("10:01").check().record["id"]
    old = export_file(one.at("10:02"), tmp_path, "old.jsonl")
    one.at("10:05").run(f"enter --check {first} --fill 7003.75")
    one.at("10:10").run("exit --price 7008.50 --reason stop")
    full = export_file(one.at("10:12"), tmp_path, "full.jsonl")
    two = Desk(tmp_path / "two")
    two.at("10:30").run(PUT_BACK.format("7003.75", "10:05:00"))
    two.run(f"exit --price 7008.50 --reason stop {BACK.format('10:10:00')}")
    two.at("10:31").run(f"journal import {old}")
    two.at("10:32").run("journal confirm --note 'broker shows one MES short, stopped'")
    refused = two.at("10:36").run(f"journal import {full}", code=2).text
    assert "was logged by hand before that restore, whose copy lacked it: they may be one trade logged twice" in refused
    assert "Day: 1 of 2 trades" in two.at("10:37").run("status").text
    # Two trades logged by hand in one journal and restored in two reads are not a pair.
    three = Desk(tmp_path / "three").prepare("50")
    three.at("10:06").run(PUT_BACK.format("7003.75", "10:05:05"))
    three.run(f"exit --price 7003.75 --reason manual {BACK.format('10:05:20')}")
    partial = export_file(three.at("10:06"), tmp_path, "partial.jsonl")
    three.at("10:07").run(PUT_BACK.format("7003.75", "10:05:50"))
    whole = export_file(three.at("10:12"), tmp_path, "whole.jsonl")
    four = Desk(tmp_path / "four")
    four.at("10:20").run(f"journal import {partial}")
    assert "record(s) added" in four.at("10:21").run(f"journal import {whole}").text
    assert "Day: 2 of 2 trades" in four.at("10:22").run("status").text


def test_two_trades_on_a_check_this_journal_lacks_keep_the_rows(tmp_path):
    """R11-JOURNAL-4: for two trades the refusal said to log the rows' trade
    by hand, which put a trade its check approved in as unapproved, when the
    rows held that check and this journal did not."""
    one = Desk(tmp_path / "one").prepare("50")
    early = export_file(one.at("09:00"), tmp_path, "early.jsonl")
    first = one.at("10:01").check().record["id"]
    one.at("10:05").run(f"enter --check {first} --fill 7003.75")
    one.at("10:10").run("exit --price 7008.50 --reason stop")
    fuller = export_file(one.at("10:12"), tmp_path, "fuller.jsonl")
    second = one.at("10:14").check(**SECOND).record["id"]
    one.at("10:15").run(f"enter --check {second} --fill 7003.50")
    one.at("10:20").run("exit --price 7000.00 --reason manual")
    two = Desk(tmp_path / "two")
    two.at("10:30").run(f"journal import {early}")
    y = "enter --unapproved --direction short --contracts 1 --stop 7008.25 --fill 7003.50 " + BACK.format("10:15:00")
    held = two.at("10:31").run(y).record["trade_id"]
    two.run(f"exit --price 7000.00 --reason manual {BACK.format('10:20:00')}")
    refused = two.at("10:33").run(f"journal import {fuller}", code=2).text
    assert ("Two trades: keep these rows, since this journal lacks the check theirs went in on: journal set-aside "
            "--readable, import them alone, then log again what this journal holds that they lack, "
            f"{held} included") in refused
    two.at("10:34").run("journal set-aside --readable")
    two.at("10:35").run(f"journal import {fuller}")
    two.at("10:36").run(y)
    two.run(f"exit --price 7000.00 --reason manual {BACK.format('10:20:00')}")
    two.at("10:37").run("journal confirm --note 'broker shows X and Y'")
    assert "SHORT 2 MES from 7003.75: LOSS -1.00R, -$47.50 | approved" in two.at("11:45").run("debrief").text


# --- the documents --------------------------------------------------------


def test_the_documents_say_what_round_11_changed():
    playbook = (ROOT / "PLAYBOOK.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    skill = SKILL.read_text(encoding="utf-8")
    for text in (playbook, readme):
        assert "and up to when if a trade has opened or closed since the check" in text
        assert "A news blackout does not stop the limit moving" in text
        assert "has ended as well" in text
    assert "it names each stretch before that in which the check approves it" in playbook
    assert "a lock that stands for the session whatever they made" in playbook
    assert "whichever side holds the one put back" in playbook
    assert "An entry logged by hand before a restore whose copy lacked it was put back for that restore too" in playbook
    assert "An exit of the day whose trade no entry line names counts that trade" in playbook
    assert "keep the newer copy when the refusal says this journal lacks the check the other went in on" in skill
