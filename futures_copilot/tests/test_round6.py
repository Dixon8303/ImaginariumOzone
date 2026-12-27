"""Regression tests for the sixth adversarial review: the round-5 changes
checked for what they broke.

Each test names the finding it closes. The scenarios are the reviewers'
reproductions, cut down to what shows the defect.
"""

import json
from pathlib import Path

from .conftest import SHORT, Desk, check_cmd, et
from .test_round2 import export_file
from .test_round4 import append, short_with_stop
from .test_round5 import UNAPPROVED, damage, lines, restored

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT.parent / ".claude" / "skills" / "futures-copilot" / "SKILL.md"


def records(desk):
    with open(desk.home / "journal.jsonl", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


# --- restores (R6-RESTORE-1 .. 5, R6-DOCS-1, 3, 4) --------------------------


def test_a_check_during_the_hold_gives_the_engine_s_order(tmp_path):
    """R6-RESTORE-1, R6-DOCS-1: every check's BLOCKED line said to log every
    fill and then confirm, though a fill made after the restore cannot be
    logged on its check until the day is confirmed."""
    two, _ = restored(tmp_path)
    brief = two.at("10:17").check().text
    assert ("Log each fill, stop move and exit made before it (--backfill --at its time), then journal confirm, "
            "then each fill made after it on its check, before any new check") in brief
    assert "Log every fill" not in brief
    # The same order as the line the import and status print.
    status = two.run("status").text
    assert status.index("log each one made before the restore") < status.index("then: journal confirm")
    assert status.index("then: journal confirm") < status.index("Then log each fill made after the restore")


def test_a_year_one_time_in_a_damaged_journal_does_not_stop_the_move(tmp_path):
    """R6-RESTORE-2: a confirmation time in year 1 overflowed when turned into
    New York time, and set-aside answered ENGINE ERROR without moving the
    file. The same time in an imported set_aside row crashed the import."""
    for name, line in (
            ("confirm", {"v": 1, "id": "CF-0a0b0c", "type": "confirm", "mode": "live", "at": "0001-01-01T00:00:00Z",
                         "wall": "0001-01-01T00:00:00Z", "session_date": "2026-12-21", "note": ""}),
            ("carried", {"v": 1, "id": "SA-0a0b0c", "type": "set_aside", "mode": "live",
                         "at": "2026-12-21T15:00:00Z", "wall": "2026-12-21T15:00:00Z", "session_date": "2026-12-21",
                         "file": "x.jsonl", "readable": False, "day_trades": 0,
                         "confirmed": ["0001-01-01T00:00:00Z"]})):
        desk = Desk(tmp_path / name).prepare()
        append(desk.at("10:20"), line)
        assert "JOURNAL UNREADABLE" in desk.run("status", code=2).text
        moved = desk.at("10:21").run("journal set-aside")
        assert (desk.home / moved.record["file"]).is_file() and "confirmed" not in moved.record
        assert "JOURNAL UNREADABLE" not in desk.run("status").text
    rows = tmp_path / "rows.jsonl"
    rows.write_text(json.dumps(line) + "\n", encoding="utf-8")
    refused = Desk(tmp_path / "fresh").at("10:20").run(f"journal import {rows}", code=2)
    assert "has an unusable confirmed" in refused.text and "ENGINE ERROR" not in refused.text


def test_a_confirmation_is_kept_by_a_set_aside_made_the_next_day(tmp_path):
    """R6-RESTORE-3: a set-aside carried only the confirmations of its own
    day, so one made the next morning lost Monday's: Monday's debrief then
    said 'never confirmed' and its approved fill could only go in as
    unapproved."""
    one = Desk(tmp_path / "one").prepare()
    check_id = one.at("10:14").check().record["id"]
    mirror = export_file(one, tmp_path, "mirror.jsonl")
    box = Desk(tmp_path / "box")
    box.at("10:15").run(f"journal import {mirror}")
    copied = export_file(box, tmp_path, "after_restore.jsonl")
    box.at("10:17").run("journal confirm --note 'broker shows nothing new'")
    fill = f'enter --check {check_id} --fill 7003.75 --backfill --at "2026-12-21 10:16:00"'
    assert box.at("10:18").run(fill).record["approved"] is True
    damage(box)
    moved = box.at("00:01", "2026-12-22").run("journal set-aside")
    assert moved.record["session_date"] == "2026-12-22"
    assert moved.record["confirmed"] == ["2026-12-21T15:17:00Z"]
    box.run(f"journal import {copied}")
    assert not lines(box.at("08:05", "2026-12-22").run("debrief --date 2026-12-21").text, "RESTORED")
    again = box.run(fill)
    assert again.record["approved"] is True and again.record["flags"] == []


def test_a_confirmation_that_came_in_with_rows_vouches_only_for_earlier_restores():
    """R6-RESTORE-5: the playbook said such a confirmation vouches for
    nothing; the engine counts it for the restores made before it."""
    playbook = (ROOT / "PLAYBOOK.md").read_text(encoding="utf-8")
    assert "vouches for nothing" not in playbook
    assert ("A confirmation that came in with the rows vouches only for the restores made before it, never for the "
            "import that brought it.") in playbook


def test_the_earliest_unconfirmed_restore_is_named(tmp_path):
    """R6-DOCS-3: after a set-aside at 10:30 and an import at 10:31:30, status
    and the confirmation named 10:31, so a fill at 10:30:40 read as one made
    before the restore."""
    desk = Desk(tmp_path / "desk").prepare()
    check_id = desk.at("10:14").check().record["id"]
    mirror = export_file(desk, tmp_path, "mirror.jsonl")
    damage(desk)
    desk.at("10:30").run("journal set-aside")
    desk.now = et("2026-12-21 10:31").replace(second=30)
    imported = desk.run(f"journal import {mirror}").text
    assert "RESTORED AT 10:30 ET" in imported and "RESTORED AT 10:31" not in imported
    assert "RESTORED AT 10:30 ET" in desk.at("10:32").run("status").text
    fill = f'enter --check {check_id} --fill 7003.75 --backfill --at "2026-12-21 10:30:40"'
    assert "restored at Mon 2026-12-21 10:30 ET" in desk.at("10:33").run(fill, code=2).text
    confirmed = desk.at("10:34").run("journal confirm --note 'broker shows one MES short filled 10:30:40'").text
    assert "up to the restore at 10:30 ET" in confirmed
    assert desk.at("10:35").run(fill).record["approved"] is True


def test_the_debrief_names_the_restore_before_its_reconcile_route(tmp_path):
    """R6-DOCS-4: on a day with an unconfirmed in-window restore the debrief
    offered the on-check route for every missing fill, above the line that
    asks for the confirmation, and called the unchecked day a success."""
    two, check_id = restored(tmp_path)
    text = two.at("12:00").run("debrief").text
    assert "Trades: 0." in text and "successful session" not in text
    # R7-DOCS-1: in the engine's order, the fills before the restore first.
    restored_at = text.index("RESTORED AT 10:15 ET, INSIDE THE WINDOW, NOT YET CONFIRMED WITH THE BROKER: log each "
                             "fill, stop move and exit made before 10:15 ET that is not here, with --backfill --at its "
                             "time (a fill on its check when this journal holds it, enter --check ID --fill PRICE, "
                             "otherwise enter --unapproved), then journal confirm, before midnight New York time, then "
                             "each fill made after 10:15 ET on its check.")
    assert "confirm today first" not in text
    route = text.index("Reconcile: ")
    assert restored_at < route
    assert ("one made before the restore at 10:15 ET on its check when this journal holds it, enter --check ID "
            "--fill PRICE --backfill --at") in text
    assert "one made after it as the line above says" in text
    later = two.at("08:00", "2026-12-22").run("debrief --date 2026-12-21").text
    assert ("RESTORED AT 10:15 ET, INSIDE THE WINDOW, and never confirmed with the broker: a fill made after 10:15 "
            "ET, on a check made before it, is logged with --unapproved.") in later
    assert later.index("RESTORED AT") < later.index("Reconcile: ") and "successful session" not in later
    # The day's fills checked against the broker after the restore: the count of 0 is now the trader's.
    matched = two.at("12:05").run("debrief --reconciled yes").text
    assert "Walking away with 0 trades is a successful session." in matched


# --- sizing (R6-SIZING-1 .. 3) ----------------------------------------------


def test_a_tighter_worst_fill_on_a_standing_check_is_announced(tmp_path):
    """R6-SIZING-1: a change that left a check's size alone but tightened its
    worst acceptable fill was announced nowhere, and a fill at the price the
    check printed was then recorded over_risk_cap."""
    lowered = Desk(tmp_path / "lowered").prepare("50")
    check = lowered.at("10:14").check()
    assert check.record["sizing"]["worst_fill"] == "7003.50"
    said = lowered.at("10:15").run("config set max_risk 48").text
    assert (f"Check {check.record['id']} still approves 2 MES, but its worst acceptable fill is now 7003.75 (was "
            "7003.50): move the entry order's limit to 7003.75.") in said
    entered = lowered.at("10:16").run(f"enter --check {check.record['id']} --fill 7003.75")
    assert entered.record["flags"] == []

    daily = Desk(tmp_path / "daily").prepare("50")
    daily.at("08:05").run("config set size_to_daily_limit off")
    daily.at("10:00").run("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7013.50")
    daily.at("10:05").run("exit --price 7011.50 --reason manual --fees 2.50")
    check = daily.at("10:14").check()
    said = daily.at("10:15").run("config set size_to_daily_limit on").text
    assert f"Check {check.record['id']} still approves 2 MES, but its worst acceptable fill is now 7003.75" in said

    costs = Desk(tmp_path / "costs").prepare("50")
    costs.at("08:05").run("config set size_includes_costs on")
    check = costs.at("10:14").check(short_with_stop(10))
    assert check.record["sizing"]["worst_fill"] == "7004.50"
    said = costs.at("10:15").run("config set commission_mes 2.50").text
    assert "its worst acceptable fill is now 7005.00 (was 7004.50)" in said
    # A change that leaves the worst fill where it was says nothing.
    quiet = Desk(tmp_path / "quiet").prepare("50")
    quiet.at("10:14").check()
    assert not lines(quiet.at("10:15").run("config set news_blackout on").text, "worst acceptable fill")


def test_a_minute_fill_flagged_only_by_a_later_change_asks_for_its_seconds(tmp_path):
    """R6-SIZING-2: a fill typed HH:MM was recorded over_risk_cap when a cap
    lowered later in that minute moved only the worst fill, though the fill
    came before the change; a void and relog could not clear it."""
    for typed in ("10:14", "10:16"):
        desk = Desk(tmp_path / typed.replace(":", "")).prepare("50")
        desk.now = et("2026-12-21 10:14").replace(second=20)
        check_id = desk.check().record["id"]
        desk.now = et(f"2026-12-21 {typed}").replace(second=40)
        desk.run("config set max_risk 48")
        desk.at("10:25")
        fill = f'enter --check {check_id} --fill 7003.50 --backfill --at "2026-12-21 {typed}'
        refused = desk.run(fill + '"', code=2).text
        # R7-SIZING-5: the refusal names what was logged, not a guessed cause.
        assert (f"the change logged at {typed}:40 ET (setting max_risk = $48.00) puts its risk past what check "
                f"{check_id} allows; before then it fits. Give the fill's time with seconds") in refused
        assert "a trade opened or closed" not in refused
        assert desk.run(fill + ':25"').record["flags"] == []
    late = Desk(tmp_path / "late").prepare("50")
    check_id = late.at("10:14").check().record["id"]
    late.now = et("2026-12-21 10:16").replace(second=40)
    late.run("config set max_risk 48")
    after = late.at("10:25").run(f'enter --check {check_id} --fill 7003.50 --backfill --at "2026-12-21 10:16:50"')
    assert after.record["flags"] == ["over_risk_cap"]


def test_a_replay_fill_is_held_to_the_room_its_check_was_sized_on(tmp_path):
    """R6-SIZING-3: in replay the check's own measure took the day as it
    stands now with the check's old costs, so a fill inside both worst
    fills was recorded over_risk_cap."""
    desk = Desk(tmp_path / "desk").at("12:00")
    for line in ("config set max_risk 35", "config set slippage_ticks 3", "config set one_position off"):
        desk.run(line)

    def replay(command, clock):
        return desk.run(f'{command} --replay --at "2026-12-14 {clock}"')

    replay("zone add 7010 7013 --id R1 --label resistance", "08:00")
    replay("zone add 6976 6980 --id S1 --label support", "08:00")
    trade = replay("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7004.75",
                   "10:00").record["trade_id"]
    # The standard short, entered 4 ticks below its 7008.50 stop.
    tight = dict(SHORT, entry="7007.50", trigger_open="7008.25", trigger_high="7008.25", trigger_low="7007.75",
                 trigger_close="7007.75")
    check = replay(check_cmd(tight), "10:30").record
    assert check["sizing"]["contracts"] == 3 and check["sizing"]["worst_fill"] == "7006.75"
    desk.at("12:01").run("config set slippage_ticks 0")
    desk.at("12:02")
    replay(f"stop --trade {trade} --price 7011.50 --reason test", "10:31")
    # 7007.25 is a fresh check's worst acceptable fill now, and inside this
    # check's own: neither measure the fill is held to is broken.
    entered = replay(f"enter --check {check['id']} --fill 7007.25", "10:33")
    assert entered.record["approved"] is True and entered.record["flags"] == []


# --- imports (R6-IMPORTS-1 .. 3) --------------------------------------------


def broken_day(tmp_path):
    """T1 (10:14, closed 10:20) lost with a damaged journal set aside at
    10:30:20, and the 09:00 mirror restored."""
    desk = Desk(tmp_path / "desk").prepare("40")
    early = export_file(desk.at("09:00"), tmp_path, "early.jsonl")
    desk.at("10:14").run(f"enter --unapproved --fill 7003.75 {UNAPPROVED}")
    desk.at("10:20").run("exit --price 7008.50 --reason stop")
    damage(desk)
    desk.now = et("2026-12-21 10:30").replace(second=20)
    assert desk.run("journal set-aside").record["day_trades"] == 1
    desk.run(f"journal import {early}")
    return desk


def test_an_entry_in_the_set_aside_s_own_second_is_not_one_the_file_held(tmp_path):
    """R6-IMPORTS-1: an entry logged with the move's own second counted as a
    trade the old file held, so a trade opened after the move could stand
    in for the lost one and unlock the day."""
    for second, held in ((19, True), (20, False)):
        desk = broken_day(tmp_path / str(second))
        desk.at("10:33").run(f'enter --unapproved --backfill --at "2026-12-21 10:30:{second:02d}" --fill 7003.75 '
                             f"{UNAPPROVED}")
        desk.run('exit --backfill --at "2026-12-21 10:32" --price 7008.50 --reason stop')
        status = desk.at("10:35").run("status").text
        assert ("showed 1 trade(s), opened before it was moved, that this one does not account for" in status) != held
        desk.at("10:36").run("journal confirm --note 'broker matches'", code=0 if held else 2)


def test_a_void_between_two_set_asides_still_accounts_for_its_trade(tmp_path):
    """R6-IMPORTS-3: a trade the first file held and the broker does not show,
    voided after the close, accounted for it until a second set-aside, which
    judged the void against its own move and brought MISSING TRADES back."""
    desk = Desk(tmp_path / "desk").prepare("40")
    first = desk.at("10:14").run(f"enter --unapproved --fill 7003.75 {UNAPPROVED}").record
    desk.at("10:20").run("exit --price 7008.50 --reason stop")
    copy1 = export_file(desk.at("10:30"), tmp_path, "copy1.jsonl")
    desk.now = et("2026-12-21 10:30").replace(second=20)
    assert desk.run("journal set-aside --readable").record["day_trades"] == 1
    desk.run(f"journal import {copy1}")
    desk.at("12:00").run(f"void {first['id']} --reason 'logged by mistake: the broker shows no such fill'")
    assert not lines(desk.at("12:01").run("debrief").text, "MISSING TRADES")
    copy2 = export_file(desk.at("12:05"), tmp_path, "copy2.jsonl")
    assert desk.at("13:00").run("journal set-aside --readable").record["day_trades"] == 1
    desk.run(f"journal import {copy2}")
    debrief = desk.at("13:05").run("debrief").text
    assert not lines(debrief, "MISSING TRADES")
    assert "DAY LOCKED: the journal set aside" not in desk.run("status").text


def test_a_fill_logged_on_the_wrong_check_leaves_that_check_free(tmp_path):
    """R6-IMPORTS-2: B, filled on C2, was logged on C1 by mistake, voided and
    logged again on C2 naming the voided trade; A, the fill C1 approved,
    was then refused on C1 as a second entry of the same trade."""
    back = '--backfill --at "2026-12-21 {}"'

    def wrong_check(name):
        desk = Desk(tmp_path / name).prepare("50")
        desk.at("08:05").run("config set one_position off")
        c1 = desk.at("10:14").check().record["id"]
        c2 = desk.at("10:40").check(entry="7003.50", trigger_low="7003.75", trigger_close="7004.00",
                                    trigger_open="7007.25").record["id"]
        mistake = desk.at("10:41").run(f"enter --check {c1} --fill 7003.50").record
        desk.at("10:50").run(f"exit --trade {mistake['trade_id']} --price 7008.50 --reason stop")
        desk.at("11:45").run(f'void {mistake["id"]} --reason "logged on the wrong check: {c2} approved this fill"')
        return desk, c1, c2, mistake["trade_id"]

    desk, c1, c2, tx = wrong_check("relog-first")
    relogged = desk.run(f"enter --check {c2} --fill 7003.50 --relogs {tx} {back.format('10:41')}").record
    assert relogged["approved"] is True and relogged["check_id"] == c2
    desk.run(f"exit --trade {relogged['trade_id']} --price 7008.50 --reason stop {back.format('10:50')}")
    # R7-IMPORTS-2: written in the relog's own second, A would be read before
    # it and join the chain the relog moved away; it waits a second.
    a_fill = f"enter --check {c1} --fill 7003.75 {back.format('10:15')}"
    assert "Wait a second and log it again" in desk.run(a_fill, code=2).text
    desk.now = desk.now.replace(second=1)
    entered = desk.run(a_fill).record
    assert entered["approved"] is True and entered["check_id"] == c1
    # Logged the other way round, A takes C1's place in the chain, so B is
    # logged on its own check as a trade of its own.
    desk, c1, c2, tx = wrong_check("check-first")
    assert desk.run(f"enter --check {c1} --fill 7003.75 {back.format('10:15')}").record["approved"] is True
    # Closed flat before C2's check, so C2 still sizes as it did.
    desk.run(f"exit --price 7003.75 --reason manual {back.format('10:30')}")
    refused = desk.run(f"enter --check {c2} --fill 7003.50 --relogs {tx} {back.format('10:41')}", code=2).text
    assert "already logs" in refused and "log it without --relogs" in refused
    assert desk.run(f"enter --check {c2} --fill 7003.50 {back.format('10:41')}").record["approved"] is True


# --- documents (R6-DOCS-2, 5, 6, 7, R6-RESTORE-4) ---------------------------


def test_a_turned_check_names_the_time_from_which_a_fill_on_it_is_refused(tmp_path):
    """R6-DOCS-2: the line said a fill on a turned check is refused, though a
    fill made before the change is approved on it."""
    desk = Desk(tmp_path / "desk").prepare("50")
    check_id = desk.at("10:14").check().record["id"]
    said = desk.at("10:18").run("config set max_risk 40").text
    assert (f"Check {check_id} no longer approves its trade: ") in said
    assert ("A fill on it made at 10:18:00 ET or later is refused: run a new check. One made before then is logged "
            "on its check with --backfill --at its time, with seconds.") in said
    before = desk.at("10:19").run(f'enter --check {check_id} --fill 7003.75 --backfill --at "2026-12-21 10:16:30"')
    assert before.record["approved"] is True and before.record["flags"] == []
    after = Desk(tmp_path / "after").prepare("50")
    late_check = after.at("10:14").check().record["id"]
    after.at("10:18").run("config set max_risk 40")
    after.at("10:19").run(f'enter --check {late_check} --fill 7003.75 --backfill --at "2026-12-21 10:18:30"', code=2)


def test_setting_the_zones_month_back_makes_them_usable(tmp_path):
    """R6-DOCS-6: a month recorded inside the window was said to end the
    session's trading, but setting the zones' month back restores them."""
    desk = Desk(tmp_path / "desk").at("08:00", "2027-03-15")
    desk.run("config set max_risk 50")
    desk.run("config set contract MESH7")
    desk.run("zone add 7010 7013 --id R1 --label resistance")
    desk.run("zone add 6976 6980 --id S1 --label support")
    said = desk.at("10:05", "2027-03-15").run("config set contract MESM7").text
    assert "Every check is NO TRADE while this month is on record" in said
    assert "Setting the month back (config set contract MESH7) makes them usable again." in said
    assert desk.at("10:10", "2027-03-15").check().headline.startswith("NO TRADE")
    desk.at("10:11", "2027-03-15").run("config set contract MESH7")
    assert desk.at("10:14", "2027-03-15").check().headline == "TRADE VALID — SHORT 2 MES"
    playbook = (ROOT / "PLAYBOOK.md").read_text(encoding="utf-8")
    assert "ends that session's trading" not in playbook
    assert "Setting the zones' month back makes them usable again" in playbook


def test_the_held_line_names_no_open_that_did_not_happen(tmp_path):
    """R6-DOCS-7: 'Held into this day' said 'still open at 09:30 ET' on a
    Saturday and before Monday's open; README promised the success line on a
    holiday."""
    desk = Desk(tmp_path / "desk")
    desk.DAY = "2026-12-18"
    desk.prepare()
    _, entered = desk.take("10:14")
    trade_id = entered.record["trade_id"]
    saturday = desk.at("12:00", "2026-12-19").run("debrief --date 2026-12-19").text
    assert f"Held into this day: {trade_id}, opened 2026-12-18, open as this day began." in saturday
    assert "09:30" not in saturday
    morning = desk.at("08:00", "2026-12-21").run("debrief --date 2026-12-21").text
    assert f"Held into this day: {trade_id}, opened 2026-12-18, open as this day began." in morning
    noon = desk.at("12:00", "2026-12-21").run("debrief --date 2026-12-21").text
    assert f"Held into this day: {trade_id}, opened 2026-12-18, still open at 09:30 ET." in noon
    holiday = Desk(tmp_path / "holiday")
    holiday.at("08:00", "2027-01-15").run("config set max_risk 50")
    closed = holiday.at("12:00", "2027-01-18").run("debrief --date 2027-01-18").text
    assert "Trades: 0." in closed and "successful session" not in closed
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "A session day with no trades, and no trade held through it, is a good day." in readme


def test_the_documents_count_and_route_the_way_the_engine_does():
    """R6-DOCS-5, R6-RESTORE-4, R6-SIZING-1: README and the playbook compared
    the set-aside count with what the journal holds, said a damaged file
    cannot be imported, and named no worst-fill change."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    playbook = (ROOT / "PLAYBOOK.md").read_text(encoding="utf-8")
    skill = SKILL.read_text(encoding="utf-8")
    for text in (readme, playbook):
        assert "than the restored journal holds" not in text and "than the journal now holds" not in text
        assert "(a trade taken after the move is not one of them)" in text
    assert "cannot be imported" not in readme
    for text in (readme, playbook, skill):
        assert "worst acceptable fill is now tighter" in text or "tighten the worst acceptable fill" in text or (
            "tighten its worst acceptable fill" in text)
