"""Regression tests for the check of the round-11 fixes: what those fixes
broke, found by a tight verification of them before they were committed.

Each test names the finding it covers. Every one fails on the round-11
fixes as they stood before this check.
"""
import json
from pathlib import Path

from .conftest import Desk
from .test_round2 import export_file
from .test_round5 import damage
from .test_round7 import at_second, two_positions
from .test_round8 import BACK
from .test_round11 import counted

ROOT = Path(__file__).resolve().parents[1]


def check_id(result):
    return next(record["id"] for record in result.written if record["type"] == "check")


def from_friday(tmp_path, name):
    """A desk set up on Friday 2026-12-18 before the open: the cap and the
    two zones, as Desk.prepare sets them on Monday."""
    desk = Desk(tmp_path / name)
    desk.at("08:00", "2026-12-18")
    for command in ("config set max_risk 50", "zone add 7010 7013 --id R1 --label resistance",
                    "zone add 6976 6980 --id S1 --label support"):
        desk.run(command)
    return desk


# --- the seconds hint (R12-MINUTE-2) ----------------------------------------


def test_the_seconds_hint_names_the_change_that_ends_a_stretch_begun_mid_minute(tmp_path):
    """R12-MINUTE-2: when the first stretch in which the check approves the
    fill began inside the typed minute, the hint gave the stretch but not
    the change that ended it, though that was not the change the refusal
    named."""
    desk, t1, check = two_positions(tmp_path, "desk")
    at_second(desk, "10:15", 50).run(f"stop --trade {t1} --price 7015.00 --reason widen")
    at_second(desk, "10:16", 10).run(f"stop --trade {t1} --price 7005.75 --reason back")
    at_second(desk, "10:16", 20).run(f"stop --trade {t1} --price 7015.00 --reason widen")
    at_second(desk, "10:16", 40).run(f"exit --trade {t1} --price 7000 --reason target")
    fill = f"enter --check {check['id']} --fill 7003.75 " + BACK
    refused = desk.at("10:20").run(fill.format("10:16"), code=2).text
    assert (f"If the fill came from 10:16:10 to 10:16:19 ET, before {t1} stop to 7015.00 WIDENED was logged at "
            '10:16:20 ET, give its time with seconds ("YYYY-MM-DD HH:MM:SS").') in refused
    assert desk.run(fill.format("10:16:15")).record["approved"]


# --- the set-aside count (R12-JOURNAL-1, 2, 3) -------------------------------


def broken(line, before, char="\n"):
    """The line with `char` typed in just before the first `before`."""
    at = line.index(before)
    return line[:at] + char + line[at:]


def test_a_line_break_inside_an_entry_line_does_not_count_its_trade_twice(tmp_path):
    """R12-JOURNAL-1: a line break typed into an entry line, or a stray
    carriage return, split it in two and each half counted as an entry: a
    one-trade day locked as done, and the confirmation was refused."""
    cases = (("after_hour", lambda line: broken(line, ':05:00Z"')),
             ("mid_line", lambda line: broken(line, '"fill_notes"')),
             ("comma", lambda line: line.replace(',"planned"', '\n"planned"', 1)),
             ("carriage", lambda line: broken(line, '"fill_notes"', "\r")))
    for name, change in cases:
        desk, moved = counted(tmp_path, name, lambda which, line: change(line) if which == "entry" else line)
        assert moved["day_trades"] == 1, name
        confirmed = at_second(desk, "10:32", 30).run("journal confirm --note 'broker shows one MES short, stopped'")
        assert "Confirmed at" in confirmed.text, name


def two_trades(tmp_path, name):
    """X (10:05, stopped at 10:10) and Y (10:15, stopped at 10:20) on their
    checks; the 10:12 mirror holds X only. Returns (desk, X, Y, mirror)."""
    desk = Desk(tmp_path / name).prepare("50")
    first = check_id(desk.at("10:01").check())
    x = desk.at("10:05").run(f"enter --check {first} --fill 7003.75").record["trade_id"]
    desk.at("10:10").run("exit --price 7008.50 --reason stop")
    mirror = export_file(desk.at("10:12"), tmp_path, f"{name}-mirror.jsonl")
    second = check_id(desk.at("10:14").check())
    y = desk.at("10:15").run(f"enter --check {second} --fill 7003.75").record["trade_id"]
    desk.at("10:20").run("exit --price 7008.50 --reason stop")
    return desk, x, y, mirror


def test_a_journal_wrapped_at_80_columns_counts_each_trade_once(tmp_path):
    """R12-JOURNAL-1: a journal hard-wrapped at 80 columns counted each of
    its two trades twice."""
    desk, _, _, _ = two_trades(tmp_path, "desk")
    path = desk.home / "journal.jsonl"
    lines = path.read_text().splitlines()
    path.write_text("".join(line[at:at + 80] + "\n" for line in lines for at in range(0, len(line), 80)))
    assert at_second(desk, "10:30", 20).run("journal set-aside").record["day_trades"] == 2


def near(trade):
    """A trade id one character off `trade`."""
    return trade[:-1] + ("0" if trade[-1] != "0" else "1")


def rewritten(desk, change):
    path = desk.home / "journal.jsonl"
    path.write_text("\n".join(change(line) for line in path.read_text().splitlines()) + "\n")


def lose_entry(desk, trade):
    """Cut the entry line of `trade` to its first five characters."""
    rewritten(desk, lambda line: line[:5] if json.loads(line)["type"] == "entry" and trade in line else line)


def test_an_exit_is_not_paired_with_the_entry_line_of_another_trade(tmp_path):
    """R12-JOURNAL-2: an exit whose entry line was past reading was paired
    with the entry line of another trade whose id was a character off, a
    trade closed by its own exit, so the count lost a trade: a restore
    missing it was confirmed and a third trade approved."""
    desk, x, y, mirror = two_trades(tmp_path, "same")
    rewritten(desk, lambda line: line.replace(y, near(x)))
    lose_entry(desk, near(x))
    assert at_second(desk, "10:30", 20).run("journal set-aside").record["day_trades"] == 2
    desk.at("10:31").run(f"journal import {mirror}")
    refused = at_second(desk, "10:32", 30).run("journal confirm --note 'broker checked'", code=2).text
    assert "accounts for 1 of them" in refused
    # The other trade closed on an earlier day.
    desk = from_friday(tmp_path, "friday")
    friday = check_id(desk.at("10:05", "2026-12-18").check())
    p = desk.run(f"enter --check {friday} --fill 7003.75").record["trade_id"]
    desk.at("10:10", "2026-12-18").run("exit --price 7008.50 --reason stop")
    early = export_file(desk.at("09:00"), tmp_path, "friday-early.jsonl")
    monday = check_id(desk.at("10:01").check())
    x = desk.at("10:05").run(f"enter --check {monday} --fill 7003.75").record["trade_id"]
    desk.at("10:10").run("exit --price 7008.50 --reason stop")
    rewritten(desk, lambda line: line.replace(x, near(p)))
    lose_entry(desk, near(p))
    assert at_second(desk, "10:30", 20).run("journal set-aside").record["day_trades"] == 1
    desk.at("10:31").run(f"journal import {early}")
    assert "accounts for 0 of them" in at_second(desk, "10:32", 30).run(
        "journal confirm --note 'broker checked'", code=2).text


def test_an_exit_is_not_paired_with_a_void_entry_line(tmp_path):
    """R12-JOURNAL-2: nor with the entry line of a void entry, which no exit
    names."""
    desk = from_friday(tmp_path, "desk")
    friday = check_id(desk.at("10:05", "2026-12-18").check())
    entered = desk.run(f"enter --check {friday} --fill 7003.75").record
    desk.at("11:45", "2026-12-18").run(f"void {entered['id']} --reason 'logged on the wrong account'")
    monday = check_id(desk.at("10:01").check())
    x = desk.at("10:05").run(f"enter --check {monday} --fill 7003.75").record["trade_id"]
    desk.at("10:10").run("exit --price 7008.50 --reason stop")
    rewritten(desk, lambda line: line.replace(x, near(entered["trade_id"])))
    lose_entry(desk, near(entered["trade_id"]))
    assert at_second(desk, "10:30", 20).run("journal set-aside").record["day_trades"] == 1


def test_a_quote_in_a_check_or_void_field_does_not_show_an_entry(tmp_path):
    """R12-JOURNAL-3: one quote in a check line's "worst_fill", or in a void
    line's "target_type", showed an entry's field: a one-trade day locked
    as done, and a day with no trade locked for the session."""
    cases = (("replaced", lambda line: line.replace('"worst_fill":', '"worst"fill":', 1)),
             ("added", lambda line: line.replace('"worst_fill":', '"worst_"fill":', 1)))
    for name, change in cases:
        desk, moved = counted(tmp_path, name, lambda which, line: change(line) if which == "check" else line)
        assert moved["day_trades"] == 1, name
        confirmed = at_second(desk, "10:32", 30).run("journal confirm --note 'broker shows one MES short, stopped'")
        assert "Confirmed at" in confirmed.text, name
    desk = from_friday(tmp_path, "void")
    friday = check_id(desk.at("10:05", "2026-12-18").check())
    entry = desk.run(f"enter --check {friday} --fill 7003.75").record["id"]
    desk.at("10:10", "2026-12-18").run("exit --price 7008.50 --reason stop")
    desk.at("09:00").run(f"void {entry} --reason 'logged on the wrong account'")
    mirror = export_file(desk.at("09:05"), tmp_path, "void-mirror.jsonl")
    rewritten(desk, lambda line: line.replace('"target_type":"entry"', '"target"type":"entry"', 1))
    assert at_second(desk, "10:30", 20).run("journal set-aside").record["day_trades"] == 0
    desk.at("10:31").run(f"journal import {mirror}")
    assert "Confirmed at" in at_second(desk, "10:32", 30).run("journal confirm --note 'broker shows no fill'").text


# --- a fill logged late after a restore (R12-IMPORTS-1) ---------------------


def test_a_fill_made_after_the_restore_is_not_taken_for_a_put_back(tmp_path):
    """R12-IMPORTS-1: a fill made after a restore, logged with --backfill,
    then left out of a newer copy imported later, was taken for a trade put
    back by hand: a later session reading the mirror in two parts refused
    the second, and showed one trade of two."""
    one = Desk(tmp_path / "one").prepare("50")
    old = export_file(one.at("09:00"), tmp_path, "old.jsonl")
    one.at("10:20").check()
    newer = export_file(one.at("10:21"), tmp_path, "newer.jsonl")
    damage(one)
    at_second(one, "10:30", 20).run("journal set-aside")
    one.at("10:31").run(f"journal import {old}")
    one.at("10:32").run("journal confirm --note 'broker shows nothing today'")
    third = check_id(one.at("10:32").check())
    one.at("10:34").run(f"enter --check {third} --fill 7003.75 {BACK.format('10:33:00')}")
    one.at("10:40").run("exit --price 7003.75 --reason manual")
    fourth = check_id(one.at("10:43").check())
    one.at("10:45").run(f"journal import {newer}")
    first_part = export_file(one.at("10:45"), tmp_path, "first-part.jsonl")
    one.at("10:46").run(f"enter --check {fourth} --fill 7003.75 {BACK.format('10:44:30')}")
    one.at("10:50").run("exit --price 7003.75 --reason manual")
    one.at("10:51").run("journal confirm --note 'broker shows both shorts'")
    whole = export_file(one.at("10:52"), tmp_path, "whole.jsonl")
    two = Desk(tmp_path / "two")
    two.at("11:00").run(f"journal import {first_part}")
    assert "record(s) added" in two.at("11:01").run(f"journal import {whole}").text
    assert "Day: 2 of 2 trades" in two.at("11:02").run("status").text


# --- the documents (R12-IMPORTS-3 and the rest) -----------------------------


def test_the_documents_say_what_the_check_of_round_11_changed():
    playbook = (ROOT / "PLAYBOOK.md").read_text(encoding="utf-8")
    assert "when it was written before that journal's first restore of its day" in playbook
    assert ("An entry this journal put back is still paired with an entry the rows bring that opened before this "
            "journal's restore, even when the rows hold the put-back too") in playbook
    assert "beside one they hold as well" not in playbook
    assert "a record broken over lines (a line break typed into it, a hard wrap) as one" in playbook
    assert "a line whose trade an exit names, or whose entry is void, is another trade's" in playbook
    assert "A field counts only where one begins" in playbook
