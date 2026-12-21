"""The append-only journal.

One JSON record per line. Nothing is ever edited or deleted: a mistake is
corrected by appending a `void` record. The day's trade count, the loss
limits and every statistic are derived by replaying this file, so if it
cannot be read the engine refuses to approve anything.

The journal holds trade results. It lives outside the repository (this
repository is public) in FUTURES_COPILOT_HOME, by default ~/.futures_copilot.
"""

from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from .config import SCHEMA_VERSION
from .market_calendar import ET

REQUIRED_KEYS = ("v", "id", "type", "mode", "at", "wall", "session_date")
MODES = ("live", "replay")
HOME_ENV = "FUTURES_COPILOT_HOME"
FILE_NAME = "journal.jsonl"


class JournalError(Exception):
    """The journal cannot be trusted. Every caller must fail closed."""


def default_home() -> Path:
    configured = os.environ.get(HOME_ENV)
    return Path(configured).expanduser() if configured else Path.home() / ".futures_copilot"


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


# Record id prefixes, so an id says what it points at. Trades carry their own
# "T-" id, separate from the id of the entry record that opened them.
ID_PREFIX = {
    "config": "S",
    "zone": "ZR",
    "zone_remove": "ZX",
    "event": "EV",
    "event_remove": "EX",
    "check": "C",
    "entry": "N",
    "stop_move": "M",
    "exit": "X",
    "review": "R",
    "note": "NT",
    "reconcile": "RC",
    "void": "V",
}


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(3)}"


def make_record(rtype: str, payload: Dict, *, at: datetime, wall: datetime, mode: str,
                record_id: Optional[str] = None) -> Dict:
    """Build a record. `at` is the clock the rules run on (real, or the
    simulated or backfilled time); `wall` is when it was really written."""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    record = {
        "v": SCHEMA_VERSION,
        "id": record_id or new_id(ID_PREFIX.get(rtype, "J")),
        "type": rtype,
        "mode": mode,
        "at": iso(at),
        "wall": iso(wall),
        "session_date": at.astimezone(ET).date().isoformat(),
    }
    for key, value in payload.items():
        if key in record:
            raise ValueError(f"payload may not set {key!r}")
        record[key] = value
    return record


def _validate(record, where: str) -> Dict:
    if not isinstance(record, dict):
        raise JournalError(f"{where} is not a record")
    missing = [key for key in REQUIRED_KEYS if key not in record]
    if missing:
        raise JournalError(f"{where} is missing {', '.join(missing)}")
    if record["mode"] not in MODES:
        raise JournalError(f"{where} has unknown mode {record['mode']!r}")
    try:
        parse_iso(record["at"])
        parse_iso(record["wall"])
    except (TypeError, ValueError):
        raise JournalError(f"{where} has an unreadable timestamp") from None
    return record


class Journal:
    def __init__(self, home: Optional[Path] = None):
        self.home = Path(home) if home is not None else default_home()
        self.path = self.home / FILE_NAME

    def read(self) -> List[Dict]:
        """Every record, in the order written. Raises JournalError on any
        line that cannot be trusted."""
        if not self.path.exists():
            return []
        records: List[Dict] = []
        seen = set()
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                for number, line in enumerate(handle, 1):
                    where = f"journal line {number}"
                    if not line.strip():
                        raise JournalError(f"{where} is blank")
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        raise JournalError(f"{where} is not valid JSON") from None
                    _validate(record, where)
                    if record["id"] in seen:
                        raise JournalError(f"{where} repeats id {record['id']}")
                    seen.add(record["id"])
                    records.append(record)
        except OSError as error:
            raise JournalError(f"journal cannot be read: {error}") from None
        return records

    def append(self, record: Dict) -> Dict:
        _validate(record, "new record")
        self.home.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
        descriptor = os.open(self.path, flags, 0o600)
        try:
            with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as error:
            raise JournalError(f"journal cannot be written: {error}") from None
        return record

    def merge(self, incoming: Iterable[Dict]) -> int:
        """Append records whose ids are not already present. Used to restore
        the journal from a mirror. Returns how many were added."""
        existing = {record["id"] for record in self.read()}
        incoming = list(incoming)
        for index, record in enumerate(incoming, 1):
            _validate(record, f"imported record {index}")  # all checked before any is written
        added = 0
        for record in incoming:
            if record["id"] in existing:
                continue
            self.append(record)
            existing.add(record["id"])
            added += 1
        return added
