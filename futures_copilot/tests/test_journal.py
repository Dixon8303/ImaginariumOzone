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
    assert "Voided records: 1 entry (each with its reason: journal tail)" in desk.run("stats").text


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
    # The journal holds every record, then the import's record of itself.
    assert lines_of(fresh)[:-1] == lines_of(desk)
    trace = json.loads(lines_of(fresh)[-1])
    assert trace["type"] == "import" and trace["added"] == len(rows)
    assert trace["checked"] == ("verified" if shape in CHECKED_SHAPES else "none")
    assert trace["digest"] == digest(json.loads(line) for line in lines_of(desk))
    told = fresh.run("debrief").text.splitlines()
    imported = [line for line in told if line.startswith("Journal import at Mon 2026-12-21 12:00 ET")]
    assert len(imported) == 1
    assert [line for line in told if line not in imported] == desk.at("12:00").run("debrief").text.splitlines()

    again = fresh.run(f"journal import {source}")
    assert again.text.startswith(f"0 record(s) added from {source}; {len(rows)} were already present.")
    assert lines_of(fresh)[:-1] == lines_of(desk)  # nothing added, so no second import record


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
    assert "DIGEST CHECK FAILED" in forced.text and "Reconcile with the broker" in forced.text
    assert forced.record["type"] == "import" and forced.record["checked"] == "failed"
    assert "--unchecked" in forced.record["note"]
    assert len(lines_of(fresh)) == len(rows) + 1
    assert "journal import: " in fresh.run("journal tail -n 1").text and "digest FAILED" in fresh.run(
        "journal tail -n 1").text


def test_rows_copied_after_the_last_digest_are_imported_and_named(desk, tmp_path):
    def cut_short(rows):
        rows[-1][6] = ""  # the last copy lost its digest cell
        rows[-3][6] = "digest " + digest(json.loads(row[5]) for row in rows[:-2])
    fresh, source, rows = restore_rows(desk, tmp_path, cut_short)
    restored = fresh.run(f"journal import {source}")
    assert "2 row(s) after it carry no digest and were not checked." in restored.text
    assert len(lines_of(fresh)) == len(rows) + 1
    assert restored.record["type"] == "import" and restored.record["checked"] == "partial"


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
        assert sorted(lines_of(fresh)[:-1]) == sorted(lines_of(desk))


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
    fresh = Desk(tmp_path / "new-container").at("12:00")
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


# --- what a record may say ---------------------------------------------------------


def damage_record(desk, rtype: str, **changes) -> None:
    """Rewrite the first record of one type in place, as a hand edit or a bad
    restore would."""
    path = desk.home / "journal.jsonl"
    lines = path.read_text().splitlines()
    for number, line in enumerate(lines):
        record = json.loads(line)
        if record["type"] == rtype:
            for key, value in changes.items():
                if value is KeyError:
                    record.pop(key)
                else:
                    record[key] = value
            lines[number] = json.dumps(record)
            break
    else:
        raise AssertionError(f"no {rtype} record")
    path.write_text("\n".join(lines) + "\n")


@pytest.mark.parametrize("rtype, changes", [
    ("config", {"value": "lots"}),
    ("config", {"value": True}),
    ("config", {"key": "max_trades_per_day"}),
    ("zone", {"low": "7010.10"}),
    ("zone", {"low": "7020.00"}),
    ("zone", {"zone_id": 7}),
    ("entry", {"contracts": 0}),
    ("entry", {"contracts": True}),
    ("entry", {"fill": 7003.75}),
    ("entry", {"direction": "LONG"}),
    ("entry", {"stop": "6990.00"}),
    ("entry", {"trade_id": KeyError}),
    ("entry", {"flags": "unapproved"}),
    ("exit", {"fees": -100}),
    ("exit", {"contracts": 5}),
    ("exit", {"at": "2026-12-21T14:00:00Z", "session_date": "2026-12-21"}),
    ("exit", {"reason": "luck"}),
    ("check", {"verdict": "MAYBE"}),
    ("check", {"sizing": KeyError}),
    ("event", {"date": "2027-1-4"}),
    ("event", {"time": "25:99"}),
    ("event", {"tier": 9}),
    ("note", {"text": 5}),
    ("note", {"type": "telemetry"}),
    ("note", {"extra": "field"}),
    ("note", {"v": 2}),
    ("note", {"at": "9999-12-31T23:59:59Z", "session_date": "9999-12-31"}),
    ("note", {"session_date": "2026-12-20"}),
])
def test_a_record_that_does_not_say_what_its_type_must_is_unreadable(desk, rtype, changes):
    desk.prepare()
    desk.event = desk.run('event add 10:00 "New Home Sales"')
    desk.lose("10:14", "10:20")
    desk.at("10:21").run("note felt fine")
    damage_record(desk, rtype, **changes)
    for command in ("status", "journal verify", "stats", f"void {json.loads(lines_of(desk)[0])['id']} --reason x"):
        refused = desk.run(command, code=2)
        assert refused.text.startswith("**NO TRADE — JOURNAL UNREADABLE**"), command
        assert refused.written == []


def test_an_import_that_could_not_be_read_back_imports_nothing(desk, tmp_path):
    desk.prepare()
    rows = [json.loads(line) for line in lines_of(desk)]
    void = dict(rows[0], id="V-bad001", type="void")  # a void with no target, reason or type of target
    for key in ("key", "value"):
        void.pop(key)
    source = tmp_path / "rows.json"
    source.write_text(json.dumps([void]))
    before = lines_of(desk)
    refused = desk.run(f"journal import {source}", code=2)
    assert refused.text.startswith("Cannot do that: nothing was imported: imported record 1 (void) is missing")
    assert lines_of(desk) == before
    assert desk.run("status").code == 0


def test_an_event_date_is_stored_in_full(ready):
    added = ready.run('event add 08:30 "CPI" --date 2027-1-13')
    assert added.record["date"] == "2027-01-13"
    assert "2027-01-13 08:30" in ready.run("event list").text
    assert ready.run("status").code == 0
    assert "YYYY-MM-DD" in ready.run('event add 08:30 "CPI" --date 13/01/2027', code=2).text
    assert "outside 1990-2100" in ready.run('event add 08:30 "CPI" --date 2200-01-13', code=2).text


@pytest.mark.parametrize("command, message", [
    ("size --entry 1E+1000000 --stop 7008.50", "out of range"),
    ("size --entry 9999999999 --stop 7008.50", "out of range"),
    ("check --direction short --entry 7003.75 --stop 1E+1000000", None),
    ('status --replay --at "9999-12-31 23:59"', "outside 1990-2100"),
    ('status --replay --at "0001-01-01 00:00"', "outside 1990-2100"),
    ('note late --backfill --at "0999-06-01 10:00"', "outside 1990-2100"),
    ("config set max_risk 1e400", "out of range"),
])
def test_absurd_numbers_and_times_are_refused_cleanly(ready, command, message):
    before = lines_of(ready)
    if message is None:  # a check answers NO TRADE and records the price it could not read
        answer = ready.run(command)
        assert answer.headline.startswith("NO TRADE") and "out of range" in answer.record["problems"]["stop"]
    else:
        refused = ready.run(command, code=2)
        assert refused.text.startswith("Cannot do that:") and message in refused.text
        assert lines_of(ready) == before
    assert ready.run("status").code == 0


def test_a_file_name_the_system_cannot_open_is_refused(ready):
    out = io.StringIO()
    code = main(["journal", "import", "bad\x00name", "--json"], now=ready.now, out=out, home=ready.home)
    answer = json.loads(out.getvalue())
    assert code == 2 and answer["text"].startswith("Cannot do that: cannot read")


def test_an_id_is_never_handed_out_twice(ready, monkeypatch):
    import futures_copilot.journal as journal_module

    first = ready.run("note one").record["id"]
    repeats = iter([first.split("-", 1)[1]] * 3 + ["0a0b0c"])
    monkeypatch.setattr(journal_module.secrets, "token_hex", lambda size: next(repeats))
    second = ready.run("note two").record["id"]
    assert second == "NT-0a0b0c" != first
    assert ready.run("journal verify").code == 0


def test_an_unexpected_error_is_an_answer_not_a_traceback(ready, monkeypatch):
    import futures_copilot.cli as cli_module

    def broken(ctx, args):
        ctx.write("note", {"text": "written before the failure"})
        raise RuntimeError("something nobody expected")

    monkeypatch.setitem(cli_module.COMMANDS, "status", broken)
    failed = ready.run("status", code=2)
    assert failed.text.startswith("**NO TRADE — ENGINE ERROR**\nRuntimeError: something nobody expected.")
    assert "wrote NT-" in failed.text and len(failed.written) == 1


def test_a_damaged_journal_is_set_aside_and_restored_from_its_mirror(ready, tmp_path):
    ready.take("10:14")
    backup = tmp_path / "backup.jsonl"
    ready.run(f"journal export --out {backup}")
    corrupt_with(ready, "cut short")

    refused = ready.run("status", code=2)
    assert "`journal set-aside`" in refused.text and "`journal import FILE`" in refused.text
    assert ready.run("journal path").text == str(ready.home / "journal.jsonl")

    moved = ready.run("journal set-aside")
    assert "The damaged journal is kept as" in moved.text
    kept = [path for path in ready.home.iterdir() if path.name.startswith("journal.damaged-")]
    assert len(kept) == 1 and stat.S_IMODE(os.stat(kept[0]).st_mode) == 0o600
    # The fresh journal starts with the record of the move, so the day knows
    # its count was rebuilt.
    fresh = [json.loads(line) for line in (ready.home / "journal.jsonl").read_text().splitlines()]
    assert [record["type"] for record in fresh] == ["set_aside"] and fresh[0]["file"] == kept[0].name

    restored = ready.run(f"journal import {backup}")
    assert "record(s) added" in restored.text
    assert "Open: " in ready.run("status").text
    assert "the journal reads" in ready.run("journal set-aside", code=2).text


# --- what an import may and may not do -------------------------------------------


def dump(tmp_path, name, records) -> str:
    source = tmp_path / name
    source.write_text(json.dumps(records))
    return str(source)


def test_records_logged_before_a_late_restore_reach_the_mirror(desk, tmp_path):
    desk.prepare()
    mirror = exported(desk, tmp_path)  # what the sheet holds from earlier
    fresh = Desk(tmp_path / "new-container").at("09:50")
    fresh.run("enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50")
    fresh.at("09:55").run("exit --price 7008.50 --reason stop")
    source = tmp_path / "sheet.json"
    source.write_text(json.dumps({"values": as_read_back(mirror)}))
    fresh.at("10:05").run(f"journal import {source}")  # the mirror's rows land below the two new records
    last_in_sheet = json.loads(mirror[-1][5])["id"]
    rows = [json.loads(line) for line in fresh.run(f"journal export --after {last_in_sheet}").text.splitlines()]
    assert [row[2] for row in rows] == ["entry", "exit", "import"]
    sheet = mirror + rows
    again = Desk(tmp_path / "third-container").at("10:30")
    restored = again.run(f"journal import {dump(tmp_path, 'all.json', {'values': as_read_back(sheet)})}")
    assert restored.text.splitlines()[1] == "The rows match the digest written with them."
    assert "Day: 1 of 2 trades | realized -$23.75" in again.run("status").text


def test_an_import_cannot_bring_a_record_from_the_future(ready, tmp_path):
    record = make_record("note", {"text": "later"}, at=et("2099-01-05 10:00"), wall=et("2099-01-05 10:00"),
                         mode="live", record_id="NT-f00001")
    before = lines_of(ready)
    refused = ready.at("10:00").run(f"journal import {dump(tmp_path, 'future.json', [record])}", code=2)
    assert "NT-f00001 is dated 2099-01-05T15:00:00Z, after now" in refused.text
    assert lines_of(ready) == before


def test_an_import_cannot_void_todays_trade_while_the_window_is_open(ready, tmp_path):
    entered = ready.lose("10:14", "10:20")
    entry = next(json.loads(line) for line in lines_of(ready) if json.loads(line).get("trade_id") == entered
                 and json.loads(line)["type"] == "entry")
    void = make_record("void", {"target": entry["id"], "target_type": "entry", "reason": "never happened"},
                       at=et("2026-12-21 10:25"), wall=et("2026-12-21 10:25"), mode="live", record_id="V-f00001")
    refused = ready.at("10:30").run(f"journal import {dump(tmp_path, 'void.json', [void])}", code=2)
    assert "voids " + entry["id"] + " (entry) before its session closed" in refused.text
    late = dict(void, at="2026-12-21T17:00:00Z", wall="2026-12-21T17:00:00Z")
    assert "1 record(s) added" in ready.at("12:05").run(f"journal import {dump(tmp_path, 'v2.json', [late])}").text


def test_settings_and_zones_without_a_digest_count_from_the_import(ready, tmp_path):
    cap = make_record("config", {"key": "max_risk", "value": 50000}, at=et("2026-12-21 09:00"),
                      wall=et("2026-12-21 09:00"), mode="live", record_id="S-f00001")
    zone = make_record("zone", {"zone_id": "NEW", "low": "7030.00", "high": "7033.00", "label": "", "contract": None},
                       at=et("2026-12-18 15:00"), wall=et("2026-12-18 15:00"), mode="live", record_id="Z-f00001")
    imported = ready.at("10:16").run(f"journal import {dump(tmp_path, 'controls.json', [cap, zone])}")
    assert "2 setting, zone or removal record(s) came without a digest: they count from now (10:16 ET)" in imported.text
    assert "DAY LOCKED: the journal took in rows no digest vouches for at 10:16 ET" in imported.text
    trace = imported.record
    assert trace["type"] == "import" and trace["checked"] == "none" and trace["late"] == ["S-f00001", "Z-f00001"]
    status = ready.run("status").text
    assert "risk cap $50.00" in status and "Waiting for the next session: max_risk -> $500.00" in status
    assert "NEW 7030.00-7033.00 (marked Dec 21 10:16 ET, after the open" in ready.run("zone list").text
    assert "Journal import at Mon 2026-12-21 10:16 ET (07:16 PT): 2 record(s), digest NOT GIVEN" in status
    assert ready.at("10:20").check().headline == "NO TRADE — DAY LOCKED"
    assert "risk cap $500.00" in ready.at("08:00", "2026-12-22").run("status").text  # the next session


def test_a_restore_that_its_digest_vouches_for_keeps_every_time(desk, tmp_path):
    a_full_day(desk)
    rows = exported(desk, tmp_path)
    fresh = Desk(tmp_path / "new-container").at("09:40", "2026-12-22")
    restored = fresh.run(f"journal import {dump(tmp_path, 'sheet.json', {'values': as_read_back(rows)})}")
    assert "DAY LOCKED" not in restored.text and "late" not in restored.record
    status = fresh.run("status").text
    assert "Zones (2)" in status and "pre-marked" in status and "DAY LOCKED" not in status
    # Restored inside the window: the rows cannot show what was never copied
    # to the mirror, so approvals wait for the trader's word.
    assert "RESTORED AT 09:40 ET, INSIDE THE WINDOW" in status
    assert fresh.at("10:14", "2026-12-22").check().headline == "NO TRADE — RESTORED: CONFIRM TODAY WITH THE BROKER"
    fresh.at("10:15", "2026-12-22").run("journal confirm --note 'broker shows no fills today'")
    assert fresh.at("10:16", "2026-12-22").check().record["verdict"] == "TRADE"


def test_the_record_of_an_import_cannot_be_voided(ready, tmp_path):
    note = make_record("note", {"text": "from the backup"}, at=et("2026-12-21 09:00"), wall=et("2026-12-21 09:00"),
                       mode="live", record_id="NT-f00002")
    trace = ready.at("10:00").run(f"journal import {dump(tmp_path, 'note.json', [note])}").record
    refused = ready.run(f"void {trace['id']} --reason oops", code=2)
    assert "an import record cannot be voided" in refused.text


def test_a_row_copied_twice_is_counted_once_in_the_import_record(desk, tmp_path):
    desk.prepare()
    rows = exported(desk, tmp_path)
    fresh = Desk(tmp_path / "new-container").at("12:00")
    imported = fresh.run(f"journal import {dump(tmp_path, 'twice.json', {'values': as_read_back(rows + rows)})}")
    assert imported.record["type"] == "import" and imported.record["added"] == len(rows)


def test_an_import_record_cannot_hold_back_a_trade_or_a_record_already_held(ready, tmp_path):
    entered = ready.lose("10:14", "10:20")
    entry = next(json.loads(line) for line in lines_of(ready)
                 if json.loads(line)["type"] == "entry" and json.loads(line)["trade_id"] == entered)
    cap = next(json.loads(line) for line in lines_of(ready) if json.loads(line)["type"] == "config")

    def forged(names, record_id):
        return make_record("import", {"added": 1, "checked": "verified", "digest": "0" * 12, "note": "",
                                      "late": names}, at=et("2026-12-21 10:25"), wall=et("2026-12-21 10:25"),
                           mode="live", record_id=record_id)

    before = lines_of(ready)
    for names in ([entry["id"]], [cap["id"]]):
        refused = ready.at("10:30").run(f"journal import {dump(tmp_path, 'f.json', [forged(names, 'IM-f00001')])}",
                                        code=2)
        assert "which this journal already holds" in refused.text
    assert lines_of(ready) == before

    fresh = Desk(tmp_path / "new-container").at("10:30")
    copied = [json.loads(line) for line in before] + [forged([entry["id"]], "IM-f00002")]
    refused = fresh.run(f"journal import {dump(tmp_path, 'all.json', copied)}", code=2)
    assert "holds back " + entry["id"] + ", a record of type entry" in refused.text
    assert not (fresh.home / "journal.jsonl").exists()
