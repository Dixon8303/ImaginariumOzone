"""Regression tests for the second adversarial review.

Each test names the finding it closes. The scenarios are the reviewers'
reproductions, cut down to what shows the defect.
"""

import json

import pytest

from futures_copilot.config import BRIEF_WORD_BUDGET, INSTRUMENTS
from futures_copilot.journal import make_record
from futures_copilot.state import build_state
from futures_copilot.ticks import PriceError, to_ticks, usd_to_cents

from .conftest import LONG, SHORT, Desk, deadline, et

MES = INSTRUMENTS["MES"]


# --- typed numbers (MATH-G2-3, MATH-G2-4) ----------------------------------


@pytest.mark.parametrize("typed", ["7003,75", "7008,50", "1,2,3", "70,03.75", "7_003.75", "7003_75"])
def test_a_comma_or_underscore_typed_for_the_point_is_not_a_price(typed):
    with pytest.raises(PriceError):
        to_ticks(typed, MES)


@pytest.mark.parametrize("typed", ["37,50", "2,50", "1_000", "0,500", "00,500", "0,125"])
def test_a_comma_typed_for_the_point_is_not_an_amount(typed):
    with pytest.raises(PriceError):
        usd_to_cents(typed, "max_risk")


def test_thousands_separators_still_read():
    assert to_ticks("7,003.75", MES) == 28015
    assert to_ticks("$7,003.75", MES) == 28015
    assert usd_to_cents("1,250.00") == 125000
    assert usd_to_cents("12,345") == 1234500 and usd_to_cents("100,000") == 10000000


def test_a_stray_digit_far_past_the_point_is_never_rounded_away():
    with pytest.raises(PriceError, match="tick grid"):
        to_ticks("7003.7500000000000000000000001", MES)
    with pytest.raises(PriceError, match="fraction of a cent"):
        usd_to_cents("50.0000000000000000000000000001", "max_risk")
    assert to_ticks("7003.75000000", MES) == 28015
    assert to_ticks("700375E-2", MES) == 28015


def test_a_huge_negative_exponent_is_refused_at_once():
    with deadline(5):
        with pytest.raises(PriceError):
            to_ticks("1e-1000000000", MES)
        with pytest.raises(PriceError):
            usd_to_cents("1e-1000000000", "fees")


def test_a_decimal_comma_cap_is_refused_and_nothing_is_written(desk):
    result = desk.run("config set max_risk 37,50", code=2)
    assert "is not a number" in result.text
    assert result.written == []
    assert "risk cap not set" in desk.run("status").text


def test_an_exit_typed_with_a_comma_is_refused(ready):
    ready.take("10:14")
    ready.at("10:20")
    result = ready.run("exit --price 7008,50 --reason stop", code=2)
    assert result.written == []
    assert "1 of 2 trades | realized $0.00" in ready.run("status").text


# --- import files (JIO2-11) -------------------------------------------------


def test_an_import_file_with_an_overlong_number_is_refused_not_a_crash(desk, tmp_path):
    long_number = "9" * 5000
    files = {
        "list.json": f"[{long_number}]",
        "rows.json": json.dumps({"values": [
            ["recorded_utc", "session_date", "type", "mode", "summary", "record_json", "journal_digest"],
            ["2026-12-21T13:00:00Z", "2026-12-21", "note", "live", "x", '{"id": ' + long_number + "}", ""],
        ]}),
        "lines.jsonl": '{"x": 1}\n[' + long_number + "]\n",
    }
    for name, text in files.items():
        path = tmp_path / name
        path.write_text(text)
        result = desk.run(f"journal import {path}", code=2)
        assert "ENGINE ERROR" not in result.text
        assert "too long" in result.text
        assert result.written == []


# --- the journal file (JIO2-9, JIO2-5, JIO2-10) -----------------------------


def _zone_add(home, low, results):
    import io
    from futures_copilot.cli import main
    from .conftest import et
    out = io.StringIO()
    code = main(["zone", "add", str(low), str(low + 3), "--json"], now=et("2026-12-21 08:00"), out=out, home=home)
    results.put((code, json.loads(out.getvalue())))


def test_commands_started_together_take_turns(desk):
    import multiprocessing
    desk.prepare()
    context = multiprocessing.get_context("fork")
    results = context.Queue()
    workers = [context.Process(target=_zone_add, args=(desk.home, 7100 + 10 * n, results)) for n in range(6)]
    for worker in workers:
        worker.start()
    answers = [results.get(timeout=60) for _ in workers]
    for worker in workers:
        worker.join(timeout=60)
    assert all(code == 0 for code, _ in answers), [payload["text"] for _, payload in answers]
    ids = [payload["text"].split()[0] for _, payload in answers]
    assert len(set(ids)) == 6, ids
    listed = desk.run("zone list").text
    assert "UNREADABLE" not in listed
    assert all(zone_id in listed for zone_id in ids)


def test_a_held_journal_answers_busy_and_writes_nothing(desk, monkeypatch):
    import fcntl
    import os
    from futures_copilot import journal as journal_module
    desk.prepare()
    monkeypatch.setattr(journal_module, "LOCK_WAIT_SECONDS", 0.2)
    descriptor = os.open(desk.home / journal_module.LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        result = desk.run("zone add 7100 7103", code=2)
    finally:
        os.close(descriptor)
    assert "another command has held the journal" in result.text
    assert result.written == []
    assert "7100.00" not in desk.run("zone list").text


def test_a_journal_saved_without_its_last_line_break_takes_the_next_record_on_a_line_of_its_own(desk):
    desk.prepare()
    path = desk.home / "journal.jsonl"
    path.write_text(path.read_text().rstrip("\n"))
    desk.run("zone add 7100 7103 --id R2")
    lines = path.read_text().splitlines()
    assert len(lines) == 4
    assert all(json.loads(line)["id"] for line in lines)
    assert "R2 7100.00-7103.00" in desk.run("zone list").text


def test_a_large_copy_of_the_journal_restores(desk, tmp_path):
    from futures_copilot.journal import make_record
    from .conftest import et
    moment = et("2026-01-05 08:00")
    lines = []
    for n in range(2000):
        record = make_record("zone", {"zone_id": f"Q{n}", "low": f"{7000 + n}.00", "high": f"{7000 + n}.50",
                                      "label": "", "contract": None},
                             at=moment, wall=moment, mode="live", record_id=f"ZR-{n:06x}")
        lines.append(json.dumps(record))
    copy = tmp_path / "copy.jsonl"
    copy.write_text("\n".join(lines) + "\n")
    desk.at("12:00", "2026-12-26")
    result = desk.run(f"journal import {copy}")
    assert "2000 record(s) added" in result.text
    # The record of the import is written in parts, each small enough for one
    # cell of the mirror (RESTORE3-5).
    traces = [record for record in result.written if record["type"] == "import"]
    assert len(traces) == 2 and [trace["part"] for trace in traces] == [[1, 2], [2, 2]]
    assert sum(len(trace["late"]) for trace in traces) == 2000
    assert "Journal: 2002 records" in desk.run("journal verify").text


# --- the command line (JIO2-7, event --id) ----------------------------------


def _main(home, words, now):
    import io
    from futures_copilot.cli import main
    out = io.StringIO()
    code = main(words, now=now, out=out, home=home)
    return code, out.getvalue()


def test_options_may_come_between_a_commands_words_on_every_python(desk, tmp_path):
    from .conftest import et
    now = et("2026-12-21 08:00")
    code, text = _main(desk.home, ["zone", "add", "--id", "R1", "7010", "7013"], now)
    assert code == 0 and "R1 7010.00-7013.00 marked" in text
    code, text = _main(desk.home, ["event", "add", "--tier", "2", "10:00", "CPI"], now)
    assert code == 0 and "10:00 ET CPI" in text
    code, text = _main(desk.home, ["config", "set", "--json", "max_risk", "50"], now)
    assert code == 0 and json.loads(text)["ok"] is True
    empty = tmp_path / "empty.json"
    empty.write_text("[]")
    code, text = _main(desk.home, ["journal", "import", "--unchecked", str(empty)], now)
    assert code == 0 and "0 record(s) added" in text


def test_a_command_line_that_does_not_parse_answers_in_json_under_json(desk):
    from .conftest import et
    now = et("2026-12-21 08:00")
    code, text = _main(desk.home, ["zone", "add", "7010", "7013", "--hgih", "7014", "--json"], now)
    assert code == 2
    payload = json.loads(text)
    assert payload["ok"] is False and "unrecognized arguments" in payload["text"] and payload["written"] == []
    code, text = _main(desk.home, ["zone", "bogus", "--json"], now)
    assert code == 2 and json.loads(text)["ok"] is False


def test_an_event_keeps_the_id_it_was_given(desk):
    desk.at("08:00")
    assert "NHS registered" in desk.run('event add 10:00 "New Home Sales" --tier 3 --id NHS').text
    assert "NHS 2026-12-21 10:00 ET New Home Sales" in desk.run("event list").text
    desk.run('event add 10:30 "Other" --id nhs', code=2)
    assert "NHS removed" in desk.run("event remove --id NHS").text
    desk.run('event add 10:30 "Again" --id NHS', code=2)


# --- voids, reviews and stop moves (GB2-1, GB2-2, GB2-3, GB2-8, MATH-G2-6, TIME2-1, TIME2-3, DOC2-7) ---

TUESDAY = "2026-12-22"


def _records(desk) -> list:
    return [json.loads(line) for line in (desk.home / "journal.jsonl").read_text().splitlines()]


def test_voiding_yesterdays_entry_cannot_unlock_today(ready):
    """GB2-3, TIME2-1: a trade held overnight and stopped out this morning
    counts against this morning. Its entry is a record of yesterday, but the
    void must still wait for this morning's close."""
    _, entered = ready.take("10:14")
    ready.at("09:35", day=TUESDAY).run("exit --price 7013.75 --reason stop")  # -$100.00: the day locks
    refused = ready.at("09:55", day=TUESDAY).run(f'void {entered.record["id"]} --reason "never happened"', code=2)
    assert "wait until that session has closed" in refused.text
    assert "Tue 2026-12-22 11:30 ET" in refused.text
    assert refused.written == []
    assert "DAY LOCKED" in ready.at("10:00", day=TUESDAY).check().text
    done = ready.at("11:31", day=TUESDAY).run(f'void {entered.record["id"]} --reason "never happened"')
    assert "is void" in done.text
    assert "Voided records for this day: " + entered.record["id"] in ready.run(f"debrief --date {TUESDAY}").text


def test_an_entry_still_open_today_cannot_be_voided_before_todays_close(ready):
    _, entered = ready.take("10:14")
    refused = ready.at("10:05", day=TUESDAY).run(f'void {entered.record["id"]} --reason "typo"', code=2)
    assert "Tue 2026-12-22 11:30 ET" in refused.text
    ready.at("11:31", day=TUESDAY).run(f'void {entered.record["id"]} --reason "typo"')


def test_an_import_cannot_void_an_overnight_trade_before_its_last_session_closes(ready, tmp_path):
    _, entered = ready.take("10:14")
    ready.at("09:35", day=TUESDAY).run("exit --price 7013.75 --reason stop")
    void = make_record("void", {"target": entered.record["id"], "target_type": "entry", "reason": "never happened"},
                       at=et(f"{TUESDAY} 09:55"), wall=et(f"{TUESDAY} 09:55"), mode="live", record_id="V-f00002")
    source = tmp_path / "void.json"
    source.write_text(json.dumps([void]))
    refused = ready.at("12:00", day=TUESDAY).run(f"journal import {source}", code=2)
    assert "before its session closed" in refused.text
    assert refused.written == []


def test_a_relogged_trade_keeps_the_stop_widening_of_the_voided_one(ready):
    """MATH-G2-6: void and re-log on the same check cannot clean a widened stop."""
    checked, entered = ready.take("10:14")
    ready.at("10:16").run("stop --price 7010")
    ready.at("10:20").run("exit --price 7010 --reason stop")
    voided = ready.at("11:45").run(f'void {entered.record["id"]} --reason "wrong fill price"')
    assert "stay on the record: stop_widened" in voided.text
    assert voided.record["violations"] == ["stop_widened"]
    again = ready.run(f'enter --check {checked.record["id"]} --fill 7003.50 --backfill --at "{ready.DAY} 10:14"')
    assert "Carried over from the voided trade it logs again: stop_widened" in again.text
    ready.run(f'exit --price 7010 --reason stop --backfill --at "{ready.DAY} 10:20"')
    reviewed = ready.run('review --grade A --adherence Y --note "fine"')
    assert "Rule adherence: N" in reviewed.text
    debrief = ready.run("debrief").text
    assert "VIOLATIONS: stop_widened" in debrief
    assert "entry voided" not in debrief  # the re-logged trade carries it; it is not counted twice


def test_a_relog_on_a_spare_check_leaves_the_voided_trades_violations_on_the_day(ready):
    """GB2-1: an unapproved trade voided and logged again on an unused check
    still counts as a trade that broke the plan."""
    spare = ready.at("10:10").check()
    taken = ready.at("10:14").run("enter --unapproved --direction short --fill 7003.75 --contracts 2 --stop 7008.50")
    ready.at("10:20").run("exit --price 7008.50 --reason stop")
    ready.at("11:45").run(f'void {taken.record["id"]} --reason "logged it wrong"')
    ready.run(f'enter --check {spare.record["id"]} --fill 7003.75 --backfill --at "{ready.DAY} 10:14"')
    ready.run(f'exit --price 7008.50 --reason stop --backfill --at "{ready.DAY} 10:20"')
    ready.run('review --grade A --adherence Y --note "fine"')
    debrief = ready.run("debrief").text
    assert f"{taken.record['trade_id']}: entry voided" in debrief
    assert "it had broken unapproved" in debrief
    assert "Rule violations: unapproved" in debrief
    stats = ready.run("stats").text
    assert "Rule adherence 50% (1 yes, 1 no" in stats
    assert "Voided trades that had broken a rule: 1" in stats
    assert "unapproved x1" in stats


def test_relogs_names_the_voided_trade_it_logs_again(ready):
    taken = ready.at("10:14").run("enter --unapproved --direction short --fill 7003.75 --contracts 2")
    trade_id = taken.record["trade_id"]
    ready.at("10:20").run("exit --price 7008.50 --reason stop")
    standing = ready.at("11:45").run(
        f'enter --unapproved --relogs {trade_id} --direction short --fill 7003.75 --contracts 2 --stop 7008.50 '
        f'--backfill --at "{ready.DAY} 10:14"', code=2)
    assert "void its entry" in standing.text
    ready.run(f'void {taken.record["id"]} --reason "the stop was resting at 7008.50"')
    wrong = ready.run(f'enter --unapproved --relogs {trade_id} --direction long --fill 7003.75 --contracts 2 '
                      f'--stop 6998 --backfill --at "{ready.DAY} 10:14"', code=2)
    assert "was short MES" in wrong.text
    again = ready.run(f'enter --unapproved --relogs {trade_id} --direction short --fill 7003.75 --contracts 2 '
                      f'--stop 7008.50 --backfill --at "{ready.DAY} 10:14"')
    assert again.record["relogs"] == trade_id
    assert "no_stop" in again.text  # carried over: the voided entry had no stop
    twice = ready.run(f'enter --unapproved --relogs {trade_id} --direction short --fill 7003.75 --contracts 1 '
                      f'--stop 7008.50 --backfill --at "{ready.DAY} 10:15"', code=2)
    assert "already logs" in twice.text


def test_voiding_a_tightening_keeps_the_widening_it_revealed(ready):
    """GB2-2: a stop tightened at 10:16 (logged late) and loosened at 10:18
    was widened. Voiding the 10:16 move afterwards does not undo that."""
    ready.take("10:14")
    ready.at("10:18").run("stop --price 7008")
    tight = ready.at("10:19").run(f'stop --price 7007 --backfill --at "{ready.DAY} 10:16"')
    gone = ready.at("10:22").run(f'void {tight.record["id"]} --reason "never moved it"')
    assert "stay on the record: stop_widened" in gone.text
    ready.at("10:30").run("exit --price 6995 --reason target")
    assert "VIOLATIONS: stop_widened" in ready.at("11:45").run("debrief").text


def test_stop_moves_in_the_same_second_follow_their_chain_whatever_their_ids(ready):
    """GB2-8: two moves stamped with the same second are replayed in the
    order their records chain, never by the random part of their ids."""
    _, entered = ready.take("10:14")
    ready.at("10:16").run("stop --price 7007")
    ready.run("stop --price 7008")
    records = _records(ready)
    first, second = [index for index, record in enumerate(records) if record["type"] == "stop_move"]
    swapped = [dict(record) for record in records]
    swapped[first]["id"], swapped[second]["id"] = swapped[second]["id"], swapped[first]["id"]
    swapped[first], swapped[second] = swapped[second], swapped[first]
    for journal in (records, swapped):
        trade = build_state(journal).trades[entered.record["trade_id"]]
        assert trade.stop == to_ticks("7008", MES)
        assert trade.widened


def test_a_partial_exit_counts_on_its_own_day_when_the_trade_closes_later(ready):
    """TIME2-3: a partial exit on Monday that hits Monday's loss limit locks
    Monday, even when the rest of the trade closes on Tuesday."""
    _, first = ready.take("10:14")
    held = first.record["trade_id"]
    later = ready.at("10:40").run("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50")
    ready.at("10:45").run(f'exit --trade {held} --contracts 1 --price 7023.75 --reason stop '
                          f'--backfill --at "{ready.DAY} 10:20"')  # -$100.00 at 10:20
    ready.at("10:50").run(f"exit --trade {later.record['trade_id']} --price 7008.50 --reason stop")
    ready.at("09:40", day=TUESDAY).run(f"exit --trade {held} --price 7000 --reason target")
    monday = ready.at("11:45", day=TUESDAY).run(f"debrief --date {ready.DAY}").text
    assert "VIOLATIONS: day_locked" in monday
    assert "Realized on this day, by exit date: -$123.75" in monday
    assert "Carried in: " + held in ready.run(f"debrief --date {TUESDAY}").text


def test_a_second_review_cannot_turn_an_admitted_n_into_y(ready):
    """DOC2-7: the grade and the note can be corrected; an N stays N, even
    when the review that said it is voided."""
    trade_id = ready.lose("10:14", "10:20")
    first = ready.at("11:45").run('review --grade B --adherence N --note "chased the entry"')
    ready.at("11:46")
    second = ready.run(f'review --trade {trade_id} --grade A --adherence Y --note "it was fine"')
    assert "Adherence stays N" in second.text
    assert "This review replaces " + first.record["id"] in second.text
    assert 'grade A, adherence N, "it was fine"' in ready.run("debrief").text
    ready.run(f'void {first.record["id"]} --reason "typo"')
    assert "adherence N" in ready.run("debrief").text
    assert "Rule adherence 0% (0 yes, 1 no" in ready.run("stats").text


def test_two_reviews_in_one_second_settle_on_the_more_cautious_whatever_their_ids(ready):
    trade_id = ready.lose("10:14", "10:20")
    ready.at("11:45").run(f'review --trade {trade_id} --grade A --adherence Y --note "fine"')
    late = ready.run(f'review --trade {trade_id} --grade C --adherence N --note "chased"')
    records = _records(ready)
    first, second = [index for index, record in enumerate(records) if record["type"] == "review"]
    swapped = [dict(record) for record in records]
    swapped[first]["id"], swapped[second]["id"] = swapped[second]["id"], swapped[first]["id"]
    for journal in (records, swapped):
        trade = build_state(journal).trades[trade_id]
        assert (trade.review["grade"], trade.review["adherence"], trade.adherent) == ("C", "N", False)
    assert "replaces" in late.text


def test_the_same_fill_logged_twice_in_one_minute_is_refused(ready):
    ready.at("10:14").run("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50")
    twice = ready.run("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50", code=2)
    assert "is the same trade" in twice.text
    assert twice.written == []
    doubled = ready.run("enter --unapproved --again --direction short --fill 7003.75 --contracts 1 --stop 7008.50")
    assert "position_already_open" in doubled.text


# --- an approval is checked again at the fill (group D) ---------------------


def test_a_zone_marked_in_the_path_after_the_check_ends_its_approval(ready):
    """MATH-G2-2, GB2-7: a level marked between the check and the fill stands
    between the entry and the target when the order fills. The zone command
    says at once which approval it ended."""
    checked = ready.at("10:14").check()
    marked = ready.at("10:15").run("zone add 6990 6992 --id MID")
    assert f"Check {checked.record['id']} no longer approves its trade" in marked.text
    assert "first zone in the way: MID at 6992.00" in marked.text
    refused = ready.at("10:16").run(f"enter --check {checked.record['id']} --fill 7003.75", code=2)
    assert "a zone marked, a rule tightened or a stop moved since the check makes it NO TRADE" in refused.text
    assert refused.written == []


def test_a_zone_marked_out_of_the_path_leaves_the_approval_alone(ready):
    checked = ready.at("10:14").check()
    marked = ready.at("10:15").run("zone add 7030 7035 --id FAR")
    assert "no longer approves" not in marked.text
    ready.at("10:16").run(f"enter --check {checked.record['id']} --fill 7003.75")


def test_a_rule_tightened_after_the_check_ends_its_approval(ready):
    checked = ready.at("10:14").check()
    tightened = ready.at("10:15").run("config set max_contracts 1")
    assert f"Check {checked.record['id']} no longer approves its trade" in tightened.text
    refused = ready.at("10:16").run(f"enter --check {checked.record['id']} --fill 7003.75", code=2)
    assert "sizes it 1 MES to 6980.00, not 2 to 6980.00" in refused.text


@pytest.mark.parametrize("fill, risk, flags", [
    ("7003.50", "$60.00", []),                 # the worst acceptable fill, costs included
    ("7003.25", "$62.50", ["over_risk_cap"]),  # one tick past it
])
def test_the_risk_at_the_fill_counts_the_costs_the_size_made_room_for(desk, fill, risk, flags):
    """MATH-G2-1: with size_includes_costs on, the check sizes with the costs
    of a loss. The fill is measured the same way, so slippage past the worst
    fill is caught."""
    desk.at("08:00")
    desk.run("config set max_risk 60")
    desk.run("config set size_includes_costs on")
    desk.run("zone add 7010 7013 --id R1")
    desk.run("zone add 6976 6980 --id S1")
    checked = desk.at("10:14").check()
    assert checked.record["sizing"]["cost_in_risk"] == 500
    assert "Worst acceptable fill 7003.50" in checked.text
    entered = desk.run(f"enter --check {checked.record['id']} --fill {fill}")
    assert f"Risk at this fill: {risk}, estimated costs included (limit $60.00)" in entered.text
    assert entered.record["flags"] == flags


@pytest.mark.parametrize("base, fill, flagged", [
    (SHORT, "7004.25", True),    # above the trigger candle's low 7004.00: it had not broken
    (SHORT, "7004.00", False),   # at the low: one tick of slippage in the trade's favour
    (SHORT, "7003.75", False),   # the break
    (LONG, "6984.75", True),     # below the trigger candle's high 6985.00
    (LONG, "6985.00", False),
    (LONG, "6985.25", False),
])
def test_a_fill_on_the_unbroken_side_of_the_trigger_candle_is_a_violation(ready, base, fill, flagged):
    """MATH-G2-8"""
    _, entered = ready.take("10:14", base, fill=fill)
    assert ("entry_before_break" in entered.record["flags"]) is flagged


def test_an_early_fill_near_the_stop_is_not_a_trade_by_the_rules(ready):
    """MATH-G2-8: the reviewer's case. Filled at 7008.25 the stop is one tick
    away, so the target reads as +113R; it was never the approved trade."""
    _, entered = ready.take("10:14", fill="7008.25")
    assert "entry_before_break" in entered.record["flags"]
    assert "unbroken side of the trigger candle's low (7004.00)" in entered.text
    assert "approved an entry on its break, at 7003.75" in entered.text
    ready.at("10:40").run("exit --price 6980 --reason target")
    stats = ready.at("11:45").run("stats").text
    assert "Rule adherence 0% (0 yes, 1 no, 0 not reviewed) | by the rules n/a" in stats
    assert "entry slippage" not in stats


def test_a_fill_typed_to_the_minute_in_the_checks_minute_takes_the_checks_time(desk):
    """MATH-G2-7: a check at 10:14:45 and a fill backfilled as "10:14". The
    fill cannot have come before the check that approved it."""
    desk.prepare()
    desk.now = et(f"{desk.DAY} 10:14").replace(second=45)
    checked = desk.check()
    check_id = checked.record["id"]
    desk.at("10:40")
    early = desk.run(f'enter --check {check_id} --fill 7003.75 --backfill --at "{desk.DAY} 10:14:30"', code=2)
    assert "was made after this entry time" in early.text and "with seconds" in early.text
    entered = desk.run(f'enter --check {check_id} --fill 7003.75 --backfill --at "{desk.DAY} 10:14"')
    assert entered.record["at"] == checked.record["at"]
    assert entered.record["fill_notes"] == ["timed_at_check"]
    assert f"Logged at 10:14:45 ET, the time of check {check_id}" in entered.text


@pytest.mark.parametrize("typed, refusal", [
    ("--instrument ES", "approved MES, not ES"),
    ("--direction long", "approved a short, not a long"),
    ("--stop 7010", "approved the stop at 7008.50"),
    ("--target 6990", "approved the target 6980.00"),
])
def test_a_typed_value_that_contradicts_the_check_is_refused(ready, typed, refusal):
    """GB2-4: an entry on a check is the trade the check approved."""
    checked = ready.check()
    refused = ready.run(f"enter --check {checked.record['id']} --fill 7003.75 {typed}", code=2)
    assert refusal in refused.text
    assert refused.written == []


def test_typed_values_that_agree_with_the_check_are_accepted(ready):
    checked = ready.check()
    entered = ready.run(f"enter --check {checked.record['id']} --fill 7003.75 --instrument MES "
                        "--direction short --stop 7008.5 --target 6980")
    assert entered.record["flags"] == []


def test_a_check_imported_without_a_digest_cannot_approve_an_earlier_fill(ready, tmp_path):
    """JIO2-8: rows no digest vouches for count from the import. A check that
    arrived that way approves nothing filled before it arrived."""
    source = Desk(tmp_path / "source").prepare()
    checked = source.at("10:14").check()
    rows = tmp_path / "check.json"
    rows.write_text(json.dumps([checked.record]))
    imported = ready.at("11:45").run(f"journal import {rows}")
    assert "1 check(s) came without a digest: they can approve only a fill made from now (11:45 ET) on." in (
        imported.text)
    refused = ready.run(
        f'enter --check {checked.record["id"]} --fill 7003.75 --backfill --at "{ready.DAY} 10:15"', code=2)
    assert "came in with an import at" in refused.text and "--unapproved" in refused.text
    assert refused.written == []


def test_what_is_left_of_the_daily_limit_pays_for_the_costs_of_a_loss(ready):
    """GB2-5: after a -$52.50 loss, $47.50 is left. Two MES risk exactly
    $47.50 to the stop, so a second stop-out with its fees would take the day
    past the -$100.00 limit. The size keeps the costs back."""
    first, _ = ready.take("10:14")
    assert "cost_in_risk" not in first.record["sizing"]
    ready.at("10:20").run("exit --price 7008.50 --reason stop --fees 5.00")
    checked = ready.at("10:40").check()
    assert checked.record["sizing"]["contracts"] == 1
    assert checked.record["sizing"]["cost_in_risk"] == 500
    assert "$5.00 per contract kept back for estimated costs" in checked.detail(5)


def test_manage_remembers_that_plus_one_r_was_reached(ready):
    """MATH-G2-9: +1R at 6999.00 is reached at 10:18 and price pulls back. The
    break-even rule still applies, and no trail is offered behind the entry."""
    ready.take("10:14")
    reached = ready.at("10:18").run("manage --price 6998")
    assert reached.text.splitlines()[1] == "MOVE THE STOP TO ENTRY (7003.75) NOW. +1R has been reached."
    assert [record["type"] for record in reached.written] == ["mark"]
    pulled_back = ready.at("10:19").run("manage --price 7001")
    assert "MOVE THE STOP TO ENTRY (7003.75) NOW. +1R has been reached at 10:18 ET." in pulled_back.text
    assert "Do not move it early" not in pulled_back.text
    assert pulled_back.written == []
    behind = ready.run("manage --price 7001 --behind 7005").text
    assert "the stop goes to the entry (7003.75)" in behind and "TRAIL" not in behind
    ready.run("stop --price 7003.75 --reason breakeven")
    assert "MOVE THE STOP" not in ready.run("manage --price 7001").text


def test_manage_takes_the_best_price_reached_between_two_looks(ready):
    ready.take("10:14")
    told = ready.at("10:19").run("manage --price 7001 --best 6998.75")
    assert "MOVE THE STOP TO ENTRY (7003.75) NOW. +1R has been reached at 10:19 ET." in told.text
    assert [record["type"] for record in told.written] == ["mark"]
    worse = ready.run("manage --price 7001 --best 7002", code=2)
    assert "is worse than the price now" in worse.text


def test_the_brief_stays_inside_its_budget_with_a_long_release_name(ready):
    """MATH-G2-5: a release name is typed text, and the brief quotes it."""
    ready.at("08:00").run("config set news_blackout on")
    name = " ".join(f"word{index}" for index in range(140))
    ready.run(f'event add --tier 1 10:15 "{name}"')
    checked = ready.at("10:14").check()
    assert checked.headline == "NO TRADE — NEWS BLACKOUT"
    assert len(checked.brief.split()) <= BRIEF_WORD_BUDGET
    assert "- BLOCKED: no new entry from 10:05 to 10:30 ET: word0 word1" in checked.brief


# --- restores: settings, zone ids, the mirror, the window (group E) ------------


def journal_copy(desk, tmp_path, name="copy.jsonl"):
    """A plain copy of the journal file: a restore source with no digest."""
    path = tmp_path / name
    path.write_text((desk.home / "journal.jsonl").read_text())
    return path


def export_file(desk, tmp_path, name, after=None):
    """The mirror rows `journal export` prints, as a file to import."""
    path = tmp_path / name
    extra = f" --after {after}" if after else ""
    path.write_text(desk.run(f"journal export{extra}").text + "\n")
    return path


def last_id(path) -> str:
    return json.loads(json.loads(path.read_text().splitlines()[-1])[5])["id"]


def test_an_old_setting_restored_without_a_digest_cannot_overrule_a_newer_one(tmp_path):
    """JIO2-3: Friday's $100, brought in on Monday from a copy without a
    digest, came before the $40 typed on Monday. The $40 stands, on Monday and
    after: an unvouched record starts at its import but keeps its place."""
    friday = Desk(tmp_path / "laptop").at("08:00", "2026-12-18")
    friday.run("config set max_risk 100")
    copy = journal_copy(friday, tmp_path)
    monday = Desk(tmp_path / "container").at("08:00", "2026-12-21")
    monday.run("config set max_risk 40")
    restored = monday.at("08:05", "2026-12-21").run(f"journal import {copy}")
    assert restored.record["checked"] == "none" and len(restored.record["late"]) == 1
    assert "risk cap $40.00" in monday.at("08:06", "2026-12-21").run("status").text
    assert "risk cap $40.00" in monday.at("08:00", "2026-12-22").run("status").text


def test_a_restore_on_a_day_off_does_not_raise_the_cap_for_the_next_session(tmp_path):
    """JIO2-3, the variant with no lock: the import is made on a Sunday, so
    nothing locks Monday. Monday's check sizes to the trader's $40."""
    friday = Desk(tmp_path / "laptop").at("08:00", "2026-12-18")
    friday.run("config set max_risk 100")
    copy = journal_copy(friday, tmp_path)
    sunday = Desk(tmp_path / "container").at("18:00", "2026-12-20")
    for command in ("config set max_risk 40", "zone add 7010 7013 --id R1", "zone add 6976 6980 --id S1"):
        sunday.run(command)
    sunday.at("18:05", "2026-12-20").run(f"journal import {copy}")
    checked = sunday.at("10:14", "2026-12-21").check()
    assert checked.record["verdict"] == "TRADE" and checked.record["sizing"]["contracts"] == 1


def test_a_trade_restored_without_a_digest_is_judged_on_its_own_journal(tmp_path):
    """JIO2-2: an approved ES trade, made under the source journal's phase and
    cap, is restored from a plain copy. It must not turn into a violation of
    the default settings the new journal had."""
    source = Desk(tmp_path / "source").at("08:00", "2026-12-18")
    for command in ("config set max_risk 500", "config set phase LIVE_EMINI", "zone add 7010 7013 --id R1",
                    "zone add 6976 6980 --id S1"):
        source.run(command)
    checked = source.at("10:20", "2026-12-21").check(instrument="ES")
    assert checked.headline == "TRADE VALID — SHORT 2 ES"
    entered = source.run(f"enter --check {checked.record['id']} --fill 7003.75")
    source.at("10:40", "2026-12-21").run("exit --price 6990 --reason target")
    copy = journal_copy(source, tmp_path)
    fresh = Desk(tmp_path / "new").at("12:00", "2026-12-21")
    restored = fresh.run(f"journal import {copy}")
    assert restored.record["unvouched_entries"] == [entered.record["id"]]
    debrief = fresh.run("debrief --date 2026-12-21").text
    assert "| approved" in debrief and "Rule violations: none recorded" in debrief
    assert "VIOLATIONS" not in debrief


def test_an_import_record_cannot_claim_rows_that_arrive_after_it(desk, tmp_path):
    """JIO2-2, the walk-around: a hand-made import record naming the sheet's
    settings as late is imported first, then the sheet itself. The second
    import is refused: a record cannot arrive after the import that says it
    brought it in."""
    desk.prepare()
    sheet = export_file(desk, tmp_path, "sheet.jsonl")
    setting = next(json.loads(json.loads(line)[5])["id"] for line in sheet.read_text().splitlines()
                   if json.loads(line)[2] == "config")
    forged = make_record("import", {"added": 1, "checked": "none", "digest": "0" * 12, "note": "", "late": [setting]},
                         at=et("2026-12-21 11:00"), wall=et("2026-12-21 11:00"), mode="live", record_id="IM-f00001")
    rows = tmp_path / "forged.json"
    rows.write_text(json.dumps([forged]))
    fresh = Desk(tmp_path / "new").at("12:00")
    fresh.run(f"journal import {rows}")
    refused = fresh.run(f"journal import {sheet}", code=2)
    assert f"IM-f00001, already in this journal, says it brought {setting} in" in refused.text
    assert refused.written == []


def test_a_zone_marked_before_a_restore_does_not_block_it(tmp_path):
    """JIO2-1: a zone given no id gets a random one, so one marked in a fresh
    container before the restore cannot take the id of a zone in the rows."""
    friday = Desk(tmp_path / "old").at("08:00", "2026-12-18")
    friday.run("zone add 7010 7013")
    friday.run("zone add 6976 6980")
    sheet = export_file(friday, tmp_path, "sheet.jsonl")
    monday = Desk(tmp_path / "new").at("08:00", "2026-12-21")
    monday.run("zone add 7020 7023")
    restored = monday.at("08:05", "2026-12-21").run(f"journal import {sheet}")
    assert restored.text.startswith("2 record(s) added")
    assert len(monday.run("zone list").text.splitlines()) == 3


def test_a_clash_of_chosen_zone_ids_names_the_way_out(tmp_path):
    """JIO2-1: the trader chose the same id in both journals. The refusal says
    how to restore anyway; set-aside now moves a journal that reads, when
    asked, and nothing is deleted."""
    friday = Desk(tmp_path / "old").at("08:00", "2026-12-18")
    friday.run("zone add 7010 7013 --id R1")
    sheet = export_file(friday, tmp_path, "sheet.jsonl")
    monday = Desk(tmp_path / "new").at("08:00", "2026-12-21")
    monday.run("zone add 7020 7023 --id R1")
    refused = monday.run(f"journal import {sheet}", code=2)
    assert "marks a second zone with the id R1" in refused.text and "journal set-aside --readable" in refused.text
    assert "add --readable" in monday.run("journal set-aside", code=2).text
    moved = monday.run("journal set-aside --readable")
    assert "The journal is kept as" in moved.text and moved.record["type"] == "set_aside"
    assert [path.name for path in monday.home.iterdir() if path.name.startswith("journal.set-aside-")]
    monday.run(f"journal import {sheet}")
    assert monday.run("zone list").text.startswith("R1 7010.00-7013.00")


def test_export_after_includes_what_an_earlier_restore_brought_in(tmp_path):
    """JIO2-4: a laptop copy restored first, then the sheet. Export --after the
    sheet's last row must include the laptop's records, which sit above the
    sheet's rows with older times, or the sheet never matches its digest."""
    laptop = Desk(tmp_path / "laptop").at("08:00", "2026-12-17")
    laptop.run("config set max_risk 50")
    laptop.at("10:00", "2026-12-17").run("enter --unapproved --direction short --fill 7003.75 --contracts 1 "
                                          "--stop 7008.50")
    laptop.at("10:05", "2026-12-17").run("exit --price 7008.50 --reason stop")
    backup = export_file(laptop, tmp_path, "laptop.jsonl")
    friday = Desk(tmp_path / "sheet").at("08:00", "2026-12-18")
    friday.run("zone add 7010 7013 --id R1")
    sheet = export_file(friday, tmp_path, "sheet.jsonl")

    container = Desk(tmp_path / "container").at("07:50", "2026-12-21")
    container.run(f"journal import {backup}")
    second = container.at("07:55", "2026-12-21").run(f"journal import {sheet}")
    assert "This journal also holds 4 record(s) the rows did not" in second.text
    rows = export_file(container, tmp_path, "rows.jsonl", after=last_id(sheet))
    types = [json.loads(line)[2] for line in rows.read_text().splitlines()]
    assert sorted(types) == ["config", "entry", "exit", "import", "import"]

    mirror = tmp_path / "mirror.jsonl"
    mirror.write_text(sheet.read_text() + rows.read_text())
    third = Desk(tmp_path / "third").at("08:30", "2026-12-21")
    assert third.run(f"journal import {mirror}").text.splitlines()[1] == "The rows match the digest written with them."


def test_a_restore_inside_the_window_waits_for_the_traders_word(desk, tmp_path):
    """DOC2-2: a mirror missing its newest rows still matches its own digest.
    A restore made inside the window holds every approval until the trader has
    checked the broker and logged what is missing."""
    desk.prepare()
    sheet = export_file(desk, tmp_path, "sheet.jsonl")
    fresh = Desk(tmp_path / "new").at("10:05")
    restored = fresh.run(f"journal import {sheet}")
    assert "RESTORED AT 10:05 ET, INSIDE THE WINDOW" in restored.text
    assert "The newest row imported was written 08:00 ET." in restored.text
    blocked = fresh.at("10:14").check()
    assert blocked.headline == "NO TRADE — RESTORED: CONFIRM TODAY WITH THE BROKER"
    # The fill the mirror never got is logged, then the trader confirms.
    fresh.run('enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50 '
              f'--backfill --at "{fresh.DAY} 09:50"')
    fresh.run(f'exit --price 7008.50 --reason stop --backfill --at "{fresh.DAY} 09:55"')
    confirmed = fresh.at("10:16").run("journal confirm --note 'broker shows one MES short, stopped'")
    assert confirmed.record["type"] == "confirm" and "Today, as the journal holds it:" in confirmed.text
    assert "RESTORED" not in fresh.run("status").text
    assert fresh.at("10:17").check().record["verdict"] == "TRADE"
    # A second restore inside the window needs a second word. (An import that
    # adds nothing changes nothing, and is no restore.)
    desk.at("10:29").run('note "written in the other container"')
    fresh.at("10:30").run(f"journal import {export_file(desk, tmp_path, 'again.jsonl')}")
    assert "RESTORED AT 10:30 ET" in fresh.run("status").text


def test_a_confirmation_cannot_be_given_early_or_brought_in(desk, tmp_path):
    desk.prepare()
    assert "no restore made inside today's window" in desk.at("10:00").run("journal confirm", code=2).text
    sheet = export_file(desk, tmp_path, "sheet.jsonl")
    fresh = Desk(tmp_path / "new").at("10:05")
    fresh.run(f"journal import {sheet}")
    backfilled = fresh.at("10:06").run(f'journal confirm --backfill --at "{fresh.DAY} 10:05"', code=2).text
    assert "cannot be backfilled" in backfilled
    # A confirmation copied in with the rows is older than the restore that
    # brings it: it vouches for nothing.
    fresh.at("10:07").run("journal confirm")
    copy = export_file(fresh, tmp_path, "with_confirm.jsonl")
    third = Desk(tmp_path / "third").at("10:20")
    third.run(f"journal import {copy}")
    assert third.check().headline == "NO TRADE — RESTORED: CONFIRM TODAY WITH THE BROKER"


def test_setting_a_journal_aside_inside_the_window_counts_as_a_restore(ready, tmp_path):
    """DOC2-3: setting the journal aside and importing an older backup must not
    wipe a day silently. The move leaves a record, and the day waits for the
    trader's word."""
    backup = export_file(ready.at("09:00"), tmp_path, "backup.jsonl")
    ready.lose("10:14", "10:20")
    moved = ready.at("10:25").run("journal set-aside --readable")
    assert "RESTORED AT 10:25 ET, INSIDE THE WINDOW" in moved.text
    ready.run(f"journal import {backup}")
    answer = ready.at("10:30").check()
    # The loss went with the file set aside: the day stays locked until it is
    # logged again, and the restore waits for the trader's word.
    assert answer.headline == "NO TRADE — DAY LOCKED"
    assert ("showed 1 trade(s), opened before it was moved, that this one does not account for"
            in answer.text)
    assert "RESTORED AT 10:25 ET, INSIDE THE WINDOW" in ready.run("status").text


def test_a_restore_before_the_open_says_how_old_its_newest_row_is(desk, tmp_path):
    desk.prepare()
    sheet = export_file(desk, tmp_path, "sheet.jsonl")
    fresh = Desk(tmp_path / "new").at("08:00", "2026-12-22")
    restored = fresh.run(f"journal import {sheet}").text
    assert "RESTORED" not in restored
    assert "The newest row imported was written Mon Dec 21 08:00 ET. Log any fill" in restored


# --- the broker check of a day with a carried-in exit (GB2-6, TIME2-2) ---------


def overnight(desk):
    """Monday 11:00: an approved short, held past the close."""
    desk.prepare()
    _, entered = desk.take("11:00")
    return entered.record["trade_id"]


def test_a_reconciliation_goes_stale_when_a_carried_in_exit_changes(desk):
    trade = overnight(desk)
    desk.at("12:00").run("debrief --date 2026-12-21 --reconciled yes")
    tuesday = "2026-12-22"
    stopped = desk.at("09:40", tuesday).run(f"exit --trade {trade} --price 7008.50 --reason stop")
    desk.at("12:00", tuesday).run(f"debrief --date {tuesday} --reconciled yes")
    void = desk.at("13:00", tuesday).run(f"void {stopped.record['id']} --reason 'wrong price'").record
    relogged = desk.at("13:01", tuesday).run(f'exit --trade {trade} --price 7013.75 --reason stop '
                                              f'--backfill --at "{tuesday} 09:40"').record
    debrief = desk.run(f"debrief --date {tuesday}").text
    assert f"The journal for this day has changed since ({', '.join(sorted([void['id'], relogged['id']]))})" in debrief
    # Monday's broker check is untouched: nothing dated Monday changed.
    assert "has changed since" not in desk.run("debrief --date 2026-12-21").text


def test_a_day_with_only_a_carried_in_loss_is_not_called_a_successful_session(desk):
    trade = overnight(desk)
    tuesday = "2026-12-22"
    desk.at("09:40", tuesday).run(f"exit --trade {trade} --price 7013.75 --reason stop")
    debrief = desk.at("12:00", tuesday).run(f"debrief --date {tuesday}").text.splitlines()
    assert "Trades: 0 opened on this day." in debrief
    assert not any("successful session" in line for line in debrief)
    assert "Realized on this day, by exit date: -$100.00. The daily loss limit counts this figure." in debrief
    assert any(line.startswith("The day hit its loss limit (-$100.00 against -$100.00) on a trade carried in")
               for line in debrief)
    assert any("and the 1 carried-in exit(s) above" in line for line in debrief)


# --- the settings look-up gives the same answer, faster (JIO2-6) ----------------


def test_the_fast_settings_look_up_matches_the_plain_one():
    """settings_at bisects over the records sorted by when they start and
    reuses what came before the session. It must answer exactly what reading
    every record does, on journals with records made in the same second,
    in session and after the close, and brought in without a digest."""
    import random
    from datetime import timedelta

    from futures_copilot.market_calendar import session_at
    from futures_copilot.schema import parse_iso
    from futures_copilot.state import config_start, resolve_settings, settings_at

    keys = [("max_risk", lambda r: r.randint(1, 12) * 1000), ("one_position", lambda r: r.random() < 0.5),
            ("max_contracts", lambda r: r.randint(0, 3)), ("phase", lambda r: r.choice(["DEMO", "LIVE_MICRO",
                                                                                     "LIVE_EMINI"]))]
    first = et("2026-12-18 07:00")
    rng = random.Random(20261225)
    mismatches = 0
    for journal in range(40):
        records, moments = [], []
        for number in range(rng.randint(1, 30)):
            moment = first + timedelta(minutes=rng.choice([0, 0, 30, 150, 155, 240, 600, 1440]) * rng.randint(0, 4))
            moments.append(moment)
            key, value = rng.choice(keys)
            records.append(make_record("config", {"key": key, "value": value(rng)}, at=moment, wall=moment,
                                       mode="live", record_id=f"S-{journal:02d}{number:04d}"))
        held = [record["id"] for record in records if rng.random() < 0.3]
        if held:
            made = max(moments) + timedelta(minutes=rng.choice([1, 90, 200]))
            records.append(make_record("import", {"added": len(records), "checked": "none", "digest": "0" * 12,
                                                  "note": "", "late": held},
                                       at=made, wall=made, mode="live", record_id=f"IM-{journal:04d}"))
        state = build_state(records)
        for _ in range(60):
            moment = first + timedelta(minutes=rng.randint(0, 6 * 1440))
            open_at = session_at(moment).open_at
            plain, _ = resolve_settings(state.config_records, now=moment, open_at=open_at, frozen=True)
            mismatches += settings_at(state, "live", moment) != plain
            counted = [record for record in state.config_records
                       if max(parse_iso(record["wall"]), config_start(record)) <= moment]
            replayed, _ = resolve_settings(counted, now=moment, open_at=None, frozen=False)
            mismatches += settings_at(state, "replay", moment, moment) != replayed
    assert mismatches == 0


def test_a_confirmation_is_refused_while_trades_the_moved_journal_showed_are_missing(ready, tmp_path):
    """DOC2-3: the journal set aside held today's losing trade; the backup put
    back does not. The trader's word is refused until the trade is logged."""
    backup = export_file(ready.at("09:00"), tmp_path, "backup.jsonl")
    ready.lose("10:14", "10:20")
    moved = ready.at("10:25").run("journal set-aside --readable")
    assert moved.record["day_trades"] == 1
    ready.run(f"journal import {backup}")
    refused = ready.at("10:26").run("journal confirm", code=2).text
    assert "showed 1 trade(s) opened by 10:25 ET, when it was moved; this journal accounts for 0 of them" in refused
    ready.run(f'enter --unapproved --direction short --fill 7003.75 --contracts 2 --stop 7008.50 '
              f'--backfill --at "{ready.DAY} 10:14"')
    ready.run(f'exit --price 7008.50 --reason stop --backfill --at "{ready.DAY} 10:20"')
    assert ready.at("10:27").run("journal confirm").record["type"] == "confirm"
