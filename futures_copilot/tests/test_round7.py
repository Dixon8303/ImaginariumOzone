"""Regression tests for the seventh adversarial review: the round-6 changes
checked for what they broke.

Each test names the finding it closes. The scenarios are the reviewers'
reproductions, cut down to what shows the defect.
"""

import json
from datetime import timedelta
from pathlib import Path

from futures_copilot.cli import mirror_row
from futures_copilot.journal import Journal
from futures_copilot.state import build_state, entry_chains

from .conftest import SHORT, Desk, check_cmd, et
from .test_round2 import export_file
from .test_round5 import lines, restored

ROOT = Path(__file__).resolve().parents[1]
WIDE = "--direction short --fill 7003.75 --contracts 1"


def records(desk):
    with open(desk.home / "journal.jsonl", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def at_second(desk, clock, second):
    desk.now = et(f"{desk.DAY} {clock}") + timedelta(seconds=second)
    return desk


def two_positions(tmp_path, name, cap="50", stop="7005.75"):
    """one_position off, an unapproved short T1 open since 10:00, and a
    TRADE check of the standard short at 10:14. Returns (desk, T1, check)."""
    desk = Desk(tmp_path / name).prepare(cap)
    desk.at("08:05").run("config set one_position off")
    t1 = desk.at("10:00").run(f"enter --unapproved {WIDE} --stop {stop}").record["trade_id"]
    check = desk.at("10:14").check().record
    assert check["verdict"] == "TRADE"
    return desk, t1, check


# --- the approval lines (R7-SIZING-1, 2, 4, R7-DOCS-2, 3) -------------------


def test_a_late_record_judges_a_check_on_the_real_clock(tmp_path):
    """R7-SIZING-1: a stop, entry or exit logged with --backfill --at judged
    the session's checks at the time it carried, not at the time a fill
    would be made now. After a cap lowered at 10:16, a loss logged late
    called a check that enter refuses 'still approves 2 MES', and a stop
    widening logged late gave a worst fill looser than the one in force."""
    desk = Desk(tmp_path / "a").prepare("50")
    check = desk.at("10:14").check().record
    assert check["sizing"]["worst_fill"] == "7003.50"
    lowered = desk.at("10:16").run("config set max_risk 48").text
    assert "still approves 2 MES, but its worst acceptable fill is now 7003.75 (was 7003.50)" in lowered
    desk.at("10:20").run(f'enter --unapproved {WIDE} --stop 7013.50 --backfill --at "2026-12-21 10:00"')
    said = desk.run('exit --price 7011.50 --reason manual --fees 2.50 --backfill --at "2026-12-21 10:05"').text
    assert "still approves" not in said
    assert (f"Check {check['id']} no longer approves its trade: a zone marked, a rule tightened or a stop moved "
            "since the check sizes it 1 MES to 6980.00, not 2 to 6980.00. A fill on it made at 10:16:00 ET or "
            "later is refused") in said
    assert "does not hold on the journal as it stands now" in desk.at("10:21").run(
        f"enter --check {check['id']} --fill 7003.75", code=2).text

    desk, t1, check = two_positions(tmp_path, "b", cap="30")
    assert check["sizing"]["contracts"] == 1 and check["sizing"]["worst_fill"] == "7002.50"
    desk.at("10:16").run("config set max_risk 28")
    said = desk.at("10:20").run(f'stop --trade {t1} --price 7008.25 --reason "logged late" '
                                '--backfill --at "2026-12-21 10:15"').text
    # The price enter holds a fill made now to, as a fresh check gives it.
    assert "its worst acceptable fill is now 7003.75 (was 7002.50)" in said
    assert "- Skip any fill past 7003.75" in desk.at("10:21").check().brief


def test_the_worst_fill_line_is_for_the_check_s_own_size(tmp_path):
    """R7-SIZING-2: after the day gained room, the line gave the worst fill
    of the bigger size a fresh check would approve, 8 ticks tighter than the
    one enter holds the check's own size to."""
    desk, t1, check = two_positions(tmp_path, "desk", stop="7013.50")
    assert check["sizing"]["contracts"] == 1 and check["sizing"]["worst_fill"] == "7001.50"
    said = desk.at("10:15").run(f"stop --trade {t1} --price 7003.75 --reason breakeven").text
    assert "Check" not in said and "worst acceptable fill" not in said
    assert "- Skip any fill past 7003.50" in desk.at("10:16").check().brief  # 2 MES now
    entered = desk.run(f"enter --check {check['id']} --fill 7002.50").record
    assert entered["approved"] is True and entered["flags"] == []

    # In replay a loosening applies at once: the check is still held to the
    # room it was sized on, so no tighter limit is given for it.
    replay = Desk(tmp_path / "replay").at("12:00")
    replay.run("config set max_risk 50")
    back = '--replay --at "2026-12-14 {}"'
    replay.run(f"zone add 7010 7013 --id R1 --label resistance {back.format('08:00')}")
    replay.run(f"zone add 6976 6980 --id S1 --label support {back.format('08:00')}")
    checked = replay.run(f"{check_cmd(SHORT)} {back.format('10:14')}").record
    replay.at("12:01").run("config set max_risk 72")
    said = replay.at("12:02").run(f"zone add 7100 7105 --id R9 --label resistance {back.format('10:15')}").text
    assert "worst acceptable fill" not in said
    assert replay.run(f"enter --check {checked['id']} --fill 7003.50 {back.format('10:16')}").record["flags"] == []


def test_no_new_limit_is_given_once_the_window_has_closed(tmp_path):
    """R7-SIZING-4: after 11:30 a cap lowered told the trader to move the
    limit of an entry order the plan says to cancel."""
    desk = Desk(tmp_path / "after").prepare("50")
    desk.at("10:14").check()
    assert desk.at("11:45").run("config set max_risk 48").text == "max_risk is now $48.00."
    inside = Desk(tmp_path / "inside").prepare("50")
    inside.at("10:14").check()
    assert "move the entry order's limit to 7003.75" in inside.at("11:20").run("config set max_risk 48").text
    # The entry cut-off (an option) ends new entries early in the same way.
    cutoff = Desk(tmp_path / "cutoff").prepare("50")
    cutoff.at("08:05").run("config set last_entry_minutes 15")
    check = cutoff.at("10:14").check().record["id"]
    assert cutoff.at("11:20").run("config set max_risk 48").text == "max_risk is now $48.00."
    said = cutoff.at("11:21").run("config set max_risk 40").text
    assert f"Check {check} no longer approves its trade" in said and "run a new check" not in said


def test_a_check_a_trade_turned_is_never_called_still_approved(tmp_path):
    """R7-DOCS-2, R7-DOCS-3: once a trade opened after a check, a later zone
    add called the check 'still approves 2 MES ... move the entry order's
    limit', and the trade's exit gave its own time as the cut-off, though
    every fill on the check after the entry was refused."""
    desk = Desk(tmp_path / "desk").prepare("50")
    first = desk.at("10:14").check().record["id"]
    taken = desk.at("10:15").check().record["id"]
    entered = desk.at("10:16").run(f"enter --check {taken} --fill 7003.75").text
    assert f"Check(s) {first} no longer approve their trade" in entered and "made at 10:16:00 ET or later" in entered
    closed = desk.at("10:30").run("exit --price 7007.75 --reason manual --fees 1.25").text
    assert f"Check(s) {first} no longer approve their trade" in closed
    assert "made at 10:16:00 ET or later is refused" in closed and "10:30:00" not in closed
    marked = desk.at("10:35").run("zone add 7100 7105 --id R9 --label far").text
    assert "still approves" not in marked and first not in marked
    # The cut-off it gives is the real one.
    desk.at("10:36")
    assert "no longer describes the day" in desk.run(
        f'enter --check {first} --fill 7003.75 --backfill --at "2026-12-21 10:20:00"', code=2).text
    assert desk.run(f'enter --check {first} --fill 7003.75 --backfill --at "2026-12-21 10:15:30"').record[
        "approved"] is True


def test_a_change_after_another_trade_opened_names_nothing_new(tmp_path):
    """R7-DOCS-3: with one_position off, a cap lowered after another trade
    had opened gave the cap's time as the cut-off of a check that trade had
    already turned."""
    desk = Desk(tmp_path / "desk").prepare("50")
    desk.at("08:05").run("config set one_position off")
    check = desk.at("10:14").check().record["id"]
    opened = desk.at("10:16").run("enter --unapproved --direction long --fill 6990 --contracts 1 --stop 6987").text
    assert f"Check(s) {check} no longer approve their trade" in opened
    assert desk.at("10:18").run("config set max_risk 40").text == "max_risk is now $40.00."


# --- fills typed to the minute (R7-SIZING-3, 5) -----------------------------


def test_a_minute_fill_asks_for_its_seconds_when_a_change_brings_it_inside(tmp_path):
    """R7-SIZING-3: a fill typed to a minute that starts past what its check
    allows and ends inside it was logged clean; given its seconds, the same
    fill was over_risk_cap."""
    def widened_then_back(name):
        desk, t1, check = two_positions(tmp_path, name)
        desk.at("10:15").run(f"stop --trade {t1} --price 7011.25 --reason test")
        at_second(desk, "10:16", 40).run(f"stop --trade {t1} --price 7005.75 --reason back")
        return desk.at("10:25"), f'enter --check {check["id"]} --fill 7003.50 --backfill --at "2026-12-21 10:16{{}}"'

    desk, fill = widened_then_back("typed")
    refused = desk.run(fill.format(""), code=2).text
    assert ("the change logged at 10:16:40 ET (T-" in refused and "stop to 7005.75) brings its risk back inside "
            "what check" in refused)
    assert "before then it is past it" in refused
    assert "a fill made before then is recorded over_risk_cap" in refused
    desk, fill = widened_then_back("early")
    assert desk.run(fill.format(":20")).record["flags"] == ["over_risk_cap"]
    desk, fill = widened_then_back("late")
    assert desk.run(fill.format(":50")).record["flags"] == []


def test_the_minute_refusal_names_what_was_logged(tmp_path):
    """R7-SIZING-5: the refusal blamed 'a rule tightened or a trade opened or
    closed' when the change was another trade's stop moved."""
    desk, t1, check = two_positions(tmp_path, "stop")
    at_second(desk, "10:16", 40).run(f"stop --trade {t1} --price 7011.25 --reason test")
    refused = desk.at("10:20").run(f'enter --check {check["id"]} --fill 7003.50 --backfill --at "2026-12-21 10:16"',
                                   code=2).text
    assert (f"the change logged at 10:16:40 ET ({t1} stop to 7011.25 WIDENED) puts its risk past what check "
            f"{check['id']} allows; before then it fits") in refused
    assert "a trade opened or closed" not in refused and "a rule tightened" not in refused
    assert "a fill made from then on is recorded over_risk_cap" in refused

    desk = Desk(tmp_path / "cap").prepare("50")
    check = desk.at("10:14").check().record["id"]
    at_second(desk, "10:16", 40).run("config set max_risk 48")
    refused = desk.at("10:20").run(f'enter --check {check} --fill 7003.50 --backfill --at "2026-12-21 10:16"',
                                   code=2).text
    assert "the change logged at 10:16:40 ET (setting max_risk = $48.00) puts its risk past" in refused


# --- relogs in one second (R7-IMPORTS-2) ------------------------------------


def test_entries_written_in_one_second_cannot_make_two_trades_one(tmp_path):
    """R7-IMPORTS-2: typed in the second of the relog that moved X's chain to
    C2, A on C1 was read before it, joined X's chain through C1 and took X's
    violation, leaving two standing trades in one chain."""
    back = '--backfill --at "2026-12-21 {}"'
    desk = Desk(tmp_path / "desk").prepare("50")
    desk.at("08:05").run("config set one_position off")
    c1 = desk.at("10:14").check().record["id"]
    c2 = desk.at("10:40").check(entry="7003.50", trigger_low="7003.75", trigger_close="7004.00",
                                trigger_open="7007.25").record["id"]
    x = desk.at("10:41").run(f"enter --check {c1} --fill 7003.25").record
    assert x["flags"] == ["over_risk_cap"]
    desk.at("10:50").run(f"exit --trade {x['trade_id']} --price 7008.50 --reason stop")
    desk.at("11:45").run(f'void {x["id"]} --reason "logged on the wrong check: {c2} approved this fill"')
    desk.at("11:46")
    b = desk.run(f"enter --check {c2} --fill 7003.50 --relogs {x['trade_id']} {back.format('10:41')}").record
    desk.run(f"exit --trade {b['trade_id']} --price 7008.50 --reason stop {back.format('10:50')}")
    a_fill = f"enter --check {c1} --fill 7003.75 {back.format('10:15')}"
    refused = desk.run(a_fill, code=2).text
    assert f"would stand in one chain with {b['trade_id']}" in refused and "Wait a second" in refused
    assert not [r for r in records(desk) if r["type"] == "entry" and r.get("check_id") == c1
                and r["id"] != x["id"]]
    desk.now = desk.now.replace(second=1)
    a = desk.run(a_fill).record
    assert a["approved"] is True and a["flags"] == []
    state = build_state(Journal(desk.home).read())
    chain = entry_chains([r for r in state.records if r["type"] == "entry"])
    assert chain[b["trade_id"]] == x["trade_id"] and chain[a["trade_id"]] == a["trade_id"]
    assert "over_risk_cap" in state.trades[b["trade_id"]].violations
    assert not state.trades[a["trade_id"]].violations


# --- restores (R7-RESTORE-1, 2, R7-DOCS-1, 4) -------------------------------


def test_a_confirmation_in_a_later_restore_s_second_is_refused(tmp_path):
    """R7-RESTORE-1: with two restores pending, a confirmation typed in the
    second one's second was written, and the hold stayed on."""
    one = Desk(tmp_path / "one").prepare()
    one.at("10:14").check()
    first = export_file(one, tmp_path, "first.jsonl")
    two = Desk(tmp_path / "two")
    two.at("10:15").run(f"journal import {first}")
    one.at("10:16").run("note 'a later row'")
    second = export_file(one, tmp_path, "second.jsonl")
    two.at("10:20").run(f"journal import {second}")
    refused = two.run("journal confirm --note 'broker shows nothing'", code=2).text
    assert "the restore was made at 10:20 ET, this same second; confirm again a second later" in refused
    assert not [r for r in records(two) if r["type"] == "confirm"]
    confirmed = at_second(two, "10:20", 1).run("journal confirm --note 'broker shows nothing'").text
    assert "up to the restore at 10:15 ET" in confirmed
    assert "RESTORED" not in two.at("10:21").check().headline


def test_a_set_aside_waits_for_an_entry_in_its_own_second(tmp_path):
    """R7-RESTORE-2: an entry written in the set-aside's own second, before
    the move, was counted by it but could never be accounted for: the day
    locked and the confirmation was refused."""
    desk = Desk(tmp_path / "desk").prepare("40")
    check = desk.at("10:14").check().record["id"]
    at_second(desk, "10:30", 20).run(f"enter --check {check} --fill 7003.75")
    copy = export_file(desk, tmp_path, "copy.jsonl")
    refused = desk.run("journal set-aside --readable", code=2).text
    assert "an entry opened at 10:30:20 ET, not before this second" in refused
    assert "Nothing was moved; wait a second and try again" in refused
    assert not [r for r in records(desk) if r["type"] == "set_aside"]
    moved = at_second(desk, "10:30", 21).run("journal set-aside --readable").record
    assert moved["day_trades"] == 1
    desk.run(f"journal import {copy}")
    assert "DAY LOCKED" not in desk.at("10:31").run("status").text
    assert desk.at("10:33").run("journal confirm --note 'broker shows the 10:30:20 short'").record["type"] == "confirm"

    # A clock set back behind an entry: the move waits for that entry's time.
    late = Desk(tmp_path / "late").prepare("40")
    check = late.at("10:14").check().record["id"]
    late.at("10:31").run(f"enter --check {check} --fill 7003.75")
    assert "try again after 10:31:00 ET" in late.at("10:30").run("journal set-aside --readable", code=2).text


def test_the_same_day_debrief_gives_the_engine_s_order(tmp_path):
    """R7-DOCS-1: inside the window the debrief said to confirm first and
    never mentioned the fills made before the restore."""
    two, _ = restored(tmp_path)
    text = two.at("10:16").run("debrief").text
    assert "confirm today first" not in text
    before = text.index("log each fill, stop move and exit made before 10:15 ET that is not here")
    assert before < text.index("then journal confirm, before midnight New York time") < text.index(
        "then each fill made after 10:15 ET on its check")
    assert "otherwise enter --unapproved" in text


def test_a_locked_day_sends_a_fill_after_the_lock_to_unapproved(tmp_path):
    """R7-DOCS-4: a restore inside the window that also locked the day told
    the trader to log a fill made after it on its check, and enter's
    refusal blamed a zone, a rule or a stop."""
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
    brief = two.at("10:17").check().brief
    assert "then each fill made after it on its check, or with --unapproved once made after the day locked" in brief
    confirmed = two.at("10:18").run("journal confirm --note 'broker shows a short at 10:16'").text
    assert "one made after the day locked goes in with --unapproved" in confirmed
    refused = two.at("10:19").run(f'enter --check {check} --fill 7003.75 --backfill --at "2026-12-21 10:16"',
                                  code=2).text
    assert "the day locked after the check, so it is NO TRADE — DAY LOCKED" in refused
    assert "rows no digest vouches for at 10:15 ET" in refused and "a zone marked" not in refused
    entered = two.run(f'enter --unapproved {WIDE} --stop 7008.50 --backfill --at "2026-12-21 10:16"').record
    assert entered["approved"] is False


# --- documents (R7-DOCS-5, 6) -----------------------------------------------


def test_no_month_is_offered_back_when_the_zones_sit_on_two_months(tmp_path):
    """R7-DOCS-5: with zones on both months on record, each month's message
    offered the other as the way back, and neither gave a usable check. The
    message also called every check UNCLEAR, though the checks read NO
    TRADE."""
    desk = Desk(tmp_path / "desk").at("08:00", "2027-03-15")
    desk.run("config set max_risk 50")
    desk.run("config set contract MESH7")
    desk.run("zone add 7010 7013 --id R1 --label resistance")
    desk.run("zone add 6976 6980 --id S1 --label support")
    first = desk.at("10:05", "2027-03-15").run("config set contract MESM7").text
    assert "Every check is NO TRADE while this month is on record" in first
    assert "Setting the month back (config set contract MESH7) makes them usable again." in first
    desk.at("10:06", "2027-03-15")
    desk.run("zone add 7020 7023 --id R2 --label resistance")
    desk.run("zone add 6986 6990 --id S2 --label support")
    for clock, month, stale in (("10:08", "MESH7", "R2, S2"), ("10:11", "MESM7", "R1, S1")):
        said = desk.at(clock, "2027-03-15").run(f"config set contract {month}").text
        assert f"cannot be used: {stale}." in said
        assert "Setting the month back" not in said and "makes them usable again" not in said
        assert "Every check is NO TRADE for the rest of this session" in said
        assert desk.at(clock, "2027-03-15").check().headline.startswith("NO TRADE")
    # A zone removed inside the window still counts, so it still decides.
    gone = Desk(tmp_path / "gone").at("08:00", "2027-03-15")
    gone.run("config set max_risk 50")
    gone.run("config set contract MESH7")
    gone.run("zone add 7010 7013 --id R1 --label resistance")
    gone.at("10:05", "2027-03-15").run("config set contract MESM7")
    gone.at("10:06", "2027-03-15").run("zone add 6986 6990 --id S2 --label support")
    gone.run('zone remove --id S2 --reason "marked on the new month too early"')
    assert "Setting the month back" not in gone.at("10:08", "2027-03-15").run("config set contract MESH7").text


def test_the_documents_say_what_the_engine_now_does():
    """R7-DOCS-6, R7-SIZING-3, 4: README promised the success line on days
    the debrief withholds it; the playbook said nothing of a change that
    brings a minute's fill back inside, or of the line after 11:30."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    playbook = (ROOT / "PLAYBOOK.md").read_text(encoding="utf-8")
    good_day = readme[readme.index("A session day with no trades"):]
    good_day = good_day[:good_day.index("\n")]
    for words in ("carried in from an earlier session", "a voided trade that broke a rule",
                  "set aside with trades this one does not account for",
                  "a restore made inside the window that you have neither confirmed with the broker nor "
                  "reconciled as matching since"):
        assert words in good_day
    assert "whichever way it moves it" in playbook
    assert "After 11:30 an entry order that has not filled is cancelled (section 3.7), so no new limit is given" in (
        playbook)
    assert "an entry order that has not filled is cancelled instead." in readme
    assert "every check is UNCLEAR" not in readme + playbook
    assert lines(readme, "every check is NO TRADE until you remove it before an open")
