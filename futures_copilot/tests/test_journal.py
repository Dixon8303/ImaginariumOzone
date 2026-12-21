"""The journal: private, append-only, fail-closed and restorable."""

import io
import json
import os
import stat

import pytest

from futures_copilot.cli import main
from futures_copilot.journal import HOME_ENV, MAX_RECORD_CHARS, Journal, JournalError, digest, make_record

from .conftest import Desk, et

REQUIRED = ("v", "id", "type", "mode", "at", "wall", "session_date")


def lines_of(desk) -> list:
    return (desk.home / "journal.jsonl").read_text().splitlines()


def a_full_day(desk) -> Desk:
    """A prepared day with one closed, reviewed trade."""
    desk.prepare()
    desk.lose("10:14", "10:20")
    desk.at("11:45").run('review --grade B --adherence Y --note "wait for the close"')
    return desk


# --- what is on disk ------------------------------------------------------------


def test_one_record_per_line_readable_only_by_the_owner(ready):
    path = ready.home / "journal.jsonl"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    records = [json.loads(line) for line in lines_of(ready)]
    assert [record["type"] for record in records] == ["config", "zone", "zone"]
    for record in records:
        assert all(key in record for key in REQUIRED)


def test_a_record_carries_the_rule_clock_and_the_real_clock(ready):
    ready.at("11:50")
    logged = ready.run(
        'enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50 '
        '--backfill --at "2026-12-21 10:05"')
    assert logged.record["at"] == "2026-12-21T15:05:00Z"
    assert logged.record["wall"] == "2026-12-21T16:50:00Z"
    assert logged.record["backfilled"] is True


def test_the_journal_folder_comes_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv(HOME_ENV, str(tmp_path / "elsewhere"))
    assert Journal().path == tmp_path / "elsewhere" / "journal.jsonl"
    monkeypatch.delenv(HOME_ENV)
    assert Journal().path.parent.name == ".futures_copilot"


def test_a_payload_cannot_overwrite_the_envelope():
    with pytest.raises(ValueError):
        make_record("note", {"id": "mine"}, at=et("2026-12-21 10:00"), wall=et("2026-12-21 10:00"), mode="live")
    with pytest.raises(ValueError):
        make_record("note", {}, at=et("2026-12-21 10:00"), wall=et("2026-12-21 10:00"), mode="paper")


def test_options_work_before_or_after_the_command(ready):
    def run(argv):
        out = io.StringIO()
        code = main(argv, now=ready.now, out=out)
        return code, out.getvalue()

    home = str(ready.home)
    before = run(["--json", "--home", home, "status"])
    after = run(["status", "--home", home, "--json"])
    assert before == after and before[0] == 0
    assert "risk cap $50.00" in json.loads(before[1])["text"]

    replayed = run(["--replay", "--at", "2026-12-18 10:00", "--home", home, "status"])
    assert "[REPLAY CLOCK]" in replayed[1]
    assert run(["status", "--home", home, "--replay", "--at", "2026-12-18 10:00"]) == replayed


def test_plain_output_names_what_was_written(ready):
    out = io.StringIO()
    main(["note", "felt rushed", "--home", str(ready.home)], now=ready.now, out=out)
    text = out.getvalue()
    assert text.startswith("Noted.\n[journal +1: NT-")


# --- fail closed ----------------------------------------------------------------


def corrupt_with(desk, how: str) -> None:
    path = desk.home / "journal.jsonl"
    lines = path.read_text().splitlines()
    first = json.loads(lines[0])
    if how == "garbage":
        lines.append("this is not json")
    elif how == "blank line":
        lines.insert(1, "")
    elif how == "cut short":
        lines[-1] = lines[-1][: len(lines[-1]) // 2]
    elif how == "missing key":
        first.pop("wall")
        lines[0] = json.dumps(first)
    elif how == "repeated id":
        lines.append(lines[0])
    elif how == "unknown mode":
        first["mode"] = "paper"
        lines[0] = json.dumps(first)
    elif how == "bad time":
        first["at"] = "yesterday"
        lines[0] = json.dumps(first)
    elif how == "not a record":
        lines.append("[1, 2, 3]")
    path.write_text("\n".join(lines) + "\n")


@pytest.mark.parametrize("how", ["garbage", "blank line", "cut short", "missing key", "repeated id",
                                 "unknown mode", "bad time", "not a record"])
def test_nothing_is_approved_when_the_journal_cannot_be_trusted(ready, how):
    corrupt_with(ready, how)
    before = lines_of(ready)
    for command in ("status", "check --direction short --entry 7003.75 --stop 7008.50", "stats", "debrief"):
        refused = ready.run(command, code=2)
        assert refused.text.startswith("**NO TRADE — JOURNAL UNREADABLE**")
        assert refused.written == []
    assert lines_of(ready) == before


def test_an_empty_journal_is_not_an_error(desk):
    assert "Journal: empty" in desk.run("status").text
    assert desk.run("journal tail").text == "The journal is empty."
    assert desk.run("journal export").text == "Nothing to export."
    assert not (desk.home / "journal.jsonl").exists()  # reading creates nothing


# --- corrections are appended, never edited ----------------------------------------


def test_a_void_cancels_a_record_without_deleting_it(desk):
    a_full_day(desk)
    entry_id = next(json.loads(line)["id"] for line in lines_of(desk) if '"type":"entry"' in line)
    before = lines_of(desk)
    assert "Trades: 1" in desk.run("debrief").text

    voided = desk.run(f'void {entry_id} --reason "logged twice"')
    assert voided.text == f"{entry_id} (entry) is void: logged twice"
    assert lines_of(desk)[: len(before)] == before  # nothing was rewritten
    assert len(lines_of(desk)) == len(before) + 1
    assert "Trades: 0" in desk.run("debrief").text
    assert "Voided entries: 1" in desk.run("stats").text


def test_the_days_count_cannot_shrink_while_the_window_is_open(ready):
    _, entered = ready.take("10:14")
    refused = ready.at("10:20").run(f'void {entered.record["id"]} --reason "changed my mind"', code=2)
    assert "wait until that session has closed" in refused.text
    ready.run("exit --price 7008.50 --reason stop")
    exit_id = json.loads(lines_of(ready)[-1])["id"]
    assert "wait until that session has closed" in ready.run(f'void {exit_id} --reason typo', code=2).text
    ready.at("11:31").run(f'void {exit_id} --reason "wrong price"')
    assert "Open: " in ready.run("status").text  # the trade is open again, to be closed correctly


def test_what_a_void_refuses(ready):
    checked = ready.check()
    entered = ready.run(f"enter --check {checked.record['id']} --fill 7003.75")
    cap_id = json.loads(lines_of(ready)[0])["id"]
    zone_id = json.loads(lines_of(ready)[1])["id"]
    ready.at("11:40")
    assert "cannot be voided" in ready.run(f"void {cap_id} --reason x", code=2).text
    assert "cannot be voided" in ready.run(f"void {zone_id} --reason x", code=2).text
    assert "void the entry first" in ready.run(f"void {checked.record['id']} --reason x", code=2).text
    assert "no record" in ready.run("void C-000000 --reason x", code=2).text
    assert "needs a reason" in ready.run(f'void {entered.record["id"]} --reason " "', code=2).text
    ready.run(f'void {entered.record["id"]} --reason "never filled"')
    assert "already void" in ready.run(f'void {entered.record["id"]} --reason again', code=2).text
    ready.run(f"void {checked.record['id']} --reason \"entry is void\"")  # now the check can go too


def test_a_voided_check_no_longer_counts(ready):
    for _ in range(3):
        last = ready.check(c4="unclear")
    assert "this is check 3 for a short at R1" in last.advisories
    ready.run(f"void {last.record['id']} --reason \"typed the wrong candle\"")
    assert "this is check 3 for a short at R1" in ready.check(c4="unclear").advisories  # not check 4


# --- the mirror: export and restore ----------------------------------------------------


def exported(desk, tmp_path) -> list:
    out = tmp_path / "mirror.jsonl"
    desk.run(f"journal export --out {out}")
    return [json.loads(line) for line in out.read_text().splitlines()]


def test_export_rows_are_readable_and_complete(desk, tmp_path):
    a_full_day(desk)
    rows = exported(desk, tmp_path)
    assert len(rows) == len(lines_of(desk))
    for row, line in zip(rows, lines_of(desk)):
        recorded, session_date, rtype, mode, summary, record_json, stamp = row
        record = json.loads(line)
        assert record_json == line  # the cell is the journal line, to the letter
        assert (recorded, session_date, rtype, mode) == (
            record["wall"], record["session_date"], record["type"], record["mode"])
        assert summary
        assert stamp == ("" if row is not rows[-1] else desk.run("journal verify").text.rsplit(", ", 1)[1])
    summaries = [row[4] for row in rows]
    assert summaries[0] == "setting max_risk = $50.00"
    assert summaries[1] == "zone R1 7010.00-7013.00 resistance"
    assert any(text.startswith("TRADE VALID — SHORT 2 MES | short MES entry 7003.75") for text in summaries)
    assert any("exit 2 at 7008.50 (stop)" in text for text in summaries)
    assert any("grade B adherence Y: wait for the close" in text for text in summaries)


def test_export_after_sends_only_what_is_new(desk, tmp_path):
    desk.prepare()
    last = json.loads(lines_of(desk)[-1])["id"]
    assert desk.run(f"journal export --after {last}").text == "Nothing to export."
    desk.at("10:14").run("note first")
    desk.run("note second")
    rows = [json.loads(line) for line in desk.run(f"journal export --after {last}").text.splitlines()]
    assert [row[4] for row in rows] == ["note: first", "note: second"]
    whole = digest(json.loads(line) for line in lines_of(desk))  # of the whole journal, not of the two rows
    assert [row[6] for row in rows] == ["", f"digest {whole}"]
    assert "no record" in desk.run("journal export --after C-nope", code=2).text


def as_read_back(rows):
    """Rows as a spreadsheet hands them back: trailing empty cells are dropped."""
    return [row[:-1] if row[-1] == "" else row for row in rows]


def mirror_shapes(rows, journal_text):
    header = ["recorded_utc", "session_date", "type", "mode", "summary", "record_json", "journal_digest"]
    cells = [row[5] for row in rows]
    sheet = {"majorDimension": "ROWS", "range": "Journal!A1:G1000", "values": [header] + as_read_back(rows)}
    return {
        "the export file": "\n".join(json.dumps(row) for row in rows),
        "an array of rows": json.dumps(rows),
        "a sheet with its header row": json.dumps(sheet),
        "a connector's answer": json.dumps({"content": sheet}),
        "a saved tool result": json.dumps([{"type": "text", "text": json.dumps({"content": sheet})}]),
        "the last two columns of a sheet": json.dumps(
            {"values": [header[5:]] + [row[5:] for row in as_read_back(rows)]}),
        "the record_json column of a sheet": json.dumps({"values": [["record_json"]] + [[cell] for cell in cells]}),
        "an array of records": json.dumps([json.loads(cell) for cell in cells]),
        "an array of record_json cells": json.dumps(["record_json"] + cells),
        "a copy of the journal file": journal_text,
        "pasted cells, one per line": "record_json\n" + "\n".join(cells) + "\n\n",
        "rows with numbers and blanks": json.dumps([[46377.5, None, row[2], "", row[4], row[5]] for row in rows]),
    }


CHECKED_SHAPES = ("the export file", "an array of rows", "a sheet with its header row", "a connector's answer",
                  "a saved tool result", "the last two columns of a sheet")
UNCHECKED_SHAPES = ("the record_json column of a sheet", "an array of records", "an array of record_json cells",
                    "a copy of the journal file", "pasted cells, one per line", "rows with numbers and blanks")


@pytest.mark.parametrize("shape", CHECKED_SHAPES + UNCHECKED_SHAPES)
def test_a_journal_is_restored_from_any_shape_the_mirror_comes_back_in(desk, tmp_path, shape):
    a_full_day(desk)
    rows = exported(desk, tmp_path)
    source = tmp_path / "dump.txt"
    source.write_text(mirror_shapes(rows, (desk.home / "journal.jsonl").read_text())[shape])

    fresh = Desk(tmp_path / "new-container").at("12:00")
    restored = fresh.run(f"journal import {source}")
    assert restored.text.startswith(f"{len(rows)} record(s) added from {source}; 0 were already present.")
    said = restored.text.splitlines()[1]
    if shape in CHECKED_SHAPES:
        assert said == "The rows match the digest written with them."
    else:
        assert said.startswith("No digest came with these rows")
    assert restored.text.splitlines()[-1] == desk.run("journal verify").text.splitlines()[-1]  # same fingerprint
    assert lines_of(fresh) == lines_of(desk)
    assert fresh.run("debrief").text == desk.at("12:00").run("debrief").text

    again = fresh.run(f"journal import {source}")
    assert again.text.startswith(f"0 record(s) added from {source}; {len(rows)} were already present.")
    assert lines_of(fresh) == lines_of(desk)


@pytest.mark.parametrize("content, problem", [
    ("this is not a mirror", "not JSON"),
    ('[["2026-12-21T13:00:00Z", "2026-12-21", "config", "live", "setting max_risk"]]', "does not end in a record_json"),
    ('{"range": "A1:F9"}', "not a record"),
    ('["{not json"]', "record_json is not JSON"),
    ("42", "not a record"),
])
def test_a_dump_that_is_not_a_mirror_is_refused(ready, tmp_path, content, problem):
    source = tmp_path / "dump.txt"
    source.write_text(content)
    before = lines_of(ready)
    assert problem in ready.run(f"journal import {source}", code=2).text
    assert lines_of(ready) == before


def test_the_digest_is_of_what_the_records_say_not_of_their_order(desk):
    a_full_day(desk)
    records = [json.loads(line) for line in lines_of(desk)]
    stamp = digest(records)
    assert len(stamp) == 12 and int(stamp, 16) >= 0
    assert digest(reversed(records)) == stamp
    assert digest(records + records[:2]) == stamp  # a row copied twice is the same journal
    assert digest(records[:-1]) != stamp
    changed = [dict(record) for record in records]
    entry = next(record for record in changed if record["type"] == "entry")
    entry["fill"] = "7003.50"  # one tick
    assert digest(changed) != stamp
    assert f"digest {stamp}" in desk.run("journal verify").text
    assert f"digest {stamp}" in desk.run("status").text


def restore_rows(desk, tmp_path, change) -> tuple:
    """Export a full day, let `change` damage the rows, and offer them to an empty journal."""
    a_full_day(desk)
    rows = exported(desk, tmp_path)
    change(rows)
    source = tmp_path / "dump.json"
    source.write_text(json.dumps({"values": as_read_back(rows)}))
    return Desk(tmp_path / "new-container").at("12:00"), source, rows


def one_tick_off(rows):
    index = next(i for i, row in enumerate(rows) if row[2] == "exit")
    rows[index][5] = rows[index][5].replace('"price":"7008.50"', '"price":"7008.25"')
    assert "7008.25" in rows[index][5]


def a_row_lost(rows):
    del rows[next(i for i, row in enumerate(rows) if row[2] == "entry")]


@pytest.mark.parametrize("change, what", [(one_tick_off, "a price changed by one tick"),
                                          (a_row_lost, "the entry row never copied")])
def test_rows_that_do_not_match_their_digest_are_refused(desk, tmp_path, change, what):
    fresh, source, _ = restore_rows(desk, tmp_path, change)
    refused = fresh.run(f"journal import {source}", code=2)
    assert "nothing was imported: the rows do not match the digest written with them" in refused.text
    assert "--unchecked" in refused.text
    assert not (fresh.home / "journal.jsonl").exists()


def test_the_trader_can_restore_a_damaged_mirror_and_the_journal_says_so(desk, tmp_path):
    fresh, source, rows = restore_rows(desk, tmp_path, a_row_lost)
    forced = fresh.run(f"journal import {source} --unchecked")
    assert f"{len(rows)} record(s) added" in forced.text
    assert "DIGEST CHECK FAILED" in forced.text and "reconcile with the broker" in forced.text
    assert forced.record["type"] == "note" and "did not match their digest" in forced.record["text"]
    assert len(lines_of(fresh)) == len(rows) + 1
    assert "did not match their digest" in fresh.run("journal tail -n 1").text


def test_rows_copied_after_the_last_digest_are_imported_and_named(desk, tmp_path):
    def cut_short(rows):
        rows[-1][6] = ""  # the last copy lost its digest cell
        rows[-3][6] = "digest " + digest(json.loads(row[5]) for row in rows[:-2])
    fresh, source, rows = restore_rows(desk, tmp_path, cut_short)
    restored = fresh.run(f"journal import {source}")
    assert "2 row(s) after it carry no digest and were not checked." in restored.text
    assert len(lines_of(fresh)) == len(rows)


def test_a_batch_copied_twice_or_late_does_no_harm(desk, tmp_path):
    desk.prepare()
    first = [json.loads(line) for line in desk.run("journal export").text.splitlines()]
    last = json.loads(lines_of(desk)[-1])["id"]
    desk.lose("10:14", "10:20")
    second = [json.loads(line) for line in desk.run(f"journal export --after {last}").text.splitlines()]
    for name, rows in (("twice-in-a-row", first + first + second), ("again-after-a-later-batch", first + second + first)):
        source = tmp_path / f"{name}.json"
        source.write_text(json.dumps({"values": as_read_back(rows)}))
        fresh = Desk(tmp_path / name).at("12:00")
        restored = fresh.run(f"journal import {source}")
        assert f"{len(first) + len(second)} record(s) added" in restored.text
        assert restored.text.splitlines()[1] == "The rows match the digest written with them."
        assert sorted(lines_of(fresh)) == sorted(lines_of(desk))


def test_a_record_that_says_something_else_under_a_known_id_stops_the_import(desk, tmp_path):
    a_full_day(desk)
    records = [json.loads(line) for line in lines_of(desk)]
    before = lines_of(desk)
    forged = dict(next(record for record in records if record["type"] == "config"), value=500000)
    source = tmp_path / "forged.json"
    source.write_text(json.dumps([forged]))
    refused = desk.run(f"journal import {source}", code=2)
    assert "nothing was imported" in refused.text and "says something else" in refused.text
    assert lines_of(desk) == before

    twice = tmp_path / "twice.json"
    twice.write_text(json.dumps(records + [forged]))
    fresh = Desk(tmp_path / "new-container")
    assert "says something else" in fresh.run(f"journal import {twice}", code=2).text
    assert not (fresh.home / "journal.jsonl").exists()
    with pytest.raises(JournalError):
        Journal(tmp_path / "direct").merge([records[0], dict(records[0], value=1)])


@pytest.mark.parametrize("field, value", [("id", ["C-1"]), ("id", ""), ("type", 7), ("session_date", None),
                                          ("mode", ["live"])])
def test_an_envelope_of_the_wrong_kind_is_refused_cleanly(ready, tmp_path, field, value):
    record = dict(json.loads(lines_of(ready)[0]), id="CF-new001")
    record[field] = value
    source = tmp_path / "odd.json"
    source.write_text(json.dumps([record]))
    before = lines_of(ready)
    refused = ready.run(f"journal import {source}", code=2)
    assert "nothing was imported" in refused.text
    assert lines_of(ready) == before


def test_an_export_file_is_private_and_a_bad_path_is_a_clean_refusal(desk, tmp_path):
    desk.prepare()
    out = tmp_path / "mirror.jsonl"
    out.write_text("left over")
    os.chmod(out, 0o644)
    desk.run(f"journal export --out {out}")
    assert stat.S_IMODE(os.stat(out).st_mode) == 0o600
    assert len(out.read_text().splitlines()) == len(lines_of(desk))
    assert "cannot write" in desk.run(f"journal export --out {tmp_path / 'no-such-folder' / 'x.jsonl'}", code=2).text


def test_text_too_long_for_one_record_is_refused_before_it_is_written(ready):
    before = lines_of(ready)
    refused = ready.at("10:14").run("note " + "word " * (MAX_RECORD_CHARS // 5 + 10), code=2)
    assert "too much text for one journal record" in refused.text
    assert lines_of(ready) == before
    assert ready.run("note " + "word " * 500).text == "Noted."


def test_one_bad_record_stops_the_whole_import(desk, tmp_path):
    a_full_day(desk)
    rows = exported(desk, tmp_path)
    broken = json.loads(rows[3][5])
    broken.pop("session_date")
    rows[3][5] = json.dumps(broken)
    source = tmp_path / "dump.json"
    source.write_text(json.dumps([row[:6] for row in rows]))  # without the digest column: the record check alone

    fresh = Desk(tmp_path / "new-container")
    refused = fresh.run(f"journal import {source}", code=2)
    assert "nothing was imported" in refused.text and "imported record 4" in refused.text
    assert not (fresh.home / "journal.jsonl").exists()
    assert "cannot read" in fresh.run(f"journal import {tmp_path / 'missing.json'}", code=2).text
    assert "needs a file" in fresh.run("journal import", code=2).text


def test_an_older_journal_merged_in_late_does_not_overrule_newer_settings(desk, tmp_path):
    a_full_day(desk)  # cap $50, set on the 21st
    source = tmp_path / "mirror.jsonl"
    desk.run(f"journal export --out {source}")

    later = Desk(tmp_path / "new-container").at("08:00", day="2026-12-22")
    later.run("config set max_risk 40")  # written before the restore
    later.run(f"journal import {source}")
    status = later.run("status").text
    assert "risk cap $40.00" in status
    assert "this week 1" in status  # the restored trade counts
    assert "Zones (2)" in status


def test_the_order_of_the_lines_does_not_change_a_trade(desk, tmp_path):
    a_full_day(desk)
    desk.at("12:00")
    told = desk.run("debrief").text
    counted = desk.run("stats").text

    shuffled = Desk(tmp_path / "shuffled").at("12:00")
    shuffled.home.mkdir(parents=True)
    (shuffled.home / "journal.jsonl").write_text("\n".join(reversed(lines_of(desk))) + "\n")
    assert shuffled.run("debrief").text == told  # the exit came before its entry in the file
    assert shuffled.run("stats").text == counted
    assert "risk cap $50.00" in shuffled.run("status").text


def test_journal_helpers(ready):
    assert ready.run("journal path").text == str(ready.home / "journal.jsonl")
    verify = ready.run("journal verify").text.splitlines()
    assert verify[0] == f"Journal readable at {ready.home / 'journal.jsonl'}"
    assert verify[1].startswith("Journal: 3 records, last ZR-")
    assert verify[1].endswith(f", digest {digest(json.loads(line) for line in lines_of(ready))}")
    tail = ready.run("journal tail -n 2").text.splitlines()
    assert len(tail) == 2 and "[live] zone S1 6976.00-6980.00 support" in tail[1]
