"""Everything the engine knows, rebuilt from the journal on every run.

Nothing here is stored. Settings, zones, trades and the day's counters are all
derived by replaying the journal, so there is one source of truth and no state
file that can drift away from it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from fractions import Fraction
from typing import Dict, List, Optional, Tuple

from .config import (
    DAILY_LOSS_MULTIPLE,
    DEFAULT_COMMISSION_SIDE_CENTS,
    DEFAULT_PHASE,
    DEFAULT_SIZE_TO_DAILY_LIMIT,
    DEFAULT_SLIPPAGE_TICKS,
    DEFAULT_STOP_ANCHOR,
    FIRST_CAP_IN_SESSION_MAX_CENTS,
    INSTRUMENTS,
    MAX_CONSECUTIVE_LOSSES,
    MAX_TRADES_PER_DAY,
    STOP_ANCHORS,
)
from .journal import parse_iso
from .market_calendar import ET
from .sizing import favour
from .ticks import to_ticks, usd_str

# MES and ES share one price grid, so prices that belong to no instrument
# (zones) are parsed on it.
GRID = INSTRUMENTS["MES"]

# What a `void` record may cancel. Zones and settings are left out on purpose:
# they have their own commands, which only ever tighten during a session.
VOIDABLE = ("entry", "exit", "stop_move", "review", "note", "check", "event", "reconcile")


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


def resolve_settings(config_records: List[Dict], *, now: datetime,
                     open_at: Optional[datetime], frozen: bool) -> Tuple[Settings, Dict]:
    """The settings in force, and the changes waiting for the next session.

    Controls are frozen at the 09:30 open: raising the risk cap, unlocking ES
    or switching a strict rule off during a session takes effect the next
    session. Lowering risk applies immediately. `frozen` is False in replay,
    where the journal's real timestamps mean nothing to the simulated clock.
    """
    values = {key: getattr(Settings(), fieldname) for key, fieldname in SETTING_FIELDS.items()}
    pending: Dict = {}
    for record in config_records:
        key, value = record.get("key"), record.get("value")
        if key not in SETTING_FIELDS:
            continue
        written = parse_iso(record["at"])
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

    def on_contract(self, contract: Optional[str]) -> bool:
        """False only when both sides are known and differ: a zone marked on
        another contract month is a level at the wrong price."""
        return self.contract is None or contract is None or self.contract == contract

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
    removed: bool = False

    @property
    def clock(self) -> str:
        return f"{self.minute // 60:02d}:{self.minute % 60:02d}"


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

    @property
    def inst(self):
        return INSTRUMENTS[self.instrument]

    @property
    def sign(self) -> int:
        return 1 if self.direction == "long" else -1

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

    def realized_cents(self, as_of: Optional[datetime] = None) -> int:
        """Profit or loss on what has been closed, net of recorded fees."""
        total = 0
        for fill in self.exits_until(as_of):
            total += self.sign * (fill.price - self.entry) * fill.contracts * self.inst.tick_value_cents
            total -= fill.fees_cents
        return total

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
        found = list(self.flags) + list(self.exit_flags)
        if self.widened:
            found.append("stop_widened")
        return sorted(set(found))

    @property
    def adherent(self) -> Optional[bool]:
        if self.violations:
            return False
        if self.review is None:
            return None
        return self.review.get("adherence") == "Y"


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

    def zone(self, zone_id: str, mode: str) -> Optional[Zone]:
        for zone in self.zones:
            if zone.mode == mode and zone.zone_id.lower() == zone_id.lower():
                return zone
        return None

    def trades_in(self, mode: str) -> List[Trade]:
        return [trade for trade in self.trades.values() if trade.mode == mode]

    def open_trades(self, mode: str, as_of: Optional[datetime] = None) -> List[Trade]:
        return [trade for trade in self.trades_in(mode) if trade.is_open(as_of)]

    def record(self, record_id: str) -> Optional[Dict]:
        for record in self.records:
            if record["id"] == record_id:
                return record
        return None


# Records that point at another record. They are applied after everything
# else, in the order they were really written.
DEPENDENT = ("zone_remove", "event_remove", "stop_move", "exit", "review")


def build_state(records: List[Dict]) -> State:
    voided: Dict[str, str] = {}
    for record in records:
        if record["type"] == "void":
            voided[record["target"]] = record.get("reason", "")

    config_records: List[Dict] = []
    zones: List[Zone] = []
    events: List[Event] = []
    checks: Dict[str, Dict] = {}
    trades: Dict[str, Trade] = {}
    reconciles: List[Dict] = []

    # A journal restored from its mirror can hold older records after newer
    # ones. The order of the lines must never decide what a trade or a setting
    # looks like, so a record that points at another (an exit at its entry, a
    # removal at its zone) is applied after the records it can point at, and
    # settings are replayed in the order they were made.
    standing = [r for r in records if r["id"] not in voided and r["type"] not in DEPENDENT + ("void",)]
    pointing = sorted((r for r in records if r["id"] not in voided and r["type"] in DEPENDENT),
                      key=lambda r: r["wall"])

    for record in standing + pointing:
        rtype = record["type"]
        at = parse_iso(record["at"])
        mode = record["mode"]

        if rtype == "config":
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
            ))

        elif rtype == "zone_remove":
            for zone in zones:
                if zone.mode == mode and zone.zone_id == record["zone_id"]:
                    zone.removed_at = at if zone.removed_at is None else min(zone.removed_at, at)

        elif rtype == "event":
            hours, minutes = record["time"].split(":")
            events.append(Event(
                event_id=record["event_id"],
                day=date.fromisoformat(record["date"]),
                minute=int(hours) * 60 + int(minutes),
                name=record["name"],
                tier=int(record.get("tier", 1)),
                mode=mode,
            ))

        elif rtype == "event_remove":
            for event in events:
                if event.event_id == record["event_id"]:
                    event.removed = True

        elif rtype == "check":
            checks[record["id"]] = record

        elif rtype == "reconcile":
            reconciles.append(record)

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
            )

        elif rtype in ("stop_move", "exit", "review"):
            trade = trades.get(record.get("trade_id"))
            if trade is None:
                continue  # its entry was voided
            if rtype == "stop_move":
                trade.stop_moves.append((at, to_ticks(record["stop"], trade.inst)))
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
            else:
                trade.review = record

    config_records.sort(key=lambda r: r["at"])
    reconciles.sort(key=lambda r: r["at"])

    for trade in trades.values():
        trade.exits.sort(key=lambda fill: fill.at)
        # Stop moves are replayed in the order they happened, not the order they
        # were typed, so a move logged late cannot hide a stop that was widened.
        trade.stop_moves.sort(key=lambda move: move[0])
        stop = trade.initial_stop
        for _, price in trade.stop_moves:
            if stop is not None and favour(trade.direction, price) < favour(trade.direction, stop):
                trade.widened = True
            stop = price
        trade.stop = stop

    return State(records, voided, config_records, zones, events, checks, trades, reconciles)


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
    budget_cents: Optional[int] = None  # what is left of the daily loss limit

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


def day_state(state: State, *, mode: str, session_date: str, now: datetime,
              max_risk_cents: Optional[int]) -> DayState:
    """The day's counters as they stood at `now`."""
    todays = [
        trade for trade in state.trades_in(mode)
        if trade.session_date == session_date and trade.opened_at <= now
    ]
    closed = sorted(
        (trade for trade in todays if trade.closed_at is not None and trade.closed_at <= now),
        key=lambda trade: trade.closed_at,
    )
    run = 0
    for trade in reversed(closed):
        if trade.realized_cents() < 0:
            run += 1
        else:
            break
    realized = sum(trade.realized_cents(now) for trade in todays)

    week = date.fromisoformat(session_date).isocalendar()[:2]
    week_trades = sum(
        1 for trade in state.trades_in(mode)
        if trade.opened_at <= now and date.fromisoformat(trade.session_date).isocalendar()[:2] == week
    )

    reasons: List[str] = []
    budget = None
    if len(todays) >= MAX_TRADES_PER_DAY:
        reasons.append(f"{len(todays)} of {MAX_TRADES_PER_DAY} trades taken")
    if run >= MAX_CONSECUTIVE_LOSSES:
        reasons.append(f"{run} consecutive losses")
    if max_risk_cents:
        limit = DAILY_LOSS_MULTIPLE * max_risk_cents
        budget = limit + realized
        if realized <= -limit:
            reasons.append(f"daily loss limit hit ({usd_str(realized)} against -{usd_str(limit)})")

    return DayState(
        mode=mode,
        session_date=session_date,
        trades=todays,
        open_trades=state.open_trades(mode, now),
        realized_cents=realized,
        consecutive_losses=run,
        week_trades=week_trades,
        lock_reasons=reasons,
        budget_cents=budget,
    )


def session_date_of(moment: datetime) -> str:
    return moment.astimezone(ET).date().isoformat()
