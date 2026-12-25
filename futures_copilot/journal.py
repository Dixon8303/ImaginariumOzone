"""The append-only journal.

One JSON record per line. Nothing is ever edited or deleted: a mistake is
corrected by appending a `void` record. The day's trade count, the loss
limits and every statistic are derived by replaying this file, so if it
cannot be read the engine refuses to approve anything.

The journal holds trade results. It lives outside the repository (this
repository is public) in FUTURES_COPILOT_HOME, by default ~/.futures_copilot.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set

from .config import SCHEMA_VERSION
from .market_calendar import ET
from .schema import (  # noqa: F401  (re-exported: the rest of the package reads them from here)
    DIGEST_LENGTH,
    ISO_FORMAT,
    MAX_RECORD_CHARS,
    MODES,
    REQUIRED_KEYS,
    RecordError,
    canonical,
    check_all,
    parse_iso,
    validate,
    validate_together,
)

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows; the target is macOS
    fcntl = None

HOME_ENV = "FUTURES_COPILOT_HOME"
FILE_NAME = "journal.jsonl"
LOCK_NAME = ".journal.lock"
LOCK_WAIT_SECONDS = 30


class JournalError(Exception):
    """The journal cannot be trusted. Every caller must fail closed."""


class JournalBusy(Exception):
    """Another command holds the journal. Nothing was read or written."""


def default_home() -> Path:
    configured = os.environ.get(HOME_ENV)
    return Path(configured).expanduser() if configured else Path.home() / ".futures_copilot"


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime(ISO_FORMAT)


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
    "import": "IM",
    "mark": "MK",
    "set_aside": "SA",
    "confirm": "CF",
}


def new_id(prefix: str, taken: Optional[Set[str]] = None) -> str:
    """A fresh id. Six hexadecimal digits are short enough to type and few
    enough to repeat in a long journal, so an id already in `taken` is never
    handed out: a repeated id makes the journal unreadable."""
    while True:
        candidate = f"{prefix}-{secrets.token_hex(3)}"
        if not taken or candidate not in taken:
            return candidate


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


def digest(records: Iterable[Dict]) -> str:
    """A short fingerprint of what a set of records says, whatever order they
    come in. Two journals with the same digest hold the same records to the
    letter; a changed digit, a missing row or an extra one changes it."""
    lines = sorted({canonical(record) for record in records})
    return hashlib.sha256("\n".join(lines).encode("ascii")).hexdigest()[:DIGEST_LENGTH]


# A record that breaks a check in a way the checks did not foresee is as
# untrustworthy as one they name: the journal answers unreadable, never with a
# traceback, so `journal set-aside` can still move it.
UNFORESEEN = (TypeError, KeyError, ValueError, AttributeError, IndexError, OverflowError, RecursionError)


def _validate(record, where: str) -> Dict:
    try:
        return validate(record, where)
    except RecordError as error:
        raise JournalError(str(error)) from None
    except UNFORESEEN as error:
        raise JournalError(f"{where} cannot be checked ({type(error).__name__})") from None


def _validate_together(records: List[Dict], where) -> None:
    try:
        validate_together(records, where)
    except RecordError as error:
        raise JournalError(str(error)) from None
    except UNFORESEEN as error:
        raise JournalError(f"the journal's records cannot be checked together ({type(error).__name__})") from None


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
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                for number, line in enumerate(handle, 1):
                    where = f"journal line {number}"
                    if not line.strip():
                        raise JournalError(f"{where} is blank")
                    try:
                        record = json.loads(line)
                    except (ValueError, RecursionError):
                        raise JournalError(f"{where} is not valid JSON") from None
                    records.append(_validate(record, where))
        except OSError as error:
            raise JournalError(f"journal cannot be read: {error}") from None
        except UnicodeDecodeError:
            raise JournalError("the journal holds bytes that are not text") from None
        _validate_together(records, lambda index: f"journal line {index + 1}")
        return records

    @contextlib.contextmanager
    def lock(self):
        """Hold the journal for one whole command, from the read that decides
        to the append that records it. Commands started together then run one
        after the other, so two of them cannot hand out the same zone id or log
        two entries on one approval. Where the file system has no locks the
        command runs unlocked rather than not at all."""
        if fcntl is None:  # pragma: no cover
            yield
            return
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(self.home / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as error:
            raise JournalError(f"the journal folder cannot be used: {error}") from None
        try:
            waited_until = time.monotonic() + LOCK_WAIT_SECONDS
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > waited_until:
                        raise JournalBusy(f"another command has held the journal for {LOCK_WAIT_SECONDS} seconds. "
                                          "Nothing was read or written. Run the command again") from None
                    time.sleep(0.02)
                except OSError:  # no locks on this file system
                    break
            yield
        finally:
            os.close(descriptor)  # closing releases the lock

    def append(self, record: Dict) -> Dict:
        self.append_all([record])
        return record

    def append_all(self, records: List[Dict]) -> None:
        """Append records in one write, made durable once at the end."""
        for record in records:
            _validate(record, "new record")
        if not records:
            return
        self.home.mkdir(parents=True, exist_ok=True)
        line = "\n".join(canonical(record) for record in records)
        try:
            # A file saved without its last line break would glue this record
            # onto the previous one and make both unreadable.
            lead = ""
            if self.path.exists() and self.path.stat().st_size:
                with open(self.path, "rb") as handle:
                    handle.seek(-1, os.SEEK_END)
                    if handle.read(1) != b"\n":
                        lead = "\n"
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
            descriptor = os.open(self.path, flags, 0o600)
            with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
                handle.write(lead + line + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as error:
            raise JournalError(f"journal cannot be written: {error}") from None

    def merge(self, incoming: Iterable[Dict]) -> List[Dict]:
        """Append records whose ids are not already present. Used to restore
        the journal from a mirror. Returns the records added. Every record
        is checked before any is written, and a record that carries the id of
        one already held but says something else stops the whole import: one
        of the two has been changed, and the journal cannot tell which. So
        does a record that would make the journal unreadable together with
        what it holds (a second zone with the same id, a void of a record
        that is not there)."""
        current = self.read()
        held = {record["id"]: canonical(record) for record in current}
        fresh: List[Dict] = []
        for index, record in enumerate(incoming, 1):
            where = f"imported record {index}"
            _validate(record, where)
            line = canonical(record)
            known = held.get(record["id"])
            if known is None:
                held[record["id"]] = line
                fresh.append(record)
            elif known != line:
                raise JournalError(f"{where} carries the id {record['id']} of a record that says something else")
        together = current + fresh
        _validate_together(together, lambda index: (
            f"journal line {index + 1}" if index < len(current)
            else f"imported record {fresh[index - len(current)]['id']}"))
        self.append_all(fresh)
        return fresh
