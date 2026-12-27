"""What a journal record may say.

Every record is checked here when it is read, when it is written and when it
is imported. A record that fails is never repaired or skipped. On read the
journal is unreadable and nothing is approved; on write or import nothing is
written. The commands only write records that pass, so a failure means the
file was damaged, edited by hand, or brought in from somewhere else.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from datetime import date, datetime, timezone
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from .config import (
    ALLOWED_SETUP,
    CLOCK_YEARS,
    CONTRACT_MONTH_CODES,
    GRADES,
    INSTRUMENTS,
    PHASES,
    REJECTED_SETUPS,
    SCHEMA_VERSION,
    STOP_ANCHORS,
)
from .market_calendar import ET
from .ticks import PriceError, to_ticks

ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
MODES = ("live", "replay")
REQUIRED_KEYS = ("v", "id", "type", "mode", "at", "wall", "session_date")
DIGEST_LENGTH = 12  # hexadecimal characters of the SHA-256
# One record must fit a spreadsheet cell of the mirror (50,000 characters)
# with room to spare, so free text that would not fit is refused when written.
MIRROR_CELL_CHARS = 50000
MAX_RECORD_CHARS = 20000
# Every record written now fits MAX_RECORD_CHARS: an import that brought in
# thousands of records without a digest is written as several parts. An
# earlier version wrote one import record up to this size, so a journal that
# holds one still reads.
MAX_IMPORT_RECORD_CHARS = 2_000_000

# What a `void` record may cancel. Zones and settings are left out on purpose:
# they have their own commands, which only ever tighten during a session. An
# import record is the trace of a restore and cannot be cancelled either.
VOIDABLE = ("entry", "exit", "stop_move", "review", "note", "check", "event", "reconcile", "mark")

# The prices a check can be given.
PRICE_INPUTS = ("entry", "stop", "target", "impulse_from", "impulse_to", "swing", "trigger",
                "trigger_open", "trigger_high", "trigger_low", "trigger_close", "break_level", "shift_extreme")
EXIT_REASONS = ("target", "stop", "breakeven", "trail", "manual", "time")
IMPORT_CHECKS = ("verified", "partial", "none", "failed")
# Records that change what the engine allows. Brought in by an import that no
# digest vouches for, they take effect when the import is made.
CONTROL_TYPES = ("config", "zone", "zone_remove", "event_remove", "void")
# What an import that no digest vouches for holds back until the moment it is
# made: the controls, and the checks, which can approve a fill only from then.
LATE_TYPES = CONTROL_TYPES + ("check",)

# Number settings and the largest value each accepts.
COUNT_SETTINGS = {"slippage_ticks": 20, "last_entry_minutes": 119, "weekly_trade_cap": 50,
                  "min_stop_ticks": 400, "max_contracts": 1000}
SWITCH_SETTINGS = ("require_premarked_zone", "one_position", "size_includes_costs", "size_to_daily_limit",
                   "news_blackout", "flat_at_close")

ID = re.compile(r"[A-Za-z0-9_-]{1,40}")
ZONE_ID = re.compile(r"[A-Za-z0-9_-]{1,12}")
CLOCK = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
FLAG = re.compile(r"[a-z][a-z_]{0,39}")
CONTRACT = re.compile(r"(\d{4})-(\d{2})")
DIGEST = re.compile(f"[0-9a-f]{{{DIGEST_LENGTH}}}")
GRID = INSTRUMENTS["MES"]  # MES and ES share one price grid

PASS_FAIL = ("PASS", "FAIL", "UNCLEAR")


class RecordError(ValueError):
    """A record that does not say what a record of its type must say."""


def canonical(record: Dict) -> str:
    """The one-line form a record is stored, mirrored and compared in."""
    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def parse_iso(text: str) -> datetime:
    if not isinstance(text, str):
        raise TypeError(f"a time is written as text, not {type(text).__name__}")
    return _parse_iso(text)


@lru_cache(maxsize=1 << 16)
def _parse_iso(text: str) -> datetime:
    # Every command reads every record's times several times over: the
    # parse is kept, as a datetime cannot be changed by whoever receives it.
    return datetime.strptime(text, ISO_FORMAT).replace(tzinfo=timezone.utc)


def strict_date(value) -> Optional[date]:
    """A YYYY-MM-DD date written exactly that way, or None."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return day if CLOCK_YEARS[0] <= day.year <= CLOCK_YEARS[1] else None


def valid_contract(value) -> bool:
    if not isinstance(value, str):
        return False
    match = CONTRACT.fullmatch(value)
    if not match:
        return False
    year, month = int(match.group(1)), int(match.group(2))
    return month in CONTRACT_MONTH_CODES and 2000 <= year <= 2100


# --- small predicates -------------------------------------------------------


def _int(value) -> bool:
    return type(value) is int  # a bool is an int to Python, never to the journal


def usable_moment(value, latest: datetime) -> bool:
    """A time written as the journal writes one, inside the clock's years and
    no later than `latest`."""
    try:
        moment = parse_iso(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return CLOCK_YEARS[0] <= moment.year <= CLOCK_YEARS[1] and moment <= latest


def _moment_before(value, record) -> bool:
    """A time written as the journal writes one, inside the clock's years and
    no later than the record."""
    try:
        at = parse_iso(record["at"])
    except (TypeError, ValueError, OverflowError):
        return False
    return usable_moment(value, at)


def _text(value) -> bool:
    return isinstance(value, str)


def _words(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _bool(value) -> bool:
    return type(value) is bool


def _price(value, inst=GRID) -> bool:
    if not isinstance(value, str):
        return False
    try:
        to_ticks(value, inst)
    except PriceError:
        return False
    return True


def _opt(check: Callable) -> Callable:
    return lambda value, *rest: value is None or check(value, *rest)


def _cents(value) -> bool:
    return _int(value) and value >= 0


def _positive_cents(value) -> bool:
    return _int(value) and value > 0


def _texts(value) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _record_id(value) -> bool:
    return isinstance(value, str) and bool(ID.fullmatch(value))


def _direction(value) -> bool:
    return value in ("long", "short")


def _instrument(value) -> bool:
    return isinstance(value, str) and value in INSTRUMENTS


def _phase(value) -> bool:
    return isinstance(value, str) and value in PHASES


def _setting_value(key: str, value) -> bool:
    if key == "phase":
        return _phase(value)
    if key == "max_risk":
        return _positive_cents(value)
    if key in ("balance", "commission_mes", "commission_es"):
        return _cents(value)
    if key in COUNT_SETTINGS:
        return _int(value) and 0 <= value <= COUNT_SETTINGS[key]
    if key in SWITCH_SETTINGS:
        return _bool(value)
    if key == "stop_anchor":
        return isinstance(value, str) and value in STOP_ANCHORS
    if key == "contract":
        return valid_contract(value)
    return False


SETTING_KEYS = ("phase", "max_risk", "balance", "commission_mes", "commission_es") + tuple(COUNT_SETTINGS) \
    + SWITCH_SETTINGS + ("stop_anchor", "contract")


# --- one rule set per record type -------------------------------------------
#
# Each entry: key -> (required, check). A check takes the value and the whole
# record and returns True when the value is acceptable. Keys a type does not
# list are refused.

def _rules_check() -> Dict:
    def inputs(value, record):
        if not isinstance(value, dict):
            return False
        inst = INSTRUMENTS.get(record.get("instrument"), GRID)
        for key, price in value.items():
            if key == "zone":
                if not (isinstance(price, str) and 0 < len(price) <= 100):
                    return False
            elif key not in PRICE_INPUTS or not _price(price, inst):
                return False
        return True

    def grades(value, record):
        return isinstance(value, dict) and all(
            key in ("1", "2", "3", "4") and grade in PASS_FAIL for key, grade in value.items())

    def notes(value, record):
        return isinstance(value, dict) and all(
            key in ("1", "2", "3", "4") and isinstance(note, str) for key, note in value.items())

    def problems(value, record):
        return isinstance(value, dict) and all(
            key in PRICE_INPUTS and isinstance(text, str) for key, text in value.items())

    def criteria(value, record):
        if not isinstance(value, list):
            return False
        for row in value:
            if not (isinstance(row, dict) and set(row) == {"n", "grade", "detail"} and _int(row["n"])
                    and 1 <= row["n"] <= 5 and row["grade"] in PASS_FAIL and isinstance(row["detail"], str)):
                return False
        return True

    def sizing(value, record):
        if not isinstance(value, dict):
            return False
        expected = {"entry", "stop", "target", "stop_ticks", "reward_ticks", "risk_per_contract",
                    "contracts", "total_risk", "worst_fill"}
        # The estimated costs per contract the size made room for, when it did;
        # what was left of the daily limit, when a stop-out with them was
        # measured against it apart from the cap; and the part of the costs the
        # cap counted, when not all of them.
        optional = {"cost_in_risk", "day_left", "cost_in_cap"}
        if not expected <= set(value) <= expected | optional:
            return False
        if any(key in value and not _cents(value[key]) for key in optional):
            return False
        inst = INSTRUMENTS.get(record.get("instrument"), GRID)
        return (_price(value["entry"], inst) and _price(value["stop"], inst)
                and _opt(_price)(value["target"], inst) and _opt(_price)(value["worst_fill"], inst)
                and _int(value["stop_ticks"]) and value["stop_ticks"] > 0
                and (value["reward_ticks"] is None or _int(value["reward_ticks"]))
                and _positive_cents(value["risk_per_contract"])
                and _int(value["contracts"]) and value["contracts"] >= 0
                and _cents(value["total_risk"]))

    return {
        "verdict": (True, lambda v, r: v in ("TRADE", "NO_TRADE")),
        "headline": (True, lambda v, r: _words(v)),
        "direction": (True, lambda v, r: _direction(v)),
        "instrument": (True, lambda v, r: _instrument(v)),
        "setup": (True, lambda v, r: v in (ALLOWED_SETUP,) + REJECTED_SETUPS),
        "phase": (True, lambda v, r: _phase(v)),
        "max_risk": (True, lambda v, r: v is None or _positive_cents(v)),
        "budget": (True, lambda v, r: v is None or _cents(v)),
        "inputs": (True, inputs),
        "grades_given": (True, grades),
        "notes": (True, notes),
        "problems": (True, problems),
        "blocks": (True, lambda v, r: _texts(v)),
        "criteria": (True, criteria),
        "advisories": (True, lambda v, r: _texts(v)),
        "target_from": (True, lambda v, r: _text(v)),
        "sizing": (False, sizing),
        "note": (False, lambda v, r: _text(v)),
    }


def _entry_price(value, record) -> bool:
    return _opt(_price)(value, INSTRUMENTS.get(record.get("instrument"), GRID))


RULES: Dict[str, Dict[str, Tuple[bool, Callable]]] = {
    "config": {
        "key": (True, lambda v, r: v in SETTING_KEYS),
        "value": (True, lambda v, r: _setting_value(r.get("key"), v)),
    },
    "zone": {
        "zone_id": (True, lambda v, r: isinstance(v, str) and bool(ZONE_ID.fullmatch(v))),
        "low": (True, lambda v, r: _price(v)),
        "high": (True, lambda v, r: _price(v)),
        "label": (True, lambda v, r: _text(v)),
        "contract": (True, lambda v, r: v is None or valid_contract(v)),
    },
    "zone_remove": {
        "zone_id": (True, lambda v, r: isinstance(v, str) and bool(ZONE_ID.fullmatch(v))),
        "reason": (True, lambda v, r: _text(v)),
    },
    "event": {
        "event_id": (True, lambda v, r: _record_id(v)),
        "date": (True, lambda v, r: strict_date(v) is not None),
        "time": (True, lambda v, r: isinstance(v, str) and bool(CLOCK.fullmatch(v))),
        "name": (True, lambda v, r: _words(v)),
        "tier": (True, lambda v, r: _int(v) and v in (1, 2, 3)),
    },
    "event_remove": {
        "event_id": (True, lambda v, r: _record_id(v)),
    },
    "check": _rules_check(),
    "entry": {
        "trade_id": (True, lambda v, r: _record_id(v)),
        "check_id": (True, lambda v, r: v is None or _record_id(v)),
        "approved": (True, lambda v, r: _bool(v)),
        "direction": (True, lambda v, r: _direction(v)),
        "instrument": (True, lambda v, r: _instrument(v)),
        "contracts": (True, lambda v, r: _int(v) and v >= 1),
        "fill": (True, lambda v, r: _entry_price(v, r) and v is not None),
        "planned": (True, _entry_price),
        "stop": (True, _entry_price),
        "target": (True, _entry_price),
        "phase": (True, lambda v, r: _phase(v)),
        "max_risk": (True, lambda v, r: v is None or _positive_cents(v)),
        "flags": (True, lambda v, r: _texts(v)),
        "fill_notes": (True, lambda v, r: _texts(v)),
        "backfilled": (True, lambda v, r: _bool(v)),
        "note": (True, lambda v, r: _text(v)),
        # The voided trade this entry logs again, its numbers corrected.
        "relogs": (False, lambda v, r: _record_id(v)),
    },
    "stop_move": {
        "trade_id": (True, lambda v, r: _record_id(v)),
        "stop": (True, lambda v, r: _price(v)),
        "from": (True, lambda v, r: v is None or _price(v)),
        "reason": (True, lambda v, r: _text(v)),
        "widened": (True, lambda v, r: _bool(v)),
        "backfilled": (True, lambda v, r: _bool(v)),
    },
    "exit": {
        "trade_id": (True, lambda v, r: _record_id(v)),
        "contracts": (True, lambda v, r: _int(v) and v >= 1),
        "price": (True, lambda v, r: _price(v)),
        "fees": (True, lambda v, r: _cents(v)),
        "reason": (True, lambda v, r: v in EXIT_REASONS + ("",)),
        "flags": (True, lambda v, r: _texts(v)),
        "backfilled": (True, lambda v, r: _bool(v)),
    },
    "review": {
        "trade_id": (True, lambda v, r: _record_id(v)),
        "grade": (True, lambda v, r: v in GRADES),
        "adherence": (True, lambda v, r: v in ("Y", "N")),
        "note": (True, lambda v, r: _words(v)),
    },
    "note": {
        "text": (True, lambda v, r: _words(v)),
    },
    # A price an open trade reached, as given to manage: once +1R has been
    # reached the break-even rule stays due, whatever price comes next.
    "mark": {
        "trade_id": (True, lambda v, r: _record_id(v)),
        "price": (True, lambda v, r: _price(v)),
    },
    "reconcile": {
        "date": (True, lambda v, r: strict_date(v) is not None),
        "matches": (True, lambda v, r: _bool(v)),
        "trades": (True, lambda v, r: _int(v) and v >= 0),
        "note": (True, lambda v, r: _text(v)),
        # The ids of the day's records the broker check covered: a record of
        # that day the journal takes in later, by any route, makes it stale.
        "covered": (False, lambda v, r: isinstance(v, list) and all(isinstance(x, str) and ID.fullmatch(x)
                                                                      for x in v)),
    },
    "void": {
        "target": (True, lambda v, r: _record_id(v) and v != r.get("id")),
        "target_type": (True, lambda v, r: v in VOIDABLE),
        "reason": (True, lambda v, r: _words(v)),
        # The rule breaks the target's trade showed when the void was written.
        "violations": (False, lambda v, r: _texts(v) and all(FLAG.fullmatch(x) for x in v)),
        # The rule breaks other trades showed that the void takes away from
        # them (a third trade of a day that becomes the second): they stay.
        "cleared": (False, lambda v, r: isinstance(v, dict) and all(
            _record_id(key) and _texts(flags) and all(FLAG.fullmatch(x) for x in flags)
            for key, flags in v.items())),
    },
    "import": {
        "added": (True, lambda v, r: _int(v) and v >= 1),
        "checked": (True, lambda v, r: v in IMPORT_CHECKS),
        "digest": (True, lambda v, r: isinstance(v, str) and bool(DIGEST.fullmatch(v))),
        "note": (True, lambda v, r: _text(v)),
        # Settings, zones and removals that came without a digest to vouch for
        # them: they count from the moment of the import, not from their own time.
        "late": (False, lambda v, r: isinstance(v, list) and all(isinstance(x, str) and ID.fullmatch(x) for x in v)),
        # Entries that came without a digest: judged on the settings of the
        # journal they were copied from.
        "unvouched_entries": (False, lambda v, r: isinstance(v, list)
                              and all(isinstance(x, str) and ID.fullmatch(x) for x in v)),
        # Records this journal already held that the imported rows lacked: a
        # mirror restored from those rows needs them copied to it.
        "kept": (False, lambda v, r: isinstance(v, list) and all(isinstance(x, str) and ID.fullmatch(x) for x in v)),
        # One import written as several records, each small enough for a
        # mirror cell: this record's place among them.
        "part": (False, lambda v, r: isinstance(v, list) and len(v) == 2 and all(_int(x) for x in v)
                 and 1 <= v[0] <= v[1]),
    },
    # A journal moved out of the way. The fresh journal starts with this record,
    # so the day knows its count was rebuilt.
    "set_aside": {
        "file": (True, lambda v, r: _words(v)),
        "readable": (True, lambda v, r: _bool(v)),
        # Trades the moved journal showed opened that day (read line by line,
        # so a damaged file still counts the lines it can show).
        "day_trades": (False, lambda v, r: _int(v) and v >= 0),
        # When the moved journal showed the trader confirming a day with the
        # broker, that day or an earlier one: a confirmation is not lost with
        # a damaged file. Each time counts for its own New York day.
        "confirmed": (False, lambda v, r: isinstance(v, list) and len(v) <= 20
                      and all(_moment_before(x, r) for x in v)),
    },
    # The trader's word, after a restore inside the window, that the broker's
    # fills for the day (the record's own session date) match the journal.
    "confirm": {
        "note": (True, lambda v, r: _text(v)),
    },
}

RECORD_TYPES = tuple(RULES)


def _consistent(record: Dict) -> Optional[str]:
    """Rules that tie one field of a record to another."""
    rtype = record["type"]
    if rtype == "zone":
        if to_ticks(record["low"], GRID) > to_ticks(record["high"], GRID):
            return "has its low edge above its high edge"
    elif rtype == "entry":
        if record["approved"] and record["check_id"] is None:
            return "is approved without a check"
        if record["stop"] is not None:
            inst = INSTRUMENTS[record["instrument"]]
            sign = 1 if record["direction"] == "long" else -1
            if sign * (to_ticks(record["fill"], inst) - to_ticks(record["stop"], inst)) <= 0:
                return "has its stop on the wrong side of the fill"
    elif rtype == "check":
        if record["verdict"] == "TRADE":
            sizing = record.get("sizing")
            if sizing is None or sizing["target"] is None or sizing["contracts"] < 1:
                return "approves a trade without a size and a target"
            if record["setup"] != ALLOWED_SETUP:
                return "approves a setup that is not a reversal"
    return None


def validate(record, where: str) -> Dict:
    """The record, when it says what a record of its type must say. Raises
    RecordError naming the first thing that is wrong."""
    if not isinstance(record, dict):
        raise RecordError(f"{where} is not a record")
    missing = [key for key in REQUIRED_KEYS if key not in record]
    if missing:
        raise RecordError(f"{where} is missing {', '.join(missing)}")
    if not _int(record["v"]) or record["v"] != SCHEMA_VERSION:
        raise RecordError(f"{where} has an unknown format version {record['v']!r}")
    if not _record_id(record["id"]):
        raise RecordError(f"{where} has an unreadable id")
    rtype = record["type"]
    if not isinstance(rtype, str) or rtype not in RULES:
        raise RecordError(f"{where} has an unknown type {rtype!r}")
    if not isinstance(record["mode"], str) or record["mode"] not in MODES:
        raise RecordError(f"{where} has unknown mode {record['mode']!r}")
    try:
        at, wall = parse_iso(record["at"]), parse_iso(record["wall"])
    except (TypeError, ValueError):
        raise RecordError(f"{where} has an unreadable timestamp") from None
    for moment in (at, wall):
        if not CLOCK_YEARS[0] <= moment.year <= CLOCK_YEARS[1]:
            raise RecordError(f"{where} has a timestamp outside {CLOCK_YEARS[0]}-{CLOCK_YEARS[1]}")
    if record["session_date"] != at.astimezone(ET).date().isoformat():
        raise RecordError(f"{where} has a session date that is not the date of its time")
    rules = RULES[rtype]
    for key in record:
        if key not in REQUIRED_KEYS and key not in rules:
            raise RecordError(f"{where} ({rtype}) holds an unknown field {key!r}")
    for key, (required, check) in rules.items():
        if key not in record:
            if required:
                raise RecordError(f"{where} ({rtype}) is missing {key}")
            continue
        if not check(record[key], record):
            raise RecordError(f"{where} ({rtype}) has an unusable {key}")
    problem = _consistent(record)
    if problem:
        raise RecordError(f"{where} ({rtype}) {problem}")
    limit = MAX_IMPORT_RECORD_CHARS if record.get("type") == "import" else MAX_RECORD_CHARS
    if len(canonical(record)) > limit:
        raise RecordError(f"{where} is longer than {limit} characters")
    return record


def validate_together(records: Iterable[Dict], where: Callable[[int], str]) -> None:
    """Rules that tie records to one another: ids that must be unique,
    records that must point at one that exists, and voids that must point at
    a record they may cancel. Line order never matters. `where(index)` names
    a record for the message."""
    listed = list(records)
    by_id: Dict[str, Dict] = {}
    entries: Dict[str, Dict] = {}
    event_ids: Dict[str, int] = {}
    zone_ids: Dict[Tuple[str, str], int] = {}
    for index, record in enumerate(listed):
        if record["id"] in by_id:
            raise RecordError(f"{where(index)} repeats id {record['id']}")
        by_id[record["id"]] = record
        rtype = record["type"]
        if rtype == "entry":
            if record["trade_id"] in entries:
                raise RecordError(f"{where(index)} opens trade {record['trade_id']} a second time")
            entries[record["trade_id"]] = record
        elif rtype == "event":
            if record["event_id"] in event_ids:
                raise RecordError(f"{where(index)} registers event {record['event_id']} a second time")
            event_ids[record["event_id"]] = index
        elif rtype == "zone":
            key = (record["mode"], record["zone_id"].lower())
            if key in zone_ids:
                raise RecordError(f"{where(index)} marks a second zone with the id {record['zone_id']}")
            zone_ids[key] = index

    # A record can point at one the journal does not hold: a mirror that lost
    # a row is restored with the rest of its rows, and a pointer with nothing
    # at its end changes nothing. A pointer to a record that is there must fit it.
    voided = set()
    for index, record in enumerate(listed):
        if record["type"] != "void":
            continue
        if record["target"] in voided:
            raise RecordError(f"{where(index)} voids {record['target']} a second time")
        voided.add(record["target"])
        target = by_id.get(record["target"])
        if target is None:
            continue
        if target["type"] != record["target_type"] or target["type"] not in VOIDABLE:
            raise RecordError(f"{where(index)} voids a record of type {target['type']}, which cannot be voided")
        if target["mode"] != record["mode"]:
            raise RecordError(f"{where(index)} voids a record of the other clock")

    # An import can hold back only settings, zones, removals and checks, and
    # only ones that were in the journal when it was made.
    for index, record in enumerate(listed):
        if record["type"] != "import":
            continue
        for target_id in record.get("late", []):
            target = by_id.get(target_id)
            if target is None:
                continue
            if target["type"] not in LATE_TYPES:
                raise RecordError(f"{where(index)} holds back {target_id}, a record of type {target['type']}: "
                                  "an import holds back only settings, zones, removals and checks")
            if parse_iso(target["wall"]) > parse_iso(record["at"]):
                raise RecordError(f"{where(index)} holds back {target_id}, which was written after the import")
        for target_id in record.get("unvouched_entries", []):
            target = by_id.get(target_id)
            if target is None:
                continue
            if target["type"] != "entry":
                raise RecordError(f"{where(index)} names {target_id}, a record of type {target['type']}, as an "
                                  "entry that came without a digest")
            if parse_iso(target["wall"]) > parse_iso(record["at"]):
                raise RecordError(f"{where(index)} names {target_id}, which was written after the import")

    exited: Dict[str, int] = {}
    for index, record in enumerate(listed):
        rtype = record["type"]
        if rtype == "entry" and record["check_id"] in by_id:
            check = by_id[record["check_id"]]
            if check["type"] != "check" or check["mode"] != record["mode"]:
                raise RecordError(f"{where(index)} names {record['check_id']}, which is not a check on its clock")
            if record["approved"] and check["verdict"] != "TRADE":
                raise RecordError(f"{where(index)} is approved by a check that said NO TRADE")
        if rtype not in ("stop_move", "exit", "review", "mark"):
            continue
        entry = entries.get(record["trade_id"])
        if entry is None:
            continue
        if entry["mode"] != record["mode"]:
            raise RecordError(f"{where(index)} points at trade {record['trade_id']} of the other clock")
        if rtype in ("stop_move", "exit", "mark") and parse_iso(record["at"]) < parse_iso(entry["at"]):
            raise RecordError(f"{where(index)} is dated before the entry of {record['trade_id']}")
        if rtype == "exit" and record["id"] not in voided and entry["id"] not in voided:
            exited[record["trade_id"]] = exited.get(record["trade_id"], 0) + record["contracts"]
            if exited[record["trade_id"]] > entry["contracts"]:
                raise RecordError(f"{where(index)} closes more contracts of {record['trade_id']} than were opened")


def check_all(records: List[Dict], label: str = "journal line") -> List[Dict]:
    """Every record on its own, then all of them together."""
    for index, record in enumerate(records, 1):
        validate(record, f"{label} {index}")
    validate_together(records, lambda index: f"{label} {index + 1}")
    return records
