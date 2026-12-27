"""Regression tests for the third adversarial review.

Each test names the finding it closes. The scenarios are the reviewers'
reproductions, cut down to what shows the defect.
"""

import json
import re
from datetime import timedelta
from pathlib import Path

from futures_copilot.journal import make_record
from futures_copilot.schema import MAX_RECORD_CHARS, MIRROR_CELL_CHARS

from .conftest import LONG, Desk, et
from .test_round2 import export_file, journal_copy

ROOT = Path(__file__).resolve().parents[2]


def records(desk):
    path = desk.home / "journal.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def stats_line(desk, words):
    return next(line.strip() for line in desk.run("stats").text.splitlines() if words in line)


# --- restores (RESTORE3-1 .. RESTORE3-7, SETTINGS3-1) ----------------------


def test_a_fill_on_a_check_made_before_an_in_window_restore_waits_for_the_traders_word(tmp_path):
    """RESTORE3-1: every new check answered NO TRADE after the restore, but
    `enter --check` on a check the restored rows carried was logged as an
    approved trade."""
    one = Desk(tmp_path / "one").prepare()
    checked = one.at("10:14").check()
    mirror = export_file(one, tmp_path, "mirror.jsonl")
    check_id = checked.record["id"]

    two = Desk(tmp_path / "two").at("10:15")
    two.run(f"journal import {mirror}")
    refused = two.at("10:16").run(f"enter --check {check_id} --fill 7003.75", code=2)
    assert "inside the window, and that day has not been confirmed with the broker since" in refused.text
    assert "--backfill --at its time" in refused.text and refused.written == []
    two.at("10:17").run("journal confirm --note 'broker shows no fill today'")
    assert two.at("10:18").run(f"enter --check {check_id} --fill 7003.75").record["approved"] is True

    # A fill made before the restore is logged as it happened.
    three = Desk(tmp_path / "three").at("10:15")
    three.run(f"journal import {mirror}")
    before = three.at("10:16").run(f'enter --check {check_id} --fill 7003.75 --backfill --at "2026-12-21 10:14:30"')
    assert before.record["approved"] is True


def test_a_restore_that_lost_an_unvouched_entry_still_opens(tmp_path):
    """RESTORE3-2, SETTINGS3-1: an import record naming an unvouched entry the
    rows no longer hold answered ENGINE ERROR, on --unchecked and on every
    command of a journal that lost that line, journal set-aside included."""
    laptop = Desk(tmp_path / "laptop").at("08:00", "2026-12-18")
    laptop.run("config set max_risk 50")
    laptop.at("10:00", "2026-12-18").run(
        "enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50")
    laptop.at("10:05", "2026-12-18").run("exit --price 7008.50 --reason stop")
    copy = journal_copy(laptop, tmp_path)
    cloud = Desk(tmp_path / "cloud").at("12:00", "2026-12-18")
    entry_id = cloud.run(f"journal import {copy}").record["unvouched_entries"][0]
    rows = [json.loads(line) for line in cloud.run("journal export").text.splitlines()]
    mirror = tmp_path / "mirror.json"
    mirror.write_text(json.dumps({"values": [row for row in rows if json.loads(row[5])["id"] != entry_id]}))

    later = Desk(tmp_path / "later").at("08:00", "2026-12-21")
    assert "do not match the digest" in later.run(f"journal import {mirror}", code=2).text
    forced = later.run(f"journal import {mirror} --unchecked")
    assert "DIGEST CHECK FAILED and the rows were imported anyway" in forced.text
    assert "risk cap $50.00" in later.run("status").text

    damaged = Desk(tmp_path / "damaged").at("08:00", "2026-12-21")
    damaged.home.mkdir(parents=True)
    kept = [line for line in (cloud.home / "journal.jsonl").read_text().splitlines()
            if json.loads(line)["id"] != entry_id]
    (damaged.home / "journal.jsonl").write_text("\n".join(kept) + "\n")
    assert "risk cap $50.00" in damaged.run("status").text
    assert damaged.run("journal set-aside --readable").record["type"] == "set_aside"


def test_a_second_set_aside_keeps_the_trades_the_first_one_counted(desk, tmp_path):
    """RESTORE3-3: a second set-aside counted 0 trades in the journal it
    moved, so the confirmation went through on a locked day."""
    desk.prepare()
    backup = tmp_path / "backup.txt"
    desk.at("09:00").run(f"journal export --out {backup}")
    desk.lose("10:14", "10:20")
    desk.lose("10:30", "10:35")
    assert desk.at("10:40").run("journal set-aside --readable").record["day_trades"] == 2
    desk.run(f"journal import {backup}")
    assert desk.at("10:41").run("journal set-aside --readable").record["day_trades"] == 2
    desk.run(f"journal import {backup}")
    refused = desk.at("10:42").run("journal confirm --note 'broker checked'", code=2)
    assert "when it was moved; this journal accounts for 0 of them" in refused.text
    assert "showed 2 trade(s) opened by 10:4" in refused.text
    assert desk.at("10:43").check().headline.startswith("NO TRADE")


def test_a_void_followed_by_a_later_session_still_restores(desk, tmp_path):
    """RESTORE3-4: an exit voided after the close, and the runner closed the
    next session, made the complete mirror impossible to restore."""
    desk.prepare()
    _, entered = desk.take("10:14")
    trade = entered.record["trade_id"]
    partial = desk.at("10:30").run(f"exit --trade {trade} --price 6999.25 --contracts 1 --reason manual")
    desk.at("12:00").run(f"void {partial.record['id']} --reason 'typed the wrong exit price'")
    desk.run(f'exit --trade {trade} --price 6999.00 --contracts 1 --reason manual --backfill --at "2026-12-21 10:30"')
    desk.at("09:40", "2026-12-22").run(f"exit --trade {trade} --price 7003.75 --reason breakeven")
    mirror = export_file(desk, tmp_path, "mirror.jsonl")
    cloud = Desk(tmp_path / "cloud").at("12:30", "2026-12-22")
    restored = cloud.run(f"journal import {mirror}")
    assert "The rows match the digest written with them." in restored.text
    weeks_later = Desk(tmp_path / "weeks_later").at("12:00", "2027-01-11")
    assert "The rows match the digest" in weeks_later.run(f"journal import {mirror}").text


def test_every_import_record_fits_one_cell_of_the_mirror(tmp_path):
    """RESTORE3-5: a restore without a digest of a few thousand records wrote
    one import record far past the 50,000 characters a sheet cell holds, so
    the mirror could never match its digest again."""
    moment = et("2026-01-05 08:00")
    lines = [json.dumps(make_record("zone", {"zone_id": f"Q{n}", "low": f"{6000 + n}.00", "high": f"{6000 + n}.50",
                                             "label": "", "contract": None},
                                    at=moment, wall=moment, mode="replay", record_id=f"ZR-{n:06x}"))
             for n in range(4500)]
    copy = tmp_path / "copy.jsonl"
    copy.write_text("\n".join(lines) + "\n")
    cloud = Desk(tmp_path / "cloud").at("12:00", "2026-12-26")
    traces = [record for record in cloud.run(f"journal import {copy}").written if record["type"] == "import"]
    assert len(traces) > 1 and sum(len(trace["late"]) for trace in traces) == 4500
    assert [trace["part"] for trace in traces] == [[n, len(traces)] for n in range(1, len(traces) + 1)]
    cells = [row[5] for row in map(json.loads, cloud.run("journal export").text.splitlines())]
    assert max(len(cell) for cell in cells) <= MAX_RECORD_CHARS < MIRROR_CELL_CHARS
    # The mirror restores again.
    mirror = export_file(cloud, tmp_path, "mirror.jsonl")
    again = Desk(tmp_path / "again").at("12:00", "2026-12-27")
    assert "The rows match the digest" in again.run(f"journal import {mirror}").text


def test_a_replay_time_in_the_future_is_refused(desk, tmp_path):
    """RESTORE3-6: a replay record dated in the future (a mistyped year)
    blocked every restore of the journal until that date."""
    desk.at("12:00")
    refused = desk.run('zone add 7010 7013 --id P1 --replay --at "2027-11-10 08:00"', code=2)
    assert "a replay time cannot be in the future" in refused.text and refused.written == []
    desk.run('zone add 7010 7013 --id P1 --replay --at "2026-11-10 08:00"')
    mirror = export_file(desk, tmp_path, "mirror.jsonl")
    assert "The rows match" in Desk(tmp_path / "cloud").at("12:05").run(f"journal import {mirror}").text


def test_a_confirmation_in_the_restores_own_second_is_refused(tmp_path):
    """RESTORE3-7: 'Confirmed' was printed for a confirmation made in the
    restore's second, and the hold stayed on."""
    one = Desk(tmp_path / "one").prepare()
    one.at("09:00").run("note 'before the open'")
    mirror = export_file(one, tmp_path, "mirror.jsonl")
    two = Desk(tmp_path / "two").at("10:05")
    two.run(f"journal import {mirror}")
    refused = two.run("journal confirm --note 'broker shows no fills today'", code=2)
    assert "this same second; confirm again a second later" in refused.text and refused.written == []
    two.now += timedelta(seconds=1)
    assert two.run("journal confirm --note 'broker shows no fills today'").record["type"] == "confirm"
    assert two.at("10:14").check().record["verdict"] == "TRADE"


# --- settings (SETTINGS3-4) -------------------------------------------------


def test_two_changes_of_a_setting_in_one_second_say_which_one_stands(desk):
    """SETTINGS3-4: the second change answered 'max_risk is now $45.00' while
    the engine held $30.00, the stricter of the two."""
    desk.at("08:00")
    assert "max_risk is now $30.00" in desk.run("config set max_risk 30").text
    looser = desk.run("config set max_risk 45")
    assert "max_risk stays $30.00: a stricter value was set in the same second" in looser.text
    assert "$45.00 is recorded but not in force" in looser.text
    assert "risk cap $30.00" in desk.run("status").text


# --- guardrails (GUARDRAILS3-1 .. GUARDRAILS3-8) ----------------------------


def test_the_cost_reserve_holds_when_the_cap_or_a_little_more_is_left(tmp_path):
    """GUARDRAILS3-1: with $50.00 or $52.50 of the daily limit left, the second
    trade was sized 2 MES with no costs kept back, and two stops filled at
    their price ended the day past -$100.00 once the fees were booked."""
    for name, fees, left in (("equal", "2.50", "$50.00"), ("above", None, "$52.50")):
        desk = Desk(tmp_path / name).prepare()
        desk.lose("10:14", "10:20", fees=fees)
        assert f"({left} left)" in desk.run("status").text
        second = desk.at("10:30").check()
        assert second.record["verdict"] == "TRADE" and second.record["sizing"]["contracts"] == 1, second.text
        assert second.record["sizing"]["cost_in_risk"] == 500
        desk.run(f"enter --check {second.record['id']} --fill 7003.75")
        out = desk.at("10:40").run("exit --price 7008.75 --reason stop --fees 2.50")
        realized = re.search(r"realized -\$(\d+)\.(\d\d)", out.text)
        assert int(realized.group(1)) * 100 + int(realized.group(2)) <= 10000, out.text
    # Nothing spent: the plan's formula alone sizes the first trade.
    fresh = Desk(tmp_path / "fresh").prepare()
    first = fresh.at("10:14").check()
    assert first.record["sizing"]["contracts"] == 2 and not first.record["sizing"].get("cost_in_risk")


def test_voiding_a_trade_keeps_the_violations_it_caused_on_the_others(ready):
    """GUARDRAILS3-2: voiding the day's clean first trade after the close made
    its third trade adherent, though the void only corrects the voided one."""
    first = ready.at("10:00").check()
    t1 = ready.run(f"enter --check {first.record['id']} --fill 7003.75")
    ready.at("10:05").run("exit --price 6999.00 --reason manual")
    third_check = ready.at("10:40").check()
    t3 = ready.run(f"enter --check {third_check.record['id']} --fill 7003.75")
    ready.at("10:50").run("exit --price 6980 --reason target")
    ready.at("11:40").run('enter --unapproved --backfill --at "2026-12-21 10:20" --direction short --fill 7003.75 '
                          '--contracts 1 --stop 7008.50')
    ready.run('exit --backfill --at "2026-12-21 10:25" --price 7008.50 --reason stop')
    third = t3.record["trade_id"]
    ready.at("11:45").run(f'review --trade {third} --grade A --adherence Y --note "x"')

    def line(text):
        return next(row for row in text.splitlines() if row.strip().startswith(third))

    assert "VIOLATIONS: day_locked" in line(ready.run("debrief").text)
    voided = ready.run(f'void {t1.record["id"]} --reason "logged twice"')
    assert voided.record["cleared"][third] == ["day_locked"]
    assert "VIOLATIONS: day_locked" in line(ready.run("debrief").text)
    assert "0 yes" in stats_line(ready, "Rule adherence")


def test_a_fill_typed_to_the_minute_is_judged_to_the_end_of_its_minute(desk):
    """GUARDRAILS3-3: a fill typed to the minute was timed at its check, which
    skipped the recheck, so a zone marked in the path seconds after the check
    no longer refused it."""
    desk.prepare()
    desk.now = et("2026-12-21 10:14").replace(second=45)
    checked = desk.check()
    desk.now = et("2026-12-21 10:14").replace(second=50)
    marked = desk.run("zone add 6990 6992 --id MID")
    assert f"Check {checked.record['id']} no longer approves its trade" in marked.text
    desk.at("10:20")
    enter = f'enter --check {checked.record["id"]} --fill 7003.75 --backfill --at'
    refused = desk.run(f'{enter} "2026-12-21 10:14:55"', code=2)
    assert "does not hold on the journal as it stands now" in refused.text and refused.written == []
    # Typed to the minute, timed at the check: the zone marked inside the
    # minute decides, so its second is named and the fill's is asked for.
    refused = desk.run(f'{enter} "2026-12-21 10:14"', code=2)
    assert "the change logged at 10:14:50 ET (zone MID" in refused.text and refused.written == []
    assert "a fill made from then on is refused on its check and goes in with --unapproved" in refused.text
    # Before the zone was marked, the fill stands.
    desk.run(f'enter --check {checked.record["id"]} --fill 7003.75 --backfill --at "2026-12-21 10:14:48"')


def test_an_open_trades_risk_counts_against_the_day_with_one_position_off(ready):
    """GUARDRAILS3-4: with one_position off, the second trade was sized as if
    the open one risked nothing."""
    ready.at("08:05").run("config set one_position off")
    first = ready.at("10:14").check(stop="7008.75")
    ready.run(f"enter --check {first.record['id']} --fill 7003.75")
    assert first.record["sizing"]["contracts"] == 2
    second = ready.at("10:15").check(stop="7008.75")
    assert second.record["verdict"] == "TRADE" and second.record["sizing"]["contracts"] == 1, second.text
    ready.at("10:16").run(f"enter --check {second.record['id']} --fill 7003.75")
    ready.at("10:20")
    for record in records(ready):
        if record["type"] == "entry":
            out = ready.run(f"exit --trade {record['trade_id']} --price 7008.75 --reason stop --fees 2.50")
    realized = re.search(r"realized -\$(\d+)\.(\d\d)", out.text)
    assert int(realized.group(1)) * 100 + int(realized.group(2)) <= 10000, out.text


def test_a_reconciliation_goes_stale_after_an_import_or_a_record_in_its_own_second(desk, tmp_path):
    """GUARDRAILS3-5: a trade brought in by an import after the reconcile, or
    written in the reconcile's own second, left it reading 'matches'."""
    desk.prepare()
    desk.take("10:14")
    desk.at("10:20").run("exit --price 7008.50 --reason stop")
    desk.at("11:45").run("debrief --reconciled yes")
    cloud = Desk(tmp_path / "cloud").at("10:30")
    cloud.run("enter --unapproved --direction long --fill 6985.25 --contracts 1 --stop 6980.50")
    cloud.at("10:35").run("exit --price 6980.50 --reason stop")
    rows = tmp_path / "rows.txt"
    cloud.at("10:40").run(f"journal export --out {rows}")
    desk.at("12:00").run(f"journal import {rows}")
    assert "The journal for this day has changed since" in desk.at("12:05").run("debrief").text
    assert "0 of 1" in stats_line(desk, "reconciled against the broker")

    same = Desk(tmp_path / "same").prepare()
    same.take("10:14")
    same.at("10:20").run("exit --price 7008.50 --reason stop")
    same.at("11:45").run("debrief --reconciled yes")
    same.run('enter --unapproved --backfill --at "2026-12-21 10:40" --direction long --fill 6985.25 --contracts 1 '
             '--stop 6980.50')
    same.run('exit --backfill --at "2026-12-21 10:45" --price 6980.50 --reason stop')
    assert "The journal for this day has changed since" in same.at("11:46").run("debrief").text
    assert "0 of 1" in stats_line(same, "reconciled against the broker")


def test_an_exit_day_is_reconciled_too_with_a_session_or_without(desk, tmp_path):
    """GUARDRAILS3-6: the exit day of a trade carried overnight never counted
    in stats, and on a holiday it could not be reconciled at all."""
    desk.prepare()
    desk.take("10:14")
    desk.at("11:45").run("debrief --reconciled yes")
    desk.at("09:35", "2026-12-22").run("exit --price 7010.00 --reason stop --fees 5.00")
    desk.at("11:45", "2026-12-22")
    assert "1 of 2" in stats_line(desk, "reconciled against the broker")
    desk.run("debrief --date 2026-12-22 --reconciled yes")
    assert "2 of 2" in stats_line(desk, "reconciled against the broker")

    holiday = Desk(tmp_path / "holiday")
    holiday.DAY = "2027-01-15"
    holiday.prepare()
    holiday.take("10:14")
    holiday.at("11:45").run("debrief --reconciled yes")
    holiday.at("10:05", "2027-01-18").run("exit --price 7010.00 --reason stop --fees 5.00")  # MLK Day
    debrief = holiday.at("12:00", "2027-01-18").run("debrief --date 2027-01-18").text
    assert any(line.startswith("Reconcile") for line in debrief.splitlines()), debrief
    holiday.run("debrief --date 2027-01-18 --reconciled yes")
    assert "2 of 2" in stats_line(holiday, "reconciled against the broker")


def test_a_void_and_relog_chain_counts_one_trade(ready):
    """GUARDRAILS3-7: in the chain void T1, T2 relogs T1, void T2, T3 relogs T2,
    T1 was kept as a second, voided trade."""
    t1 = ready.at("10:14").run("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50")
    ready.at("10:20").run("exit --price 7008.50 --reason stop")
    ready.at("11:45").run(f'void {t1.record["id"]} --reason "wrong fill price"')
    t2 = ready.run(f'enter --unapproved --relogs {t1.record["trade_id"]} --direction short --fill 7003.50 '
                   f'--contracts 1 --stop 7008.50 --backfill --at "2026-12-21 10:14"')
    ready.run('exit --backfill --at "2026-12-21 10:20" --price 7008.50 --reason stop')
    ready.at("11:50").run(f'void {t2.record["id"]} --reason "wrong fill price again"')
    ready.run(f'enter --unapproved --relogs {t2.record["trade_id"]} --direction short --fill 7003.75 --contracts 1 '
              f'--stop 7008.50 --backfill --at "2026-12-21 10:14"')
    ready.run('exit --backfill --at "2026-12-21 10:20" --price 7008.50 --reason stop')
    debrief = ready.at("11:55").run("debrief").text
    assert "entry voided" not in debrief
    assert "(0 yes, 1 no, 0 not reviewed)" in stats_line(ready, "Rule adherence")
    assert "unapproved x1" in stats_line(ready, "Recorded violations")


def test_an_admitted_n_follows_a_relog_chain_to_the_trade_that_stands(ready):
    """GUARDRAILS3-7: an N admitted on the first entry of a chain stayed on a
    voided record, and the trade that stands read Y."""
    spare = ready.at("10:10").check()
    c1 = ready.at("10:14").check()
    t1 = ready.run(f"enter --check {c1.record['id']} --fill 7003.75")
    ready.at("10:40").run("exit --price 6980 --reason target")
    ready.at("11:45").run('review --grade B --adherence N --note "entered before the candle closed"')
    ready.run(f'void {t1.record["id"]} --reason "wrong fill"')
    t2 = ready.run(f'enter --check {c1.record["id"]} --fill 7003.50 --backfill --at "2026-12-21 10:14:30"')
    ready.run('exit --price 6980 --reason target --backfill --at "2026-12-21 10:40"')
    ready.at("11:50").run(f'void {t2.record["id"]} --reason "wrong fill again"')
    ready.run(f'enter --check {spare.record["id"]} --relogs {t2.record["trade_id"]} --fill 7003.75 '
              f'--backfill --at "2026-12-21 10:14:30"')
    ready.run('exit --price 6980 --reason target --backfill --at "2026-12-21 10:40"')
    ready.run('review --grade A --adherence Y --note "fine"')
    assert "entry voided" not in ready.run("debrief").text
    assert "(0 yes, 1 no, 0 not reviewed)" in stats_line(ready, "Rule adherence")


def test_the_twin_refusal_says_to_log_the_earlier_exit_first(ready):
    """GUARDRAILS3-8: the refusal offered only --again, which records the
    position as doubled."""
    ready.now = et("2026-12-21 10:14").replace(second=10)
    first = ready.run("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50")
    trade = first.record["trade_id"]
    ready.now = et("2026-12-21 10:14").replace(second=50)
    twin = ready.run("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50", code=2)
    assert f"If {trade} had already closed, log its exit first (exit --trade {trade} --backfill" in twin.text
    ready.run(f'exit --trade {trade} --price 7008.50 --reason stop --backfill --at "2026-12-21 10:14:40"')
    again = ready.run("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50")
    assert again.record["flags"] == ["unapproved"]


# --- documents (DOCS3-1 .. DOCS3-8) -----------------------------------------


def test_a_set_aside_after_the_close_names_the_trades_the_journal_lost(desk, tmp_path):
    """DOCS3-2: a damaged journal set aside after 11:30 and its backup imported
    dropped the day's trade and loss, and the debrief called it a successful
    session."""
    desk.prepare("40")
    backup = tmp_path / "backup.txt"
    desk.at("08:05").run(f"journal export --out {backup}")
    desk.take("10:14")
    desk.at("10:20").run("exit --price 7008.50 --reason stop --fees 2.50")
    with open(desk.home / "journal.jsonl", "a", encoding="utf-8") as handle:
        handle.write('{"v":1,"id":"NT-trunc')
    desk.at("12:00")
    assert desk.run("journal set-aside").record["day_trades"] == 1
    desk.run(f"journal import {backup}")
    debrief = desk.run("debrief").text
    assert "MISSING TRADES" in debrief
    assert "showed 1 trade(s), opened before it was moved, that this one does not account for" in debrief
    assert "successful session" not in debrief
    assert ("showed 1 trade(s), opened before it was moved, that this one does not account for"
            in desk.run("status").text)
    # Logging the trade as it happened clears it.
    desk.run('enter --unapproved --backfill --at "2026-12-21 10:15" --direction short --fill 7003.75 --contracts 1 '
             '--stop 7008.50')
    desk.run('exit --backfill --at "2026-12-21 10:20" --price 7008.50 --reason stop --fees 2.50')
    assert "MISSING TRADES" not in desk.run("debrief").text


def test_a_missing_trade_logged_and_voided_after_the_close_is_accounted_for(desk, tmp_path):
    """DOCS3-2: an entry the damaged file held by mistake can be logged and
    voided, with its reason, once the session has closed."""
    desk.prepare("40")
    backup = tmp_path / "backup.txt"
    desk.at("08:05").run(f"journal export --out {backup}")
    desk.at("10:14").run("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50")
    with open(desk.home / "journal.jsonl", "a", encoding="utf-8") as handle:
        handle.write('{"v":1,"id":"NT-trunc')
    desk.at("10:30").run("journal set-aside")
    desk.run(f"journal import {backup}")
    assert "that this one does not account for" in desk.at("10:31").run("status").text
    entered = desk.run('enter --unapproved --backfill --at "2026-12-21 10:14" --direction short --fill 7003.75 '
                       '--contracts 1 --stop 7008.50')
    refused = desk.run(f"void {entered.record['id']} --reason 'logged on the wrong account'", code=2)
    assert refused.written == []
    desk.at("12:00").run(f"void {entered.record['id']} --reason 'logged on the wrong account'")
    debrief = desk.run("debrief").text
    assert "MISSING TRADES" not in debrief and "logged on the wrong account" in debrief


def test_zone_and_config_name_old_checks_and_a_trade_names_the_checks_it_turns(desk):
    """DOCS3-4: zone add and config set looked only at checks of the last ten
    minutes, and enter and exit never named the checks a trade turned."""
    desk.prepare("40")
    old = desk.at("10:14").check()
    marked = desk.at("10:26").run("zone add 6990 6992 --id M1 --label mid")
    assert f"Check {old.record['id']} no longer approves its trade" in marked.text

    moved = Desk(desk.home.parent / "moved").prepare("40")
    short = moved.at("10:14").check()
    long_ = moved.check(base=LONG)
    entered = moved.at("10:15").run(f"enter --check {short.record['id']} --fill 7003.75")
    assert f"Check(s) {long_.record['id']} no longer approve their trade" in entered.text
    assert short.record["id"] not in entered.text.split("no longer approve")[0].split("Check(s)")[-1]
    # A check run while the position is open is NO TRADE, so only the long
    # check of 10:14, still unused, is named again when the trade closes.
    assert moved.at("10:16").check(base=LONG).record["verdict"] == "NO_TRADE"
    stopped = moved.at("10:18").run("exit --price 7008.50 --reason stop")
    assert f"Check(s) {long_.record['id']} no longer approve their trade" in stopped.text
    assert "closed part or all of a position after them" in stopped.text


def test_a_late_exit_names_a_check_made_after_the_time_it_carries(ready):
    """DOCS3-4: an exit logged late, at a time before a check, turns that check
    too: here its slipped loss leaves less of the daily limit than the check
    sized against."""
    ready.at("08:05").run("config set one_position off")
    first = ready.at("10:00").check()
    ready.run(f"enter --check {first.record['id']} --fill 7003.75 --contracts 1")
    second = ready.at("10:15").check()
    assert second.record["verdict"] == "TRADE" and second.record["sizing"]["contracts"] == 2, second.text
    late = ready.at("10:20").run('exit --price 7015.00 --reason stop --backfill --at "2026-12-21 10:10"')
    assert f"Check {second.record['id']} no longer approves its trade" in late.text
    assert ready.run(f"enter --check {second.record['id']} --fill 7003.75", code=2).written == []


def test_zones_marked_before_a_roll_stop_counting_without_a_contract_on_record(desk):
    """DOCS3-5: with no contract month on record, a zone drawn on the March
    contract was still accepted after the roll to June."""
    desk.at("08:00", "2027-03-12")
    desk.run("config set max_risk 40")
    desk.run("zone add 7010 7013 --id R1 --label resistance")
    desk.run("zone add 6976 6980 --id S1 --label support")
    status = desk.at("08:00", "2027-03-22").run("status").text
    assert "Contract month not set (the front month is MESM7)" in status
    assert "while MESH7 was the front month" in status
    checked = desk.at("10:14", "2027-03-22").check()
    assert checked.record["verdict"] == "NO_TRADE"
    assert "was marked while MESH7 was the front month and no contract month was on record" in checked.detail(2)
    # The same zones on the day they were marked are fine.
    same_day = Desk(desk.home.parent / "same_day").at("08:00", "2027-03-12")
    same_day.run("config set max_risk 40")
    same_day.run("zone add 7010 7013 --id R1 --label resistance")
    same_day.run("zone add 6976 6980 --id S1 --label support")
    assert same_day.at("10:14", "2027-03-12").check().record["verdict"] == "TRADE"


def test_a_day_whose_only_trade_was_voided_reads_zero_opened(ready):
    """DOCS3-6: PLAYBOOK §3.8 quotes 'Trades: 0 opened on this day.' for a
    voided rule-breaking trade; the engine printed 'Trades: 0.'."""
    t1 = ready.at("10:14").run("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50")
    ready.at("10:20").run("exit --price 7008.50 --reason stop")
    ready.at("11:45").run(f'void {t1.record["id"]} --reason "typed on the wrong day"')
    debrief = ready.run("debrief").text
    assert "Trades: 0 opened on this day." in debrief and "successful session" not in debrief


def test_the_confirm_refusal_offers_an_import_only_for_a_readable_file(desk, tmp_path):
    """DOCS3-7: after an in-window set-aside of a damaged journal, the refusal
    suggested importing that file, which fails."""
    desk.prepare()
    backup = tmp_path / "backup.txt"
    desk.at("09:00").run(f"journal export --out {backup}")
    desk.lose("10:14", "10:20")
    with open(desk.home / "journal.jsonl", "a", encoding="utf-8") as handle:
        handle.write('{"v":1,"id":"NT-trunc')
    desk.at("10:22").run("journal set-aside")
    desk.run(f"journal import {backup}")
    refused = desk.at("10:23").run("journal confirm --note x", code=2)
    assert "Log each missing trade as it happened" in refused.text
    assert "import that file" not in refused.text
    assert str(desk.home) in refused.text


def test_an_import_without_a_digest_on_a_weekend_locks_nothing(desk, tmp_path):
    """DOCS3-8: an unvouched import on Saturday printed DAY LOCKED, though no
    session was locked."""
    friday = Desk(tmp_path / "friday")
    friday.DAY = "2026-12-18"
    friday.prepare()
    copy = journal_copy(friday, tmp_path)
    imported = desk.at("08:30", "2026-12-19").run(f"journal import {copy}")
    assert "DAY LOCKED" not in imported.text
    assert desk.at("10:14", "2026-12-21").check().record["verdict"] == "TRADE"
    # The same import on a session day, before the close, locks it.
    monday = Desk(tmp_path / "monday").at("08:30", "2026-12-21")
    assert "DAY LOCKED" in monday.run(f"journal import {copy}").text


def test_every_documented_import_reads_from_the_journal_folder():
    """DOCS3-3: PLAYBOOK §11 printed the forced restore with a relative path,
    read from the repository root."""
    paths = []
    for name in ("futures_copilot/README.md", "futures_copilot/PLAYBOOK.md", ".claude/skills/futures-copilot/SKILL.md"):
        text = (ROOT / name).read_text()
        paths += re.findall(r"python3 -m futures_copilot journal import (\S+)", text)
    assert paths
    for path in paths:
        assert path.startswith(("~/.futures_copilot/", "~/Desktop/")), path
