"""Everything the engine knows, rebuilt from the journal on every run.

Nothing here is stored. Settings, zones, trades and the day's counters are all
derived by replaying the journal, so there is one source of truth and no state
file that can drift away from it.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from fractions import Fraction
from typing import Dict, List, Optional, Set, Tuple

from .config import (
    DAILY_LOSS_MULTIPLE,
    DEFAULT_COMMISSION_SIDE_CENTS,
    DEFAULT_PHASE,
    DEFAULT_SIZE_TO_DAILY_LIMIT,
    DEFAULT_SLIPPAGE_TICKS,
    DEFAULT_STOP_ANCHOR,
    EVENT_WINDOWS,
    FIRST_CAP_IN_SESSION_MAX_CENTS,
    FLAT_AT_CLOSE_GRACE_MINUTES,
    GRADES,
    INSTRUMENTS,
    MAX_CONSECUTIVE_LOSSES,
    MAX_TRADES_PER_DAY,
    PHASE_INSTRUMENTS,
    STOP_ANCHORS,
)
from . import contracts
from .journal import iso, parse_iso
from .market_calendar import ET, is_session_day, session_at, window_bounds
from .schema import CONTROL_TYPES, VOIDABLE  # noqa: F401  (VOIDABLE is re-exported)
from .sizing import favour, round_trip_cost_cents
from .ticks import to_ticks, usd_str

# MES and ES share one price grid, so prices that belong to no instrument
# (zones) are parsed on it.
GRID = INSTRUMENTS["MES"]

# --- settings ---------------------------------------------------------------


@dataclass(frozen=True)
class Settings:
    phase: str = DEFAULT_PHASE
    max_risk_cents: Optional[int] = None
    balance_cents: Optional[int] = None
    commission_mes_cents: int = DEFAULT_COMMISSION_SIDE_CENTS["MES"]
    commission_es_cents: int = DEFAULT_COMMISSION_SIDE_CENTS["ES"]
    slippage_ticks: int = DEFAULT_SLIPPAGE_TICKS
    require_premarked_zone: bool = True
    one_position: bool = True
    size_includes_costs: bool = False
    stop_anchor: str = DEFAULT_STOP_ANCHOR
    size_to_daily_limit: bool = DEFAULT_SIZE_TO_DAILY_LIMIT
    contract: Optional[str] = None  # "YYYY-MM"; None means not tracked
    # Options the plan does not contain. Off (False or 0) by default.
    news_blackout: bool = False
    flat_at_close: bool = False
    last_entry_minutes: int = 0  # no new entry this close to 11:30
    weekly_trade_cap: int = 0
    min_stop_ticks: int = 0
    max_contracts: int = 0

    def commission_side_cents(self, symbol: str) -> int:
        return self.commission_es_cents if symbol == "ES" else self.commission_mes_cents


# journal key -> Settings field
SETTING_FIELDS = {
    "phase": "phase",
    "max_risk": "max_risk_cents",
    "balance": "balance_cents",
    "commission_mes": "commission_mes_cents",
    "commission_es": "commission_es_cents",
    "slippage_ticks": "slippage_ticks",
    "require_premarked_zone": "require_premarked_zone",
    "one_position": "one_position",
    "size_includes_costs": "size_includes_costs",
    "stop_anchor": "stop_anchor",
    "size_to_daily_limit": "size_to_daily_limit",
    "contract": "contract",
    "news_blackout": "news_blackout",
    "flat_at_close": "flat_at_close",
    "last_entry_minutes": "last_entry_minutes",
    "weekly_trade_cap": "weekly_trade_cap",
    "min_stop_ticks": "min_stop_ticks",
    "max_contracts": "max_contracts",
}

# Switches that are stricter when on.
STRICT_WHEN_ON = ("require_premarked_zone", "one_position", "size_includes_costs",
                  "size_to_daily_limit", "news_blackout", "flat_at_close")
# Numbers that are stricter when higher.
STRICT_WHEN_HIGHER = ("last_entry_minutes", "min_stop_ticks", "commission_mes", "commission_es",
                      "slippage_ticks")
# Limits where zero means "no limit" and a lower number is stricter.
LIMITS = ("weekly_trade_cap", "max_contracts")


def loosens(key: str, old, new) -> bool:
    """True when a change would relax a control. A change that loosens waits
    for the next session; everything else applies at once."""
    if key == "max_risk":
        if old is None:
            return new > FIRST_CAP_IN_SESSION_MAX_CENTS
        return new > old
    if key == "phase":
        return new == "LIVE_EMINI" and old != "LIVE_EMINI"
    if key in STRICT_WHEN_ON:
        return bool(old) and not bool(new)
    if key in STRICT_WHEN_HIGHER:
        return new < old
    if key in LIMITS:
        return bool(old) and (not new or new > old)
    if key == "stop_anchor":
        return STOP_ANCHORS.index(new) > STOP_ANCHORS.index(old)
    return False


def config_start(record: Dict) -> datetime:
    """When a settings record starts to count: its own time, or the import
    that brought it in without a digest."""
    return parse_iso(record.get("_start") or record["at"])


def default_values() -> Dict:
    return {key: getattr(Settings(), fieldname) for key, fieldname in SETTING_FIELDS.items()}


def resolve_settings(config_records: List[Dict], *, now: datetime,
                     open_at: Optional[datetime], frozen: bool,
                     base: Optional[Dict] = None) -> Tuple[Settings, Dict]:
    """The settings in force, and the changes waiting for the next session.

    Controls are frozen at the 09:30 open: raising the risk cap, unlocking ES
    or switching a strict rule off during a session takes effect the next
    session. Lowering risk applies immediately. `frozen` is False in replay,
    where the journal's real timestamps mean nothing to the simulated clock.
    `base` is the values the records are applied on, the defaults when absent.
    """
    values = dict(base) if base is not None else default_values()
    pending: Dict = {}
    for record in config_records:
        key, value = record.get("key"), record.get("value")
        if key not in SETTING_FIELDS:
            continue
        # A setting an import brought in without a digest keeps its own place
        # in the order of settings, so a newer one still overrules it, but it
        # starts no earlier than the import, as if typed then.
        written = config_start(record)
        if frozen and written > now:
            continue
        in_session = frozen and open_at is not None and written >= open_at
        if in_session and loosens(key, values[key], value):
            pending[key] = value
            continue
        values[key] = value
        pending.pop(key, None)
    settings = Settings(**{SETTING_FIELDS[key]: value for key, value in values.items()})
    return settings, pending


# --- zones and events -------------------------------------------------------


@dataclass
class Zone:
    zone_id: str
    low: int  # ticks
    high: int  # ticks
    label: str
    mode: str
    registered_at: datetime
    removed_at: Optional[datetime] = None
    contract: Optional[str] = None  # the contract month it was marked on
    # Marked while no contract month was on record: the front month of the
    # day it was marked, the contract its chart most likely showed.
    assumed_contract: Optional[str] = None

    def on_contract(self, contract: Optional[str]) -> bool:
        """False only when both sides are known and differ: a zone marked on
        another contract month is a level at the wrong price. `contract` is
        None on the replay clock, which says nothing about contract months."""
        mine = self.contract or self.assumed_contract
        return mine is None or contract is None or mine == contract

    @property
    def marked_on(self) -> Optional[str]:
        return self.contract or self.assumed_contract

    def registered(self, now: datetime) -> bool:
        return self.registered_at <= now

    def removed(self, now: datetime) -> bool:
        return self.removed_at is not None and self.removed_at <= now

    def premarked(self, open_at: Optional[datetime]) -> bool:
        """Marked before this session's open."""
        return open_at is not None and self.registered_at < open_at

    def is_obstacle(self, now: datetime, open_at: Optional[datetime]) -> bool:
        """Counts as a level in the path of a trade. A zone removed during the
        session still counts for the rest of it: removing the zone that sits in
        front of the target is the same move as moving the target."""
        if not self.registered(now):
            return False
        if not self.removed(now):
            return True
        return open_at is not None and self.removed_at >= open_at


@dataclass
class Event:
    event_id: str
    day: date
    minute: int  # minutes after midnight, New York time
    name: str
    tier: int
    mode: str
    registered_at: Optional[datetime] = None
    removed_at: Optional[datetime] = None  # removed, or its record voided

    @property
    def clock(self) -> str:
        return f"{self.minute // 60:02d}:{self.minute % 60:02d}"

    def window(self) -> Tuple[int, int]:
        """The minutes (after midnight, New York time) between which a new
        entry is discouraged or refused around the release. Start included,
        end not."""
        before, after = EVENT_WINDOWS.get(self.tier, (0, 0))
        return self.minute - before, self.minute + after

    def removed(self, now: datetime) -> bool:
        return self.removed_at is not None and self.removed_at <= now

    def counts(self, now: datetime, open_at: Optional[datetime]) -> bool:
        """Whether the release still counts for its own day at `now`. One
        removed once that day's session has opened counts for the rest of the
        day: removing the release is the same move as switching the blackout
        off, and that waits for the next session."""
        if self.registered_at is not None and self.registered_at > now:
            return False
        if not self.removed(now):
            return True
        return open_at is not None and self.removed_at >= open_at


# --- trades -----------------------------------------------------------------


@dataclass
class Fill:
    record_id: str
    contracts: int
    price: int  # ticks
    at: datetime
    fees_cents: int
    reason: str


@dataclass
class Trade:
    trade_id: str
    record_id: str
    mode: str
    phase: str
    session_date: str
    instrument: str
    direction: str
    contracts: int
    entry: int  # ticks
    initial_stop: Optional[int]
    stop: Optional[int]
    target: Optional[int]
    approved: bool
    check_id: Optional[str]
    opened_at: datetime
    max_risk_cents: Optional[int]
    flags: List[str] = field(default_factory=list)
    backfilled: bool = False
    note: str = ""
    planned_entry: Optional[int] = None  # the entry the check approved
    fill_notes: List[str] = field(default_factory=list)
    exits: List[Fill] = field(default_factory=list)
    exit_flags: List[str] = field(default_factory=list)
    stop_moves: List[Tuple[datetime, int]] = field(default_factory=list)  # in time order
    widened: bool = False  # some stop move went away from the entry
    review: Optional[Dict] = None
    wall: Optional[datetime] = None  # when the entry was really written
    derived_flags: List[str] = field(default_factory=list)  # found by audit(), from the whole journal
    # Rule breaks the trade showed before one of its records was voided, or
    # that a voided trade it logs again showed: a void never clears them.
    carried_flags: List[str] = field(default_factory=list)
    marks: List[Tuple[datetime, int]] = field(default_factory=list)  # prices reached, as given to manage
    admitted_n: bool = False  # some review of the trade, voided or replaced since, said N
    relogs: Optional[str] = None  # the voided trade this entry logs again

    @property
    def inst(self):
        return INSTRUMENTS[self.instrument]

    @property
    def sign(self) -> int:
        return 1 if self.direction == "long" else -1

    def reached(self, multiple: Fraction, as_of: Optional[datetime] = None) -> Optional[datetime]:
        """When the journal first shows the trade at +`multiple`R, or None."""
        if self.initial_stop is None:
            return None
        risk = abs(self.entry - self.initial_stop)
        start = favour(self.direction, self.entry)
        moments = sorted([(at, price) for at, price in self.marks]
                         + [(fill.at, fill.price) for fill in self.exits])
        for at, price in moments:
            if as_of is not None and at > as_of:
                break
            if favour(self.direction, price) - start >= multiple * risk:
                return at
        return None

    def stop_at(self, as_of: datetime) -> Optional[int]:
        """The stop that was in force at a moment."""
        stop = self.initial_stop
        for moved_at, price in self.stop_moves:
            if moved_at <= as_of:
                stop = price
        return stop

    def exits_until(self, as_of: Optional[datetime] = None) -> List[Fill]:
        if as_of is None:
            return list(self.exits)
        return [fill for fill in self.exits if fill.at <= as_of]

    def remaining(self, as_of: Optional[datetime] = None) -> int:
        return self.contracts - sum(fill.contracts for fill in self.exits_until(as_of))

    def is_open(self, as_of: Optional[datetime] = None) -> bool:
        if as_of is not None and self.opened_at > as_of:
            return False
        return self.remaining(as_of) > 0

    @property
    def closed_at(self) -> Optional[datetime]:
        left = self.contracts
        for fill in self.exits:
            left -= fill.contracts
            if left <= 0:
                return fill.at
        return None

    def fill_cents(self, fill: Fill) -> int:
        """Profit or loss of one exit, net of its recorded fees."""
        return self.sign * (fill.price - self.entry) * fill.contracts * self.inst.tick_value_cents - fill.fees_cents

    def realized_cents(self, as_of: Optional[datetime] = None) -> int:
        """Profit or loss on what has been closed, net of recorded fees."""
        return sum(self.fill_cents(fill) for fill in self.exits_until(as_of))

    @property
    def order(self) -> Tuple:
        """Sort key: when the trade was opened, then when it was written."""
        return (self.opened_at, self.wall or self.opened_at, self.trade_id)

    @property
    def initial_risk_cents(self) -> Optional[int]:
        """What the trade risked when it was opened. A trade logged with no
        stop is measured against the risk cap that was in force."""
        if self.initial_stop is not None:
            distance = self.sign * (self.entry - self.initial_stop)
            if distance > 0:
                return distance * self.contracts * self.inst.tick_value_cents
        return self.max_risk_cents

    @property
    def r_multiple(self) -> Optional[Fraction]:
        risk = self.initial_risk_cents
        if self.is_open() or not risk:
            return None
        return Fraction(self.realized_cents(), risk)

    @property
    def outcome(self) -> str:
        if self.is_open():
            return "open"
        pnl = self.realized_cents()
        return "win" if pnl > 0 else "loss" if pnl < 0 else "scratch"

    @property
    def violations(self) -> List[str]:
        """Rule breaks the engine recorded itself. Any of these makes the
        trade non-adherent whatever the review says."""
        found = list(self.flags) + list(self.exit_flags) + list(self.derived_flags) + list(self.carried_flags)
        if self.widened:
            found.append("stop_widened")
        return sorted(set(found))

    @property
    def adherent(self) -> Optional[bool]:
        """An admitted N is never turned back into Y by a later review."""
        if self.violations or self.admitted_n:
            return False
        if self.review is None:
            return None
        return self.review.get("adherence") == "Y"


@dataclass
class VoidedTrade:
    """A trade whose entry was voided and that nothing logs again, kept for
    the rules it had broken: it counts as one trade that did not follow them."""
    trade_id: str
    mode: str
    phase: str
    session_date: str
    opened_at: datetime
    violations: List[str]
    admitted_n: bool
    void_id: str
    reason: str

    @property
    def adherent(self) -> bool:
        return not self.violations and not self.admitted_n


# --- the whole state --------------------------------------------------------


@dataclass
class State:
    records: List[Dict]
    voided: Dict[str, str]
    config_records: List[Dict]
    zones: List[Zone]
    events: List[Event]
    checks: Dict[str, Dict]
    trades: Dict[str, Trade]
    reconciles: List[Dict] = field(default_factory=list)
    imports: List[Dict] = field(default_factory=list)
    voided_trades: List[VoidedTrade] = field(default_factory=list)  # only those that broke a rule
    late: Dict[str, datetime] = field(default_factory=dict)  # held back by an import, until it was made
    # Entries an import brought in without a digest, and that import: they are
    # judged on the settings their own journal had.
    unvouched: Dict[str, str] = field(default_factory=dict)
    restores: List[Dict] = field(default_factory=list)  # imports and set-asides, in the order they happened
    confirms: List[Dict] = field(default_factory=list)
    _settings: Dict[Tuple, Settings] = field(default_factory=dict, repr=False)
    _starts: Dict[Tuple, Tuple[List[datetime], List[int]]] = field(default_factory=dict, repr=False)
    _prefixes: Dict[Tuple, List[Dict]] = field(default_factory=dict, repr=False)
    _memo: Dict[Tuple, object] = field(default_factory=dict, repr=False)  # indexes built once per state

    def zone(self, zone_id: str, mode: str) -> Optional[Zone]:
        for zone in self.zones:
            if zone.mode == mode and zone.zone_id.lower() == zone_id.lower():
                return zone
        return None

    def trades_in(self, mode: str) -> List[Trade]:
        """One clock's trades in the order they were opened. The order of
        the journal's lines never decides a report."""
        return sorted((trade for trade in self.trades.values() if trade.mode == mode), key=lambda trade: trade.order)

    def open_trades(self, mode: str, as_of: Optional[datetime] = None) -> List[Trade]:
        return [trade for trade in self.trades_in(mode) if trade.is_open(as_of)]

    def record(self, record_id: str) -> Optional[Dict]:
        for record in self.records:
            if record["id"] == record_id:
                return record
        return None


# Records that point at another record. They are applied after everything
# else, in the order they were really written.
DEPENDENT = ("zone_remove", "event_remove", "stop_move", "exit", "review", "mark")


def _config_order(config_records: List[Dict]) -> List[Dict]:
    """Settings in the order they were made. Two changes of one setting made
    in the same second cannot be told apart by time, and a restored journal
    may hold them in either order, so when one of them is stricter than every
    other it is replayed last and stands. Otherwise (a contract month, a
    balance) the order they were written in decides."""
    def same(record: Dict) -> Tuple:
        return (record["at"], record["wall"], record["key"])

    ordered = sorted(config_records, key=same)
    result: List[Dict] = []
    index = 0
    while index < len(ordered):
        # Sorted, so the records made in one second, of one setting, are next
        # to each other.
        end = index + 1
        while end < len(ordered) and same(ordered[end]) == same(ordered[index]):
            end += 1
        group = ordered[index:end]
        for candidate in group:
            others = [record for record in group if record is not candidate]
            if others and all(loosens(candidate["key"], candidate["value"], other["value"]) for other in others):
                group.remove(candidate)
                group.append(candidate)
                break
        result.extend(group)
        index += len(group)
    return result


def _by_wall(record: Dict) -> Tuple:
    """When a record was really written. The id only settles a tie, so that
    two records written in the same second fall in the same order whatever
    the order of the lines."""
    return (record["wall"], record["at"], record["id"])


GRADE_RANK = {grade: rank for rank, grade in enumerate(GRADES)}  # A best


def _review_order(record: Dict) -> Tuple:
    """Reviews in the order written. Of two written in the same second, an N
    outranks a Y and the lower grade outranks the higher, whatever their ids."""
    return (record["wall"], record["at"], record.get("adherence") == "N",
            GRADE_RANK.get(record.get("grade"), len(GRADES)), record["id"])


def _chain_moves(moves: List[Tuple[datetime, int, Optional[int], Dict]], start: Optional[int]) -> List[Tuple[datetime, int]]:
    """Stop moves in the order they happened. Moves stamped with the same time
    follow the chain their records carry, each naming the stop it replaced, so
    the random part of an id never decides which of two moves came first."""
    moves = sorted(moves, key=lambda move: move[0])
    ordered: List[Tuple[datetime, int]] = []
    current = start
    index = 0
    while index < len(moves):
        group = [move for move in moves[index:] if move[0] == moves[index][0]]
        index += len(group)
        group.sort(key=lambda move: (move[3]["wall"], move[3]["id"]))
        while group:
            following = next((move for move in group if move[2] is not None and move[2] == current), group[0])
            group.remove(following)
            ordered.append((following[0], following[1]))
            current = following[1]
    return ordered


def import_group(record: Dict) -> str:
    """One import, however many records it was written as. The parts of one
    import are written together: they share their time, their wall clock and
    the digest of the rows they took in."""
    if not record.get("part"):
        return record["id"]
    return "|".join(str(record.get(key)) for key in ("at", "wall", "digest", "added", "checked"))


def build_state(records: List[Dict], *, carry: bool = True) -> State:
    """The state the journal describes. `carry` keeps, for every voided part
    of a trade, the rules the trade had broken before the void."""
    voids: Dict[str, Dict] = {}
    for record in records:
        if record["type"] == "void":
            voids[record["target"]] = record
    voided: Dict[str, str] = {target: void.get("reason", "") for target, void in voids.items()}

    config_records: List[Dict] = []
    zones: List[Zone] = []
    events: List[Event] = []
    checks: Dict[str, Dict] = {}
    trades: Dict[str, Trade] = {}
    reconciles: List[Dict] = []
    confirms: List[Dict] = []
    zone_index: Dict[Tuple[str, str], List[Zone]] = {}  # (mode, id in lower case) -> its zones
    moves: Dict[str, List[Tuple[datetime, int, Optional[int], Dict]]] = {}
    imports = sorted((r for r in records if r["type"] == "import"), key=_by_wall)

    # Settings, zones and removals brought in by an import that no digest
    # vouched for count from the moment of that import, whatever time they
    # carry: an import cannot change what was allowed before it was made.
    late: Dict[str, datetime] = {}
    late_import: Dict[str, str] = {}
    unvouched: Dict[str, str] = {}
    for record in imports:  # oldest first: the first import to bring a record in decides
        made, group = parse_iso(record["at"]), import_group(record)
        for target in record.get("late", []):
            if target not in late or made < late[target]:
                late[target], late_import[target] = made, group
        for target in record.get("unvouched_entries", []):
            unvouched.setdefault(target, group)

    def effective(record: Dict) -> datetime:
        at = parse_iso(record["at"])
        if record["type"] not in CONTROL_TYPES:
            return at
        made = late.get(record["id"])
        return made if made is not None and made > at else at

    # A journal restored from its mirror can hold older records after newer
    # ones. The order of the lines must never decide what a trade or a setting
    # looks like, so a record that points at another (an exit at its entry, a
    # removal at its zone) is applied after the records it can point at, and
    # settings are replayed in the order they were made. A voided release is
    # kept, as removed when it was voided: removing a release during its own
    # session must not lift the blackout around it.
    standing = [r for r in records
                if (r["id"] not in voided or r["type"] == "event") and r["type"] not in DEPENDENT + ("void",)]
    pointing = sorted((r for r in records if r["id"] not in voided and r["type"] in DEPENDENT), key=_by_wall)

    for record in standing + pointing:
        rtype = record["type"]
        at = effective(record)
        mode = record["mode"]

        if rtype == "config":
            if at != parse_iso(record["at"]):
                record = dict(record, _start=iso(at), _import=late_import[record["id"]])
            config_records.append(record)

        elif rtype == "zone":
            zones.append(Zone(
                zone_id=record["zone_id"],
                low=to_ticks(record["low"], GRID),
                high=to_ticks(record["high"], GRID),
                label=record.get("label", ""),
                mode=mode,
                registered_at=at,
                contract=record.get("contract"),
                assumed_contract=(None if record.get("contract") or mode != "live"
                                  else contracts.front(parse_iso(record["at"]).astimezone(ET).date())),
            ))
            zone_index.setdefault((mode, record["zone_id"].lower()), []).append(zones[-1])

        elif rtype == "zone_remove":
            for zone in zone_index.get((mode, record["zone_id"].lower()), ()):
                zone.removed_at = at if zone.removed_at is None else min(zone.removed_at, at)

        elif rtype == "event":
            hours, minutes = record["time"].split(":")
            void = voids.get(record["id"])
            events.append(Event(
                event_id=record["event_id"],
                day=date.fromisoformat(record["date"]),
                minute=int(hours) * 60 + int(minutes),
                name=record["name"],
                tier=int(record.get("tier", 1)),
                mode=mode,
                registered_at=parse_iso(record["at"]),
                removed_at=effective(void) if void is not None else None,
            ))

        elif rtype == "event_remove":
            for event in events:
                if event.mode == mode and event.event_id == record["event_id"]:
                    event.removed_at = at if event.removed_at is None else min(event.removed_at, at)

        elif rtype == "check":
            checks[record["id"]] = record

        elif rtype == "reconcile":
            reconciles.append(record)

        elif rtype == "confirm":
            confirms.append(record)

        elif rtype == "entry":
            inst = INSTRUMENTS[record["instrument"]]
            stop = record.get("stop")
            target = record.get("target")
            planned = record.get("planned")
            trades[record["trade_id"]] = Trade(
                trade_id=record["trade_id"],
                record_id=record["id"],
                mode=mode,
                phase=record.get("phase", DEFAULT_PHASE),
                session_date=record["session_date"],
                instrument=record["instrument"],
                direction=record["direction"],
                contracts=int(record["contracts"]),
                entry=to_ticks(record["fill"], inst),
                initial_stop=to_ticks(stop, inst) if stop else None,
                stop=to_ticks(stop, inst) if stop else None,
                target=to_ticks(target, inst) if target else None,
                approved=bool(record.get("approved")),
                check_id=record.get("check_id"),
                opened_at=at,
                max_risk_cents=record.get("max_risk"),
                flags=list(record.get("flags", [])),
                backfilled=bool(record.get("backfilled")),
                note=record.get("note", ""),
                planned_entry=to_ticks(planned, inst) if planned else None,
                fill_notes=list(record.get("fill_notes", [])),
                wall=parse_iso(record["wall"]),
                relogs=record.get("relogs"),
            )

        elif rtype in ("stop_move", "exit", "review", "mark"):
            trade = trades.get(record.get("trade_id"))
            if trade is None or trade.mode != mode:
                continue  # its entry was voided, or is not in the journal
            if rtype == "mark":
                trade.marks.append((at, to_ticks(record["price"], trade.inst)))
            elif rtype == "stop_move":
                replaced = record.get("from")
                moves.setdefault(trade.trade_id, []).append(
                    (at, to_ticks(record["stop"], trade.inst),
                     to_ticks(replaced, trade.inst) if replaced else None, record))
            elif rtype == "exit":
                trade.exit_flags.extend(record.get("flags", []))
                trade.exits.append(Fill(
                    record_id=record["id"],
                    contracts=int(record["contracts"]),
                    price=to_ticks(record["price"], trade.inst),
                    at=at,
                    fees_cents=int(record.get("fees", 0)),
                    reason=record.get("reason", ""),
                ))
            elif trade.review is None or _review_order(record) > _review_order(trade.review):
                trade.review = record  # the last one written stands

    config_records = _config_order(config_records)
    # The last reconciliation written decides; of two written in the same
    # second, a reported mismatch outranks a match.
    reconciles.sort(key=lambda r: (r["wall"], r["at"], bool(r["matches"]) is False, r["id"]))

    for trade in trades.values():
        trade.exits.sort(key=lambda fill: (fill.at, fill.record_id))
        # Stop moves are replayed in the order they happened, not the order they
        # were typed, so a move logged late cannot hide a stop that was widened.
        trade.stop_moves = _chain_moves(moves.get(trade.trade_id, []), trade.initial_stop)
        stop = trade.initial_stop
        for _, price in trade.stop_moves:
            if stop is not None and favour(trade.direction, price) < favour(trade.direction, stop):
                trade.widened = True
            stop = price
        trade.stop = stop
    # A widening stays on the record even when the move is voided: voiding a
    # move, or a tightening before it, does not undo having widened the stop.
    for record in records:
        if record["type"] == "stop_move" and record.get("widened"):
            trade = trades.get(record["trade_id"])
            if trade is not None and trade.mode == record["mode"]:
                trade.widened = True

    # An N admitted in a review stays, even when that review is voided or a
    # later one says Y.
    admitted = {record["trade_id"] for record in records
                if record["type"] == "review" and record.get("adherence") == "N"}
    for trade in trades.values():
        trade.admitted_n = trade.trade_id in admitted

    for trade in trades.values():
        trade.marks.sort()
    restores = sorted((r for r in records if r["type"] in ("import", "set_aside")), key=_by_wall)
    confirms.sort(key=_by_wall)
    state = State(records, voided, config_records, zones, events, checks, trades, reconciles, imports, late=late,
                  unvouched=unvouched, restores=restores, confirms=confirms)
    audit(state)
    if carry:
        _carry_voided_violations(state, voids, admitted)
    return state


TRADE_PARTS = ("entry", "exit", "stop_move")


def _carry_voided_violations(state: State, voids: Dict[str, Dict], admitted: Set[str]) -> None:
    """A void corrects what happened; it never clears what was broken. Each
    void of an entry, an exit or a stop move records the rule breaks its trade
    showed at that moment. Those stay with the trade; when the entry itself
    was voided they pass to the entry that logs it again (on the same check,
    or one that names it with --relogs), or else stay on the day as a voided
    trade that did not follow the rules."""
    by_id = {record["id"]: record for record in state.records}
    carried: Dict[str, Set[str]] = {}
    for target_id, void in voids.items():
        target = by_id.get(target_id)
        if target is None or target["type"] not in TRADE_PARTS:
            continue
        recorded = void.get("violations")
        if recorded is None:  # a void written before voids recorded them
            moment = parse_iso(void["wall"])
            earlier = build_state([r for r in state.records if parse_iso(r["wall"]) < moment], carry=False)
            shown = earlier.trades.get(target["trade_id"])
            recorded = shown.violations if shown is not None else []
        # The voided record's own flags stay too, whatever the void says.
        carried.setdefault(target["trade_id"], set()).update(list(recorded) + list(target.get("flags", [])))
        # So do the rule breaks the other trades of those days showed when the
        # void was written: a void cannot make a third trade the second.
        for other, flags in void.get("cleared", {}).items():
            carried.setdefault(other, set()).update(flags)

    entries = {record["trade_id"]: record for record in state.records if record["type"] == "entry"}
    for trade_id, flags in list(carried.items()):
        trade = state.trades.get(trade_id)
        if trade is not None:
            trade.carried_flags = sorted(set(trade.carried_flags) | flags)

    # What a voided entry carried passes to the trade that stands in its chain
    # of voids and relogs: the entry that logs it again, on the same check or
    # naming it with --relogs, and on through every void, however the chain
    # was built. A chain with no trade standing stays on the day as one voided
    # trade that did not follow the rules.
    chain = entry_chains(list(entries.values()))
    groups: Dict[str, List[Dict]] = {}
    for record in entries.values():
        groups.setdefault(chain[record["trade_id"]], []).append(record)
    for group in groups.values():
        voided = sorted((record for record in group
                         if record["id"] in voids and record["trade_id"] not in state.trades), key=_by_wall)
        if not voided:
            continue
        flags: Set[str] = set()
        for entry in voided:
            flags |= set(carried.get(entry["trade_id"], set())) | set(entry.get("flags", []))
        owned = any(entry["trade_id"] in admitted for entry in voided)
        standing = sorted((state.trades[record["trade_id"]] for record in group if record["trade_id"] in state.trades),
                          key=lambda trade: trade.order)
        if standing:
            heir = standing[0]
            heir.carried_flags = sorted(set(heir.carried_flags) | flags)
            heir.admitted_n = heir.admitted_n or owned
            continue
        if flags or owned:
            last = voided[-1]
            void = voids[last["id"]]
            state.voided_trades.append(VoidedTrade(
                trade_id=last["trade_id"], mode=last["mode"], phase=last.get("phase", DEFAULT_PHASE),
                session_date=last["session_date"], opened_at=parse_iso(last["at"]),
                violations=sorted(flags), admitted_n=owned, void_id=void["id"], reason=void.get("reason", "")))
    state.voided_trades.sort(key=lambda voided: (voided.opened_at, voided.trade_id))


def _start_index(state: State, kind: str, source: Optional[str]) -> Tuple[List[datetime], List[int]]:
    """The settings records ordered by when they start to count, with their
    place in the order of settings. `kind` is "at" for the live clock and
    "wall" for the replay clock; `source` names an import whose own records
    count from their own time (the view of the journal they came from)."""
    key = (kind, source)
    index = state._starts.get(key)
    if index is None:
        entries = []
        for rank, record in enumerate(state.config_records):
            start = record.get("_start") if record.get("_import") != source else None
            own = parse_iso(record[kind])
            moment = max(own, parse_iso(start)) if start else own
            entries.append((moment, rank))
        entries.sort()
        index = ([moment for moment, _ in entries], [rank for _, rank in entries])
        state._starts[key] = index
    return index


def _prefix_values(state: State, kind: str, source: Optional[str]) -> Optional[List[Dict]]:
    """When the records start in the order of settings (no import moved one),
    the values after the first j records, for every j: a record that starts
    before the session it is read in simply applies. None otherwise."""
    key = (kind, source)
    if key not in state._prefixes:
        _, ranks = _start_index(state, kind, source)
        prefixes = None
        if all(rank == place for place, rank in enumerate(ranks)):
            values = default_values()
            prefixes = [dict(values)]
            for record in state.config_records:
                if record.get("key") in SETTING_FIELDS:
                    values[record["key"]] = record.get("value")
                prefixes.append(dict(values))
        state._prefixes[key] = prefixes
    return state._prefixes[key]


def _counted(state: State, ranks: List[int], source: Optional[str]) -> List[Dict]:
    records = [state.config_records[rank] for rank in sorted(ranks)]
    if source is None:
        return records
    return [{k: v for k, v in record.items() if k not in ("_start", "_import")}
            if record.get("_import") == source else record for record in records]


def settings_at(state: State, mode: str, moment: datetime, wall: Optional[datetime] = None,
                source: Optional[str] = None) -> Settings:
    """The settings that were in force at a moment. On the replay clock the
    journal's times say nothing about the simulated day, so the settings are
    the ones written before `wall`, when the replayed record was made.

    `source` is an import that brought the record being judged in without a
    digest: the settings that came with it count from their own time, as they
    did in the journal they were copied from. An import cannot make an honest
    trade look broken, nor clear what a trade of this journal broke.

    The answer depends only on which settings records count and, when one was
    written during that moment's session, on when the session opened. The
    records are kept sorted by when they start, so the ones that count are
    found by bisection and the answer is kept on the state under that key."""
    if mode == "live":
        starts, ranks = _start_index(state, "at", source)
        count = bisect_right(starts, moment)
        open_at = session_at(moment).open_at
        during = open_at is not None and count > 0 and starts[count - 1] >= open_at
        key = ("live", source, count, open_at if during else None)
        if key not in state._settings:
            prefixes = _prefix_values(state, "at", source)
            if prefixes is not None:
                # The records that started before the session simply apply;
                # only the few written during it can be held back.
                before = bisect_left(starts, open_at, 0, count) if during else count
                state._settings[key], _ = resolve_settings(
                    _counted(state, ranks[before:count], source), now=moment, open_at=open_at, frozen=True,
                    base=prefixes[before])
            else:
                state._settings[key], _ = resolve_settings(_counted(state, ranks[:count], source), now=moment,
                                                           open_at=open_at, frozen=True)
        return state._settings[key]
    starts, ranks = _start_index(state, "wall", source)
    count = len(starts) if wall is None else bisect_right(starts, wall)
    key = ("replay", source, count)
    if key not in state._settings:
        prefixes = _prefix_values(state, "wall", source)
        if prefixes is not None:
            state._settings[key] = Settings(**{SETTING_FIELDS[name]: value
                                               for name, value in prefixes[count].items()})
        else:
            state._settings[key], _ = resolve_settings(_counted(state, ranks[:count], source), now=moment,
                                                       open_at=None, frozen=False)
    return state._settings[key]


def realized_on(trades: List[Trade], session_date: str, as_of: datetime) -> int:
    """Profit or loss realized on one date: every exit filled that day, net
    of its fees, whichever day its trade was opened. A trade held overnight
    and stopped out in the morning is a loss of that morning."""
    total = 0
    for trade in trades:
        for fill in trade.exits:
            if fill.at <= as_of and fill.at.astimezone(ET).date().isoformat() == session_date:
                total += trade.fill_cents(fill)
    return total


def losing_run(trades: List[Trade], session_date: str, as_of: datetime) -> int:
    """Consecutive losses at the end of the trades closed on one date."""
    closed = sorted(
        (trade for trade in trades
         if trade.closed_at is not None and trade.closed_at <= as_of
         and trade.closed_at.astimezone(ET).date().isoformat() == session_date),
        key=lambda trade: (trade.closed_at, trade.order),
    )
    run = 0
    for trade in reversed(closed):
        if trade.realized_cents() < 0:
            run += 1
        else:
            break
    return run


def audit(state: State) -> None:
    """The rule breaks a trade shows once the whole journal is known.

    A trade is judged against what was true when it was opened: the trades
    before it that day, the positions open at that moment, the window, the
    phase, the releases and the settings then in force. Flags written at entry
    time only knew the journal as it stood when the entry was logged; a trade
    backfilled earlier, or restored later, can change what the others were.
    """
    for mode in ("live", "replay"):
        trades = sorted(state.trades_in(mode), key=lambda trade: trade.order)
        events_by_day: Dict[date, List[Event]] = {}
        for event in state.events:
            if event.mode == mode:
                events_by_day.setdefault(event.day, []).append(event)
        # Exits and closes by the New York date they happened on, for the
        # day's loss limit and losing run. Every exit counts on its own date,
        # a partial one too, whenever the rest of its trade is closed.
        closes_by_day: Dict[str, List[Trade]] = {}
        exits_by_day: Dict[str, List[Tuple[datetime, int, str]]] = {}
        for trade in trades:
            if trade.closed_at is not None:
                closes_by_day.setdefault(trade.closed_at.astimezone(ET).date().isoformat(), []).append(trade)
            for fill in trade.exits:
                exits_by_day.setdefault(fill.at.astimezone(ET).date().isoformat(), []).append(
                    (fill.at, trade.fill_cents(fill), trade.trade_id))
        taken_on: Dict[str, int] = {}
        taken_in_week: Dict[Tuple[int, int], int] = {}
        before: List[Trade] = []  # trades opened earlier that may still be open
        for trade in trades:
            moment, key = trade.opened_at, trade.session_date
            source = state.unvouched.get(trade.record_id)
            settings = settings_at(state, mode, moment, trade.wall, source)
            session = session_at(moment)
            found: List[str] = []
            if not session.is_open:
                found.append("outside_window")
            if taken_on.get(key, 0) >= MAX_TRADES_PER_DAY:
                found.append("day_locked")
            others = [other for other in closes_by_day.get(key, []) if other is not trade]
            if losing_run(others, key, moment) >= MAX_CONSECUTIVE_LOSSES:
                found.append("day_locked")
            cap = settings.max_risk_cents
            realized = sum(cents for at, cents, owner in exits_by_day.get(key, [])
                           if at <= moment and owner != trade.trade_id)
            if cap and realized <= -DAILY_LOSS_MULTIPLE * cap:
                found.append("day_locked")
            before = [other for other in before if other.is_open(moment)]
            if settings.one_position and before:
                found.append("position_already_open")
            if trade.instrument not in PHASE_INSTRUMENTS[settings.phase]:
                found.append("instrument_locked")
            if session.is_open:
                minute = session.now.hour * 60 + session.now.minute
                if settings.news_blackout:
                    for event in events_by_day.get(session.session_date, []):
                        start, end = event.window()
                        if event.counts(moment, session.open_at) and start <= minute < end:
                            found.append("news_blackout")
                if settings.last_entry_minutes and session.in_last_minutes(settings.last_entry_minutes):
                    found.append("entry_cutoff")
            week = date.fromisoformat(key).isocalendar()[:2]
            if settings.weekly_trade_cap and taken_in_week.get(week, 0) >= settings.weekly_trade_cap:
                found.append("week_locked")
            closed_at = trade.closed_at
            if closed_at is not None:
                close = window_bounds(date.fromisoformat(key))[1]
                at_close = settings_at(state, mode, close, trade.wall, source)
                if at_close.flat_at_close and closed_at > close + timedelta(minutes=FLAT_AT_CLOSE_GRACE_MINUTES):
                    found.append("held_past_close")
            trade.derived_flags = sorted(set(found))
            taken_on[key] = taken_on.get(key, 0) + 1
            taken_in_week[week] = taken_in_week.get(week, 0) + 1
            before.append(trade)


# --- the day ----------------------------------------------------------------


@dataclass
class DayState:
    mode: str
    session_date: str
    trades: List[Trade]
    open_trades: List[Trade]
    realized_cents: int
    consecutive_losses: int
    week_trades: int
    lock_reasons: List[str]
    budget_cents: Optional[int] = None  # what is left of the daily loss limit, net of open risk
    # A restore made inside today's window, not yet confirmed against the
    # broker: until it is, the journal may lack the day's newest records.
    unconfirmed_restore: Optional[datetime] = None
    # What the open trades would lose, with costs, if each were stopped now.
    open_risk_cents: int = 0
    # Open trades whose stop is not recorded: their risk is not known.
    open_without_stop: List["Trade"] = field(default_factory=list)
    # Trades a journal set aside today showed opened today that this journal
    # does not hold, and the file that showed them.
    missing_trades: int = 0
    missing_from: Optional[str] = None
    # The lock reason those trades give, when they are missing: the one lock
    # that logging them clears.
    gap_reason: Optional[str] = None
    # The lock reasons the day's profit and loss gives (the daily loss limit,
    # a losing run): a win among trades this journal lacks could lift them.
    pnl_reasons: List[str] = field(default_factory=list)

    def risk_budget(self, cap: Optional[int], size_to_daily_limit: bool) -> Optional[int]:
        """The most the next trade may risk: the cap, or less when the daily
        limit has less than that left."""
        if not cap:
            return cap
        if size_to_daily_limit and self.budget_cents is not None:
            return max(0, min(cap, self.budget_cents))
        return cap

    @property
    def trades_taken(self) -> int:
        return len(self.trades)

    @property
    def locked(self) -> bool:
        return bool(self.lock_reasons)

    @property
    def session_reasons(self) -> List[str]:
        """The lock reasons that stand for the rest of the session: all but
        the trades a journal set aside today showed and this one does not yet
        account for, which logging them clears."""
        return [reason for reason in self.lock_reasons if reason != self.gap_reason]

    @property
    def gap_fills_day(self) -> bool:
        """Whether the trades a journal set aside today showed, which this
        one does not yet account for, and the trades this one holds by now
        reach the day's trade limit. They opened before the move: logged, the
        day is done from the moment its second trade opened."""
        return bool(self.missing_trades) and self.trades_taken + self.missing_trades >= MAX_TRADES_PER_DAY

    @property
    def locked_for_session(self) -> bool:
        """Locked by a reason that stands for the rest of the session: any
        but the missing trades of a journal set aside today, unless logging
        them reaches the day's trade limit."""
        return bool(self.session_reasons) or self.gap_fills_day


def open_risk(trades: List[Trade], now: datetime, settings: Optional[Settings]) -> Tuple[int, List[Trade]]:
    """What the open trades would lose if each were stopped now at the stop in
    force: the distance from the entry to the stop on the losing side, on the
    contracts still open, and, with the settings, both commissions and one
    tick of slippage per contract (the entry's slippage is in its fill). A
    stop past the entry adds nothing. Trades with no stop recorded are
    returned apart: their risk is not known."""
    total, unknown = 0, []
    for trade in trades:
        stop, left = trade.stop_at(now), trade.remaining(now)
        if stop is None:
            unknown.append(trade)
            continue
        loss_ticks = max(0, favour(trade.direction, trade.entry) - favour(trade.direction, stop))
        total += loss_ticks * left * trade.inst.tick_value_cents
        if settings is not None:
            total += left * round_trip_cost_cents(trade.inst, settings.commission_side_cents(trade.instrument),
                                                  settings.slippage_ticks, 1)
    return total, unknown


def chains_of(entries: List[Dict], then: Optional[Dict] = None) -> Tuple[Dict[str, str], Dict[Tuple[str, str], str]]:
    """The chains of voids and relogs: each entry's trade id mapped to the
    first trade of its chain, and each check, as (clock, check id), mapped to
    the chain of the trade it approved. `then` is an entry not yet written,
    placed after all of them.

    A chain is one trade: an entry, the entries that log it again (naming it
    with --relogs, or on the same check), and so on through every void, in
    the order they were written. The trade belongs to the check of the last
    entry logged for it on a check. An entry named with --relogs by one on
    another check was logged on the wrong check: its chain moves to that
    check, and an entry logged later on the check it left is a trade of its
    own. Entries of different clocks are never one trade."""
    ordered = sorted(entries, key=_by_wall) + ([then] if then is not None else [])
    rank = {record["trade_id"]: place for place, record in enumerate(ordered)}
    parent = {trade_id: trade_id for trade_id in rank}
    mode_of = {record["trade_id"]: record["mode"] for record in ordered}

    def root(trade_id: str) -> str:
        while parent[trade_id] != trade_id:
            parent[trade_id] = parent[parent[trade_id]]
            trade_id = parent[trade_id]
        return trade_id

    def join(one: str, other: str) -> None:
        one, other = root(one), root(other)
        if one != other:
            first, later = (one, other) if rank[one] < rank[other] else (other, one)
            parent[later] = first

    of_check: Dict[Tuple[str, str], str] = {}  # a check -> a trade of its chain
    for record in ordered:
        trade_id, named = record["trade_id"], record.get("relogs")
        if named in parent and mode_of[named] == record["mode"]:
            join(trade_id, named)
        if record.get("check_id"):
            check = (record["mode"], record["check_id"])
            if check in of_check:
                join(trade_id, of_check[check])
            top = root(trade_id)
            for other in [other for other, member in of_check.items() if other != check and root(member) == top]:
                del of_check[other]
            of_check[check] = trade_id
    return ({trade_id: root(trade_id) for trade_id in parent},
            {check: root(member) for check, member in of_check.items()})


def entry_chains(entries: List[Dict]) -> Dict[str, str]:
    """Each entry's trade id mapped to the first trade of its chain (see
    chains_of)."""
    return chains_of(entries)[0]


def set_aside_gap(state: State, mode: str, session_date: str, now: datetime) -> Optional[Tuple[int, int, Dict]]:
    """The journal set aside on a day, by `now`, that showed the most trades
    opened that day which this journal does not account for: how many it
    showed, how many of those this journal accounts for, and its record. None
    when every one is accounted for.

    A trade the old file showed is accounted for by an entry of that day
    opened before the move, counted once through a chain of voids and
    relogs. A trade opened after the move, or in its own second, is not one
    the old file held. The entry stands, or was voided after the first move
    that counted the day's trades once it had opened: logging a trade the old
    file held and voiding it, with its reason, accounts for it on the record,
    and an entry can be voided only after its session. A later move carries
    that count, so a void made between two moves still accounts for it. An
    entry already voided when the first file was moved was never counted."""
    if mode != "live":
        return None
    moves = sorted((record for record in state.restores
                    if record["type"] == "set_aside" and record["session_date"] == session_date
                    and parse_iso(record["at"]) <= now and record.get("day_trades", 0)),
                   key=lambda record: parse_iso(record["at"]))
    if not moves:
        return None
    entries = [record for record in state.records if record["type"] == "entry" and record["mode"] == mode]
    chain = entry_chains(entries)
    voided_at: Dict[str, datetime] = {}  # an entry's id -> when its first void was written
    for record in state.records:
        if record["type"] == "void":
            written = parse_iso(record["wall"])
            voided_at[record["target"]] = min(voided_at.get(record["target"], written), written)

    def stood(record: Dict) -> bool:
        opened = parse_iso(record["at"])
        first = next(parse_iso(move["wall"]) for move in moves if parse_iso(move["at"]) > opened)
        voided = voided_at.get(record["id"])
        return voided is None or voided > first

    worst = None
    for move in moves:
        moment = parse_iso(move["at"])
        held = len({chain[record["trade_id"]] for record in entries
                    if record["session_date"] == session_date and parse_iso(record["at"]) < moment
                    and stood(record)})
        gap = move["day_trades"] - held
        if gap > 0 and (worst is None or gap > worst[0] - worst[1]):
            worst = (move["day_trades"], held, move)
    return worst


def missing_trades(state: State, mode: str, session_date: str, now: datetime) -> Tuple[int, Optional[str]]:
    """How many more trades opened on a day a journal set aside that day
    showed than this journal accounts for, and that file's name."""
    gap = set_aside_gap(state, mode, session_date, now)
    if gap is None:
        return 0, None
    shown, held, move = gap
    return shown - held, move["file"]


def day_state(state: State, *, mode: str, session_date: str, now: datetime,
              max_risk_cents: Optional[int], settings: Optional[Settings] = None) -> DayState:
    """The day's counters as they stood at `now`. With the settings, the
    estimated costs of stopping the open trades come off what is left of the
    daily limit too."""
    mine = state.trades_in(mode)
    # Trades count on the day they were opened; profit and loss on the day the
    # exit was filled, so a trade held overnight and stopped out in the morning
    # counts against that morning's limits.
    todays = sorted((trade for trade in mine if trade.session_date == session_date and trade.opened_at <= now),
                    key=lambda trade: trade.order)
    run = losing_run(mine, session_date, now)
    realized = realized_on(mine, session_date, now)

    week = date.fromisoformat(session_date).isocalendar()[:2]
    week_trades = sum(
        1 for trade in state.trades_in(mode)
        if trade.opened_at <= now and date.fromisoformat(trade.session_date).isocalendar()[:2] == week
    )

    reasons: List[str] = []
    budget = None
    if len(todays) >= MAX_TRADES_PER_DAY:
        reasons.append(f"{len(todays)} of {MAX_TRADES_PER_DAY} trades taken")
    missing, missing_from = missing_trades(state, mode, session_date, now)
    gap_reason = None
    if missing:
        gap_reason = (f"the journal set aside today ({missing_from}) showed {missing} trade(s), opened before it "
                      "was moved, that this one does not account for: log each as it happened")
        reasons.append(gap_reason)
    if mode == "live" and is_session_day(date.fromisoformat(session_date)):
        close = window_bounds(date.fromisoformat(session_date))[1]
        for record in state.imports:
            made = parse_iso(record["at"])
            if (record["checked"] != "verified" and made <= now and made < close
                    and made.astimezone(ET).date().isoformat() == session_date):
                reasons.append(f"the journal took in rows no digest vouches for at {made.astimezone(ET):%H:%M} ET "
                               "(journal import): today's count may be incomplete")
                break
    pnl_reasons: List[str] = []
    if run >= MAX_CONSECUTIVE_LOSSES:
        reasons.append(f"{run} consecutive losses")
        pnl_reasons.append(reasons[-1])
    still_open = state.open_trades(mode, now)
    at_risk, no_stop = open_risk(still_open, now, settings)
    if max_risk_cents:
        limit = DAILY_LOSS_MULTIPLE * max_risk_cents
        # An open trade's loss to its stop is booked the day it is stopped:
        # the next trade is sized as if it already had been.
        budget = limit + realized - at_risk
        if realized <= -limit:
            reasons.append(f"daily loss limit hit ({usd_str(realized)} against -{usd_str(limit)})")
            pnl_reasons.append(reasons[-1])

    return DayState(
        mode=mode,
        session_date=session_date,
        trades=todays,
        open_trades=still_open,
        realized_cents=realized,
        consecutive_losses=run,
        week_trades=week_trades,
        lock_reasons=reasons,
        budget_cents=budget,
        unconfirmed_restore=unconfirmed_restore(state, session_date, now) if mode == "live" else None,
        open_risk_cents=at_risk,
        open_without_stop=no_stop,
        missing_trades=missing,
        missing_from=missing_from,
        gap_reason=gap_reason,
        pnl_reasons=pnl_reasons,
    )


def restored_in_window(state: State, session_date: str) -> List[datetime]:
    """When the journal was restored (imported into, or set aside) inside one
    session's window."""
    day = date.fromisoformat(session_date)
    if not is_session_day(day):
        return []
    open_at, close_at = window_bounds(day)
    return [parse_iso(record["at"]) for record in state.restores
            if record["mode"] == "live" and open_at <= parse_iso(record["at"]) < close_at]


def unconfirmed_restore(state: State, session_date: str, now: datetime,
                        confirmed_by: Optional[datetime] = None) -> Optional[datetime]:
    """When the restores made inside the window, by `now`, that the trader has
    not confirmed against the broker since began: the first of them, or None
    when the last one is confirmed. A mirror can lack the rows written after
    its last copy; the digest cannot show what was never copied. A fill made
    after that first restore is held until the day is confirmed.

    `confirmed_by` counts confirmations made up to that later moment too: a
    fill made between a restore and its confirmation is judged on the journal
    the trader has since vouched for."""
    pending = pending_restores(state, session_date, now, confirmed_by)
    return pending[0] if pending else None


def pending_restores(state: State, session_date: str, now: datetime,
                     confirmed_by: Optional[datetime] = None) -> List[datetime]:
    """The restores made inside the window, by `now`, that the trader has not
    confirmed against the broker since, earliest first (see
    unconfirmed_restore)."""
    made = sorted(moment for moment in restored_in_window(state, session_date) if moment <= now)
    until = max(now, confirmed_by) if confirmed_by is not None else now
    vouched = max((moment for moment in confirmations(state, session_date) if moment <= until), default=None)
    # A confirmation covers the restores made strictly before it: no record an
    # import brings in is dated after the import, so a confirmation copied in
    # with the rows cannot vouch for that import.
    return [moment for moment in made if vouched is None or moment >= vouched]


def confirmations(state: State, session_date: str) -> List[datetime]:
    """When the trader confirmed a day with the broker: the confirmations this
    journal holds, and those a journal set aside since showed for that day. A
    confirmation lost with a damaged file still vouches for the restores made
    before it."""
    moments = [parse_iso(record["at"]) for record in state.confirms if record["session_date"] == session_date]
    for record in state.restores:
        if record["type"] == "set_aside":
            carried = (parse_iso(moment) for moment in record.get("confirmed", []))
            moments.extend(moment for moment in carried if session_date_of(moment) == session_date)
    return moments


def session_date_of(moment: datetime) -> str:
    return moment.astimezone(ET).date().isoformat()
