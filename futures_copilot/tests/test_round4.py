"""Regression tests for the fourth adversarial review: the round-3 changes
checked for what they broke.

Each test names the finding it closes. The scenarios are the reviewers'
reproductions, cut down to what shows the defect.
"""

import json
import re

from futures_copilot.journal import make_record

from .conftest import SHORT, Desk, et
from .test_round2 import export_file, journal_copy
from .test_round3 import records, stats_line


def short_with_stop(ticks):
    """The standard short, entered `ticks` ticks below the 7008.50 stop."""
    entry = 700850 - ticks * 25
    low = entry + 25
    return dict(SHORT, entry=f"{entry / 100:.2f}", trigger_low=f"{low / 100:.2f}", trigger_high="7008",
                trigger_open="7007.75", trigger_close=f"{(low + 25) / 100:.2f}")


def append(desk, *lines):
    with open(desk.home / "journal.jsonl", "a", encoding="utf-8") as handle:
        for record in lines:
            handle.write(json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n")


# --- restores (R4-RESTORE-1 .. 6, R4-GUARDRAILS-1, R4-DOCS-6) ---------------


def test_a_fill_typed_to_the_minute_of_an_in_window_restore_is_held(tmp_path):
    """R4-RESTORE-1, R4-GUARDRAILS-1: a fill typed HH:MM in the minute of both
    the check and a later restore was judged at the check's second, before the
    restore, and logged as approved with no confirmation."""
    one = Desk(tmp_path / "one").prepare()
    one.now = et("2026-12-21 10:14").replace(second=10)
    check_id = one.check().record["id"]
    mirror = export_file(one, tmp_path, "mirror.jsonl")

    def restored(name):
        desk = Desk(tmp_path / name)
        desk.now = et("2026-12-21 10:14").replace(second=30)
        desk.run(f"journal import {mirror}")
        return desk.at("10:16")

    for typed in ("2026-12-21 10:14", "2026-12-21 10:14:45"):
        refused = restored(typed[-8:].replace(":", "")).run(
            f'enter --check {check_id} --fill 7003.75 --backfill --at "{typed}"', code=2)
        assert "that day has not been confirmed with the broker since" in refused.text and refused.written == []
    minute = restored("minute").run(f'enter --check {check_id} --fill 7003.75 --backfill --at "2026-12-21 10:14"',
                                    code=2)
    assert "give its time with seconds" in minute.text
    before = restored("before").run(f'enter --check {check_id} --fill 7003.75 --backfill --at "2026-12-21 10:14:20"')
    assert before.record["approved"] is True


def test_a_fill_typed_to_any_minute_is_held_to_the_end_of_it(tmp_path):
    """The same gap outside the check's minute: a fill typed 10:16 was taken
    at 10:16:00, before a restore at 10:16:30 in that minute."""
    one = Desk(tmp_path / "one").prepare()
    check_id = one.at("10:14").check().record["id"]
    mirror = export_file(one, tmp_path, "mirror.jsonl")
    two = Desk(tmp_path / "two")
    two.now = et("2026-12-21 10:16").replace(second=30)
    two.run(f"journal import {mirror}")
    two.at("10:18")
    refused = two.run(f'enter --check {check_id} --fill 7003.75 --backfill --at "2026-12-21 10:16"', code=2)
    assert "give its time with seconds" in refused.text and refused.written == []
    assert two.run(f'enter --check {check_id} --fill 7003.75 --backfill --at "2026-12-21 10:16:10"').record["approved"]


def test_a_fill_between_a_restore_and_its_confirmation_is_logged_on_its_check(tmp_path):
    """R4-RESTORE-3, R4-DOCS-6: a fill made after an in-window restore was
    refused before the confirmation and still refused after it, with a
    message that sent the trader back to `journal confirm`."""
    one = Desk(tmp_path / "one").prepare()
    check_id = one.at("10:14").check().record["id"]
    mirror = export_file(one, tmp_path, "mirror.jsonl")
    two = Desk(tmp_path / "two").at("10:15")
    two.run(f"journal import {mirror}")
    refused = two.at("10:16").run(f"enter --check {check_id} --fill 7003.75", code=2)
    # R8-DOCS-1: the route is the engine's order, the confirmation after the
    # fills made before the restore.
    assert "then journal confirm, then log this fill on its check" in refused.text
    two.at("10:17").run("journal confirm --note 'broker shows one MES short filled at 10:16'")
    logged = two.at("10:18").run(f'enter --check {check_id} --fill 7003.75 --backfill --at "2026-12-21 10:16"')
    assert logged.record["approved"] is True and logged.record["flags"] == []


def test_missing_trades_count_a_void_and_relog_once(desk, tmp_path):
    """R4-RESTORE-2, R4-RECORDS-1: a restored trade voided and logged again
    counted twice against the set-aside file, so the day unlocked with one of
    its two trades still missing."""
    desk.prepare("40")
    backup = tmp_path / "backup.txt"
    desk.at("08:05").run(f"journal export --out {backup}")
    for opened, closed in (("10:14", "10:20"), ("10:40", "10:45")):
        desk.at(opened).run("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50")
        desk.at(closed).run("exit --price 7008.50 --reason stop")
    assert desk.at("12:00").run("journal set-aside --readable").record["day_trades"] == 2
    desk.run(f"journal import {backup}")
    first = desk.run('enter --unapproved --backfill --at "2026-12-21 10:14" --direction short --fill 7003.50 '
                     '--contracts 1 --stop 7008.50')
    desk.run('exit --backfill --at "2026-12-21 10:20" --price 7008.50 --reason stop')
    desk.at("12:05").run(f"void {first.record['id']} --reason 'typed the wrong fill price'")
    desk.run(f'enter --unapproved --relogs {first.record["trade_id"]} --backfill --at "2026-12-21 10:14" '
             '--direction short --fill 7003.75 --contracts 1 --stop 7008.50')
    desk.run('exit --backfill --at "2026-12-21 10:20" --price 7008.50 --reason stop')
    assert "showed 1 trade(s), opened before it was moved, that this one does not account for" in desk.run("debrief").text
    assert "DAY LOCKED: the journal set aside today" in desk.run("status").text


def test_a_trade_opened_after_a_set_aside_is_not_one_it_counted(desk, tmp_path):
    """R4-RESTORE-2: a trade opened after the set-aside was taken for the one
    the old file held, and the lock cleared. A second set-aside adds it to
    the first one's count (R4-RESTORE-4)."""
    desk.prepare("40")
    backup = tmp_path / "backup.txt"
    desk.at("08:05").run(f"journal export --out {backup}")
    desk.at("10:14").run("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50")
    desk.at("10:20").run("exit --price 7008.50 --reason stop")
    assert desk.at("10:30").run("journal set-aside --readable").record["day_trades"] == 1
    desk.run(f"journal import {backup}")
    desk.at("10:40").run("enter --unapproved --direction long --fill 6985.25 --contracts 1 --stop 6980.50")
    desk.at("10:45").run("exit --price 6980.50 --reason stop")
    assert "DAY LOCKED: the journal set aside today" in desk.at("10:46").run("status").text
    assert desk.at("10:50").run("journal set-aside --readable").record["day_trades"] == 2
    desk.run(f"journal import {backup}")
    refused = desk.at("10:51").run("journal confirm --note 'broker checked'", code=2)
    assert "showed 2 trade(s) opened by 10:50 ET, when it was moved; this journal accounts for 0 of them" in refused.text


def test_the_confirm_refusal_offers_no_import_of_a_file_this_disk_lacks(tmp_path):
    """R4-RESTORE-6: a set-aside record that came back through the mirror
    offered to import a file that exists only on the machine that wrote it."""
    one = Desk(tmp_path / "one").prepare()
    backup = tmp_path / "backup.txt"
    one.at("09:00").run(f"journal export --out {backup}")
    one.lose("10:14", "10:20")
    one.at("10:22").run("journal set-aside --readable")
    one.run(f"journal import {backup}")
    mirror = export_file(one, tmp_path, "mirror.jsonl")
    two = Desk(tmp_path / "two").at("10:30")
    two.run(f"journal import {mirror}")
    refused = two.at("10:31").run("journal confirm --note 'broker checked'", code=2)
    assert "That file is not on this disk: the broker's fills are the record" in refused.text
    assert "import that file" not in refused.text
    # On the machine that holds it, the import is offered.
    assert "import that file" in one.at("10:31").run("journal confirm --note 'broker checked'", code=2).text


def test_an_import_written_in_parts_keeps_its_settings_with_its_entries(tmp_path):
    """R4-RESTORE-5: an import long enough to be written in parts listed the
    settings in one part and the entries in another, so the entries were
    judged on the defaults: here a second overlapping trade read
    position_already_open with one_position off on record."""
    laptop = Desk(tmp_path / "laptop").at("08:00", "2026-12-18")
    laptop.run("config set max_risk 50")
    laptop.run("config set one_position off")
    moment = et("2026-12-18 08:01")
    append(laptop, *(make_record("zone", {"zone_id": f"Q{n}", "low": f"{6000 + n % 900}.00",
                                          "high": f"{6000 + n % 900}.50", "label": "", "contract": None},
                                 at=moment, wall=moment, mode="replay", record_id=f"ZR-{n:06x}")
                     for n in range(2000)))
    laptop.at("10:00", "2026-12-18").run("enter --unapproved --direction short --fill 7003.75 --contracts 1 "
                                         "--stop 7008.50")
    second = laptop.at("10:05", "2026-12-18").run("enter --unapproved --direction short --fill 7004.00 "
                                                  "--contracts 1 --stop 7008.50 --again")
    laptop.at("10:10", "2026-12-18")
    for record in records(laptop):
        if record["type"] == "entry":
            laptop.run(f"exit --trade {record['trade_id']} --price 7008.50 --reason stop")
    trade = second.record["trade_id"]

    def line(desk):
        return [row for row in desk.run("debrief --date 2026-12-18").text.splitlines() if trade in row]

    before = line(laptop.at("12:00", "2026-12-18"))
    cloud = Desk(tmp_path / "cloud").at("08:00", "2026-12-21")
    traces = [record for record in cloud.run(f"journal import {journal_copy(laptop, tmp_path)}").written
              if record["type"] == "import"]
    assert len(traces) > 1
    assert line(cloud) == before and "position_already_open" not in " ".join(before)


# --- guardrails (R4-GUARDRAILS-2 .. 6) --------------------------------------


def test_the_second_trade_fits_the_cap_and_what_is_left_with_costs(tmp_path):
    """R4-GUARDRAILS-2: with $52.50 to $67.50 of the daily limit left, a
    10-tick stop was sized 2 MES where 3 fit the cap and, stopped out with
    estimated costs, what was left."""
    for loss_ticks, wanted in ((24, 3), (36, 3), (38, 2), (20, 4)):
        desk = Desk(tmp_path / f"loss{loss_ticks}").prepare("50")
        desk.at("10:00").run("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7013.50")
        desk.at("10:05").run(f"exit --price {(700375 + loss_ticks * 25) / 100:.2f} --reason manual --fees 2.50")
        checked = desk.at("10:30").check(short_with_stop(10))
        assert checked.record["verdict"] == "TRADE" and checked.record["sizing"]["contracts"] == wanted, checked.text
        left = 10000 - loss_ticks * 125 - 250
        lost = re.search(r"loses \$(\d+)\.(\d\d) of the \$(\d+)\.(\d\d) left", checked.detail(5))
        assert int(lost.group(1)) * 100 + int(lost.group(2)) <= left == int(lost.group(3)) * 100 + int(lost.group(4))


def test_the_cost_reserve_refuses_no_trade_that_fits(tmp_path):
    """R4-GUARDRAILS-2: cap $20.00, 4 ticks of slippage, an 8-tick stop and
    $35.00 left. One contract risks $10.00 and $22.50 with costs, inside both
    limits, but the check refused it; and the fill at its own price read
    over_risk_cap."""
    desk = Desk(tmp_path / "desk").prepare("20")
    desk.at("08:01").run("config set slippage_ticks 4")
    first = desk.at("10:00").check(short_with_stop(8))
    desk.run(f"enter --check {first.record['id']} --fill {first.record['sizing']['entry']}")
    desk.at("10:05").run(f"exit --price {first.record['sizing']['entry']} --reason manual --fees 5.00")
    second = desk.at("10:30").check(short_with_stop(8))
    assert second.record["verdict"] == "TRADE" and second.record["sizing"]["contracts"] == 1, second.text
    assert "loses $22.50 of the $35.00 left under the daily limit" in second.detail(5)
    entered = desk.run(f"enter --check {second.record['id']} --fill {second.record['sizing']['entry']}")
    assert entered.record["flags"] == []


def test_an_open_trade_with_no_stop_leaves_the_daily_limit_unknown(ready):
    """R4-GUARDRAILS-3: with one_position off, a trade open with no stop on
    record counted as risking nothing, and the next one was sized to the
    whole cap."""
    ready.at("08:05").run("config set one_position off")
    open_trade = ready.at("10:14").run("enter --unapproved --direction short --fill 7003.75 --contracts 2")
    blocked = ready.at("10:15").check()
    assert blocked.record["verdict"] == "NO_TRADE"
    assert f"{open_trade.record['trade_id']} is open with no stop recorded" in blocked.detail(5)
    ready.run(f"stop --trade {open_trade.record['trade_id']} --price 7008.75")
    sized = ready.at("10:16").check()
    assert sized.record["verdict"] == "TRADE" and sized.record["sizing"]["contracts"] == 1, sized.text


def test_a_fill_typed_to_the_check_minute_is_measured_on_the_day_at_the_check(desk):
    """R4-GUARDRAILS-4: a fill typed HH:MM, timed at its check, was measured
    against the day at HH:MM:00, when an earlier trade closed before the check
    was still open, and read over_risk_cap."""
    desk.prepare()
    desk.at("08:05").run("config set one_position off")
    desk.at("10:10").run("enter --unapproved --direction short --fill 7003.75 --contracts 2 --stop 7008.50")
    desk.now = et("2026-12-21 10:14").replace(second=20)
    desk.run("exit --price 7005.00 --reason manual --fees 2.50")
    desk.now = et("2026-12-21 10:14").replace(second=45)
    checked = desk.check()
    assert checked.record["sizing"]["contracts"] == 2
    entered = desk.at("10:20").run(f'enter --check {checked.record["id"]} --fill 7003.75 --backfill '
                                   '--at "2026-12-21 10:14"')
    assert entered.record["flags"] == [] and entered.record["fill_notes"] == ["timed_at_check"]


def test_a_relog_that_names_the_first_trade_of_a_chain_counts_once(ready):
    """R4-GUARDRAILS-5: void T1, T2 relogs T1, void T2, T3 relogs T1 counted
    T2 as a second, voided trade."""
    t1 = ready.at("10:14").run("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50")
    ready.at("10:20").run("exit --price 7008.50 --reason stop")
    ready.at("11:45").run(f'void {t1.record["id"]} --reason "wrong fill price"')
    t2 = ready.run(f'enter --unapproved --relogs {t1.record["trade_id"]} --direction short --fill 7003.50 '
                   f'--contracts 1 --stop 7008.50 --backfill --at "2026-12-21 10:14"')
    ready.run('exit --backfill --at "2026-12-21 10:20" --price 7008.50 --reason stop')
    ready.at("11:50").run(f'void {t2.record["id"]} --reason "wrong fill price again"')
    ready.run(f'enter --unapproved --relogs {t1.record["trade_id"]} --direction short --fill 7003.75 --contracts 1 '
              f'--stop 7008.50 --backfill --at "2026-12-21 10:14"')
    ready.run('exit --backfill --at "2026-12-21 10:20" --price 7008.50 --reason stop')
    assert "entry voided" not in ready.at("11:55").run("debrief").text
    assert "(0 yes, 1 no, 0 not reviewed)" in stats_line(ready, "Rule adherence")
    assert "unapproved x1" in stats_line(ready, "Recorded violations")


def test_a_widened_stop_names_the_checks_it_turns(ready):
    """R4-GUARDRAILS-6: an open trade's stop moved away from its entry after a
    check, with one_position off, left less of the daily limit than the check
    sized against, and the fill on that check was still approved."""
    ready.at("08:05").run("config set one_position off")
    first = ready.at("10:14").check(stop="7008.75")
    trade = ready.run(f"enter --check {first.record['id']} --fill 7003.75").record["trade_id"]
    second = ready.at("10:15").check(stop="7008.75")
    assert second.record["verdict"] == "TRADE"
    moved = ready.at("10:16").run(f"stop --trade {trade} --price 7012.50")
    assert f"Check {second.record['id']} no longer approves its trade" in moved.text
    refused = ready.at("10:17").run(f"enter --check {second.record['id']} --fill 7003.75", code=2)
    assert "a stop moved since the check" in refused.text and refused.written == []


# --- records (R4-RECORDS-2, 4, 5) -------------------------------------------


def test_zones_on_an_old_month_say_what_they_block(desk):
    """R4-RECORDS-2: status and the docs said such zones 'stop counting'; they
    make every check UNCLEAR until they are removed before an open, and a
    month recorded inside the window ends that session's trading. R6-DOCS-6:
    only while that month is on record; setting the month back restores them."""
    desk.at("08:00", "2027-03-15")
    desk.run("config set max_risk 50")
    desk.run("zone add 7010 7013 --id R1 --label resistance")
    desk.run("zone add 6976 6980 --id S1 --label support")
    status = desk.run("status").text
    assert "every check is NO TRADE until it is removed before an open" in status and "stop counting" not in status
    inside = desk.at("10:05", "2027-03-15").run("config set contract MESM7").text
    assert "Every check is NO TRADE while this month is on record" in inside
    assert "Setting the month back (config set contract MESH7) makes them usable again." in inside
    assert "Otherwise, before the next open, remove R1, S1 and mark the levels again on this contract." in inside
    assert "rest of this session" not in inside
    before = Desk(desk.home.parent / "before").at("08:00", "2027-03-15")
    before.run("zone add 7010 7013 --id R1 --label resistance")
    assert "Remove them and mark the levels again on this contract before the open." in before.run(
        "config set contract MESM7").text


def test_a_same_second_loosening_says_which_value_waits(desk):
    """R4-RECORDS-4: two loosenings of one setting in one second inside the
    window; the second answered that its own, looser value would take effect
    at the next session, where the stricter one does."""
    desk.prepare("50")
    desk.at("10:00")
    assert "max_risk -> $60.00 is recorded and takes effect at the next session" in desk.run(
        "config set max_risk 60").text
    looser = desk.run("config set max_risk 70").text
    assert ("max_risk -> $70.00 is recorded but will not take effect: $60.00, set in the same second, is stricter "
            "and is the one that takes effect at the next session.") in looser
    assert "risk cap $60.00" in desk.at("08:00", "2026-12-22").run("status").text


def test_a_day_spent_holding_a_carried_trade_is_no_successful_session(desk):
    """R4-RECORDS-5: a holiday whose only record was a stop move of a carried
    trade printed the plan's 0-trade success line."""
    desk.DAY = "2027-01-15"
    desk.prepare()
    _, entered = desk.take("10:14")
    desk.at("11:45").run("debrief --reconciled yes")
    desk.at("10:05", "2027-01-18").run(f"stop --trade {entered.record['trade_id']} --price 7006.00 --reason trail")
    debrief = desk.at("12:00", "2027-01-18").run("debrief --date 2027-01-18").text
    assert "Trades: 0 opened on this day." in debrief and "successful session" not in debrief
    assert "Days with fills or stop moves reconciled against the broker: 1 of 2" in desk.run("stats").text


# --- documents (R4-DOCS-1, 7) -----------------------------------------------


def test_a_replay_record_from_before_the_future_check_still_restores(desk, tmp_path):
    """R4-DOCS-1: a practice zone written, before the engine refused it, with a
    mistyped future year blocked every restore of the journal, --unchecked
    included."""
    desk.at("08:00").run("config set max_risk 40")
    written = et("2026-12-21 08:30")
    append(desk, make_record("zone", {"zone_id": "P1", "low": "7010.00", "high": "7013.00", "label": "",
                                      "contract": None},
                             at=et("2027-11-10 08:00"), wall=written, mode="replay", record_id="ZR-p1"))
    mirror = export_file(desk.at("08:31"), tmp_path, "mirror.jsonl")
    assert "The rows match the digest" in Desk(tmp_path / "cloud").at("12:00", "2026-12-22").run(
        f"journal import {mirror}").text
    Desk(tmp_path / "forced").at("12:00", "2026-12-22").run(f"journal import {mirror} --unchecked")


def test_an_import_that_locks_the_day_still_names_its_newest_row(tmp_path):
    """R4-DOCS-7: the read-back asks about anything changed after the newest
    row imported, but an import that locked the day did not print it."""
    one = Desk(tmp_path / "one").prepare()
    one.at("09:10").run("config set max_risk 30")
    imported = Desk(tmp_path / "two").at("09:15").run(f"journal import {journal_copy(one, tmp_path)}").text
    assert "DAY LOCKED" in imported and "The newest row imported was written 09:10" in imported

