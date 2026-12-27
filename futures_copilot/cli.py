"""Command line for the Futures Co-Pilot.

    python3 -m futures_copilot status
    python3 -m futures_copilot check --direction short --entry ... --stop ...

The co-pilot (Claude) runs these and relays the output. Every number a trader
hears during the session comes from here, not from the model's arithmetic.

Clocks:
    (nothing)                    the real clock
    --replay --at "DATE TIME"    a simulated clock, for bar-replay practice;
                                 kept apart from real trading in every count
    --backfill --at "DATE TIME"  log a real trade after the fact (enter, stop,
                                 exit only); the record is marked as backfilled
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from . import __version__, contracts
from .checklist import (
    ENTRY_FLAG_CODES,
    TRADE,
    Decision,
    RiskMeasure,
    Setup,
    contract_in_force,
    decision_payload,
    evaluate,
    hhmm,
    release_window,
    render,
    render_brief,
    risk_measure,
    standing_blocks,
    todays_releases,
    worst_fill_held,
)
from .config import (
    ALLOWED_SETUP,
    BREAKEVEN_TRIGGER_R,
    CHECK_STALE_MINUTES,
    CLOCK_YEARS,
    DAILY_LOSS_MULTIPLE,
    DEFAULT_INSTRUMENT,
    FLAT_AT_CLOSE_GRACE_MINUTES,
    GRADES,
    INSTRUMENTS,
    MAX_TRADES_PER_DAY,
    MIN_REWARD_TO_RISK,
    PARABOLIC_HINT_R,
    PHASE_INSTRUMENTS,
    PHASES,
    REJECTED_SETUPS,
    RISK_RANGE_HINT_CENTS,
    STOP_ANCHORS,
    STOP_BUFFER_TICKS,
    ZONE_COUNT_WARN,
    ZONE_WIDTH_WARN_TICKS,
)
from .contracts import ContractError
from .journal import (
    ID_PREFIX,
    MAX_RECORD_CHARS,
    Journal,
    JournalBusy,
    JournalError,
    canonical,
    digest,
    iso,
    make_record,
    new_id,
    parse_iso,
)
from .market_calendar import (
    CLOSED,
    ET,
    OPEN,
    PRE_OPEN,
    Session,
    clock_str,
    closure_name,
    previous_session_day,
    session_at,
    window_bounds,
)
from .review import compute_stats, milestone_report, render_stats
from .schema import (
    COUNT_SETTINGS,
    EXIT_REASONS,
    ID,
    LATE_TYPES,
    PRICE_INPUTS,
    RECORD_TYPES,
    ZONE_ID,
    RecordError,
    strict_date,
    usable_moment,
    validate,
    validate_together,
)
from .sizing import compute, estimate_costs, favour
from .state import (
    GRID,
    SETTING_FIELDS,
    TRADE_PARTS,
    VOIDABLE,
    DayState,
    Settings,
    State,
    Trade,
    build_state,
    chains_of,
    day_state,
    import_group,
    missing_trades,
    pending_restores,
    resolve_settings,
    set_aside_gap,
    settings_at,
    unconfirmed_restore,
)
from .ticks import PriceError, points_str, price_str, r_str, ratio_floor, to_ticks, usd_str, usd_to_cents


class UsageError(Exception):
    """The command cannot be carried out as asked."""


# --- clock ------------------------------------------------------------------


@dataclass
class Clock:
    at: datetime  # the time the rules run on
    wall: datetime  # the real time
    mode: str  # "live" or "replay"
    backfilled: bool = False
    minute_only: bool = False  # the time was typed as HH:MM, without seconds


def parse_when(text: str) -> datetime:
    """A date and time typed by the operator, read as New York time."""
    cleaned = text.strip().replace("T", " ")
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            moment = datetime.strptime(cleaned, pattern)
        except ValueError:
            continue
        if not CLOCK_YEARS[0] <= moment.year <= CLOCK_YEARS[1]:
            raise UsageError(f"the year {moment.year} is outside {CLOCK_YEARS[0]}-{CLOCK_YEARS[1]}")
        return moment.replace(tzinfo=ET)
    raise UsageError(f'cannot read the time {text!r}; write it as "2026-12-21 10:14" (New York time)')


def resolve_clock(args, real_now: datetime) -> Clock:
    replay, backfill, when = args.replay, args.backfill, args.at
    if replay and backfill:
        raise UsageError("use --replay or --backfill, not both")
    if when and not (replay or backfill):
        raise UsageError("--at needs --replay (practice on old data) or --backfill (log a real trade late)")
    if (replay or backfill) and not when:
        raise UsageError('--replay and --backfill need --at "YYYY-MM-DD HH:MM" (New York time)')
    minute_only = bool(when) and when.strip().replace("T", " ").count(":") == 1
    if replay:
        at = parse_when(when).astimezone(timezone.utc)
        if at > real_now:
            # A replay practises on data that already exists. A time typed
            # with the wrong year would also stop every later restore.
            raise UsageError("a replay time cannot be in the future")
        return Clock(at, real_now, "replay", minute_only=minute_only)
    if backfill:
        at = parse_when(when).astimezone(timezone.utc)
        if at > real_now:
            raise UsageError("a backfilled time cannot be in the future")
        return Clock(at, real_now, "live", backfilled=True, minute_only=minute_only)
    return Clock(real_now, real_now, "live")


# --- context ----------------------------------------------------------------


class Context:
    def __init__(self, journal: Journal, clock: Clock, records: Optional[List[Dict]] = None):
        self.journal = journal
        self.clock = clock
        self.written: List[Dict] = []
        self.brief: Optional[str] = None  # the market-hours form of the answer, when a command has one
        self.reload(records)

    def reload(self, records: Optional[List[Dict]] = None) -> None:
        """Rebuild everything from the journal: read from the file, or from
        `records` when the caller holds what the file now says."""
        self.state: State = build_state(self.journal.read() if records is None else records)
        self.session: Session = session_at(self.clock.at)
        self.settings, self.pending = resolve_settings(
            self.state.config_records,
            now=self.clock.at,
            open_at=self.session.open_at,
            frozen=self.clock.mode == "live",
        )
        if self.clock.mode == "replay" and self.settings.contract:
            # The contract month is a fact about today's market. It says nothing
            # about the old data a replay runs on.
            self.settings = replace(self.settings, contract=None)
        # Every setting ever recorded, ignoring the clock. Used only to measure a
        # backfilled trade that predates the first time the cap was written down.
        self.latest_settings, _ = resolve_settings(
            self.state.config_records, now=self.clock.wall, open_at=None, frozen=False)

    @property
    def mode(self) -> str:
        return self.clock.mode

    def day(self) -> DayState:
        return day_state(
            self.state,
            mode=self.mode,
            session_date=self.session.session_date.isoformat(),
            now=self.clock.at,
            max_risk_cents=self.settings.max_risk_cents,
            settings=self.settings,
        )

    def zones(self):
        return [zone for zone in self.state.zones if zone.mode == self.mode]

    def prior_checks(self, direction: str, zone_id: Optional[str]) -> int:
        """Checks already run this session for this direction at this zone."""
        if not zone_id:
            return 0
        today = self.session.session_date.isoformat()
        return sum(
            1 for record in self.state.checks.values()
            if record["mode"] == self.mode and record["session_date"] == today
            and record["direction"] == direction
            and str(record.get("inputs", {}).get("zone", "")).lower() == zone_id.lower()
            and parse_iso(record["at"]) <= self.clock.at
        )

    def events(self):
        return [event for event in self.state.events if event.mode == self.mode]

    def taken_ids(self) -> set:
        """Every id in the journal: records, trades and events."""
        taken = {record["id"] for record in self.state.records}
        taken.update(record["trade_id"] for record in self.state.records if record["type"] == "entry")
        taken.update(record["event_id"] for record in self.state.records if record["type"] == "event")
        return taken

    def fresh_id(self, prefix: str) -> str:
        return new_id(prefix, self.taken_ids())

    def write(self, rtype: str, payload: Dict, *, mode: Optional[str] = None,
              at: Optional[datetime] = None, record_id: Optional[str] = None) -> Dict:
        return self.write_all(rtype, [payload], mode=mode, at=at, record_id=record_id)[0]

    def write_all(self, rtype: str, payloads: List[Dict], *, mode: Optional[str] = None,
                  at: Optional[datetime] = None, record_id: Optional[str] = None) -> List[Dict]:
        """Write records of one type together: checked as one, appended as one."""
        made = [make_record(
            rtype, payload,
            at=at or self.clock.at, wall=self.clock.wall,
            mode=mode or self.mode,
            record_id=(record_id if record_id and len(payloads) == 1 else None) or self.fresh_id(ID_PREFIX[rtype]),
        ) for payload in payloads]
        for record in made:
            # Every record written fits one cell of the mirror.
            size = len(canonical(record))
            if size > MAX_RECORD_CHARS:
                raise UsageError(f"that is too much text for one journal record ({size} characters, "
                                 f"limit {MAX_RECORD_CHARS}). Shorten it")
        try:
            for record in made:
                validate(record, "the new record")
            # With the journal they join: a record that would make the whole
            # file unreadable (a second zone with one id) is never written.
            listed = self.state.records + made
            first = len(self.state.records)
            validate_together(listed, lambda index: "the new record" if index >= first
                              else f"journal line {index + 1}")
        except RecordError as error:
            raise UsageError(f"the engine will not write a record it could not read back: {error}") from None
        self.journal.append_all(made)
        self.written.extend(made)
        # The journal is locked for the whole command, so the file now holds
        # what was read plus these lines: no need to read it all again. The
        # records are taken back from their stored form, as a read gives them.
        self.reload(self.state.records + [json.loads(canonical(record)) for record in made])
        return made


# --- small formatters -------------------------------------------------------


def span(minutes: int) -> str:
    hours, rest = divmod(max(0, minutes), 60)
    if hours >= 24:
        days, hours = divmod(hours, 24)
        return f"{days}d {hours}h"
    return f"{hours}h {rest:02d}m" if hours else f"{rest} min"


def et_clock(moment: datetime) -> str:
    return f"{moment.astimezone(ET):%H:%M} ET"


# Number settings where zero means the option is off.
OFF_WHEN_ZERO = ("last_entry_minutes", "weekly_trade_cap", "min_stop_ticks", "max_contracts")


def setting_text(key: str, value) -> str:
    if key in ("max_risk", "balance", "commission_mes", "commission_es"):
        return "not set" if value is None else usd_str(value)
    if key == "contract":
        if value is None:
            return "not set"
        return f"{contracts.code('MES', value)} / {contracts.code('ES', value)} ({contracts.month_name(value)})"
    if key in OFF_WHEN_ZERO and not value:
        return "off"
    if isinstance(value, bool):
        return "on" if value else "off"
    return str(value)


def fingerprint(records: List[Dict]) -> str:
    """Enough to tell whether a mirror holds the same journal: the count, the
    record written last and a digest of what every record says. Neither
    depends on the order of the lines."""
    if not records:
        return "Journal: empty"
    last = max(records, key=lambda record: (record["wall"], record["at"], record["id"]))
    return (f"Journal: {len(records)} records, last {last['id']} written {last['wall']}, "
            f"digest {digest(records)}")


def trade_line(trade: Trade) -> str:
    inst = trade.inst
    parts = [f"{trade.trade_id} {trade.direction.upper()} {trade.contracts} {trade.instrument} "
             f"from {price_str(trade.entry, inst)}"]
    parts.append(f"stop {price_str(trade.stop, inst)}" if trade.stop is not None else "NO STOP RECORDED")
    if trade.target is not None:
        parts.append(f"target {price_str(trade.target, inst)}")
    return ", ".join(parts)


def day_line(day: DayState, settings: Settings) -> str:
    text = (f"Day: {day.trades_taken} of {MAX_TRADES_PER_DAY} trades | realized {usd_str(day.realized_cents)} | "
            f"consecutive losses {day.consecutive_losses} | this week {day.week_trades}")
    if settings.max_risk_cents:
        text += f" | loss limit -{usd_str(DAILY_LOSS_MULTIPLE * settings.max_risk_cents)}"
        if day.realized_cents < 0 and day.budget_cents is not None:
            text += f" ({usd_str(max(0, day.budget_cents))} left)"
    return text


def restore_line(made: datetime, locked: bool = False) -> str:
    """The route after a restore made inside the window. A locked day
    approves nothing: a fill made after the lock goes in as unapproved."""
    after = ("on its check, or with --unapproved once made after the day locked" if locked
             else "on its check, before any new check")
    return (f"RESTORED AT {et_clock(made)}, INSIDE THE WINDOW: no check approves a trade until the trader confirms "
            "today with the broker. Ask for every fill, stop move and exit since the mirror's last row, log each "
            "one made before the restore (--backfill --at the time it happened), then: journal confirm. Then log "
            f"each fill made after the restore {after}")


def lock_line(day: DayState) -> Optional[str]:
    """The day's lock. A lock by the trades a journal set aside today
    showed, and nothing else, clears once each is logged: no new trade
    until then."""
    if not day.locked:
        return None
    end = "Done for the day. Walk away." if day.locked_for_session else "No new trade until each one is logged."
    return f"DAY LOCKED: {'; '.join(day.lock_reasons)}. {end}"


def summarize(record: Dict) -> str:
    """One line a person can read, for the journal tail and the mirror."""
    rtype = record["type"]
    if rtype == "config":
        return f"setting {record['key']} = {setting_text(record['key'], record['value'])}"
    if rtype == "zone":
        return f"zone {record['zone_id']} {record['low']}-{record['high']} {record.get('label', '')}".strip()
    if rtype == "zone_remove":
        return f"zone {record['zone_id']} removed"
    if rtype == "event":
        return f"event {record['date']} {record['time']} ET {record['name']}"
    if rtype == "event_remove":
        return f"event {record['event_id']} removed"
    if rtype == "check":
        inputs = record.get("inputs", {})
        return (f"{record['headline']} | {record['direction']} {record['instrument']} "
                f"entry {inputs.get('entry', '?')} stop {inputs.get('stop', '?')}")
    if rtype == "entry":
        tag = "" if record.get("approved") else " UNAPPROVED"
        return (f"{record['trade_id']}{tag} {record['direction']} {record['contracts']} {record['instrument']} "
                f"at {record['fill']} stop {record.get('stop') or 'none'}")
    if rtype == "stop_move":
        return f"{record['trade_id']} stop to {record['stop']}" + (" WIDENED" if record.get("widened") else "")
    if rtype == "exit":
        return f"{record['trade_id']} exit {record['contracts']} at {record['price']} ({record.get('reason', '')})"
    if rtype == "review":
        return (f"{record['trade_id']} grade {record['grade']} adherence {record['adherence']}: "
                f"{record.get('note', '')}")
    if rtype == "mark":
        return f"{record['trade_id']} reached {record['price']} (given to manage)"
    if rtype == "note":
        return f"note: {record.get('text', '')}"
    if rtype == "reconcile":
        return f"reconciled {record['date']} with the broker: {'matches' if record['matches'] else 'MISMATCH'}"
    if rtype == "void":
        return f"void {record['target']}: {record.get('reason', '')}"
    if rtype == "import":
        late = f", {len(record['late'])} counted from the import" if record.get("late") else ""
        part = f" (record {record['part'][0]} of {record['part'][1]})" if record.get("part") else ""
        return f"journal import{part}: {record['added']} record(s), digest {IMPORT_WORDS[record['checked']]}{late}"
    if rtype == "set_aside":
        kind = "a journal that read" if record["readable"] else "a damaged journal"
        return f"journal set aside ({kind}), kept as {record['file']}"
    if rtype == "confirm":
        return f"the trader confirmed {record['session_date']} against the broker: {record.get('note', '')}".rstrip(": ")
    return rtype


IMPORT_WORDS = {"verified": "verified", "partial": "verified in part", "none": "NOT GIVEN", "failed": "FAILED"}


def import_lines(ctx: Context, since: datetime, until: datetime) -> List[str]:
    """The imports made between two moments, one line each. An import written
    as several records is one import."""
    groups: Dict[str, List[Dict]] = {}
    for record in ctx.state.imports:
        made = parse_iso(record["at"])
        if since <= made <= until:
            groups.setdefault(import_group(record), []).append(record)
    lines = []
    for records in groups.values():
        first, late = records[0], sum(len(record.get("late", [])) for record in records)
        lines.append(f"Journal import at {clock_str(parse_iso(first['at']))}: {first['added']} record(s), digest "
                     f"{IMPORT_WORDS[first['checked']]}"
                     + (f"; {late} setting, zone or check record(s) counted from the import" if late else ""))
    return lines


# --- commands ---------------------------------------------------------------


def cmd_status(ctx: Context, args) -> str:
    session, settings, day = ctx.session, ctx.settings, ctx.day()
    lines = [clock_str(ctx.clock.at) + ("  [REPLAY CLOCK]" if ctx.mode == "replay" else "")]
    nxt = f"{ctx.session.next_open.astimezone(ET):%a %Y-%m-%d} 09:30 ET"
    if session.status == OPEN:
        lines.append(f"Window: OPEN, {span(session.minutes_left)} left (closes 11:30 ET)")
    elif session.status == PRE_OPEN:
        lines.append(f"Window: NOT OPEN YET. Opens 09:30 ET, in {span(session.minutes_to_open)}. No trading before then.")
    elif session.status == CLOSED:
        lines.append(f"Window: CLOSED at 11:30 ET. Stop trading. Next session {nxt}, in {span(session.minutes_to_open)}.")
    else:
        lines.append(f"Window: NO SESSION TODAY ({session.reason}). Next session {nxt}, in {span(session.minutes_to_open)}.")
    if session.early_close:
        lines.append(f"NYSE closes early today ({session.early_close}): thin session.")

    cap = settings.max_risk_cents
    allowed = "/".join(PHASE_INSTRUMENTS[settings.phase])
    lines.append(f"Phase {settings.phase} | instrument {allowed} | risk cap {setting_text('max_risk', cap)} | "
                 f"stop beyond the {settings.stop_anchor}")
    if not cap:
        lines.append("RISK CAP NOT SET: nothing can be sized until it is (config set max_risk AMOUNT).")
    for key, value in ctx.pending.items():
        lines.append(f"Waiting for the next session: {key} -> {setting_text(key, value)}")
    options = [key for key in ("news_blackout", "flat_at_close", "size_includes_costs") if getattr(settings, key)]
    options += [f"{key} {getattr(settings, key)}" for key in OFF_WHEN_ZERO if getattr(settings, key)]
    if options:
        lines.append("Options on: " + ", ".join(options))
    relaxed = [key for key in ("require_premarked_zone", "one_position", "size_to_daily_limit")
               if not getattr(settings, key)]
    if relaxed:
        lines.append("Switched OFF: " + ", ".join(relaxed))
    if ctx.mode == "live":
        lines.extend(contract_lines(ctx))

    lines.append(day_line(day, settings))
    locked = lock_line(day)
    if locked:
        lines.append(locked)
    if day.unconfirmed_restore is not None:
        lines.append(restore_line(day.unconfirmed_restore, day.locked_for_session))
    if session.status == CLOSED and day.open_trades:
        if settings.flat_at_close:
            lines.append("flat_at_close is on: CLOSE THE OPEN POSITION NOW.")
        else:
            lines.append("The window is closed: no new entries. The open trade runs to its stop or target; "
                         "the stop only tightens. Cancel any resting entry order.")
    for trade in day.open_trades:
        text = "Open: " + trade_line(trade)
        if trade.initial_stop is not None:
            distance = abs(trade.entry - trade.initial_stop)
            level = trade.entry + trade.sign * BREAKEVEN_TRIGGER_R * distance
            text += f" (+{BREAKEVEN_TRIGGER_R}R at {price_str(level, trade.inst)})"
        lines.append(text)

    zones = [zone for zone in ctx.zones() if zone.registered(ctx.clock.at) and not zone.removed(ctx.clock.at)]
    if zones:
        lines.append(f"Zones ({len(zones)}):")
        for zone in sorted(zones, key=lambda z: -z.high):
            lines.append("  " + zone_line(zone, session, contract_in_force(settings, session.session_date)))
        if len(zones) > ZONE_COUNT_WARN:
            lines.append(f"  {len(zones)} zones are marked: with this many levels price is always near one. "
                         "Keep the major ones.")
    else:
        lines.append("Zones: none marked. Criterion 2 cannot pass without a zone marked before the open.")
    for event in todays_releases(ctx.events(), session):
        lines.append("Release today: " + release_text(event, settings))
    if ctx.mode == "live":
        start = datetime.combine(session.session_date, datetime.min.time(), tzinfo=ET)
        lines.extend(import_lines(ctx, start, ctx.clock.wall))
    lines.append(fingerprint(ctx.state.records))
    return "\n".join(lines)


def contract_lines(ctx: Context) -> List[str]:
    """Which contract month is being traded, and when it stops."""
    settings, day = ctx.settings, ctx.session.session_date
    symbol = PHASE_INSTRUMENTS[settings.phase][0]
    front = contracts.code(symbol, contracts.front(day))
    tracked = settings.contract
    if tracked is None:
        lines = [f"Contract month not set (the front month is {front}). A zone is taken to be on the front month "
                 f"of the day it was marked: after a roll, a zone marked before it is on the old month and cannot "
                 f"be used, and every check is NO TRADE until it is removed before an open. To record it: "
                 f"config set contract {front}"]
        tracked = contracts.front(day)
    else:
        last = contracts.expiry_day(tracked)
        if ctx.clock.at >= contracts.expiry_moment(tracked):
            return [f"CONTRACT EXPIRED: {contracts.code(symbol, tracked)} stopped trading {last:%a %Y-%m-%d}. "
                    f"Set the current one: config set contract {front}"]
        lines = [f"Contract {contracts.code(symbol, tracked)}: last trading day {last:%a %Y-%m-%d} "
                 f"({(last - day).days} days)"]
    if contracts.in_roll_window(tracked, day):
        lines.append(f"Roll window: volume is moving to {contracts.code(symbol, contracts.next_after(tracked))}. "
                     "Zones do not carry from one contract to the next.")
    return lines


def release_text(event, settings: Settings) -> str:
    text = f"{event.clock} ET {event.name} (tier {event.tier})"
    start, end = release_window(event)
    if end > start:
        rule = "no new entry" if settings.news_blackout else "proposed no-entry window"
        text += f": {rule} {hhmm(start)}-{hhmm(end)} ET"
    return text


def zone_line(zone, session: Session, contract: Optional[str] = None) -> str:
    band = f"{zone.zone_id} {price_str(zone.low, GRID)}-{price_str(zone.high, GRID)}"
    if zone.label:
        band += f" {zone.label}"
    marked = f"marked {zone.registered_at.astimezone(ET):%b %d %H:%M} ET"
    if not zone.on_contract(contract):
        where = (f"on {contracts.code('MES', zone.contract)}" if zone.contract else
                 f"while {contracts.code('MES', zone.marked_on)} was the front month, with no contract month on record")
        return f"{band} ({marked} {where}: ANOTHER CONTRACT MONTH, unusable until removed and marked again)"
    if session.open_at is None:
        return f"{band} ({marked})"
    if zone.premarked(session.open_at):
        return f"{band} (pre-marked, {marked})"
    return f"{band} ({marked}, after the open: a level in the path today, an entry zone from the next session)"


def parse_bool(text: str) -> bool:
    lowered = text.strip().lower()
    if lowered in ("yes", "y", "true", "on", "1"):
        return True
    if lowered in ("no", "n", "false", "off", "0"):
        return False
    raise UsageError(f"{text!r} is not yes or no")


def parse_setting(key: str, text: str, today: date):
    if key == "stop_anchor":
        value = text.strip().lower()
        if value not in STOP_ANCHORS:
            raise UsageError(f"stop_anchor must be one of {', '.join(STOP_ANCHORS)}")
        return value
    if key == "contract":
        return contracts.parse(text, today)
    if key in COUNT_SETTINGS:
        if key in OFF_WHEN_ZERO and text.strip().lower() == "off":
            return 0
        try:
            number = int(text)
        except ValueError:
            raise UsageError(f"{key} must be a whole number") from None
        if not 0 <= number <= COUNT_SETTINGS[key]:
            raise UsageError(f"{key} must be between 0 and {COUNT_SETTINGS[key]}")
        return number
    if key == "phase":
        cleaned = re.sub(r"[^A-Z]", "", text.upper())
        names = {re.sub(r"[^A-Z]", "", phase): phase for phase in PHASES}
        names.update({"MICRO": "LIVE_MICRO", "EMINI": "LIVE_EMINI", "LIVEES": "LIVE_EMINI"})
        if cleaned not in names:
            raise UsageError(f"phase must be one of {', '.join(PHASES)}")
        return names[cleaned]
    if key == "max_risk":
        cents = usd_to_cents(text, "risk cap")
        if cents <= 0:
            raise UsageError("the risk cap must be above zero")
        return cents
    if key in ("balance", "commission_mes", "commission_es"):
        cents = usd_to_cents(text, key)
        if cents < 0:
            raise UsageError(f"{key} cannot be negative")
        return cents
    return parse_bool(text)


def cmd_config(ctx: Context, args) -> str:
    if args.action == "show":
        lines = ["Settings in force:"]
        for key, fieldname in SETTING_FIELDS.items():
            lines.append(f"  {key}: {setting_text(key, getattr(ctx.settings, fieldname))}")
        for key, value in ctx.pending.items():
            lines.append(f"Waiting for the next session: {key} -> {setting_text(key, value)}")
        return "\n".join(lines)
    if args.key not in SETTING_FIELDS:
        raise UsageError(f"unknown setting {args.key!r}; settings are {', '.join(SETTING_FIELDS)}")
    if args.value is None:
        raise UsageError("config set needs a value")
    if ctx.clock.mode != "live" or ctx.clock.backfilled:
        raise UsageError("settings are changed on the real clock only")
    value = parse_setting(args.key, args.value, ctx.session.session_date)
    if args.key == "contract" and ctx.clock.at >= contracts.expiry_moment(value):
        raise UsageError(
            f"{contracts.code('MES', value)} stopped trading {contracts.expiry_day(value):%a %Y-%m-%d}; "
            f"the current contract is {contracts.code('MES', contracts.front(ctx.session.session_date))}")
    first_cap = args.key == "max_risk" and ctx.settings.max_risk_cents is None
    ctx.write("config", {"key": args.key, "value": value}, mode="live")
    shown = setting_text(args.key, value)
    if args.key in ctx.pending:
        if first_cap:
            low, high = (usd_str(cents) for cents in RISK_RANGE_HINT_CENTS)
            return (f"max_risk -> {shown} is recorded and takes effect at the next session: a first cap above "
                    f"{high} cannot start in the middle of one. To trade today, set a cap inside the plan's "
                    f"{low} to {high} range.")
        waiting = ctx.pending[args.key]
        if waiting != value:
            # Two loosenings of one setting in one second: the stricter one waits.
            return (f"{args.key} -> {shown} is recorded but will not take effect: "
                    f"{setting_text(args.key, waiting)}, set in the same second, is stricter and is the one that "
                    "takes effect at the next session.")
        return (f"{args.key} -> {shown} is recorded and takes effect at the next session. "
                "Controls are frozen once the window opens; only a tighter setting applies at once.")
    standing = getattr(ctx.settings, SETTING_FIELDS[args.key])
    if standing != value:
        # Two changes of one setting in one second: the stricter one stands.
        lines = [f"{args.key} stays {setting_text(args.key, standing)}: a stricter value was set in the same second, "
                 f"and of two such changes the stricter one counts. {shown} is recorded but not in force."]
    else:
        lines = [f"{args.key} is now {shown}."]
    if args.key == "contract":
        now, open_at = ctx.clock.at, ctx.session.open_at
        # Inside the window a zone removed since the open still counts.
        counting = [zone for zone in ctx.zones()
                    if (zone.is_obstacle(now, open_at) if ctx.session.is_open
                        else zone.registered(now) and not zone.removed(now))]
        stale = [zone.zone_id for zone in counting if not zone.on_contract(value)]
        if stale:
            text = (f"{len(stale)} zone(s) were marked on another contract month and cannot be used: "
                    f"{', '.join(stale)}.")
            if ctx.session.is_open:
                # The month back helps only when every zone that counts today
                # was marked on it: zones on two months leave one set stale.
                # A zone removed in the window stays out until the next open,
                # so the month back helps only the zones still standing.
                months = sorted({zone.marked_on for zone in counting if zone.marked_on})
                standing = [zone.zone_id for zone in counting
                            if not zone.removed(now) and not zone.on_contract(value)]
                gone = [zone_id for zone_id in stale if zone_id not in standing]
                remove = f"remove {', '.join(standing)} and " if standing else ""
                if (len(months) == 1 and months[0] != value and standing
                        and contracts.expiry_moment(months[0]) > now):
                    one = len(gone) == 1
                    back = (f"makes {', '.join(standing)} usable again; {', '.join(gone)} "
                            f"{'was' if one else 'were'} removed and {'is' if one else 'are'} not usable again "
                            f"({'it counts as a level' if one else 'they count as levels'} in the path for the rest "
                            "of today's session)" if gone else "makes them usable again")
                    text += (" Every check is NO TRADE while this month is on record: a zone marked now is not "
                             "pre-marked, and one removed now still counts until the next open. Setting the month "
                             f"back (config set contract {contracts.code('MES', months[0])}) {back}. Otherwise, "
                             f"before the next open, {remove}mark the levels again on this contract.")
                else:
                    text += (" Every check is NO TRADE for the rest of this session: no contract month that can "
                             "be set leaves every zone that counts today usable, a zone marked now is not "
                             "pre-marked, and one removed now still counts until the next open. Before the next "
                             f"open, {remove}mark the levels again on the contract being traded.")
            else:
                text += " Remove them and mark the levels again on this contract before the open."
            lines.append(text)
    lines.extend(stale_approvals(ctx))
    return "\n".join(lines)


def cmd_zone(ctx: Context, args) -> str:
    now, session = ctx.clock.at, ctx.session
    if ctx.clock.backfilled:
        raise UsageError("a zone cannot be backfilled: it is pre-marked or it is not")
    if args.action == "list":
        zones = [zone for zone in ctx.zones() if zone.registered(now) and not zone.removed(now)]
        if not zones:
            return "No zones marked."
        return "\n".join(zone_line(zone, session, contract_in_force(ctx.settings, session.session_date))
                         for zone in sorted(zones, key=lambda z: -z.high))

    if args.action == "remove":
        zone = ctx.state.zone(args.zone_id or "", ctx.mode)
        if zone is None or zone.removed(now):
            raise UsageError(f"no active zone {args.zone_id!r}")
        ctx.write("zone_remove", {"zone_id": zone.zone_id, "reason": args.reason or ""})
        if session.open_at is not None and now >= session.open_at:
            return (f"{zone.zone_id} removed. It still counts as a level in the path for the rest of "
                    "today's session, so removing it cannot improve a ratio today.")
        return f"{zone.zone_id} removed."

    if args.low is None or args.high is None:
        raise UsageError("zone add needs the two edges of the zone")
    low, high = sorted((to_ticks(args.low, GRID), to_ticks(args.high, GRID)))
    taken = {zone.zone_id.lower() for zone in ctx.zones()}
    if args.zone_id:
        zone_id = args.zone_id
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,12}", zone_id):
            raise UsageError("a zone id is 1 to 12 letters, digits, hyphens or underscores")
        if zone_id.lower() in taken:
            raise UsageError(f"zone id {zone_id} has been used before; choose another")
    else:
        # Random, like every record id: a zone marked in a fresh container
        # before its journal is restored must not take the id of a zone the
        # restored rows hold.
        zone_id = new_id("Z")
        while zone_id.lower() in taken:
            zone_id = new_id("Z")
    ctx.write("zone", {
        "zone_id": zone_id,
        "low": price_str(low, GRID),
        "high": price_str(high, GRID),
        "label": args.label or "",
        "contract": ctx.settings.contract,
    })
    band = f"{zone_id} {price_str(low, GRID)}-{price_str(high, GRID)}"
    if session.open_at is not None and now >= session.open_at:
        lines = [f"{band} marked at {et_clock(now)}, after the open. It counts as a level in the path today "
                 "and becomes usable as an entry zone from the next session."]
    else:
        when = "today's session" if session.status == PRE_OPEN else "the next session"
        lines = [f"{band} marked at {et_clock(now)}: pre-marked for {when}."]
    if high - low > ZONE_WIDTH_WARN_TICKS:
        lines.append(f"Note: this zone is {points_str(high - low, GRID)} pts tall. A zone that wide is hard to "
                     "call a level.")
    active = sum(1 for zone in ctx.zones() if zone.registered(now) and not zone.removed(now))
    if active > ZONE_COUNT_WARN:
        lines.append(f"Note: {active} zones are now marked. With this many levels price is always near one.")
    lines.extend(stale_approvals(ctx))
    return "\n".join(lines)


def cmd_event(ctx: Context, args) -> str:
    now, session = ctx.clock.at, ctx.session
    if args.action == "list":
        listed = []
        for e in sorted(ctx.events(), key=lambda e: (e.day, e.minute)):
            if not e.removed(now):
                listed.append(f"{e.event_id} {e.day.isoformat()} {e.clock} ET {e.name} (tier {e.tier})")
            elif e.day == session.session_date and e.counts(now, session.open_at):
                listed.append(f"{e.event_id} {e.day.isoformat()} {e.clock} ET {e.name} (tier {e.tier}), "
                              "removed during the session: still counts today")
        return "\n".join(listed) if listed else "No releases registered."
    if args.action == "remove":
        match = next((e for e in ctx.events() if e.event_id == args.event_id and not e.removed(now)), None)
        if match is None:
            raise UsageError(f"no event {args.event_id!r}")
        ctx.write("event_remove", {"event_id": match.event_id})
        if match.day == session.session_date and session.open_at is not None and now >= session.open_at:
            return (f"{match.event_id} removed. It still counts for the rest of today's session: removing a "
                    "release once the session has opened does not lift the window around it.")
        return f"{match.event_id} removed."
    if not args.time or not args.name:
        raise UsageError('event add needs a time and a name, for example: event add 10:00 "ISM Manufacturing"')
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", args.time):
        raise UsageError("write the release time as HH:MM, New York time")
    day = ctx.session.session_date.isoformat()
    if args.date:
        try:
            parsed = datetime.strptime(args.date.strip(), "%Y-%m-%d").date()
        except ValueError:
            raise UsageError("write the date as YYYY-MM-DD") from None
        day = parsed.isoformat()  # 2027-1-4 is stored as 2027-01-04
        if strict_date(day) is None:
            raise UsageError(f"the year {parsed.year} is outside {CLOCK_YEARS[0]}-{CLOCK_YEARS[1]}")
    if args.event_id:
        if not ZONE_ID.fullmatch(args.event_id):
            raise UsageError("an event id is 1 to 12 letters, digits, '-' or '_'")
        if any(e.event_id.lower() == args.event_id.lower() for e in ctx.state.events):
            raise UsageError(f"an event with the id {args.event_id} was registered before. Pick another id")
        event_id = args.event_id
    else:
        event_id = ctx.fresh_id("E")  # the event's own id, separate from its record id
    ctx.write("event", {"event_id": event_id, "date": day, "time": args.time,
                        "name": args.name, "tier": args.tier})
    event = next(e for e in ctx.events() if e.event_id == event_id)
    return f"{event_id} registered: {day} {release_text(event, ctx.settings)}."


def cmd_size(ctx: Context, args) -> str:
    inst = INSTRUMENTS[args.instrument]
    entry, stop = to_ticks(args.entry, inst), to_ticks(args.stop, inst)
    if entry == stop:
        raise UsageError("the entry and the stop are the same price")
    direction = "short" if stop > entry else "long"
    target = to_ticks(args.target, inst) if args.target else None
    cap = usd_to_cents(args.risk, "risk") if args.risk else ctx.settings.max_risk_cents
    sizing = compute(inst, direction, entry, stop, target, cap)
    costs = estimate_costs(inst, sizing, ctx.settings.commission_side_cents(inst.symbol),
                           ctx.settings.slippage_ticks)
    lines = ["CALCULATOR ONLY. This is arithmetic, not a trade approval."]
    lines.append(
        f"{direction.upper()} {inst.symbol}: entry {price_str(entry, inst)}, stop {price_str(stop, inst)} = "
        f"{points_str(sizing.stop_ticks, inst)} pts = {usd_str(sizing.risk_per_contract_cents)} per contract")
    if cap:
        if sizing.contracts < 1:
            lines.append(f"NO TRADE — STOP TOO WIDE FOR RISK CAP ({usd_str(cap)}).")
        else:
            lines.append(f"{sizing.contracts} contract(s) risk {usd_str(sizing.total_risk_cents)} of {usd_str(cap)}")
    else:
        lines.append("Risk cap not set: no contract count.")
    lines.append(
        f"+1R {price_str(sizing.level(1), inst)} | +2R {price_str(sizing.level(2), inst)} | "
        f"+3R {price_str(sizing.level(3), inst)} (the nearest zone in the way must be at or beyond +3R)")
    if target is not None:
        ratio = max(sizing.reward_to_risk, Fraction(0))
        verdict = "meets" if sizing.meets_minimum else "is below"
        lines.append(f"Target {price_str(target, inst)}: 1:{ratio_floor(ratio)}, which {verdict} 1:{MIN_REWARD_TO_RISK}")
    lines.append(
        f"Estimated cost per contract: {usd_str(costs.win_cents)} on a win, {usd_str(costs.loss_cents)} on a loss "
        f"({int(costs.share_of_r * 100)}% of 1R)")
    return "\n".join(lines)


PRICE_FIELDS = PRICE_INPUTS


def cmd_check(ctx: Context, args) -> str:
    if ctx.clock.backfilled:
        raise UsageError("a check cannot be backfilled: approval is given before the trade or not at all")
    inst = INSTRUMENTS[args.instrument]
    setup = Setup(direction=args.direction, instrument=args.instrument, setup=args.setup,
                  zone_id=args.zone)
    for name in PRICE_FIELDS:
        raw = getattr(args, name)
        if raw is None:
            continue
        try:
            setattr(setup, name, to_ticks(raw, inst))
        except PriceError as error:
            setup.problems[name] = str(error)
    for number in (1, 2, 3, 4):
        grade = getattr(args, f"c{number}")
        if grade:
            setup.grades[number] = grade.upper()
        note = getattr(args, f"c{number}_note")
        if note:
            setup.notes[number] = note

    decision = evaluate(setup, settings=ctx.settings, session=ctx.session, day=ctx.day(),
                        zones=ctx.zones(), events=ctx.events(),
                        prior_checks=ctx.prior_checks(args.direction, args.zone))
    payload = decision_payload(decision, setup)
    if args.note:
        payload["note"] = args.note
    record = ctx.write("check", payload)

    lines = []
    if ctx.mode == "replay":
        lines.append("[REPLAY: practice on old data, not a live approval]")
    lines.append(render(decision))
    if decision.is_trade:
        lines.append(f"Check {record['id']}. Valid only for this setup at this entry. "
                     f"When filled: enter --check {record['id']} --fill PRICE")
    else:
        lines.append(f"Check {record['id']} logged. Do not take this trade.")
    lines.append(day_line(ctx.day(), ctx.settings))

    taken = f"{ctx.day().trades_taken} of {MAX_TRADES_PER_DAY} trades taken today"
    footer = f"Check {record['id']} | {taken}"
    if ctx.mode == "replay":
        footer = "REPLAY practice, not a live approval | " + footer
    ctx.brief = render_brief(decision, footer)
    return "\n".join(lines)


# Records no recheck reads: what a check says, and the rules a fill breaks,
# never move at their time.
INERT_TYPES = ("note", "check", "review", "mark")


def _entry_flags(ctx: Context, day: DayState, instrument: str) -> List[str]:
    """Every standing block this entry went through, as violation names."""
    blocks = standing_blocks(ctx.settings, ctx.session, day, ctx.events(), instrument)
    return [code for code, _, _ in blocks if code in ENTRY_FLAG_CODES]


def entry_flags_at(ctx: Context, instrument: str, moment: datetime) -> List[str]:
    """The standing blocks a fill made at a moment went through, as violation
    names: on the rules, the day and the releases as they stood then."""
    settings = settings_at(ctx.state, ctx.mode, moment) if ctx.mode == "live" else ctx.settings
    session = session_at(moment)
    day = day_state(ctx.state, mode=ctx.mode, session_date=session.session_date.isoformat(), now=moment,
                    max_risk_cents=settings.max_risk_cents, settings=settings)
    blocks = standing_blocks(settings, session, day, ctx.events(), instrument)
    return [code for code, _, _ in blocks if code in ENTRY_FLAG_CODES]


def minute_flag_changes(ctx: Context, instrument: str, start: List[str], latest: datetime,
                        extra: Optional[Callable[[datetime], List[str]]] = None) -> List[Tuple[datetime, str]]:
    """The changes logged in the minute a fill is typed to that put it under
    a rule it would break, or lift one, each with its moment: the standing
    blocks then, and what `extra` adds for that moment. The rules themselves
    start and end on whole minutes; only a record can split one."""
    before, told = set(start), []
    for moment in recheck_moments(ctx, ctx.clock.at, latest + timedelta(seconds=1)):
        then = set(entry_flags_at(ctx, instrument, moment)) | set(extra(moment) if extra else [])
        if then == before:
            continue
        effect = " and ".join(part for part in (
            f"puts it under {', '.join(sorted(then - before))}" if then - before else "",
            f"lifts {', '.join(sorted(before - then))}" if before - then else "") if part)
        told.append((moment, f"the change logged at {moment.astimezone(ET):%H:%M:%S} ET ({logged_at(ctx, moment)}) "
                             f"{effect}"))
        before = then
    return told


def minute_flag_refusal(ctx: Context, instrument: str, start: List[str], latest: datetime,
                        extra: Optional[Callable[[datetime], List[str]]] = None) -> Optional[str]:
    """Why a fill typed to the minute needs its seconds: a change logged in
    that minute puts it under a rule it would break, or lifts one."""
    told = [text for _, text in minute_flag_changes(ctx, instrument, start, latest, extra)]
    if not told:
        return None
    return (f"in the minute this fill is typed to, {'; then '.join(told)}. Give the fill's time with seconds "
            '("YYYY-MM-DD HH:MM:SS"): the rules recorded as broken depend on when it came')


def logged_at(ctx: Context, moment: datetime, skip: Iterable[str] = INERT_TYPES) -> str:
    """What was logged at a moment, as the journal tail puts it: the records
    of this clock (the restores are the live clock's) that count, less those
    of the types skipped. A voided record counts only as a release, which
    stays removed from the time of its void."""
    return "; ".join(summarize(record) for record in ctx.state.records
                     if record["mode"] == ctx.mode and parse_iso(record["at"]) == moment
                     and record["type"] not in skip
                     and (record["id"] not in ctx.state.voided or record["type"] == "event"))


def setup_from_check(check: Dict) -> Setup:
    """The setup a check record describes, exactly as it was graded."""
    inst = INSTRUMENTS[check["instrument"]]
    inputs = check["inputs"]
    setup = Setup(direction=check["direction"], instrument=check["instrument"], setup=check["setup"],
                  zone_id=inputs.get("zone"))
    for name in PRICE_FIELDS:
        if name in inputs:
            setattr(setup, name, to_ticks(inputs[name], inst))
    setup.grades = {int(number): grade for number, grade in check["grades_given"].items()}
    setup.notes = {int(number): note for number, note in check["notes"].items()}
    setup.problems = dict(check["problems"])
    return setup


def recheck(ctx: Context, check: Dict, fill_at: Optional[datetime] = None, gap: bool = True) -> Optional[str]:
    """Why a check no longer approves the trade it recorded, or None (see
    recheck_decision)."""
    return recheck_decision(ctx, check, fill_at, gap)[0]


def recheck_decision(ctx: Context, check: Dict, fill_at: Optional[datetime] = None,
                     gap: bool = True) -> Tuple[Optional[str], Optional[Decision]]:
    """Run a check again, at its own time, on the journal as it stands now.
    Returns why it no longer approves the trade it recorded, or None, and the
    last run made: the one at the fill when there is one.

    An approval is only as good as the journal it was given on. A trade
    logged afterwards with an earlier time, or a record that did not come from
    the check command at all, changes what the check would have said; an entry
    is approved only by a check that still says the same thing.

    A restore made inside the window and not yet confirmed holds a check; it
    does not turn it. enter judges that hold itself, so neither run here
    counts it: once the day is confirmed, the check approves what it did.
    Without `gap`, the run at the fill leaves out the lock that trades a
    journal set aside today showed, missing from this one, give: what the
    check says once they are logged, as far as this journal can tell."""
    why, decision = check_time_run(ctx, check)
    fill_at = fill_at or ctx.clock.at
    if why is not None or fill_at <= parse_iso(check["at"]):
        return why, decision
    return fill_time_run(ctx, check, fill_at, decision, gap)


def at_best(day: DayState) -> DayState:
    """The day at best for trades this journal lacks, whose profit and loss
    is not known: no bound on what is left of the daily limit, and no lock a
    win among them could lift (the daily loss limit, a losing run)."""
    return replace(day, budget_cents=None,
                   lock_reasons=[reason for reason in day.lock_reasons if reason not in day.pnl_reasons])


def check_time_run(ctx: Context, check: Dict, best: bool = False) -> Tuple[Optional[str], Decision]:
    """The check run again at its own time on the journal as it stands now:
    why it no longer approves the trade it recorded, or None, and the run.
    With `best`, on the day at best for trades this journal lacks (at_best)."""
    checked_at = parse_iso(check["at"])
    session = session_at(checked_at)
    settings = settings_at(ctx.state, ctx.mode, checked_at, parse_iso(check["wall"]))
    if ctx.mode == "replay":
        settings = replace(settings, contract=None)
    day = day_state(ctx.state, mode=ctx.mode, session_date=session.session_date.isoformat(), now=checked_at,
                    max_risk_cents=settings.max_risk_cents, settings=settings)
    day = replace(day, unconfirmed_restore=None)
    if best:
        day = at_best(day)
    decision = evaluate(setup_from_check(check), settings=settings, session=session, day=day,
                        zones=ctx.zones(), events=ctx.events(), prior_checks=0)
    if decision.verdict != TRADE or decision.sizing is None:
        return decision.headline, decision
    inst = INSTRUMENTS[check["instrument"]]
    recorded = check["sizing"]
    now = decision.sizing
    if (price_str(now.entry, inst), price_str(now.stop, inst), price_str(now.target, inst), now.contracts) != (
            recorded["entry"], recorded["stop"], recorded["target"], recorded["contracts"]):
        return (f"it would now size {now.contracts} {check['instrument']} to {price_str(now.target, inst)}, "
                f"not {recorded['contracts']} to {recorded['target']}"), decision
    return None, decision


def fill_time_run(ctx: Context, check: Dict, fill_at: datetime, decision: Decision,
                  gap: bool = True, best: bool = False) -> Tuple[Optional[str], Decision]:
    """The same setup, on the rules in force at a fill made after the check
    and with every zone marked before it, given the check's own run, which
    approved. A rule tightened or a level marked in the path after the check
    applies at once: the approval is only as good as the day it was given on,
    and a later level the trade must cross is a closer target. With `best`,
    on the day at best for trades this journal lacks (at_best)."""
    checked_at = parse_iso(check["at"])
    session = session_at(checked_at)
    inst = INSTRUMENTS[check["instrument"]]
    recorded = check["sizing"]
    now = decision.sizing
    zones = [replace(zone, registered_at=checked_at) if checked_at < zone.registered_at <= fill_at else zone
             for zone in ctx.zones()]
    strict = ctx.settings
    if ctx.mode == "live" and fill_at != ctx.clock.at:
        strict = settings_at(ctx.state, ctx.mode, fill_at)
    if ctx.mode == "replay":
        strict = replace(strict, contract=None)
    # The day as it stands at the fill: a stop moved away from its entry
    # since the check leaves less of the daily limit for this trade.
    later = day_state(ctx.state, mode=ctx.mode, session_date=session.session_date.isoformat(), now=fill_at,
                      max_risk_cents=strict.max_risk_cents, settings=strict)
    later = replace(later, unconfirmed_restore=None)
    if not gap:
        later = replace(later, lock_reasons=later.session_reasons, missing_trades=0, gap_reason=None)
    if best:
        later = at_best(later)
    again = evaluate(setup_from_check(check), settings=strict, session=session, day=later,
                     zones=zones, events=ctx.events(), prior_checks=0)
    if again.verdict != TRADE or again.sizing is None:
        if later.locked:
            # The day was not locked at the check: it locked before the fill.
            return (f"the day locked after the check, so it is {again.headline}: {'; '.join(later.lock_reasons)}",
                    again)
        failed = next((c for c in again.criteria if c.grade != "PASS"), None)
        why = f" ({failed.number}. {failed.name}: {failed.grade} - {failed.detail})" if failed else ""
        return (f"a zone marked, a rule tightened or a stop moved since the check makes it {again.headline}{why}",
                again)
    fresh = again.sizing
    if (fresh.contracts < now.contracts or fresh.stop != now.stop
            or favour(check["direction"], fresh.target) < favour(check["direction"], now.target)):
        return (f"a zone marked, a rule tightened or a stop moved since the check sizes it {fresh.contracts} "
                f"{check['instrument']} to {price_str(fresh.target, inst)}, not {recorded['contracts']} to "
                f"{recorded['target']}"), again
    return None, again


def fill_now(ctx: Context) -> datetime:
    """When a fill made now comes: the real time on the live clock, for a
    backfilled command too; the replay's own time in practice."""
    return ctx.clock.wall if ctx.mode == "live" else ctx.clock.at


def settings_now(ctx: Context) -> Settings:
    """The settings a fill made now is held to."""
    now = fill_now(ctx)
    return settings_at(ctx.state, ctx.mode, now) if ctx.mode == "live" and now != ctx.clock.at else ctx.settings


def entry_open(ctx: Context, session_date: str) -> Optional[DayState]:
    """Whether an entry order made now can still be approved in that session:
    the day as it stands now, or None outside the window, in the entry
    cut-off, on a locked day and past the weekly cap. Then an unfilled entry
    order is cancelled, so no line invites one or moves its limit."""
    now, settings = fill_now(ctx), settings_now(ctx)
    session = session_at(now)
    if not session.is_open or session.session_date.isoformat() != session_date:
        return None
    if settings.last_entry_minutes and session.in_last_minutes(settings.last_entry_minutes):
        return None
    day = day_state(ctx.state, mode=ctx.mode, session_date=session_date, now=now,
                    max_risk_cents=settings.max_risk_cents, settings=settings)
    if day.locked or (settings.weekly_trade_cap and day.week_trades >= settings.weekly_trade_cap):
        return None
    return day


def new_check_route(ctx: Context, session_date: str) -> Optional[str]:
    """What a new check made now needs before it can approve a trade in that
    session, said as the route an order not yet filled takes: None when no
    new check made now can approve one (when no entry order can, entry_open,
    in a news blackout that lasts until the cut-off or the close, or with
    zones that count today on another contract month that no month set back
    makes usable). Otherwise 'run a new check': once the month is set back,
    once the trader has confirmed a day an unconfirmed restore holds, and,
    each said apart, with one_position on once the open position has closed
    and after the blackout."""
    day = entry_open(ctx, session_date)
    if day is None:
        return None
    now, settings = fill_now(ctx), settings_now(ctx)
    session = session_at(now)
    free = blackout_end(ctx, settings, session)
    if free is not None:
        last = session.close_at - timedelta(minutes=settings.last_entry_minutes or 0)
        if free >= last.hour * 60 + last.minute:
            return None
    stale, back = stale_month(ctx, settings, session)
    if stale and back is None:
        return None
    waits = []
    if settings.one_position and day.open_trades:
        ids = [trade.trade_id for trade in day.open_trades]
        waits.append(f"{', '.join(ids)} {'has' if len(ids) == 1 else 'have'} closed")
    if free is not None and waits:
        waits.append(f"the blackout has ended, at {hhmm(free)} ET")
    route = "run a new check"
    if waits:
        route += f" once {' and '.join(waits)}"
    elif free is not None:
        route += f" from {hhmm(free)} ET, when the blackout ends"
    if back is not None:
        route = f"set the month back (config set contract {back}), then {route}"
    if held_now(ctx, session_date, now):
        route = f"confirm today with the broker (journal confirm), then {route}"
    return route


def blackout_end(ctx: Context, settings: Settings, session: Session) -> Optional[int]:
    """With news_blackout on, the minute (after midnight, New York time) at
    which no release window holds any longer, when one holds now: a check
    made before then is NO TRADE. Windows that meet or overlap run on."""
    if not settings.news_blackout:
        return None
    windows = [release_window(event) for event in todays_releases(ctx.events(), session)]
    minute = start = session.now.hour * 60 + session.now.minute
    moved = True
    while moved:
        moved = False
        for low, high in windows:
            if low <= minute < high:
                minute, moved = high, True
    return minute if minute != start else None


def stale_month(ctx: Context, settings: Settings, session: Session) -> Tuple[bool, Optional[str]]:
    """Whether a zone that counts in this session was marked on another
    contract month than the one in force, which makes every check NO TRADE,
    and the contract that, set back, makes every one usable again: the one
    month they were all marked on, still trading, when one still stands
    (None otherwise, as config set contract says)."""
    in_force = contract_in_force(settings, session.session_date)
    counting = [zone for zone in ctx.zones() if zone.is_obstacle(session.now, session.open_at)]
    if all(zone.on_contract(in_force) for zone in counting):
        return False, None
    months = sorted({zone.marked_on for zone in counting if zone.marked_on})
    standing = [zone for zone in counting if not zone.removed(session.now)]
    if (len(months) == 1 and months[0] != in_force and standing
            and contracts.expiry_moment(months[0]) > session.now):
        return True, contracts.code("MES", months[0])
    return True, None


def held_now(ctx: Context, session_date: str, now: datetime) -> bool:
    """Whether an unconfirmed restore inside the window holds a fill made now
    on a check of that session."""
    return ctx.mode == "live" and unconfirmed_restore(ctx.state, session_date, now,
                                                      confirmed_by=ctx.clock.wall) is not None


def trade_changes(ctx: Context, after: datetime, until: datetime) -> List[datetime]:
    """When trades of this clock opened, or closed part or all, after one
    moment and by another, earliest first."""
    moments = set()
    for trade in ctx.state.trades_in(ctx.mode):
        if after < trade.opened_at <= until:
            moments.add(trade.opened_at)
        moments.update(fill.at for fill in trade.exits if after < fill.at <= until)
    return sorted(moments)


def stored_measure(check: Dict, cap: Optional[int]) -> RiskMeasure:
    """The measure a check sized its trade on, as the check recorded it: the
    costs and limits its worst acceptable fill was given on."""
    sizing = check["sizing"]
    in_risk = int(sizing.get("cost_in_risk", 0))
    sized_on = sizing.get("day_left")
    return RiskMeasure(budget=check.get("budget") or cap, cost_in_cap=int(sizing.get("cost_in_cap", in_risk)),
                       day_left=int(sized_on) if sized_on is not None else None, cost_in_risk=in_risk,
                       reserve=sized_on is not None)


def worst_fill_now(ctx: Context, check: Dict) -> int:
    """The worst acceptable fill of the check's own size for a fill made now,
    as enter holds it: to the measure in force now and to the one the check
    sized on."""
    now, settings = fill_now(ctx), settings_now(ctx)
    day = day_state(ctx.state, mode=ctx.mode, session_date=check["session_date"], now=now,
                    max_risk_cents=settings.max_risk_cents, settings=settings)
    inst = INSTRUMENTS[check["instrument"]]
    sizing = check["sizing"]
    cap = check.get("max_risk") or settings.max_risk_cents or ctx.latest_settings.max_risk_cents
    return worst_fill_held(check["direction"], inst, to_ticks(sizing["stop"], inst), to_ticks(sizing["target"], inst),
                           int(sizing["contracts"]), [risk_measure(settings, day, inst), stored_measure(check, cap)])


def recheck_moments(ctx: Context, after: datetime, until: datetime) -> List[datetime]:
    """The moments strictly between two times at which what a fill gets can
    change: those of the records of this clock that a check, or the rules a
    fill breaks, can turn on. The restores are records of the live clock."""
    return sorted({parse_iso(record["at"]) for record in ctx.state.records
                   if record["type"] not in INERT_TYPES and record["mode"] == ctx.mode
                   and after < parse_iso(record["at"]) < until})


def check_moments(ctx: Context, check: Dict, after: datetime, until: datetime) -> List[datetime]:
    """The moments strictly between two times at which what a fill on a check
    gets can change (recheck_moments). On the replay clock, also the second
    after the check: settings are written on the real clock, and a replay
    fill made after the check is held to those in force now."""
    moments = recheck_moments(ctx, after, until)
    if ctx.mode == "replay":
        second = parse_iso(check["at"]) + timedelta(seconds=1)
        if after < second < until and second not in moments:
            moments = sorted(moments + [second])
    return moments


def check_runs(ctx: Context, check: Dict, until: datetime) -> List[Tuple[datetime, str, str]]:
    """What a fill on a check gets at each moment from the check until
    `until`, as (from, status, cause): 'ok', logged on its check; 'held',
    logged on it once the day is confirmed with the broker; or 'refused',
    because the check came in with an import no digest vouched for after
    that moment ('arrival'), a rerun of it fails ('recheck') or the day can
    no longer be confirmed ('hold'). A run lasts until the next one starts;
    what a fill gets changes only at a record's time. A check can stop
    approving and approve again: a stop widened and moved back."""
    checked_at = parse_iso(check["at"])
    arrived = ctx.state.late.get(check["id"])
    today = check["session_date"]
    confirmable = session_at(ctx.clock.wall).session_date.isoformat() == today
    first, decision = check_time_run(ctx, check)
    runs: List[Tuple[datetime, str, str]] = []
    for moment in [checked_at] + check_moments(ctx, check, checked_at, until):
        if arrived is not None and moment < arrived:
            got = ("refused", "arrival")
        elif first is not None or (moment > checked_at and fill_time_run(ctx, check, moment, decision)[0]):
            got = ("refused", "recheck")
        elif (ctx.mode == "live"
              and unconfirmed_restore(ctx.state, today, moment, confirmed_by=ctx.clock.wall) is not None):
            got = ("held", "hold") if confirmable else ("refused", "hold")
        else:
            got = ("ok", "")
        if not runs or runs[-1][1:] != got:
            runs.append((moment,) + got)
    return runs


def first_turn(runs: List[Tuple[datetime, str, str]]) -> Optional[datetime]:
    """When a rerun of the check first refused a fill, if it did."""
    return next((moment for moment, _, cause in runs if cause == "recheck"), None)


def route_line(ctx: Context, runs: List[Tuple[datetime, str, str]], until: datetime, checked_at: datetime,
               them: bool = False, new: Optional[str] = "run a new check", waits: Optional[GapWait] = None) -> str:
    """Which fills on a turned check are still logged on it, from what a fill
    gets from the check until `until` (check_runs): every fill from `until`
    on is refused. A fill made in a stretch it approved is the trade it
    approved. An order not yet filled takes `new`, the new-check route
    (new_check_route): None once no new check can approve a trade. From the
    move of a journal whose trades this one lacks (gap_wait), the refusal
    lasts only until they are logged, up to the moment it would stand even
    then. Times in a session other than the one a fill made now is in carry
    their date."""
    it = "them" if them else "it"
    route = "--replay --at" if ctx.mode == "replay" else "--backfill --at"
    day = session_at(checked_at).session_date
    dated = day != session_at(fill_now(ctx)).session_date
    logged = (f'{route} "{day.isoformat()} HH:MM:SS" (its time, with seconds)' if dated
              else f"{route} its time, with seconds")
    moved, ends, waits_held = waits if waits is not None else (None, None, False)
    wait = (" until each missing trade is logged; then"
            f"{', once today is confirmed with the broker (journal confirm),' if waits_held else ''} it goes on its "
            "check if they leave the check approving it")
    spans = []  # (from, to, held)
    for index, (moment, status, _) in enumerate(runs):
        end = runs[index + 1][0] if index + 1 < len(runs) else until
        if status != "refused" and end > moment:
            spans.append((moment, end, status == "held"))
    if not spans:
        return f"A fill on {it} is refused." if new is None else f"A fill on {it} is refused; {new}."
    clock = lambda moment: f"{moment.astimezone(ET):{'%a %Y-%m-%d %H:%M:%S' if dated else '%H:%M:%S'}}"  # noqa: E731
    confirm = "once today is confirmed with the broker (journal confirm)"
    if spans[0][0] == checked_at and all(one[1] == two[0] for one, two in zip(spans, spans[1:])):
        # One stretch from the check on: a fill before its end is the trade.
        held = next((start for start, _, is_held in spans if is_held), None)
        if held is None:
            tail = ""
        elif held == checked_at:
            tail = f", {confirm}"
        else:
            tail = f"; one made from {clock(held)} ET, after the restore, only {confirm}"
        run, before = ("." if new is None else f": {new}."), "then"
        if moved is not None and spans[-1][1] == moved:
            run = f": one made before {clock(ends)} ET only{wait}." if ends is not None else f"{wait}."
            before = f"{clock(moved)} ET"
        return (f"A fill on {it} made at {clock(spans[-1][1])} ET or later is refused{run} One made before {before} "
                f"is logged on its check with {logged}{tail}.")
    # Times are whole seconds: a stretch's last second is the one before its end.
    told = ", or ".join(f"from {clock(start)} to {clock(end - timedelta(seconds=1))} ET"
                        + (f" {confirm}" if held else "") for start, end, held in spans)
    coming = "" if new is None else f" For a fill still to come, {new}."
    if moved is not None and spans[-1][1] == moved:
        made = (f"from {clock(moved)} to {clock(ends - timedelta(seconds=1))} ET" if ends is not None
                else f"at {clock(moved)} ET or later")
        coming = f" One made {made} is refused only{wait}.{coming}"
    return f"A fill on {it} is refused, except one made {told}, which is logged on its check with {logged}.{coming}"


def approves_again(ctx: Context, check: Dict, now: datetime) -> Optional[str]:
    """When the record just written brings back a check an earlier change
    had turned (a stop widened and moved back, at its own time or backfilled
    to an earlier one), the line that says so (approval_line). A restore
    after it holds what follows; it does not turn it."""
    checked_at, moment = parse_iso(check["at"]), ctx.clock.at
    if moment <= checked_at:
        return None
    before = check_moments(ctx, check, checked_at, moment)
    if not recheck(ctx, check, fill_at=before[-1] if before else checked_at):
        return None
    runs = check_runs(ctx, check, now + timedelta(seconds=1))
    index = next((index for index, run in enumerate(runs) if run[0] == moment), None)
    if (not index or runs[index - 1][2] != "recheck"
            or any(status == "refused" for _, status, _ in runs[index:])):
        return None
    return approval_line(check, runs, again=True)


def approval_line(check: Dict, runs: List[Tuple[datetime, str, str]], again: bool,
                  voided: Optional[str] = None, until: Optional[Tuple[datetime, List[str], Optional[str]]] = None
                  ) -> str:
    """The line that says a check approves its trade, from what a fill on it
    gets (check_runs, whose last run is not refused): from when, the
    stretches in which a fill on it is refused, and, on a day an unconfirmed
    restore holds, from when a fill on it waits for the confirmation. With
    no stretch refused, it says the void of `voided` brought it back. With
    `until`, a trade opened or closed after the check: the moment, the
    trades, and the route an order not yet filled takes (new_check_route).
    The approval ends then, and a fill from then on is refused."""
    clock = lambda at: f"{at.astimezone(ET):%H:%M:%S}"  # noqa: E731
    confirm = "once today is confirmed with the broker (journal confirm)"
    refused = [(start, runs[index + 1][0] - timedelta(seconds=1))
               for index, (start, status, _) in enumerate(runs[:-1]) if status == "refused"]
    last = max((index for index, (_, status, _) in enumerate(runs) if status == "refused"), default=None)
    since = runs[last + 1][0] if last is not None else None
    held = next((start for start, status, _ in runs if status == "held" and (since is None or start >= since)), None)
    ends, after = "", ""  # when the approval ends, and what a fill from then on gets
    if until is not None:
        moment, trades, new = until
        ends = f"{clock(moment)} ET, when {', '.join(trades)} opened or closed"
        after = f" A fill on it made at {clock(moment)} ET or later is refused{f': {new}' if new else ''}."
    if since is None:
        line = (f"Check {check['id']} approves its trade again{f' for a fill made before {ends}' if ends else ''}: "
                f"with {voided} void, the stop move that turned it no longer counts.")
        if held is not None and held == runs[0][0]:
            line += f" A fill on it{' made before then' if ends else ''} is logged on it only {confirm}."
        elif held is not None:
            upto = f" to {clock(until[0] - timedelta(seconds=1))}" if until is not None else ""
            line += (f" A fill on it made from {clock(held)}{upto} ET, after the restore, is logged on it only "
                     f"{confirm}.")
        return line + after
    tail = ""
    if held == since:
        tail = f", {confirm}"
    elif held is not None:
        tail = f"; a fill on it made from {clock(held)} ET, after the restore, only {confirm}"
    with_void = f", with {voided} void" if voided else ""
    told = ", or ".join(f"from {clock(start)} to {clock(end)} ET" for start, end in refused)
    return (f"Check {check['id']} approves its trade{' again' if again else ''} from {clock(since)} ET"
            f"{f' until {ends}' if ends else ''}{with_void}{tail}. A fill on it made {told} is refused.{after}")


def stale_approvals(ctx: Context, skip: Iterable[str] = ()) -> List[str]:
    """Checks of today's session, approving a trade not yet entered, that a
    fill made now would be refused on, whatever their age, with the moment
    from which each refuses one; and, while a new entry can still be
    approved, those approved again and those still approved whose worst
    acceptable fill has tightened. A record backfilled into an earlier
    session names that session's checks too: a fill on one of them is dated
    in that session, by its last second.

    A check a trade opened or closed after refuses every fill from then on,
    and the entry or exit that did it named the check: it is named again only
    when it stopped approving a fill before then."""
    now = fill_now(ctx)
    sessions = [(session_at(now).session_date.isoformat(), now)]
    own = ctx.session.session_date
    if own.isoformat() < sessions[0][0]:
        end = datetime.combine(own + timedelta(days=1), datetime.min.time(), tzinfo=ET) - timedelta(seconds=1)
        sessions.append((own.isoformat(), min(now, end)))
    lines: List[str] = []
    for today, until in sessions:
        lines.extend(session_approvals(ctx, today, until, skip))
    return lines


def session_approvals(ctx: Context, today: str, now: datetime, skip: Iterable[str]) -> List[str]:
    """The lines stale_approvals gives for the checks of one session, for a
    fill made at `now`."""
    new = new_check_route(ctx, today)
    open_now = entry_open(ctx, today) is not None
    held = held_now(ctx, today, now)
    used = {trade.check_id for trade in ctx.state.trades.values() if trade.check_id}
    lines = []
    for check in ctx.state.checks.values():
        if (check["mode"] != ctx.mode or check["session_date"] != today or check["verdict"] != TRADE
                or check["id"] in used or check["id"] in skip):
            continue
        checked_at = parse_iso(check["at"])
        changes = trade_changes(ctx, checked_at, now)
        if changes:
            runs = check_runs(ctx, check, changes[0])
            cut = first_turn(runs)
            if cut is not None:
                refused = route_line(ctx, runs, changes[0], checked_at, new=new,
                                     waits=gap_wait(ctx, check, changes[0]))
                lines.append(f"Check {check['id']} no longer approves its trade: {recheck(ctx, check, fill_at=cut)}. "
                             f"{refused}")
            continue
        why = recheck(ctx, check, fill_at=now)
        if why:
            refused = route_line(ctx, check_runs(ctx, check, now), now, checked_at, new=new,
                                 waits=gap_wait(ctx, check, now))
            lines.append(f"Check {check['id']} no longer approves its trade: {why}. {refused}")
            continue
        was = check["sizing"].get("worst_fill")
        if not open_now:
            # Past the window, in the entry cut-off, on a locked day and past
            # the weekly cap an unfilled entry order is cancelled: no line
            # invites it (entry_open). In a news blackout, or with the month
            # to set back, its limit still moves.
            continue
        again = approves_again(ctx, check, now)
        if again:
            lines.append(again)
        if was is None:
            continue
        # Still approved, but a tightening can move only the worst acceptable
        # fill: a fill past it is a rule broken, so the order's limit moves.
        # It is the price enter holds a fill of this size to, made now. A fill
        # further in the trade's favour risks more: the worst acceptable fill
        # tightens toward the entry.
        inst = INSTRUMENTS[check["instrument"]]
        worst = worst_fill_now(ctx, check)
        if favour(check["direction"], worst) < favour(check["direction"], to_ticks(was, inst)):
            shown = price_str(worst, inst)
            once = ", once today is confirmed with the broker (journal confirm)," if held else ","
            lines.append(f"Check {check['id']} still approves {check['sizing']['contracts']} {check['instrument']}"
                         f"{once} but its worst acceptable fill is now {shown} (was {was}): move the entry order's "
                         f"limit to {shown}. A fill past it is recorded over_risk_cap.")
    return lines


GapWait = Tuple[datetime, Optional[datetime], bool]


def gap_wait(ctx: Context, check: Dict, now: datetime) -> Optional[GapWait]:
    """When the lock that trades a journal set aside today showed, missing
    from this one, give is what refuses a fill on a check from the moment
    that journal was moved: that moment; the first moment by `now` from
    which a fill is refused even once they are logged (gap_refusal), if one
    comes; and whether an unconfirmed restore holds the day, so that a fill
    then waits for the confirmation too. Logging them clears their lock. Not
    for another day's check: that day can no longer be confirmed."""
    today = check["session_date"]
    if ctx.mode != "live" or session_at(ctx.clock.wall).session_date.isoformat() != today:
        return None
    gap = set_aside_gap(ctx.state, ctx.mode, today, now)
    if gap is None:
        return None
    moved = parse_iso(gap[2]["at"])
    if gap_refusal(ctx, check, moved, moved) is not None:
        return None
    ends = next((moment for moment in check_moments(ctx, check, moved, now + timedelta(seconds=1))
                 if gap_refusal(ctx, check, moment, moved) is not None), None)
    return moved, ends, held_now(ctx, today, now)


def turned_approvals(ctx: Context, record: Dict) -> List[str]:
    """Checks of this session, not yet entered, that an entry or exit just
    written turns: a trade that opens or closes after a check makes the check
    describe another day, and a fill on it made from then on is refused.
    Each is named with the moment it turned: an earlier trade that opened or
    closed after it, or a change that refused a fill on it before then, set
    an earlier one."""
    moment = parse_iso(record["at"])
    today = ctx.session.session_date.isoformat()
    new = new_check_route(ctx, today)
    used = {trade.check_id for trade in ctx.state.trades.values() if trade.check_id}
    groups: Dict[str, List[str]] = {}
    for check in ctx.state.checks.values():
        checked_at = parse_iso(check["at"])
        if (check["mode"] != ctx.mode or check["session_date"] != today or check["verdict"] != TRADE
                or check["id"] in used or checked_at >= moment):
            continue
        end = next((change for change in trade_changes(ctx, checked_at, moment) if change < moment), moment)
        refused = route_line(ctx, check_runs(ctx, check, end), end, checked_at, them=True, new=new,
                             waits=gap_wait(ctx, check, end))
        groups.setdefault(refused, []).append(check["id"])
    what = "opened" if record["type"] == "entry" else "closed part or all of"
    lines = [f"Check(s) {', '.join(sorted(ids))} no longer approve their trade: {record['trade_id']} {what} a "
             f"position after them. {refused}" for refused, ids in sorted(groups.items(), key=lambda item: item[1])]
    turned = {check_id for ids in groups.values() for check_id in ids}
    # A record logged late can turn a check made after the time it carries.
    return lines + stale_approvals(ctx, skip=turned)



SECONDS_HINT = ' If the fill came before that, give its time with seconds ("YYYY-MM-DD HH:MM:SS").'


def refused_route(ctx: Context) -> str:
    """Where a fill its check does not approve goes: in as unapproved, or,
    for an order not yet filled, to a new check while one made now can still
    approve a trade (new_check_route)."""
    new = new_check_route(ctx, ctx.session.session_date.isoformat())
    if new is not None:
        return f"{new[0].upper()}{new[1:]}, or log the trade with --unapproved."
    return "Log the trade with --unapproved."


def changed_since(ctx: Context, after: datetime, until: datetime) -> List[str]:
    """Trades of this clock that opened, or closed part or all, after one
    moment and by another."""
    return sorted({trade.trade_id for trade in ctx.state.trades_in(ctx.mode)
                   if after < trade.opened_at <= until or any(after < fill.at <= until for fill in trade.exits)})


# What a fill on a check gets at a moment of the minute it is typed to.
MINUTE_OUTCOMES = {
    "ok": ("its risk fits what check {id} allows", "is logged on its check"),
    "over": ("its risk is past what check {id} allows", "is recorded over_risk_cap"),
    "refused": ("check {id} does not approve it", "is refused on its check and goes in with --unapproved"),
}


def minute_refusal(ctx: Context, check_id: str, first: Tuple[datetime, str], turns: List[Tuple[datetime, str]],
                   timed_at_check: bool = False) -> str:
    """Why a fill typed to the minute needs its seconds: a change logged in
    that minute decides what it gets on its check (logged on it, recorded
    over_risk_cap, or refused when a rerun of the check fails), whichever way
    it moves it. Each change is named by what was logged and its second."""
    def effect(before: str, after: str) -> str:
        if after == "refused":
            return f"makes check {check_id} no longer approve it"
        if before == "refused":
            past = ", past the risk it allows" if after == "over" else ""
            return f"makes check {check_id} approve it again{past}"
        if after == "over":
            return f"puts its risk past what check {check_id} allows"
        return f"brings its risk back inside what check {check_id} allows"

    def change(moment: datetime, before: str, after: str) -> str:
        named = logged_at(ctx, moment)
        check = ctx.state.checks.get(check_id)
        if (not named and ctx.mode == "replay" and check is not None
                and moment == parse_iso(check["at"]) + timedelta(seconds=1)):
            # Nothing was logged then: settings are written on the real clock,
            # and a replay fill made after the check is held to those in force
            # now (check_moments).
            since = [summarize(record) for record in ctx.state.records
                     if record["type"] == "config" and parse_iso(record["wall"]) > parse_iso(check["wall"])]
            told = f" ({'; '.join(since)}, set since the check)" if since else ""
            return (f"from {moment.astimezone(ET):%H:%M:%S} ET, the second after the check, a replay fill is held to "
                    f"the rules in force now{told}, which {effect(before, after)}")
        return f"the change logged at {moment.astimezone(ET):%H:%M:%S} ET ({named}) {effect(before, after)}"

    def gets(outcome: str) -> str:
        return MINUTE_OUTCOMES[outcome][1]

    seconds = 'Give the fill\'s time with seconds ("YYYY-MM-DD HH:MM:SS")'
    if len(turns) == 1:
        (moment, after), before = turns[0], first[1]
        if "refused" in (before, after):
            start = {"ok": "the check approves it", "over": "the check approves it, past the risk it allows",
                     "refused": "the check does not approve it"}[before]
        else:
            start = {"ok": "it fits", "over": "it is past it"}[before]
        # Only what differs from a fill logged on its check is said.
        told = [f"a fill made before then {gets(before)}" if before != "ok" else "",
                f"{'one' if before != 'ok' else 'a fill'} made from then on {gets(after)}" if after != "ok" else ""]
        return (f"in the minute this fill is typed to, {change(moment, before, after)}; before then {start}. "
                f"{seconds}: {'; '.join(part for part in told if part)}")
    when = (f"at the check's own second ({first[0].astimezone(ET):%H:%M:%S})" if timed_at_check
            else "at the minute's first second")
    said, before = [], first[1]
    for moment, after in turns:
        said.append(change(moment, before, after))
        before = after
    seen = {first[1]} | {outcome for _, outcome in turns}
    told = [f"a fill made while its risk is past what the check allows {gets('over')}" if "over" in seen else "",
            f"one made while the check does not approve it {gets('refused')}" if "refused" in seen else ""]
    return (f"in the minute this fill is typed to, {MINUTE_OUTCOMES[first[1]][0].format(id=check_id)} {when}; then "
            f"{'; then '.join(said)}. {seconds}: {'; '.join(part for part in told if part)}")


def refuse_set_aside_minute(ctx: Context, latest: datetime) -> None:
    """A fill typed to the minute of a set-aside that counted the day's trades
    cannot be placed on either side of the move: whether the old file held it
    decides whether it accounts for one of the trades the file showed. A fill
    in the move's own second is not one it held, so no second of a minute
    that starts at the move is."""
    if ctx.mode != "live" or latest <= ctx.clock.at:
        return
    today = ctx.session.session_date.isoformat()
    for record in ctx.state.restores:
        if (record["type"] == "set_aside" and record["session_date"] == today and record.get("day_trades")
                and ctx.clock.at < parse_iso(record["at"]) <= latest):
            raise UsageError(f"the journal was set aside at {clock_str(parse_iso(record['at']))}, in the minute this "
                             "fill is typed to: whether the old file held the trade depends on its second. Give the "
                             'fill\'s time with seconds ("YYYY-MM-DD HH:MM:SS")')


def gap_refusal(ctx: Context, check: Dict, moment: datetime, moved: datetime) -> Optional[Tuple[str, str]]:
    """Why a fill on a check made at a moment is refused whatever the trades
    a journal set aside today showed, missing from this one, turn out to be,
    as (kind, why): 'lock' for a lock that stands for the rest of the session
    whatever they made or the day's trades they make with this journal's
    (they opened before the move, `moved`), 'check' for a trade this journal
    holds that opened or closed after the check, or a rerun of it that fails
    on anything but their lock and their profit or loss (gap_rerun). None
    when only they can tell."""
    then = settings_at(ctx.state, ctx.mode, moment)
    day = day_state(ctx.state, mode=ctx.mode, session_date=check["session_date"], now=moment,
                    max_risk_cents=then.max_risk_cents, settings=then)
    final = [reason for reason in day.session_reasons if reason not in day.pnl_reasons]
    if final:
        return "lock", "; ".join(final)
    if day.gap_fills_day:
        named = ", ".join(trade.trade_id if trade.opened_at < moved else
                          f"{trade.trade_id}, opened at {trade.opened_at.astimezone(ET):%H:%M:%S} ET,"
                          for trade in day.trades).rstrip(",")
        total = day.trades_taken + day.missing_trades
        early = ", all opened before the move" if all(trade.opened_at < moved for trade in day.trades) else ""
        return "lock", (f"logged, they{f' and {named}' if named else ''}{',' if named.endswith('ET') else ''} make "
                        f"{total} of {MAX_TRADES_PER_DAY} trades{early}")
    moves = changed_since(ctx, parse_iso(check["at"]), moment)
    if moves:
        return "check", f"{', '.join(moves)} opened or closed after it"
    if recheck(ctx, check, fill_at=moment, gap=False) is None:
        return None
    why = gap_rerun(ctx, check, moment)
    return ("check", why) if why else None


def gap_rerun(ctx: Context, check: Dict, moment: datetime) -> Optional[str]:
    """Why a rerun of a check refuses a fill made at a moment whatever the
    trades a journal set aside today showed, missing from this one, made or
    lost, or None when some outcome of them could leave it approving: their
    profit or loss sets what is left of the daily limit, which can size the
    check, and the locks it gives. Run on the day at best for them (at_best),
    the size is the one the cap and the stop give. At the check's own time
    some room gives back any size up to that one, so a larger one than the
    check recorded is no refusal; at the fill the check's own size is enough."""
    why, decision = check_time_run(ctx, check, best=True)
    recorded = check["sizing"]
    if why is not None:
        sizing = decision.sizing
        if decision.verdict != TRADE or sizing is None:
            return why
        inst = INSTRUMENTS[check["instrument"]]
        shown = (price_str(sizing.entry, inst), price_str(sizing.stop, inst), price_str(sizing.target, inst))
        if shown != (recorded["entry"], recorded["stop"], recorded["target"]) or sizing.contracts < int(
                recorded["contracts"]):
            return why
        decision = replace(decision, sizing=replace(sizing, contracts=int(recorded["contracts"])))
    if moment <= parse_iso(check["at"]):
        return None
    return fill_time_run(ctx, check, moment, decision, gap=False, best=True)[0]


def held_route(ctx: Context, check: Dict, latest: datetime, moments: List[datetime],
               approves: Callable[[datetime], bool],
               recorded_with: Callable[[datetime], Tuple[str, ...]]) -> str:
    """What a fill on a check held by an unconfirmed restore can do, on the
    day it is logged: what came before the restore, then the trader's word,
    then the fill. Confirming changes nothing else the check is judged on, so
    the fill is judged as it will be once the day is confirmed: at each of
    `moments`, those after the restore at which it can have come, `approves`
    says whether the check approves a fill made then, and `recorded_with`
    what such a fill is recorded with (its risk against the check, the rules
    it breaks). When that differs in the minute, its seconds decide."""
    if session_at(ctx.clock.wall).session_date != ctx.session.session_date:
        return ("That day is over and can no longer be confirmed: journal confirm is given on the restore's own day, "
                "before midnight New York time. Log the trade with --unapproved.")
    today = ctx.session.session_date.isoformat()
    gap = set_aside_gap(ctx.state, ctx.mode, today, ctx.clock.wall)
    if gap is not None:
        # The trades the file showed are not in this journal, so no rerun of
        # the check can tell what they do to it: the day is judged without
        # them, and the route says what they can still change.
        moved = parse_iso(gap[2]["at"])
        cannot = (f"Today cannot be confirmed until this journal accounts for the trades the file set aside at "
                  f"{et_clock(moved)} showed (journal confirm says how many).")
        # Each second the fill can have come is judged on its own: what is
        # known now that refuses it, whatever those trades are.
        known = [(moment, gap_refusal(ctx, check, moment, moved)) for moment in moments]
        if all(why is not None for _, why in known):
            kind, why = known[0][1]
            if kind == "lock":
                return f"{cannot} Even then, the day locked before this fill ({why}): log it with --unapproved."
            return (f"{cannot} Even then, check {check['id']} would not approve this fill: {why}. Log it with "
                    "--unapproved.")
        route = (f"{cannot} If this fill is one of them, log it with --unapproved; otherwise log those first, then "
                 "confirm today and log this one on the check")
        refused = [(moment, why) for moment, why in known if why is not None]
        if refused:
            opened = [moment for moment, why in known if why is None]
            cut, (kind, why) = refused[0]
            if max(opened) < cut:
                route += f", with its seconds: from {cut.astimezone(ET):%H:%M:%S} ET it is refused even then ({why})"
            else:
                route += (", with its seconds: a change logged in the minute it is typed to decides whether the check "
                          "approves it")
        return (f"{route}. Logged, they turn the check if one of them opened or closed after it or what they leave of "
                "the daily limit sizes it otherwise, or they lock the day: the fill then goes in with --unapproved.")
    approving = [moment for moment in moments if approves(moment)]
    if not approving:
        moved = changed_since(ctx, parse_iso(check["at"]), latest)
        why = f"{', '.join(moved)} opened or closed after it" if moved else recheck(ctx, check, fill_at=latest)
        return f"Confirming today would not let check {check['id']} approve it: {why}. Log the trade with --unapproved."
    route = ("Otherwise ask the broker for every fill, stop move and exit since the mirror's last row, log each one "
             "made before the restore (--backfill --at the time it happened), then journal confirm, then log this "
             "fill on its check")
    if len(approving) < len(moments):
        return (f"{route}, with its seconds: a change logged in the minute it is typed to decides whether the check "
                "approves it.")
    if len({recorded_with(moment) for moment in moments}) > 1:
        return (f"{route}, with its seconds: a change logged in the minute it is typed to decides what the fill is "
                "recorded with.")
    return f"{route}."


def risk_past(measures: List[RiskMeasure], quantity: int, per_contract: int) -> Tuple[bool, RiskMeasure]:
    """Whether a fill's risk, `quantity` contracts at `per_contract` cents to
    the stop, is past any of the measures it is held to, and the measure to
    show: the first it is past, else the first."""
    over_any, shown = False, None
    for measure in measures:
        over = bool(measure.budget) and quantity * (per_contract + measure.cost_in_cap) > measure.budget
        if measure.day_left is not None and quantity * (per_contract + measure.cost_in_risk) > measure.day_left:
            over = True
        if shown is None or (over and not over_any):
            shown = measure
        over_any = over_any or over
    return over_any, shown


def cmd_enter(ctx: Context, args) -> str:
    day = ctx.day()
    settings = ctx.settings
    flags: List[str] = []
    fill_notes: List[str] = []
    planned = None
    cap = settings.max_risk_cents or ctx.latest_settings.max_risk_cents
    measures: List[RiskMeasure] = []  # what the fill's risk is held to
    start_measures: List[RiskMeasure] = []  # the same at the first second the fill can have come, when earlier
    holds_at: Dict[datetime, bool] = {}  # whether the check approves a fill at each moment of a typed minute

    if args.check:
        if args.unapproved:
            raise UsageError("use --check or --unapproved, not both")
        check = ctx.state.checks.get(args.check)
        if check is None or check["mode"] != ctx.mode:
            raise UsageError(f"no check {args.check!r} in this journal")
        if check["verdict"] != TRADE:
            raise UsageError(
                f"check {args.check} was NO TRADE. If the trade was taken anyway, log it honestly with --unapproved.")
        if any(trade.check_id == args.check for trade in ctx.state.trades.values()):
            raise UsageError(f"check {args.check} already has an entry; a second entry needs its own check")
        heir = standing_heir(ctx, check_id=args.check)
        if heir is not None:
            raise UsageError(f"the trade check {args.check} approved is logged again as {heir}; a second entry needs "
                             "its own check")
        if check["session_date"] != ctx.session.session_date.isoformat():
            raise UsageError(f"check {args.check} belongs to another session. Run a new check, or use --unapproved.")
        typed_against_check(args, check)
        checked_at = parse_iso(check["at"])
        arrived = ctx.state.late.get(args.check)
        # The latest moment the fill can have come. A fill typed as HH:MM in
        # the check's own minute is timed at the check, but its second is not
        # known: whatever changed before the minute ended is held against it.
        latest = ctx.clock.at
        if checked_at > ctx.clock.at:
            if ctx.clock.minute_only and checked_at.replace(second=0, microsecond=0) == ctx.clock.at:
                # Typed as HH:MM, the fill came in the check's own minute: it
                # cannot have been earlier than the check that approved it.
                ctx.clock = replace(ctx.clock, at=checked_at)
                fill_notes.append("timed_at_check")
                latest = checked_at.replace(second=0, microsecond=0) + timedelta(seconds=59)
                # The rules and the day as they stood when the fill is timed: a
                # cap lowered earlier in the minute is in force, and a trade
                # that closed between the start of the minute and the check is
                # closed.
                ctx.reload(ctx.state.records)
                settings = ctx.settings
                cap = settings.max_risk_cents or ctx.latest_settings.max_risk_cents
                day = ctx.day()
            else:
                raise UsageError(f"check {args.check} was made after this entry time, at {clock_str(checked_at)}: "
                                 "it cannot have approved it. A fill in the same minute can be given with seconds "
                                 '("YYYY-MM-DD HH:MM:SS")')
        elif ctx.clock.minute_only:
            # Typed as HH:MM, the fill came at some second of that minute:
            # whatever changed before the minute ended is held against it.
            latest = ctx.clock.at.replace(second=0, microsecond=0) + timedelta(seconds=59)
        refuse_set_aside_minute(ctx, latest)

        def seconds(helps: bool, limit: Optional[datetime] = None, said: Optional[datetime] = None) -> str:
            # Giving the fill's seconds helps only when what refuses it came
            # inside the typed minute and the check approves a fill made at
            # some second before it (`limit`). Each stretch before it in which
            # the check approves one is given: a check can stop approving and
            # approve again. A change that ends the first, earlier than the one
            # the refusal names (`said`), is named by what was logged.
            if latest <= ctx.clock.at or not helps:
                return ""
            stretches = approved_stretches(limit) if limit is not None else []
            if not stretches:
                return SECONDS_HINT
            told = []
            for start, end in stretches:
                named = logged_at(ctx, end) if not told and end != said else ""
                ended = f"{end.astimezone(ET):%H:%M:%S} ET"
                if start == moments[0]:
                    told.append(f"before {ended}{f', when {named} was logged' if named else ''}")
                else:
                    told.append(f"from {start.astimezone(ET):%H:%M:%S} to "
                                f"{(end - timedelta(seconds=1)).astimezone(ET):%H:%M:%S} ET"
                                f"{f', before {named} was logged at {ended}' if named else ''}")
            return f" If the fill came {', or '.join(told)}, give its time with seconds (\"YYYY-MM-DD HH:MM:SS\")."

        # Whether the check approves a fill made at each moment it can have
        # come: its own time and, typed to the minute, each change logged
        # inside that minute. A check can approve again (a stop widened and
        # moved back), so every moment is run.
        moments = [ctx.clock.at]
        if latest > ctx.clock.at:
            moments += check_moments(ctx, check, ctx.clock.at, latest + timedelta(seconds=1))
        holds_at = {moment: recheck(ctx, check, fill_at=moment) is None for moment in moments}

        def approves(moment: datetime) -> bool:
            # Not before an import brought the check in, no trade opened or
            # closed since the check, and a rerun of the check passes.
            return ((arrived is None or moment >= arrived) and holds_at[moment]
                    and not changed_since(ctx, checked_at, moment))

        def recorded_with(moment: datetime) -> Tuple[str, ...]:
            # What a fill the check approves at a moment is recorded with: its
            # risk past what the check allows then, and the rules it breaks.
            inst = INSTRUMENTS[check["instrument"]]
            then = settings_at(ctx.state, ctx.mode, moment) if ctx.mode == "live" else settings
            day_then = day_state(ctx.state, mode=ctx.mode, session_date=check["session_date"], now=moment,
                                 max_risk_cents=then.max_risk_cents, settings=then)
            size = args.contracts if args.contracts is not None else int(check["sizing"]["contracts"])
            distance = (favour(check["direction"], to_ticks(args.fill, inst))
                        - favour(check["direction"], to_ticks(check["sizing"]["stop"], inst)))
            per_contract = distance * inst.tick_value_cents
            over = per_contract > 0 and risk_past([risk_measure(then, day_then, inst),
                                                   stored_measure(check, check.get("max_risk") or cap)],
                                                  size, per_contract)[0]
            return ("over" if over else "ok",) + tuple(sorted(entry_flags_at(ctx, check["instrument"], moment)))

        def approved_stretches(limit: datetime) -> List[Tuple[datetime, datetime]]:
            # The stretches of the typed minute before `limit` in which the
            # check approves the fill, each as its first second and the second
            # after its last.
            found: List[Tuple[datetime, datetime]] = []
            bounds = [moment for moment in moments if moment < limit] + [limit]
            for start, end in zip(bounds, bounds[1:]):
                if not approves(start):
                    continue
                if found and found[-1][1] == start:
                    found[-1] = (found[-1][0], end)
                else:
                    found.append((start, end))
            return found

        if arrived is not None and ctx.clock.at < arrived:
            if arrived <= latest and any(approves(moment) for moment in moments):
                raise UsageError(
                    f"check {args.check} came in at {arrived.astimezone(ET):%H:%M:%S} ET, with an import no digest "
                    "vouched for, in the minute this fill is typed to: it cannot approve a fill made before then. "
                    'Give the fill\'s time with seconds ("YYYY-MM-DD HH:MM:SS"): a fill made before then is refused on '
                    "its check and goes in with --unapproved")
            raise UsageError(
                f"check {args.check} came in with an import at {clock_str(arrived)} that no digest vouched for: it "
                "cannot approve a fill made before then. Log the trade with --unapproved.")

        # Judged as of the latest moment the fill can have come, and on every
        # confirmation written since: a fill made between a restore and its
        # confirmation is logged on its check once the day is confirmed.
        today = ctx.session.session_date.isoformat()
        held = (unconfirmed_restore(ctx.state, today, latest, confirmed_by=ctx.clock.wall)
                if ctx.mode == "live" else None)
        if held is not None:
            early = unconfirmed_restore(ctx.state, today, ctx.clock.at, confirmed_by=ctx.clock.wall)
            before = early is None and any(approves(moment) for moment in moments if moment < held)
            after = [moment for moment in moments if moment >= held]
            raise UsageError(
                f"the journal was restored at {clock_str(held)}, inside the window, and that day has not been "
                f"confirmed with the broker since: check {args.check} cannot approve a fill made after the restore. "
                f"A fill made before the restore is logged with --backfill --at its time. "
                f"{held_route(ctx, check, latest, after, approves, recorded_with)}"
                f"{seconds(before, held, held)}")
        moved = changed_since(ctx, checked_at, latest)
        if moved:
            first = trade_changes(ctx, checked_at, latest)[0]
            raise UsageError(
                f"check {args.check} no longer describes the day: {', '.join(moved)} opened or closed after it. "
                f"{refused_route(ctx)}"
                f"{seconds(any(approves(moment) for moment in moments), first, first)}")
        changed = recheck(ctx, check, fill_at=latest)
        if changed and not any(holds_at.values()):
            raise UsageError(
                f"check {args.check} does not hold on the journal as it stands now: {changed}. "
                f"{refused_route(ctx)}")
        direction, instrument = check["direction"], check["instrument"]
        inst = INSTRUMENTS[instrument]
        sizing = check["sizing"]
        stop, target = to_ticks(sizing["stop"], inst), to_ticks(sizing["target"], inst)
        approved_size = int(sizing["contracts"])
        quantity = args.contracts if args.contracts is not None else approved_size
        if quantity > approved_size:
            flags.append("size_exceeds_approval")
        # A fill typed to the minute is stale when it may have come more than
        # ten minutes after its check: the end of that minute, or now when
        # sooner, is held against it.
        end = min(latest, ctx.clock.wall) if ctx.mode == "live" else latest
        if (end - checked_at).total_seconds() > CHECK_STALE_MINUTES * 60:
            fill_notes.append("stale_check")
        approved = True
        planned = sizing["entry"]
        trigger = check["inputs"].get("trigger_low" if direction == "short" else "trigger_high")
        cap = check.get("max_risk") or cap
        # The fill is held to the measure in force at the fill (the rules
        # then, on the day as it stands then: a loss logged late or a rule
        # tightened since the check counts) and to the one the check sized on,
        # whose costs and limits its worst acceptable fill was given on.
        at_fill = settings
        if ctx.mode == "live" and latest > ctx.clock.at:
            at_fill = settings_at(ctx.state, ctx.mode, latest)
        day_at_fill = day if latest == ctx.clock.at else day_state(
            ctx.state, mode=ctx.mode, session_date=today, now=latest, max_risk_cents=at_fill.max_risk_cents,
            settings=at_fill)
        sized = stored_measure(check, cap)
        measures = [risk_measure(at_fill, day_at_fill, inst), sized]
        # A fill typed to the minute came at some second of it. When a change
        # inside the minute decides whether the fill fits, its seconds decide:
        # the fill is refused until they are given.
        if latest > ctx.clock.at:
            start_measures = [risk_measure(settings, day, inst), sized]
        # A trade logged again after its entry was voided keeps every violation
        # the voided entry carried: void and re-log cannot clean a record. An
        # entry since named, with --relogs, by one on another check was that
        # check's trade, not this one's.
        for record in own_entries(ctx, args.check):
            if record["id"] in ctx.state.voided:
                flags.extend(record.get("flags", []))
                fill_notes.append("relogged")
    else:
        if not args.unapproved:
            raise UsageError("enter needs --check ID, or --unapproved for a trade taken without approval")
        if not args.direction or args.contracts is None:
            raise UsageError("an unapproved entry needs --direction, --fill and --contracts (and --stop if one exists)")
        latest = ctx.clock.at
        if ctx.clock.minute_only:
            latest = ctx.clock.at.replace(second=0, microsecond=0) + timedelta(seconds=59)
            refuse_set_aside_minute(ctx, latest)
        direction, instrument = args.direction, args.instrument or DEFAULT_INSTRUMENT
        trigger = None
        inst = INSTRUMENTS[instrument]
        measures = [RiskMeasure(budget=cap, cost_in_cap=0, day_left=None, cost_in_risk=0, reserve=False)]
        stop = to_ticks(args.stop, inst) if args.stop else None
        target = to_ticks(args.target, inst) if args.target else None
        quantity = args.contracts
        approved = False
        flags.append("unapproved")
        if stop is None:
            flags.append("no_stop")

    if quantity < 1:
        raise UsageError("contracts must be 1 or more")
    standing = _entry_flags(ctx, day, instrument)
    flags.extend(standing)
    over_then: Optional[Callable[[datetime], List[str]]] = None  # an unapproved fill's risk against the cap then
    fill = to_ticks(args.fill, inst)
    relogs = relogged_trade(ctx, args.relogs, direction, instrument, args.check) if args.relogs else None
    if relogs:
        fill_notes.append("relogged")
    if not args.again:
        twin = next((trade for trade in ctx.state.open_trades(ctx.mode, ctx.clock.at)
                     if trade.instrument == instrument and trade.direction == direction
                     and trade.contracts == quantity and trade.entry == fill
                     and trade.opened_at.replace(second=0) == ctx.clock.at.replace(second=0)), None)
        if twin is not None:
            raise UsageError(f"{twin.trade_id} is the same trade: same fill, size and minute. Nothing was logged. "
                             f"If {twin.trade_id} had already closed, log its exit first (exit --trade "
                             f"{twin.trade_id} --backfill --at its time ...), then this entry. If the position really "
                             "was doubled, log it again with --again")
    risk_cents = shown = None
    if stop is not None:
        distance = favour(direction, fill) - favour(direction, stop)
        if distance <= 0:
            side = "above" if direction == "short" else "below"
            raise UsageError(f"a {direction} filled at {price_str(fill, inst)} cannot have its stop at "
                             f"{price_str(stop, inst)}: the stop must be {side} the fill")
        # A fill past the worst acceptable price breaks the plan whatever the
        # reason (a late entry, slippage): the risk or the ratio no longer fits.
        # Each measure counts the estimated costs the size made room for, and a
        # stop-out at this fill, with its costs, must leave the day inside its
        # limit when the measure counts what is left apart.
        per_contract = distance * inst.tick_value_cents

        def held_to(measures: List[RiskMeasure]) -> Tuple[bool, RiskMeasure]:
            return risk_past(measures, quantity, per_contract)

        over_any, shown = held_to(measures)
        if not approved:
            def cap_broken(moment: datetime) -> List[str]:
                # The cap in force at a moment: one lowered inside a typed
                # minute decides whether the fill's risk was past it.
                then = settings_at(ctx.state, ctx.mode, moment) if ctx.mode == "live" else settings
                limit = then.max_risk_cents or ctx.latest_settings.max_risk_cents
                return ["over_risk_cap"] if limit and quantity * per_contract > limit else []
            over_then = cap_broken
        if start_measures:
            # What a fill on the check gets at the minute's first second and
            # after each change logged inside it: refused when the check does
            # not approve it then, else logged, over_risk_cap when its risk is
            # past what the check allows then. When that differs, its seconds
            # decide.
            gets_at = []
            for moment, holds in sorted(holds_at.items()):
                if not holds:
                    gets_at.append((moment, "refused"))
                    continue
                if moment == ctx.clock.at:
                    then_measures = start_measures
                else:
                    then = settings_at(ctx.state, ctx.mode, moment) if ctx.mode == "live" else settings
                    day_then = day_state(ctx.state, mode=ctx.mode, session_date=today, now=moment,
                                         max_risk_cents=then.max_risk_cents, settings=then)
                    then_measures = [risk_measure(then, day_then, inst), sized]
                gets_at.append((moment, "over" if held_to(then_measures)[0] else "ok"))
            turns = [(moment, got) for (moment, got), (_, before) in zip(gets_at[1:], gets_at) if got != before]
            if turns:
                # A rule a change in the minute puts the fill under, or lifts,
                # decides something only where the check approves the fill on
                # both sides of it.
                got = dict(gets_at)
                before_it = {moment: prior for (moment, _), (_, prior) in zip(gets_at[1:], gets_at)}
                also = [text for moment, text in minute_flag_changes(ctx, instrument, standing, latest)
                        if got.get(moment) != "refused" and before_it.get(moment) != "refused"]
                text = minute_refusal(ctx, args.check, gets_at[0], turns, timed_at_check="timed_at_check" in fill_notes)
                if also:
                    text += (f". In that minute too, {'; then '.join(also)}: the rules recorded as broken depend on "
                             "when it came")
                raise UsageError(text)
        if latest > ctx.clock.at:
            # Typed to the minute: a rule switched on, a release marked, a
            # trade opened or closed, or a cap lowered later in it can decide
            # which rules the fill broke. Its seconds decide that, so they are
            # asked for.
            refusal = minute_flag_refusal(ctx, instrument, standing + (over_then(ctx.clock.at) if over_then else []),
                                          latest, over_then)
            if refusal:
                raise UsageError(refusal)
        if over_any:
            flags.append("over_risk_cap")
        risk_cents = quantity * (per_contract + shown.cost_in_cap)
        if target is not None:
            reward = favour(direction, target) - favour(direction, fill)
            if reward < MIN_REWARD_TO_RISK * distance:
                flags.append("below_min_rr_at_fill")
    elif latest > ctx.clock.at:
        refusal = minute_flag_refusal(ctx, instrument, standing, latest)
        if refusal:
            raise UsageError(refusal)
    before_break = None
    if trigger is not None:
        # The plan enters on the break of the trigger candle. A fill on the
        # unbroken side of its low (short) or high (long) cannot come from an
        # order at the break: the trade was taken before its confirmation, and
        # its R would be measured from a stop the check never approved. A fill
        # at the trigger price itself is one tick of slippage in the trade's
        # favour, which a stop order can get.
        level = to_ticks(trigger, inst)
        if favour(direction, fill) < favour(direction, level):
            flags.append("entry_before_break")
            before_break = level

    trade_id = ctx.fresh_id("T")
    entry_id = ctx.fresh_id(ID_PREFIX["entry"])
    refuse_joined_chain(ctx, {"id": entry_id, "trade_id": trade_id, "mode": ctx.mode, "check_id": args.check or None,
                              "wall": iso(ctx.clock.wall), "at": iso(ctx.clock.at),
                              **({"relogs": relogs} if relogs else {})})
    entry_record = ctx.write("entry", {
        "trade_id": trade_id,
        "check_id": args.check or None,
        "approved": approved,
        "direction": direction,
        "instrument": instrument,
        "contracts": quantity,
        "fill": price_str(fill, inst),
        "planned": planned,
        "stop": price_str(stop, inst) if stop is not None else None,
        "target": price_str(target, inst) if target is not None else None,
        "phase": settings.phase,
        "max_risk": cap,
        "flags": sorted(set(flags)),
        "fill_notes": sorted(set(fill_notes)),
        "backfilled": ctx.clock.backfilled,
        "note": args.note or "",
        **({"relogs": relogs} if relogs else {}),
    }, record_id=entry_id)
    trade = ctx.state.trades[trade_id]
    lines = [("LOGGED: " if approved else "UNAPPROVED TRADE LOGGED: ") + trade_line(trade)]
    if "timed_at_check" in fill_notes:
        lines.append(f"Logged at {ctx.clock.at.astimezone(ET):%H:%M:%S} ET, the time of check {args.check}: the "
                     "fill came in the same minute.")
    if risk_cents is not None:
        costs = ", estimated costs included" if shown.cost_in_cap else ""
        text = f"Risk at this fill: {usd_str(risk_cents)}{costs}" + (
            f" (limit {usd_str(shown.budget)})" if shown.budget else "")
        if shown.day_left is not None:
            loss = quantity * (abs(fill - stop) * inst.tick_value_cents + shown.cost_in_risk)
            text += (f"; stopped out with estimated costs it loses {usd_str(loss)} of the {usd_str(shown.day_left)} "
                     "left under the daily limit")
        lines.append(text)
        level = fill + trade.sign * BREAKEVEN_TRIGGER_R * abs(fill - stop)
        lines.append(f"+{BREAKEVEN_TRIGGER_R}R at {price_str(level, inst)}: move the stop to entry there.")
        lines.append("Is the hard stop resting in the market? Confirm it now.")
    else:
        lines.append("NO STOP RECORDED. Place a hard stop now and log it: stop --price PRICE")
    if flags:
        lines.append("RULE VIOLATIONS RECORDED: " + ", ".join(sorted(set(flags))))
    if before_break is not None:
        side = "low" if direction == "short" else "high"
        lines.append(f"entry_before_break: {price_str(fill, inst)} is on the unbroken side of the trigger candle's "
                     f"{side} ({price_str(before_break, inst)}). The check approved an entry on its break, at "
                     f"{planned}.")
    inherited = sorted(set(trade.carried_flags) - set(flags))
    if inherited:
        lines.append("Carried over from the voided trade it logs again: " + ", ".join(inherited)
                     + ". A void never clears a broken rule.")
    if fill_notes:
        lines.append("Fill notes: " + ", ".join(sorted(set(fill_notes))))
    lines.extend(turned_approvals(ctx, entry_record))
    after = ctx.day()
    lines.append(day_line(after, ctx.settings))
    return "\n".join(lines)


def typed_against_check(args, check: Dict) -> None:
    """An entry logged on a check is the trade the check approved. A typed
    value that differs from it describes another trade, which the check did
    not approve."""
    inst = INSTRUMENTS[check["instrument"]]
    sizing = check["sizing"]
    if args.instrument and args.instrument != check["instrument"]:
        raise UsageError(f"check {check['id']} approved {check['instrument']}, not {args.instrument}: a fill on "
                         f"{args.instrument} is another trade. Log it with --unapproved.")
    if args.direction and args.direction != check["direction"]:
        raise UsageError(f"check {check['id']} approved a {check['direction']}, not a {args.direction}: log the "
                         "trade with --unapproved.")
    if args.stop and to_ticks(args.stop, inst) != to_ticks(sizing["stop"], inst):
        raise UsageError(f"check {check['id']} approved the stop at {sizing['stop']}. Log the entry on the check "
                         f"without --stop, then the stop where it was really placed: stop --price "
                         f"{price_str(to_ticks(args.stop, inst), inst)} (a stop further away is recorded as widened).")
    if args.target and to_ticks(args.target, inst) != to_ticks(sizing["target"], inst):
        raise UsageError(f"check {check['id']} approved the target {sizing['target']}. Leave --target out: the exit "
                         "records where the trade really closed.")


def relogged_trade(ctx: Context, trade_id: str, direction: str, instrument: str,
                   check_id: Optional[str] = None) -> str:
    """The voided trade an entry says it logs again. It must be a trade of this
    clock and session whose entry was voided, in the same direction and on the
    same instrument, that nothing else logs again yet. Logged on another check
    than its own, the trade becomes that check's: the trade its own check
    approved, if logged since, is not this one."""
    entry = next((record for record in ctx.state.records
                  if record["type"] == "entry" and record["trade_id"] == trade_id and record["mode"] == ctx.mode), None)
    if entry is None:
        raise UsageError(f"no trade {trade_id!r} to log again")
    if entry["id"] not in ctx.state.voided:
        raise UsageError(f"{trade_id} stands; void its entry ({entry['id']}) before logging it again")
    if entry["session_date"] != ctx.session.session_date.isoformat():
        raise UsageError(f"{trade_id} was a trade of {entry['session_date']}: log it again with --backfill "
                         f"--at \"{entry['session_date']} HH:MM\"")
    if entry["direction"] != direction or entry["instrument"] != instrument:
        raise UsageError(f"{trade_id} was {entry['direction']} {entry['instrument']}: a re-logged trade is the same "
                         "trade with its numbers corrected")
    coming = {"trade_id": "", "mode": ctx.mode, "check_id": check_id, "relogs": trade_id}
    taken = standing_heir(ctx, then=coming)
    if taken:
        raise UsageError(f"{taken} already logs {trade_id} again. If this fill is another trade, log it without "
                         "--relogs")
    return trade_id


def standing_heir(ctx: Context, check_id: Optional[str] = None, then: Optional[Dict] = None) -> Optional[str]:
    """The trade that stands in the chain of the trade a check approved, or
    in the chain an entry not yet written (`then`, its trade id empty) would
    join. A chain is one trade: it holds one that stands."""
    entries = [record for record in ctx.state.records if record["type"] == "entry" and record["mode"] == ctx.mode]
    chain, of_check = chains_of(entries, then)
    roots = {chain[""]} if then is not None else set()
    if check_id is not None and (ctx.mode, check_id) in of_check:
        roots.add(of_check[(ctx.mode, check_id)])
    return next((trade.trade_id for trade in ctx.state.trades_in(ctx.mode) if chain.get(trade.trade_id) in roots),
                None)


def chain_reading(entries: List[Dict], then: Optional[Dict] = None) -> Tuple[Dict, Dict]:
    """What the chains of voids and relogs say, whatever entry each chain is
    named for: each entry's trade with the trades of its chain, and each
    check with the trades of the chain it approved."""
    chain, of_check = chains_of(entries, then)
    members: Dict[str, Set[str]] = {}
    for trade_id, top in chain.items():
        members.setdefault(top, set()).add(trade_id)
    return ({trade_id: frozenset(members[top]) for trade_id, top in chain.items()},
            {check: frozenset(members[top]) for check, top in of_check.items()})


def refuse_joined_chain(ctx: Context, coming: Dict) -> None:
    """An entry is read among the others in the order they were written, and
    of two written in the same second, by the time each carries. Read there,
    an entry about to be written must not join a chain in which another
    entry stands: a chain is one trade. Nor may it be read before an entry
    written earlier, in this same second or with a clock that was ahead,
    when that order ties the trades to other checks than the order they were
    written in does: the journal cannot tell which came first."""
    entries = [record for record in ctx.state.records if record["type"] == "entry" and record["mode"] == ctx.mode]
    chain, _ = chains_of(entries + [coming])
    mine = chain[coming["trade_id"]]
    standing = sorted(record["trade_id"] for record in entries
                      if record["id"] not in ctx.state.voided and chain[record["trade_id"]] == mine)
    place = (coming["wall"], coming["at"], coming["id"])
    later = [record for record in entries if (record["wall"], record["at"], record["id"]) > place]
    misread = bool(later) and chain_reading(entries + [coming]) != chain_reading(entries, then=coming)

    def wait() -> str:
        ids = ", ".join(sorted({record["trade_id"] for record in later}))
        ahead = parse_iso(max(record["wall"] for record in later))
        if ahead > parse_iso(coming["wall"]):
            # A clock ahead by a day or more: the time alone names the wrong day.
            shown = (f"{ahead.astimezone(ET):%H:%M:%S} ET"
                     if ahead.astimezone(ET).date() == parse_iso(coming["wall"]).astimezone(ET).date()
                     else f"{ahead.astimezone(ET):%a %Y-%m-%d %H:%M:%S} ET")
            return (f"{ids} was written at {shown}, by a clock ahead of this one, and is read after it. Nothing was "
                    f"logged. Try again after {shown}")
        return f"{ids} was logged in this same second and is read after it. Nothing was logged. Wait a second and log it again"

    if standing and misread:
        raise UsageError(f"written now, this entry would stand in one chain with {', '.join(standing)}, as one "
                         f"trade: {wait()}")
    if standing:
        raise UsageError(f"{', '.join(standing)} already stands in the chain this entry would join: a chain is one "
                         "trade. Nothing was logged")
    if misread:
        raise UsageError("written now, this entry would be read before one written earlier, and the journal would "
                         f"tie its trades to other checks than they were logged on: {wait()}")


def own_entries(ctx: Context, check_id: str) -> List[Dict]:
    """The entries logged on a check that are still the trade it approved:
    not one since named, with --relogs, by an entry on another check."""
    entries = [record for record in ctx.state.records if record["type"] == "entry" and record["mode"] == ctx.mode]
    chain, of_check = chains_of(entries)
    mine = of_check.get((ctx.mode, check_id))
    return [record for record in entries if record.get("check_id") == check_id and chain[record["trade_id"]] == mine]


def pick_trade(ctx: Context, trade_id: Optional[str], *, want_open: bool,
               as_of: Optional[datetime] = None) -> Trade:
    """The trade a command is about. With `as_of`, an open trade is one that
    was open at that moment: a stop move logged after the fact belongs to the
    trade as it stood then, even if it has closed since."""
    trades = ctx.state.trades_in(ctx.mode)
    if trade_id:
        match = next((trade for trade in trades if trade.trade_id == trade_id), None)
        if match is None:
            raise UsageError(f"no trade {trade_id!r}")
        if want_open and not match.is_open(as_of):
            if as_of is not None and match.opened_at > as_of:
                raise UsageError(f"{trade_id} was entered at {et_clock(match.opened_at)}: a record cannot be "
                                 "earlier than its entry")
            raise UsageError(f"{trade_id} is already closed" if as_of is None
                             else f"{trade_id} was already closed at that time")
        return match
    if want_open:
        candidates = [trade for trade in trades if trade.is_open(as_of)]
        what = "open trade" if as_of is None else "trade open at that time"
        if not candidates and as_of is not None:
            later = [trade for trade in trades if trade.is_open() and trade.opened_at > as_of]
            if len(later) == 1:
                raise UsageError(f"{later[0].trade_id} was entered at {et_clock(later[0].opened_at)}: a record "
                                 "cannot be earlier than its entry")
    else:
        candidates = [trade for trade in trades if not trade.is_open() and trade.review is None]
        what = "closed trade waiting for review"
    if not candidates:
        raise UsageError(f"there is no {what}")
    if len(candidates) > 1:
        ids = ", ".join(trade.trade_id for trade in candidates)
        raise UsageError(f"more than one {what} ({ids}); name one with --trade")
    return candidates[0]


def cmd_stop(ctx: Context, args) -> str:
    trade = pick_trade(ctx, args.trade, want_open=True, as_of=ctx.clock.at)
    inst = trade.inst
    new = to_ticks(args.price, inst)
    if ctx.clock.at < trade.opened_at:
        raise UsageError("a stop move cannot be earlier than its entry")
    old = trade.stop_at(ctx.clock.at)
    widened = old is not None and favour(trade.direction, new) < favour(trade.direction, old)
    ctx.write("stop_move", {
        "trade_id": trade.trade_id,
        "stop": price_str(new, inst),
        "from": price_str(old, inst) if old is not None else None,
        "reason": args.reason or "",
        "widened": widened,
        "backfilled": ctx.clock.backfilled,
    })
    was = price_str(old, inst) if old is not None else "none"
    lines = [f"{trade.trade_id} stop {was} -> {price_str(new, inst)}"]
    if widened:
        lines.append("RULE VIOLATION RECORDED: the stop was moved away from the entry. A stop only ever tightens.")
    # A stop moved away from the entry puts more of the daily limit at risk; one
    # logged late, either way, changes the day a later check was given on.
    lines.extend(stale_approvals(ctx))
    locked = favour(trade.direction, new) - favour(trade.direction, trade.entry)
    if locked == 0:
        lines.append("The stop is at the entry: the trade can no longer lose more than costs.")
    elif locked > 0 and trade.initial_stop is not None:
        risk = abs(trade.entry - trade.initial_stop)
        lines.append(f"Locked in {r_str(Fraction(locked, risk))}.")
    return "\n".join(lines)


def cmd_manage(ctx: Context, args) -> str:
    trade = pick_trade(ctx, args.trade, want_open=True)
    inst = trade.inst
    price = to_ticks(args.price, inst)
    best = price
    if args.best is not None:
        told = to_ticks(args.best, inst)
        if favour(trade.direction, told) < favour(trade.direction, price):
            raise UsageError(f"--best is the best price the trade has reached; {price_str(told, inst)} is worse "
                             f"than the price now ({price_str(price, inst)})")
        best = told
    moved = favour(trade.direction, price) - favour(trade.direction, trade.entry)
    lines = []
    if trade.initial_stop is None:
        lines.append(f"{trade_line(trade)}: now {price_str(price, inst)}, {points_str(abs(moved), inst)} pts "
                     f"{'in profit' if moved >= 0 else 'against'}.")
        if trade.stop is None:
            lines.append("NO STOP RECORDED. Place a hard stop now.")
        else:
            lines.append(f"Stop {price_str(trade.stop, inst)}. No stop was recorded at entry, so R cannot be "
                         "measured for this trade.")
        return "\n".join(lines)
    risk = abs(trade.entry - trade.initial_stop)
    now_r = Fraction(moved, risk)
    best_r = Fraction(favour(trade.direction, best) - favour(trade.direction, trade.entry), risk)
    lines.append(f"{trade_line(trade)}: now {price_str(price, inst)} = {r_str(now_r)}")
    stop_gain = favour(trade.direction, trade.stop) - favour(trade.direction, trade.entry)
    at_stop = favour(trade.direction, price) <= favour(trade.direction, trade.stop)
    # Once +1R has been reached the stop belongs at the entry, whatever price
    # comes after: the journal remembers it, so a pullback cannot make the
    # break-even rule look early. A trail never sits looser than the entry.
    reached = trade.reached(BREAKEVEN_TRIGGER_R, ctx.clock.at)
    recorded = ""
    if reached is None and best_r >= BREAKEVEN_TRIGGER_R and stop_gain < 0:
        mark = ctx.write("mark", {"trade_id": trade.trade_id, "price": price_str(best, inst)})
        trade = ctx.state.trades[trade.trade_id]
        reached = trade.reached(BREAKEVEN_TRIGGER_R, ctx.clock.at)
        recorded = (f"Recorded ({mark['id']}): +{BREAKEVEN_TRIGGER_R}R reached at {price_str(best, inst)}. Until "
                    "the stop is at the entry, every answer says to move it there.")
    breakeven_due = not at_stop and reached is not None and stop_gain < 0
    if at_stop:
        lines.append("Price is at or through the stop. If the position is still on, it has no protection: exit.")
    elif breakeven_due:
        when = "" if now_r >= BREAKEVEN_TRIGGER_R else f" at {et_clock(reached)}"
        lines.append(f"MOVE THE STOP TO ENTRY ({price_str(trade.entry, inst)}) NOW. "
                     f"+{BREAKEVEN_TRIGGER_R}R has been reached{when}.")
    elif stop_gain >= 0:
        lines.append(f"Stop {price_str(trade.stop, inst)} is at breakeven or better ({r_str(Fraction(stop_gain, risk))} locked).")
    else:
        level = trade.entry + trade.sign * BREAKEVEN_TRIGGER_R * risk
        lines.append(f"Stop stays at {price_str(trade.stop, inst)} until +{BREAKEVEN_TRIGGER_R}R "
                     f"({price_str(level, inst)}). Do not move it early and never move it away.")
    if trade.target is not None:
        left = favour(trade.direction, trade.target) - favour(trade.direction, price)
        total = favour(trade.direction, trade.target) - favour(trade.direction, trade.entry)
        if left > 0:
            lines.append(f"Target {price_str(trade.target, inst)} is {points_str(left, inst)} pts away "
                         f"({r_str(Fraction(total, risk))} if reached).")
        else:
            lines.append(f"Price is at or beyond the target {price_str(trade.target, inst)}.")

    side = "low" if trade.direction == "long" else "high"
    if args.behind is not None:
        level = to_ticks(args.behind, inst)
        proposal = level - trade.sign * STOP_BUFFER_TICKS
        if favour(trade.direction, proposal) >= favour(trade.direction, price):
            lines.append(f"{price_str(level, inst)} is not behind the price: a trailing stop goes beyond the "
                         f"{side} of the last candle structure.")
        elif breakeven_due and favour(trade.direction, proposal) <= favour(trade.direction, trade.entry):
            lines.append(f"One tick beyond {price_str(level, inst)} is {price_str(proposal, inst)}, behind the "
                         f"entry: the stop goes to the entry ({price_str(trade.entry, inst)}), not there. "
                         "A trail starts once the candle structure is past the entry.")
            lines.append(f"Then log it: stop --price {price_str(trade.entry, inst)} --reason breakeven")
        elif favour(trade.direction, proposal) <= favour(trade.direction, trade.stop):
            lines.append(f"Keep the stop at {price_str(trade.stop, inst)}. One tick beyond "
                         f"{price_str(level, inst)} is {price_str(proposal, inst)}, which is no tighter, "
                         "and a stop only tightens.")
        else:
            locked = Fraction(favour(trade.direction, proposal) - favour(trade.direction, trade.entry), risk)
            effect = (f"That locks in {r_str(locked)}." if locked >= 0
                      else f"That cuts the risk left to {r_str(-locked).lstrip('+')}.")
            lines.append(f"TRAIL: move the stop to {price_str(proposal, inst)}, one tick beyond "
                         f"{price_str(level, inst)}. {effect}")
            lines.append(f"Then log it: stop --price {price_str(proposal, inst)} --reason trail")
    elif now_r >= PARABOLIC_HINT_R and not at_stop:
        lines.append("Parabolic rule: if the 1-minute candles are expanding into the target, trail the stop "
                     f"behind the last candle rather than give the open profit back "
                     f"(manage --price PRICE --behind CANDLE_{side.upper()}).")

    if ctx.session.status == CLOSED and trade.session_date == ctx.session.session_date.isoformat():
        if ctx.settings.flat_at_close:
            lines.append("flat_at_close is on and the window has closed: CLOSE THE POSITION NOW.")
        else:
            lines.append("The window has closed: no new entries. This trade runs to its stop or target; "
                         "the stop only tightens.")
    if recorded:
        lines.append(recorded)
    return "\n".join(lines)


def cmd_exit(ctx: Context, args) -> str:
    trade = pick_trade(ctx, args.trade, want_open=True)
    inst = trade.inst
    price = to_ticks(args.price, inst)
    left = trade.remaining()
    quantity = args.contracts if args.contracts is not None else left
    if quantity < 1 or quantity > left:
        raise UsageError(f"{trade.trade_id} has {left} contract(s) open")
    fees = usd_to_cents(args.fees, "fees") if args.fees else 0
    if fees < 0:
        raise UsageError("fees cannot be negative")
    if ctx.clock.at < trade.opened_at:
        raise UsageError("an exit cannot be earlier than its entry")
    flags: List[str] = []
    # Judged by the setting in force at that session's close, not today's: a
    # rule switched off overnight does not excuse the position held through it.
    close_at = window_bounds(date.fromisoformat(trade.session_date))[1]
    if (settings_at(ctx.state, ctx.mode, close_at, trade.wall).flat_at_close
            and ctx.clock.at > close_at + timedelta(minutes=FLAT_AT_CLOSE_GRACE_MINUTES)):
        flags.append("held_past_close")
    exit_record = ctx.write("exit", {
        "trade_id": trade.trade_id,
        "contracts": quantity,
        "price": price_str(price, inst),
        "fees": fees,
        "reason": args.reason or "",
        "flags": flags,
        "backfilled": ctx.clock.backfilled,
    })
    trade = ctx.state.trades[trade.trade_id]
    lines = []
    if flags:
        lines.append("RULE VIOLATION RECORDED: held past the 11:30 close with flat_at_close on.")
    if trade.is_open():
        lines.append(f"{trade.trade_id}: {quantity} out at {price_str(price, inst)}, {trade.remaining()} still open. "
                     f"Realized so far {usd_str(trade.realized_cents())}.")
    else:
        multiple = trade.r_multiple
        result = r_str(multiple) if multiple is not None else "R not measurable (no stop was recorded)"
        lines.append(f"{trade.trade_id} CLOSED: {trade.outcome.upper()} {result}, {usd_str(trade.realized_cents())}"
                     + (" after recorded fees" if any(fill.fees_cents for fill in trade.exits) else " before fees"))
        if trade.violations:
            lines.append("Violations on this trade: " + ", ".join(trade.violations))
    lines.extend(turned_approvals(ctx, exit_record))
    day = ctx.day()
    lines.append(day_line(day, ctx.settings))
    locked = lock_line(day)
    if locked:
        lines.append(locked)
    elif not trade.is_open() and ctx.session.is_open:
        why = ("A loss is not a reason to take the next one." if trade.outcome == "loss"
               else "A result is not a reason to take the next one.")
        lines.append(f"{MAX_TRADES_PER_DAY - day.trades_taken} trade(s) left today. "
                     f"A second trade needs its own A+ setup. {why}")
    if not trade.is_open():
        lines.append("After the close: review --grade A|B|C --adherence Y|N --note \"one behavioural improvement\"")
    return "\n".join(lines)


def cmd_review(ctx: Context, args) -> str:
    trade = pick_trade(ctx, args.trade, want_open=False)
    if trade.is_open():
        raise UsageError(f"{trade.trade_id} is still open; review it after it is closed")
    note = (args.note or "").strip()
    if not note:
        raise UsageError('a review needs one behavioural improvement: --note "..."')
    earlier = trade.review
    written = ctx.write("review", {
        "trade_id": trade.trade_id,
        "grade": args.grade.upper(),
        "adherence": args.adherence.upper(),
        "note": note,
    })
    trade = ctx.state.trades[trade.trade_id]
    multiple = trade.r_multiple
    lines = [
        f"{trade.trade_id} reviewed.",
        f"Setup grade: {args.grade.upper()}",
        f"Rule adherence: {'Y' if trade.adherent else 'N'}",
        f"R-multiple: {r_str(multiple) if multiple is not None else 'not measurable'}",
        f"Behavioural improvement: {note}",
    ]
    if args.adherence.upper() == "Y" and trade.violations:
        lines.append("Adherence is recorded as N: the journal holds violations for this trade ("
                     + ", ".join(trade.violations) + ").")
    elif args.adherence.upper() == "Y" and trade.admitted_n:
        lines.append("Adherence stays N: an earlier review of this trade said N, and an admitted N is never "
                     "turned back into Y.")
    standing = trade.review
    if earlier is not None and standing is not None and standing["id"] == written["id"]:
        lines.append(f"This review replaces {earlier['id']} for the grade and the note.")
    elif standing is not None and standing["id"] != written["id"]:
        lines.append(f"{standing['id']} still stands for the grade and the note: it was written in the same second, "
                     "and of two such reviews the more cautious one counts.")
    return "\n".join(lines)


def cmd_note(ctx: Context, args) -> str:
    text = " ".join(args.text).strip()
    if not text:
        raise UsageError("a note needs some text")
    ctx.write("note", {"text": text})
    return "Noted."


def result_line(trade: Trade) -> str:
    """One trade as the debrief shows it."""
    inst = trade.inst
    head = f"{trade.trade_id} {trade.direction.upper()} {trade.contracts} {trade.instrument} from {price_str(trade.entry, inst)}"
    if trade.is_open():
        stop = f"stop {price_str(trade.stop, inst)}" if trade.stop is not None else "NO STOP RECORDED"
        body = f"OPEN, {stop}"
    else:
        multiple = trade.r_multiple
        body = (f"{trade.outcome.upper()} {r_str(multiple) if multiple is not None else 'R not measurable'}, "
                f"{usd_str(trade.realized_cents())}")
    parts = [f"{head}: {body}", "approved" if trade.approved else "UNAPPROVED"]
    if trade.violations:
        parts.append("VIOLATIONS: " + ", ".join(trade.violations))
    if trade.fill_notes:
        parts.append("fill notes: " + ", ".join(trade.fill_notes))
    if trade.review is not None:
        parts.append(f"reviewed: grade {trade.review['grade']}, adherence {'Y' if trade.adherent else 'N'}, "
                     f"\"{trade.review.get('note', '')}\"")
    return " | ".join(parts)


def _day_records(ctx: Context) -> Dict[str, List[Dict]]:
    """For each date, the records a broker check of that date covers: entries,
    exits and stop moves dated that day, of whatever trade (one opened earlier
    and closed that day too), voids of those, and the void of an entry whose
    trade has a record on that day. Built once per journal read."""
    key = ("day_records", ctx.mode)
    if key not in ctx.state._memo:
        records = ctx.state.records
        by_id = {record["id"]: record for record in records}
        dated: Dict[str, List[Dict]] = {}
        trade_dates: Dict[str, set] = {}
        for record in records:
            if record["mode"] == ctx.mode and record["type"] in TRADE_PARTS:
                dated.setdefault(record["session_date"], []).append(record)
                trade_dates.setdefault(record["trade_id"], set()).add(record["session_date"])
        for record in records:
            if record["type"] != "void" or record["mode"] != ctx.mode:
                continue
            target = by_id.get(record["target"])
            if target is None or target["type"] not in TRADE_PARTS or target["mode"] != ctx.mode:
                continue
            # A void changes the day of what it voids; a voided entry takes the
            # whole trade with it, so every day the trade touched changes.
            days = {target["session_date"]}
            if target["type"] == "entry":
                days |= trade_dates.get(target["trade_id"], set())
            for when in days:
                dated.setdefault(when, []).append(record)
        ctx.state._memo[key] = dated
    return ctx.state._memo[key]


def reconcile_status(ctx: Context, key: str) -> Tuple[Optional[Dict], List[str]]:
    """The reconciliation that stands for a date, and what was logged for that
    date after it. The last one recorded decides. It goes stale when the
    journal holds a record the broker check covers (see _day_records) that the
    reconciliation did not: one written after it, in its own second, or taken
    in by an import whatever time it carries."""
    done = [record for record in ctx.state.reconciles if record["mode"] == ctx.mode and record["date"] == key]
    if not done:
        return None, []
    last = done[-1]
    covered = last.get("covered")
    if covered is None:  # written before reconciliations listed what they covered
        later = {record["id"] for record in _day_records(ctx).get(key, []) if record["wall"] > last["wall"]}
    else:
        later = {record["id"] for record in _day_records(ctx).get(key, [])} - set(covered)
    return last, sorted(later)


def cmd_debrief(ctx: Context, args) -> str:
    """The post-session reviewer: what was checked, what was traded, what was
    broken, and what is still owed."""
    session, now = ctx.session, ctx.clock.at
    if args.date:
        try:
            day = datetime.strptime(args.date, "%Y-%m-%d").date()
        except ValueError:
            raise UsageError("write the date as YYYY-MM-DD") from None
        if day > session.session_date:
            raise UsageError("that session has not happened yet")
    else:
        day = session.session_date if session.status in (OPEN, CLOSED) else previous_session_day(session.session_date)
        # A trade taken on a day without a session (a holiday, a weekend) is
        # reviewed like any other: the latest such day since then comes first.
        traded = [date.fromisoformat(trade.session_date) for trade in ctx.state.trades_in(ctx.mode)
                  if trade.opened_at <= now]
        later = [when for when in traded if day < when <= session.session_date]
        if later:
            day = max(later)
    key = day.isoformat()
    closure = closure_name(day)
    open_at, close_at = window_bounds(day)
    # A day holding any fill or stop move, of a trade opened then or earlier,
    # is one the broker check covers, with a session or without.
    active = bool(_day_records(ctx).get(key))
    over = (closure is None or active) and now >= close_at

    checks = [record for record in ctx.state.checks.values()
              if record["mode"] == ctx.mode and record["session_date"] == key]
    valid = sum(1 for record in checks if record["verdict"] == TRADE)
    trades = [trade for trade in ctx.state.trades_in(ctx.mode) if trade.session_date == key]

    if args.reconciled is not None:
        if ctx.mode != "live":
            raise UsageError("reconciliation is recorded on the real clock only")
        if closure is not None and not active:
            raise UsageError("there was no session that day, and no fill or stop move is logged for it")
        if not over:
            raise UsageError("reconcile after the window has closed")
        ctx.write("reconcile", {"date": key, "matches": parse_bool(args.reconciled),
                                "trades": len(trades), "note": args.note or "",
                                "covered": sorted({record["id"] for record in _day_records(ctx).get(key, [])})})

    lines = [f"DEBRIEF {day:%a %Y-%m-%d}" + ("  [REPLAY]" if ctx.mode == "replay" else "")]
    if closure is not None:
        lines.append("No session: " + ("weekend." if closure == "weekend" else f"NYSE closed, {closure}."))
    elif now < open_at:
        lines.append("The window has not opened yet.")
    elif not over:
        lines.append("The window is still open: this is the day so far.")
    lines.append(f"Checks: {len(checks)} ({valid} valid, {len(checks) - valid} NO TRADE)")

    gone = [voided for voided in ctx.state.voided_trades if voided.mode == ctx.mode and voided.session_date == key]
    # Trades opened earlier and closed on this day: their result counts
    # against this day's loss limit.
    carried_in = []
    for trade in ctx.state.trades_in(ctx.mode):
        if trade.session_date >= key:
            continue
        fills = [fill for fill in trade.exits if fill.at.astimezone(ET).date() == day and fill.at <= now]
        if fills:
            carried_in.append((trade, sum(trade.fill_cents(fill) for fill in fills)))
    missing, missing_from = missing_trades(ctx.state, ctx.mode, key, now)
    # A trade opened earlier and still open when the window opened: the day
    # was spent holding it, which is not walking away. On a day with no
    # session, or before the open, it is one that was open as the day began.
    if closure is None and now >= open_at:
        held_at, held_when = open_at, f"still open at {et_clock(open_at)}"
    else:
        held_at, held_when = datetime.combine(day, datetime.min.time(), tzinfo=ET), "open as this day began"
    holding = [trade for trade in ctx.state.trades_in(ctx.mode)
               if trade.session_date < key and trade.is_open(held_at)]
    # A restore made inside that day's window and not confirmed with the
    # broker: the journal may lack fills made before it, so a count of 0 is
    # not one the trader has checked, unless the day was reconciled as
    # matching since.
    pending = unconfirmed_restore(ctx.state, key, ctx.clock.wall) if ctx.mode == "live" else None
    if pending is not None:
        last, later = reconcile_status(ctx, key)
        if last is not None and last["matches"] and parse_iso(last["at"]) > pending and not later:
            unchecked = False
        else:
            unchecked = True
    else:
        unchecked = False
    if not trades:
        if (over and closure is None and not gone and not carried_in and not holding and not missing
                and not unchecked):
            lines.append("Trades: 0. Walking away with 0 trades is a successful session.")
        else:
            lines.append("Trades: 0 opened on this day." if carried_in or gone or holding else "Trades: 0.")
    else:
        realized = sum(trade.realized_cents() for trade in trades)
        measured = [trade.r_multiple for trade in trades if trade.r_multiple is not None]
        total = f" | {r_str(sum(measured, Fraction(0)))}" if measured else ""
        lines.append(f"Trades: {len(trades)} | realized {usd_str(realized)}{total}")
        lines.extend("  " + result_line(trade) for trade in trades)
    for trade in holding:
        lines.append(f"Held into this day: {trade.trade_id}, opened {trade.session_date}, {held_when}. A day spent "
                     "managing a carried trade is not a day walked away from.")
    if missing:
        lines.append(f"MISSING TRADES: the journal set aside that day ({missing_from}) showed {missing} trade(s), "
                     f"opened before it was moved, that this one does not account for. Log each as it happened "
                     f"({MISSING_ROUTE.format(day=chr(34) + key + ' HH:MM' + chr(34))}). A cloud container's disk "
                     "does not keep the file: the broker's fills are the record.")
    for voided in gone:
        broke = ", ".join(voided.violations) if voided.violations else "an admitted N"
        lines.append(f"  {voided.trade_id}: entry voided ({voided.void_id}: {voided.reason}); it had broken {broke}. "
                     "A void does not clear a broken rule: it counts as a trade that did not follow the plan.")
    if trades or gone:
        broken = sorted({flag for trade in trades for flag in trade.violations}
                        | {flag for voided in gone for flag in voided.violations})
        lines.append("Rule violations: " + (", ".join(broken) if broken else "none recorded"))
    # What the loss limit counted on this day: every exit filled on it, of
    # whatever trade. It differs from the line above when a trade of this day
    # closed later, or one of an earlier day closed on it.
    booked = sum(trade.fill_cents(fill) for trade in ctx.state.trades_in(ctx.mode) for fill in trade.exits
                 if fill.at.astimezone(ET).date() == day and fill.at <= now)
    if (trades or carried_in) and booked != sum(trade.realized_cents(now) for trade in trades):
        lines.append(f"Realized on this day, by exit date: {usd_str(booked)}. The daily loss limit counts this figure.")
    for trade, amount in carried_in:
        lines.append(f"Carried in: {trade.trade_id}, opened {trade.session_date}, closed on this day: "
                     f"{usd_str(amount)}. It counts against this day's loss limit.")
    if carried_in and not trades:
        cap = settings_at(ctx.state, ctx.mode, min(now, close_at), ctx.clock.wall).max_risk_cents
        limit = DAILY_LOSS_MULTIPLE * cap if cap else None
        if limit and booked <= -limit:
            lines.append(f"The day hit its loss limit ({usd_str(booked)} against -{usd_str(limit)}) on a trade "
                         "carried in: done for the day, whatever the count of new trades.")

    still_open = [trade for trade in trades if trade.is_open()]
    if still_open and over:
        lines.append("STILL OPEN after the close: " + ", ".join(trade.trade_id for trade in still_open)
                     + ". Manage to the stop or target; no new entries.")
    owed = [trade for trade in trades if not trade.is_open() and trade.review is None]
    for trade in owed:
        lines.append(f"Review owed: review --trade {trade.trade_id} --grade A|B|C --adherence Y|N "
                     "--note \"one behavioural improvement\"")

    voids = []
    by_id = {record["id"]: record for record in ctx.state.records}
    touched: Dict[str, set] = {}  # a trade's id -> every date one of its records falls on
    for record in ctx.state.records:
        if record["type"] in TRADE_PARTS:
            touched.setdefault(record["trade_id"], set()).add(record["session_date"])
    for record in ctx.state.records:
        if record["type"] != "void" or record["mode"] != ctx.mode:
            continue
        target = by_id.get(record["target"])
        if target is None:
            continue
        days = touched.get(target["trade_id"], set()) if target["type"] in TRADE_PARTS else set()
        if target["session_date"] == key or key in days:
            voids.append(f"{target['id']} ({target['type']}): {record['reason']}")
    if voids:
        lines.append("Voided records for this day: " + "; ".join(voids))
    if ctx.mode == "live":
        start = datetime.combine(day, datetime.min.time(), tzinfo=ET)
        lines.extend(import_lines(ctx, start, min(start + timedelta(days=1) - timedelta(seconds=1), ctx.clock.wall)))

    # The restore comes before the broker check: it decides how a fill made
    # after it is logged.
    if pending is not None and session_at(ctx.clock.wall).session_date == day:
        # The engine's order: what came before the restore, then the
        # trader's word, then what came after it.
        locked = ctx.session.session_date == day and ctx.day().locked_for_session
        after = "on its check, or with --unapproved once made after the day locked" if locked else "on its check"
        lines.append(f"RESTORED AT {et_clock(pending)}, INSIDE THE WINDOW, NOT YET CONFIRMED WITH THE BROKER: log "
                     f"each fill, stop move and exit made before {et_clock(pending)} that is not here, with "
                     "--backfill --at its time (a fill on its check when this journal holds it, enter --check ID "
                     "--fill PRICE, otherwise enter --unapproved), then journal confirm, before midnight New York "
                     f"time, then each fill made after {et_clock(pending)} {after}. After midnight, a fill made after "
                     "the restore, on a check made before it, can only be logged as unapproved.")
    elif pending is not None:
        lines.append(f"RESTORED AT {et_clock(pending)}, INSIDE THE WINDOW, and never confirmed with the broker: a "
                     f"fill made after {et_clock(pending)}, on a check made before it, is logged with --unapproved.")
    last, later = reconcile_status(ctx, key)
    if last is not None:
        lines.append("Reconciled with the broker: "
                     + ("matches" if last["matches"] else "MISMATCH REPORTED")
                     + f" (recorded {clock_str(parse_iso(last['at']))})")
        if later:
            lines.append(f"The journal for this day has changed since ({', '.join(later)}): compare it with the "
                         f"broker again, then: debrief --date {key} --reconciled yes")
    elif over and ctx.mode == "live":
        carried_text = f" and the {len(carried_in)} carried-in exit(s)" if carried_in else ""
        when = chr(34) + key + " HH:MM" + chr(34)
        if pending is None:
            route = f"on its check when this journal holds it, enter --check ID --fill PRICE --backfill --at {when}"
        else:
            route = (f"one made before the restore at {et_clock(pending)} on its check when this journal holds it, "
                     f"enter --check ID --fill PRICE --backfill --at {when}; one made after it as the line above says")
        lines.append(f"Reconcile: compare the {len(trades)} trade(s){carried_text} above with the broker's fills "
                     f"for the day. A fill that is not here is logged as it happened ({route}; otherwise enter "
                     f"--unapproved --backfill --at {when} ...). Then: debrief --date {key} --reconciled yes")
    return "\n".join(lines)


def cmd_stats(ctx: Context, args) -> str:
    lines: List[str] = []
    live = ctx.state.trades_in("live")
    gone = {mode: [voided for voided in ctx.state.voided_trades if voided.mode == mode] for mode in ("live", "replay")}
    lines.append(render_stats(compute_stats(live, "REAL CLOCK (all phases)", gone["live"])))
    phases = [phase for phase in PHASES
              if any(trade.phase == phase for trade in live) or any(v.phase == phase for v in gone["live"])]
    per_phase = {phase: compute_stats([t for t in live if t.phase == phase], f"Phase {phase}",
                                      [v for v in gone["live"] if v.phase == phase]) for phase in phases}
    if len(phases) > 1:
        for phase in phases:
            lines.append(render_stats(per_phase[phase]))
    current = ctx.settings.phase
    current_stats = per_phase.get(current) or compute_stats([], f"Phase {current}")
    replay = ctx.state.trades_in("replay")
    replay_stats = compute_stats(replay, "REPLAY PRACTICE (not real trading)", gone["replay"])
    lines.extend(milestone_report(current, current_stats, replay_stats))
    if replay:
        lines.append(render_stats(replay_stats))
    voided: Dict[str, int] = {}
    for record in ctx.state.records:
        if record["id"] in ctx.state.voided:
            voided[record["type"]] = voided.get(record["type"], 0) + 1
    if voided:
        lines.append("Voided records: " + ", ".join(f"{count} {rtype}" for rtype, count in sorted(voided.items()))
                     + " (each with its reason: journal tail)")
    checks = [record for record in ctx.state.checks.values() if record["mode"] == "live"]
    if checks:
        passed = sum(1 for record in checks if record["verdict"] == TRADE)
        lines.append(f"Checks run on the real clock: {len(checks)} ({passed} valid, {len(checks) - passed} NO TRADE)")
    # Every day the broker check covers: an entry, an exit or a stop move.
    traded = {trade.session_date for trade in live}
    traded |= {fill.at.astimezone(ET).date().isoformat() for trade in live for fill in trade.exits}
    traded |= {moved.astimezone(ET).date().isoformat() for trade in live for moved, _ in trade.stop_moves}
    if traded:
        live_ctx = ctx if ctx.mode == "live" else None
        matched = set()
        for key in traded:
            if live_ctx is None:
                break
            last, later = reconcile_status(live_ctx, key)
            if last is not None and last["matches"] and not later:
                matched.add(key)
        lines.append(f"Days with fills or stop moves reconciled against the broker: {len(matched)} of {len(traded)}")
    return "\n".join(lines)


def cmd_void(ctx: Context, args) -> str:
    target = ctx.state.record(args.record_id)
    if target is None:
        raise UsageError(f"no record {args.record_id!r}")
    if target["id"] in ctx.state.voided:
        raise UsageError(f"{args.record_id} is already void")
    if target["type"] == "import":
        raise UsageError("an import record cannot be voided: it is the journal's own account of what was brought in")
    if target["type"] not in VOIDABLE:
        raise UsageError(f"a record of type {target['type']} cannot be voided; "
                         "zones and settings are changed with their own commands")
    reason = (args.reason or "").strip()
    if not reason:
        raise UsageError("a void needs a reason")
    if target["type"] == "check" and any(t.check_id == target["id"] for t in ctx.state.trades.values()):
        raise UsageError("that check has an entry; void the entry first")
    close = void_close(ctx.state.records, ctx.state.trades, target, ctx.clock.wall)
    if close is not None and ctx.clock.wall < close:
        raise UsageError(f"wait until that session has closed ({clock_str(close)}): {target['id']} belongs to a "
                         "trade that counts in it, and the day's count cannot shrink while the window is open")
    payload = {"target": target["id"], "target_type": target["type"], "reason": reason}
    broken: List[str] = []
    if target["type"] in TRADE_PARTS:
        trade = ctx.state.trades.get(target["trade_id"])
        broken = list(trade.violations) if trade is not None else []
        payload["violations"] = broken
        cleared = cleared_by_void(ctx, target, trade)
        if cleared:
            payload["cleared"] = cleared
    # A void is written on the real clock: the checks a stop move bears on
    # are judged on the move's own clock, in its own session.
    view = judged_in(ctx, target) if target["type"] == "stop_move" else None
    before = approval_runs(view) if view is not None else {}
    ctx.write("void", payload, mode=target["mode"], at=ctx.clock.wall)
    line = f"{target['id']} ({target['type']}) is void: {reason}"
    if broken:
        line += (f"\nThe rules this trade broke stay on the record: {', '.join(broken)}. "
                 "A void corrects what happened, never what was broken.")
    if target["type"] != "stop_move":
        return line
    # A void undoes a stop move from its own time: the trade's stop is as if
    # it had never moved. The checks of the session that changes are named,
    # as a stop command names them: those a fill made now is refused on, and
    # those whose approval it changed that a fill made now is logged on.
    if view is not ctx:
        view.reload(ctx.state.records)
    lines = [line] + stale_approvals(view)
    lines.extend(approved_again_by_void(view, before, target["id"], lines))
    return "\n".join(lines)


def judged_in(ctx: Context, target: Dict) -> Context:
    """The context the checks a stop move bears on are judged in: the move's
    own clock and session. On the live clock the move's own time names its
    session, and a fill made now stays at the real time; on the replay clock
    a fill is dated in the move's session by its last second."""
    if target["mode"] == ctx.mode and target["session_date"] == ctx.session.session_date.isoformat():
        return ctx
    if target["mode"] == "live":
        at = parse_iso(target["at"])
    else:
        day = date.fromisoformat(target["session_date"])
        at = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=ET) - timedelta(seconds=1)
    return Context(ctx.journal, Clock(at=at, wall=ctx.clock.wall, mode=target["mode"]), ctx.state.records)


def approval_runs(ctx: Context) -> Dict[str, List[Tuple[datetime, str, str]]]:
    """What a fill on each check of the session a fill made now is in gets,
    for the checks approving a trade not yet entered (check_runs): from the
    check until now, or until the first trade that opened or closed after
    it. None once an entry order made now cannot be approved (entry_open):
    no line invites one."""
    now = fill_now(ctx)
    today = session_at(now).session_date.isoformat()
    if entry_open(ctx, today) is None:
        return {}
    used = {trade.check_id for trade in ctx.state.trades.values() if trade.check_id}
    found = {}
    for check in ctx.state.checks.values():
        if (check["mode"] != ctx.mode or check["session_date"] != today or check["verdict"] != TRADE
                or check["id"] in used):
            continue
        changes = trade_changes(ctx, parse_iso(check["at"]), now)
        found[check["id"]] = check_runs(ctx, check, changes[0] if changes else now + timedelta(seconds=1))
    return found


def approved_again_by_void(ctx: Context, before: Dict[str, List[Tuple[datetime, str, str]]], voided: str,
                           said: List[str]) -> List[str]:
    """The checks whose approval a void of a stop move changed, which a fill
    is logged on again: each is named with from when it approves and the
    stretches in which a fill on it is still refused (approval_line). Those
    a fill made now is refused on are named by stale_approvals. A check a
    trade opened or closed after approves only a fill made before then: the
    line ends there, and a fill made from then on is refused."""
    after = approval_runs(ctx)
    now = fill_now(ctx)
    new = new_check_route(ctx, session_at(now).session_date.isoformat())
    lines = []
    for check_id in sorted(after):
        runs, old = after[check_id], before.get(check_id)
        if (old is None or old == runs or runs[-1][1] == "refused"
                or not any(status == "refused" for _, status, _ in old + runs)
                or any(f"Check {check_id} " in line for line in said)):
            continue
        check = ctx.state.checks[check_id]
        checked_at = parse_iso(check["at"])
        changes = trade_changes(ctx, checked_at, now)
        until = (changes[0], changed_since(ctx, checked_at, changes[0]), new) if changes else None
        lines.append(approval_line(check, runs, again=any(status == "refused" for _, status, _ in old),
                                   voided=voided, until=until))
    return lines


def cleared_by_void(ctx: Context, target: Dict, trade: Optional[Trade]) -> Dict[str, List[str]]:
    """The rule breaks of the other trades a void could change: those opened
    on a day the voided record's trade touched or in the same week, or while
    it was open. They stay with those trades once the void is written."""
    days = {record["session_date"] for record in ctx.state.records
            if record["type"] in TRADE_PARTS and record.get("trade_id") == target["trade_id"]}
    days.add(target["session_date"])
    weeks = {date.fromisoformat(day).isocalendar()[:2] for day in days}
    cleared = {}
    for other in ctx.state.trades_in(target["mode"]):
        if other.trade_id == target["trade_id"] or not other.violations:
            continue
        overlaps = trade is not None and trade.opened_at <= other.opened_at and trade.is_open(other.opened_at)
        if (other.session_date in days or overlaps
                or date.fromisoformat(other.session_date).isocalendar()[:2] in weeks):
            cleared[other.trade_id] = sorted(other.violations)
    return cleared


def void_close(records: List[Dict], trades: Dict[str, Trade], target: Dict, moment: datetime,
               open_then: Optional[bool] = None) -> Optional[datetime]:
    """The close a void of a live entry or exit waits for: that of the last
    session its trade touched (its entry, every exit and stop move, and the
    session of `moment` itself while the trade is still open then). A trade
    entered yesterday and stopped out this morning counts against this
    morning, so its entry cannot be voided until this morning's window closes."""
    if target["mode"] != "live" or target["type"] not in ("entry", "exit"):
        return None
    trade_id = target["trade_id"]
    days = {target["session_date"]}
    days.update(record["session_date"] for record in records
                if record["type"] in TRADE_PARTS and record.get("trade_id") == trade_id and record["mode"] == "live")
    trade = trades.get(trade_id)
    still_open = open_then if open_then is not None else (trade is not None and trade.is_open(moment))
    if still_open:
        days.add(moment.astimezone(ET).date().isoformat())
    return max(window_bounds(date.fromisoformat(day))[1] for day in days)


def _open_then(view: List[Dict], trade_id: str, moment: datetime, undone: set) -> bool:
    """Whether a trade was open at a moment, from its own records alone: its
    entry, less the exits filled by then, leaving out the records voided."""
    entry = next((record for record in view if record["type"] == "entry" and record["id"] not in undone), None)
    if entry is None or parse_iso(entry["at"]) > moment:
        return False
    closed = sum(record["contracts"] for record in view
                 if record["type"] == "exit" and record["id"] not in undone and parse_iso(record["at"]) <= moment)
    return entry["contracts"] - closed > 0


def import_parts(payload: Dict, lists: Dict[str, List[str]], now: datetime) -> Optional[List[Dict]]:
    """The payloads of one import's records. The ids it lists are spread over
    as many records as it takes for each to fit one cell of the mirror; each
    then says which part it is. None if a part would still not fit."""
    def size(body: Dict) -> int:
        return len(canonical(make_record("import", body, at=now, wall=now, mode="live", record_id="IM-0000000000")))

    room = MAX_RECORD_CHARS - size(dict(payload, part=[999, 999])) - 64
    bodies: List[Dict] = [dict(payload)]
    used = 0
    for key, ids in lists.items():
        for record_id in ids:
            cost = len(record_id) + 3 + (len(key) + 6 if key not in bodies[-1] else 0)
            if used + cost > room and used:
                bodies.append(dict(payload))
                used, cost = 0, len(record_id) + 3 + len(key) + 6
            bodies[-1].setdefault(key, []).append(record_id)
            used += cost
    if len(bodies) > 1:
        for number, body in enumerate(bodies, 1):
            body["part"] = [number, len(bodies)]
    if any(size(body) > MAX_RECORD_CHARS for body in bodies):
        return None
    return bodies


MIRROR_COLUMNS = ("recorded_utc", "session_date", "type", "mode", "summary", "record_json", "journal_digest")
DIGEST_CELL = re.compile(r"digest ([0-9a-f]{12})")


def mirror_row(record: Dict) -> List[str]:
    """One journal record as a row of the mirror. The last cell is filled in
    by the export, on the last row only."""
    return [record["wall"], record["session_date"], record["type"], record["mode"], summarize(record),
            canonical(record), ""]


def _write_private(path: Path, text: str) -> None:
    """Write a file only its owner can read: an export holds trade results."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, 0o600)


MAX_CARRIED_CONFIRMS = 20  # a set-aside keeps the latest confirmations its file showed, no more


# What a journal line that does not read can still show: fields an entry
# alone carries, its times and ids, and the practice clock. A write cut off
# mid-line, or a line with one character lost, keeps most of them: a lost
# character breaks at most one of the entry's own fields or its type. A
# field is read only where one begins, so a check's "worst_fill" or a void's
# "target_type" broken by a character does not show an entry's.
CUT_ENTRY = re.compile(r'(?:^|[{,])\s*(?:"(?:approved|fill|planned)"\s*:|"type"\s*:\s*"entry")')
CUT_FIELD = {name: re.compile(rf'"{name}"\s*:\s*"([^"]*)"') for name in ("at", "session_date", "id", "trade_id",
                                                                        "mode", "wall")}
CUT_HOUR = re.compile(r'"at"\s*:\s*"(\d{4}-\d{2}-\d{2})T(\d{2})')  # a time cut short still names its day


def _trades_opened_on(path: Path, day: str, wall: datetime) -> Tuple[int, List[str], Optional[datetime]]:
    """Trades a journal file shows opened on a day, on the real clock and not
    voided, read line by line: a damaged file still counts what it can show.
    A journal that was itself set aside that day counts what its own record
    of the move showed, plus the trades opened after that move (or in its
    second), so a second set-aside cannot forget the first one's trades. With
    them, the latest times the file shows the trader confirming a day with
    the broker, that day or an earlier one, so a confirmation is not lost
    with the file, and the latest time one of those trades opened at or after
    `wall`, if any: a move then could not tell whether the file held it.

    Only an entry whose time can be read as written counts for that last
    one: dated on its own session day and no later than it was written. A
    line dated past its day, or after its own writing, is damage, not a
    trade from the future: it counts among the trades, and the copy restored
    or the broker's fill gives its time. So does a line whose session date
    or time alone names the day, and one an earlier move counted: written
    before that move, it is in its count whatever time it now carries.

    The read fails closed. Only a line of the practice clock is passed over:
    one whose clock or type no longer reads counts as the real clock's, and
    as an entry when it carries an entry's fields. A line that does not read
    at all counts as an entry of the day when it still shows an entry's own
    field, or its type, and the day's date. And an exit of the day whose
    trade no entry line names counts that trade, unless an entry line that
    may be its own accounts for it: one whose trade id does not read, or is
    a character or two off the exit's, opened before the exit. An exit whose
    own trade id does not read counts nothing: its entry line names the
    trade. A trade known only by its exit opened before the exit: after a
    move, it is in that move's count while the count holds trades this file
    does not show opened before the move."""
    def moment(record: Dict, key: str = "at") -> Optional[datetime]:
        try:
            return parse_iso(str(record.get(key)))
        except (ValueError, TypeError, OverflowError):
            return None

    def trusted(record: Dict) -> Optional[datetime]:
        opened, written = moment(record), moment(record, "wall")
        if opened is None or written is None or opened > written:
            return None
        return opened if opened.astimezone(ET).date().isoformat() == day else None

    def of_day(record: Dict) -> bool:
        # A good record's session date is the New York date of its time. A
        # line on which the two differ is damage: either one naming the day
        # counts it.
        opened = moment(record)
        return day in (record.get("session_date"), opened.astimezone(ET).date().isoformat() if opened else None)

    def kind_of(record: Dict) -> object:
        # A type that no longer reads is told by the fields only one type carries.
        kind = record.get("type")
        if isinstance(kind, str) and kind in RECORD_TYPES:
            return kind
        if "fill" in record or "approved" in record:
            return "entry"
        if "fees" in record and "trade_id" in record:
            return "exit"
        if "day_trades" in record:
            return "set_aside"
        return kind

    def cut_line(line: str) -> Optional[Dict]:
        # What a line that does not read shows of an entry of the day, if anything.
        if not CUT_ENTRY.search(line):
            return None
        shown = {name: match.group(1) for name, pattern in CUT_FIELD.items() for match in [pattern.search(line)]
                 if match}
        if shown.get("mode") == "replay":
            return None
        if of_day(shown):
            return shown
        hour = CUT_HOUR.search(line)
        try:
            opened = datetime.fromisoformat(f"{hour.group(1)}T{hour.group(2)}:00:00+00:00") if hour else None
        except ValueError:
            return None
        return shown if opened is not None and opened.astimezone(ET).date().isoformat() == day else None

    def named(value: object) -> Optional[str]:
        # A trade id that reads, or None.
        return value if isinstance(value, str) and ID.fullmatch(value) else None

    def records_in(handle: Iterable[str]) -> Iterator[Tuple[int, str]]:
        # One record a line, numbered by its first: a line break typed into
        # a record, a hard wrap or a stray carriage return splits it, so a
        # line that does not open a record goes on the one before when that
        # one does not close.
        number, text = 0, None
        for index, line in enumerate(handle, 1):
            if text is not None and not text.rstrip().endswith("}") and not line.lstrip().startswith("{"):
                text = text[:-1] + line if text.endswith("\n") else text + line
                continue
            if text is not None:
                yield number, text
            number, text = index, line
        if text is not None:
            yield number, text

    entries: Dict[str, Tuple[Optional[datetime], Optional[datetime]]] = {}  # an entry's id -> its time, its writing
    clocked: Dict[str, Optional[datetime]] = {}  # an entry's id -> its open time, when it can be trusted
    traded: Set[str] = set()  # the trades the entry lines that read, or show their trade, name
    lines: List[Tuple[Optional[str], Optional[datetime], Optional[str]]] = []  # every entry line's trade, if it
    # reads, its time and its record's id
    exits: Dict[str, Tuple[Optional[datetime], Optional[datetime]]] = {}  # a trade's id -> its first exit's times
    closed: Set[str] = set()  # the trades an exit line names, of any day
    voided, moves, confirmed = set(), [], set()
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for number, line in records_in(handle):
                try:
                    record = json.loads(line)
                except (ValueError, RecursionError):
                    record = None
                if not isinstance(record, dict):
                    shown = cut_line(line)
                    if shown is not None:
                        key = shown.get("id") or f"line {number}"
                        entries[key] = (moment(shown), moment(shown, "wall"))
                        clocked[key] = None
                        trade = named(shown.get("trade_id"))
                        if trade is not None:
                            traded.add(trade)
                        lines.append((trade, moment(shown), shown.get("id")))
                    continue
                if record.get("mode") == "replay":
                    continue
                kind = kind_of(record)
                if kind == "entry":
                    trade = named(record.get("trade_id"))
                    if trade is not None:
                        traded.add(trade)
                    lines.append((trade, moment(record), str(record.get("id"))))
                    if of_day(record):
                        entries[str(record.get("id"))] = (moment(record), moment(record, "wall"))
                        clocked[str(record.get("id"))] = trusted(record)
                elif kind == "exit":
                    trade = named(record.get("trade_id"))
                    if trade is not None:
                        closed.add(trade)
                    if of_day(record) and trade is not None:
                        exits.setdefault(trade, (moment(record), moment(record, "wall")))
                elif kind == "void":
                    voided.add(str(record.get("target")))
                elif kind == "set_aside":
                    count = record.get("day_trades")
                    if (of_day(record) and isinstance(count, int) and not isinstance(count, bool)
                            and 0 <= count <= 1000):
                        moves.append((moment(record), count))
                    carried = record.get("confirmed")
                    if isinstance(carried, list):
                        confirmed.update(str(when) for when in carried)
                elif kind == "confirm":
                    confirmed.add(str(record.get("at")))
    except OSError:
        return 0, [], None
    standing = [times for record_id, times in entries.items() if record_id not in voided]
    # An exit whose trade no entry line names counts a trade all the same:
    # its entry line is past reading. An entry line that may be its own, one
    # whose trade does not read or is a character or two off the exit's,
    # opened before it, accounts for it instead, each for one exit. A line
    # whose trade an exit names, or whose entry is void, is another trade's.
    spare = [(trade, opened) for trade, opened, record_id in lines
             if (trade is None or trade not in closed) and (record_id is None or record_id not in voided)]
    lone: List[Tuple[Optional[datetime], Optional[datetime]]] = []  # the exits' times of trades known only so
    for trade_id, (left, written) in sorted(exits.items(), key=lambda item: item[0]):
        if trade_id in traded:
            continue
        before = [index for index, (_, opened) in enumerate(spare)
                  if opened is None or left is None or opened <= left]
        own = next((index for index in before if spare[index][0] is not None and near(spare[index][0], trade_id)),
                   next((index for index in before if spare[index][0] is None), None))
        if own is None:
            lone.append((left, written))
        else:
            spare.pop(own)
    best = len(standing) + len(lone)
    for when, count in moves:
        if when is None:
            best = max(best, count)
            continue
        # An entry opened after an earlier move is not in that move's count,
        # unless its line was written before the move: then the file moved
        # held it, and its time is damage. A line whose writing cannot be read
        # counts.
        after = sum(1 for opened, written in standing if opened is not None
                    and opened >= when and (written is None or written >= when))
        # A trade known only by its exit opened before the exit: one that left
        # after the move may be among the trades the move counted that this
        # file shows no entry of before it.
        late = sum(1 for left, written in lone if left is not None and left >= when
                   and (written is None or written >= when))
        shown = len(standing) - after + len(lone) - late
        best = max(best, count + after + max(0, late - max(0, count - shown)))
    # Only times that read, inside the clock's years and no later than the
    # move, and few enough for one record.
    times = sorted({parse_iso(text) for text in confirmed if usable_moment(text, wall)})
    late = max((opened for record_id, opened in clocked.items()
                if record_id not in voided and opened is not None and opened >= wall), default=None)
    return best, [iso(when) for when in times[-MAX_CARRIED_CONFIRMS:]], late


def near(one: str, two: str, most: int = 2) -> bool:
    """Whether two ids differ by at most `most` characters lost, added or
    changed: damage, not another id."""
    if abs(len(one) - len(two)) > most:
        return False
    row = list(range(len(two) + 1))
    for index, letter in enumerate(one, 1):
        diagonal, row[0] = row[0], index
        for column, other in enumerate(two, 1):
            diagonal, row[column] = row[column], min(row[column] + 1, row[column - 1] + 1,
                                                     diagonal + (letter != other))
    return row[-1] <= most


def set_aside(journal: Journal, wall: datetime, readable: bool = False) -> Tuple[str, List[Dict]]:
    """Move the journal out of the way, under a new name in the same folder, so
    a backup can be restored. Nothing is deleted. A journal that reads is moved
    only when asked (a restore whose zone ids clash with what this journal
    holds). The fresh journal starts with a record of the move: the day then
    knows its count was rebuilt."""
    if not journal.path.exists():
        raise UsageError("there is no journal file to set aside")
    try:
        journal.read()
    except Exception:  # noqa: BLE001 - whatever stops the journal reading, it is moved as damaged
        reads = False
    else:
        reads = True
        if not readable:
            raise UsageError("the journal reads; there is nothing to set aside. To move a journal that reads "
                             "(before a restore it clashes with), add --readable")
    today = wall.astimezone(ET).date().isoformat()
    day_trades, confirmed, late = _trades_opened_on(journal.path, today, wall)
    if late is not None:
        # A trade opened before the move is one the file held; one opened in
        # its second, or after it, is not. The count cannot hold a trade that
        # no entry, even this one restored, could account for.
        wait = ("wait a second and try again" if late <= wall
                else f"try again after {late.astimezone(ET):%H:%M:%S} ET")
        raise UsageError(f"the journal holds an entry opened at {late.astimezone(ET):%H:%M:%S} ET, not before this "
                         f"second: moved now, its record could not say whether the file held that trade. Nothing was "
                         f"moved; {wait}")
    stamp = wall.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = journal.path.with_name(f"journal.{'set-aside' if reads else 'damaged'}-{stamp}.jsonl")
    if target.exists():
        raise UsageError(f"{target.name} already exists; wait a second and try again")
    try:
        os.rename(journal.path, target)
    except OSError as error:
        raise UsageError(f"cannot move the journal: {error}") from None
    payload = {"file": target.name, "readable": reads, "day_trades": day_trades}
    if confirmed:
        payload["confirmed"] = confirmed
    record = make_record("set_aside", payload, at=wall, wall=wall, mode="live",
                         record_id=new_id(ID_PREFIX["set_aside"]))
    journal.append(record)
    what = "journal" if reads else "damaged journal"
    text = (f"The {what} is kept as {target}. The journal now holds only {record['id']}, the record of this move.\n"
            "Restore it before anything else: journal import FILE (the mirror rows or a backup).")
    session = session_at(wall)
    if session.open_at is not None and session.open_at <= wall < session.close_at:
        # Trades the file showed that reach the day's limit locked the day
        # before the move: no fill made after it goes on a check.
        text += "\n" + restore_line(wall, day_trades >= MAX_TRADES_PER_DAY)
    return text, [record]


# How a trade the journal lost is logged again: on its own check when this
# journal holds it (the fill came before the restore, so the check can approve
# it), otherwise as unapproved.
MISSING_ROUTE = ("on its check when this journal holds it, enter --check ID --fill PRICE --backfill --at {day}; "
                 "otherwise enter --unapproved --backfill --at {day} ...; then its stop moves and exit")


def confirm_day(ctx: Context, args) -> str:
    """The trader's word, after a restore inside the window, that the
    broker's fills for today match the journal as it stands. The co-pilot
    writes it only after the trader has looked at the broker."""
    if ctx.mode != "live" or ctx.clock.backfilled:
        raise UsageError("journal confirm is said now, on the real clock")
    day = ctx.day()
    made = day.unconfirmed_restore
    if made is None:
        raise UsageError("there is no restore made inside today's window waiting to be confirmed")
    last = pending_restores(ctx.state, day.session_date, ctx.clock.at)[-1]
    if ctx.clock.at <= last:
        # The hold lifts only for a confirmation dated after every restore it
        # covers: one in a restore's own second would leave that one held.
        raise UsageError(f"the restore was made at {et_clock(last)}, this same second; confirm again a second later")
    gap = set_aside_gap(ctx.state, ctx.mode, day.session_date, ctx.clock.at)
    if gap is not None:
        shown, held, move = gap
        path = ctx.journal.path.with_name(move["file"])
        route = f"Log each missing trade as it happened ({MISSING_ROUTE.format(day='its time')})"
        doubled, either = (doubles_in_file(ctx, path) if move.get("readable") and path.is_file()
                           else ("", False))
        if doubled:
            # That file may log a trade this journal holds again: importing
            # it would count the trade twice, so the import refuses it.
            route += (f". Importing that file {'may' if either else 'would'} log a trade twice: "
                      f"{doubled.replace(' in these rows ', ' in it ')} Keep one copy: log the missing trades as "
                      "above, or keep that file instead: journal set-aside --readable, import that file alone, then "
                      "log again what this journal holds that it lacks (a fill on a check it lacks goes in with "
                      "--unapproved)")
        elif move.get("readable") and path.is_file():
            route += (", or import that file with journal import (rows no digest vouches for lock the day before "
                      "11:30)")
        elif not move.get("readable"):
            route += ". That file did not read when it was set aside: the broker's fills are the record"
        else:
            route += ". That file is not on this disk: the broker's fills are the record"
        raise UsageError(f"the journal set aside today ({path}) showed {shown} trade(s) opened by "
                         f"{et_clock(parse_iso(move['at']))}, when it was moved; this journal accounts for {held} of "
                         f"them. {route}. Then: journal confirm")
    written = ctx.write("confirm", {"note": args.note or ""})
    after = ("on its check now; one made after the day locked goes in with --unapproved" if ctx.day().locked
             else "on its check now, before any new check")
    lines = [f"Confirmed at {et_clock(ctx.clock.at)} ({written['id']}): the trader's word that this journal holds "
             f"every fill the broker shows for {day.session_date} up to the restore at {et_clock(made)}. Log each "
             f"fill made after the restore {after}."]
    trades = ctx.day().trades
    if trades:
        lines.append("Today, as the journal holds it:")
        lines.extend("  " + trade_line(trade) for trade in trades)
    else:
        lines.append("Today, as the journal holds it: no trades.")
    lines.append(day_line(ctx.day(), ctx.settings))
    return "\n".join(lines)


def cmd_journal(ctx: Context, args) -> str:
    records = ctx.state.records
    if args.action == "path":
        return str(ctx.journal.path)
    if args.action == "confirm":
        return confirm_day(ctx, args)
    if args.action == "verify":
        return f"Journal readable at {ctx.journal.path}\n{fingerprint(records)}"
    if args.action == "tail":
        chosen = records[-args.count:] if args.count > 0 else []
        if not chosen:
            return "The journal is empty."
        return "\n".join(f"{r['id']} {r['at']} [{r['mode']}] {summarize(r)}" for r in chosen)
    if args.action == "export":
        chosen = records
        if args.after:
            ids = [record["id"] for record in records]
            if args.after not in ids:
                raise UsageError(f"no record {args.after!r} to export after")
            index = ids.index(args.after)
            # After it in the file, or written after it: a restore appends the
            # mirror's rows below records written before the restore. An import
            # after it also names the records this journal held that its rows
            # lacked: the mirror restored from those rows lacks them too.
            missing = {target for record in records[index + 1:] if record["type"] == "import"
                       for target in record.get("kept", [])}
            chosen = [record for position, record in enumerate(records)
                      if position > index or record["wall"] > records[index]["wall"] or record["id"] in missing]
        rows = [mirror_row(record) for record in chosen]
        if rows:  # the digest of the whole journal travels with the last row
            rows[-1][-1] = f"digest {digest(records)}"
        text = "\n".join(json.dumps(row) for row in rows)
        if args.out:
            try:
                _write_private(Path(args.out).expanduser(), text + ("\n" if text else ""))
            except OSError as error:
                raise UsageError(f"cannot write {args.out}: {error}") from None
            return f"{len(rows)} row(s) written to {args.out}. Columns: {', '.join(MIRROR_COLUMNS)}"
        return text if rows else "Nothing to export."
    if args.action == "import":
        if not args.file:
            raise UsageError("journal import needs a file")
        try:
            raw = Path(args.file).expanduser().read_text(encoding="utf-8").strip()
        except OSError as error:
            raise UsageError(f"cannot read {args.file}: {error}") from None
        except UnicodeDecodeError:
            raise UsageError(f"{args.file} holds bytes that are not text") from None
        except ValueError as error:  # a path the system cannot open, such as one with a null byte
            raise UsageError(f"cannot read {args.file!r}: {error}") from None
        incoming = _parse_import(raw)
        return import_records(ctx, incoming, args.file, unchecked=args.unchecked)
    raise UsageError("unknown journal action")


def entry_text(record: Dict) -> str:
    """An entry record as the trader would know it from the broker."""
    on = f"on check {record['check_id']}" if record.get("check_id") else "unapproved"
    return (f"{record['trade_id']} ({record['direction']} {record['contracts']} {record['instrument']} from "
            f"{record['fill']} at {parse_iso(record['at']).astimezone(ET):%H:%M:%S} ET, {on})")


def copy_route(vouched: bool, either: bool, keep_rows: Optional[Dict] = None) -> str:
    """What to do when rows may log a trade this journal holds: keep one
    copy, or, when the pair may be two trades, log the other by hand. With
    `keep_rows`, the entry this journal holds of the pair, the rows' entry is
    on a check this journal lacks: logged by hand it would lose its check, so
    two trades keep the rows and log that entry again."""
    lock = "" if vouched else "; rows no digest vouches for lock the day before 11:30"
    again = ("then log again what this journal holds that they lack{} (a fill on a check they lack goes in with "
             "--unapproved)")
    keep = ("keep one copy. To keep this journal, leave these rows out. To keep these rows instead: journal set-aside "
            f"--readable, import them alone, {again.format('')}{lock}.")
    if not either:
        return f"K{keep[1:]}"
    if keep_rows is not None:
        two = ("keep these rows, since this journal lacks the check theirs went in on: journal set-aside "
               f"--readable, import them alone, {again.format(', ' + keep_rows['trade_id'] + ' included')}{lock}.")
    else:
        two = f"log the one these rows hold as it happened instead ({MISSING_ROUTE.format(day='its time')})."
    return f"Ask the broker. One trade: {keep} Two trades: {two}"


def doubles_in_file(ctx: Context, path: Path) -> Tuple[str, bool]:
    """Why importing the file at `path` may log a trade this journal already
    holds, and whether the pair may be two trades (doubled_entry); an empty
    string also when the file cannot be read: the import then says what is
    wrong with it."""
    try:
        incoming = _parse_import(path.read_text(encoding="utf-8").strip())
    except (OSError, UnicodeDecodeError, ValueError, UsageError):
        return "", False
    held = {record["id"]: record for record in ctx.state.records}
    fresh, seen = [], set(held)
    for record in incoming.records:
        if isinstance(record, dict) and record.get("id") not in seen:
            seen.add(record.get("id"))
            fresh.append(record)
    try:
        for index, record in enumerate(incoming.records, 1):
            validate(record, f"imported record {index}")
    except RecordError:
        return "", False
    known = dict(held)
    known.update({record["id"]: record for record in incoming.records})
    voided = {record["target"] for record in known.values() if record["type"] == "void"}
    return doubled_entry(held, fresh, known, voided, incoming.records)[:2]


def doubled_entry(held: Dict[str, Dict], fresh: List[Dict], known: Dict[str, Dict], voided: Set[str],
                  rows: List[Dict]) -> Tuple[str, bool, Optional[Dict], Optional[Dict]]:
    """Why an entry the rows bring may log a trade this journal already
    holds, or an empty string; whether the two may be two trades; and the
    pair: the rows' entry, then the one this journal holds.

    A chain is one trade: an entry must not stand in one with an entry held
    (on the same check, or through --relogs). And a trade put back by hand
    after a restore carries the time it happened, while the same trade in a
    newer copy carries the time it was logged: an entry that opened before a
    restore, on the same day, instrument and direction as an entry put back
    after it, may be that trade, whichever side holds the one put back. The
    restore is one of the journal that holds the put-back: this journal's for
    an entry it holds, the rows' for one they bring. An entry logged by hand
    before a restore whose copy lacked it (the import's `kept`) was put back
    for that restore too, when it was written before that journal's first
    restore of its day: a fill made after it and logged late was not. Size,
    fill and minute are typed by hand and need not match, so only the broker
    can tell one trade from two. A trade the restored copy held is not one
    put back, so two trades of the same price and minute, both restored, are
    not a pair, and an entry put back in the rows' journal is not paired, for
    the rows' restore, with an entry the rows hold as well. An entry put back
    in this journal is still paired with one the rows bring that opened
    before this journal's restore, even when the rows hold the put-back too:
    a mirror written by two sessions can hold one trade twice."""
    fresh_ids = {record["id"] for record in fresh}
    entries = [record for record in known.values() if record["type"] == "entry"]
    chain, _ = chains_of(entries)
    standing: Dict[str, List[Dict]] = {}
    for record in entries:
        if record["id"] not in voided:
            standing.setdefault(chain[record["trade_id"]], []).append(record)
    for members in standing.values():
        theirs = [record for record in members if record["id"] not in fresh_ids]
        mine = [record for record in members if record["id"] in fresh_ids]
        if theirs and mine:
            return (f"{entry_text(mine[0])} in these rows would stand in one chain with {entry_text(theirs[0])}, "
                    "which this journal holds: a chain is one trade.", False, mine[0], theirs[0])

    def restores(journal: Iterable[Dict]) -> Tuple[List[datetime], Dict[str, datetime]]:
        # A journal's restores, and for each entry one of them kept, the
        # latest: a restore whose copy lacked it. Restores are the real
        # clock's: the practice clock's times are always in the past, so no
        # replay entry is put back.
        moments, kept = set(), {}
        for record in journal:
            if record["type"] in ("import", "set_aside") and record["mode"] == "live":
                moment = parse_iso(record["wall"])
                moments.add(moment)
                for target in record.get("kept", []):
                    kept[target] = max(kept.get(target, moment), moment)
        return sorted(moments), kept

    def live(record: Dict) -> bool:
        return record["type"] == "entry" and record["mode"] == "live" and record["id"] not in voided

    def put_back(record: Dict, journal: Tuple[List[datetime], Dict[str, datetime]]
                 ) -> Optional[Tuple[datetime, bool]]:
        # The restore an entry was put back after, and whether it was logged
        # by hand before that restore instead.
        if not live(record):
            return None
        opened, written = parse_iso(record["at"]), parse_iso(record["wall"])
        after = [moment for moment in journal[0] if opened < moment <= written]
        if after:
            return after[-1], False
        if record.get("backfilled") and record["id"] in journal[1]:
            # Only a hand log written before the journal's first restore of
            # its day: a fill made after that restore and logged late was
            # not put back, whatever a later copy lacked.
            first = next((moment for moment in journal[0]
                          if moment.astimezone(ET).date().isoformat() == record["session_date"]), None)
            if first is None or written < first:
                return journal[1][record["id"]], True
        return None

    def key(record: Dict) -> Tuple[str, str, str]:
        return record["session_date"], record["instrument"], record["direction"]

    rows_ids = {record["id"] for record in rows}
    mine_restores, row_restores = restores(held.values()), restores(rows)
    held_backs = [(record, mark) for record in held.values() for mark in [put_back(record, mine_restores)] if mark]
    clock = lambda moment: f"{moment.astimezone(ET):%H:%M:%S}"  # noqa: E731
    hand = "was logged by hand before that restore, whose copy lacked it"
    for record in fresh:
        if not live(record):
            continue
        opened = parse_iso(record["at"])
        pairs = []  # (how far apart they opened, the reason, the entry held)
        for other, (restore, by_hand) in held_backs:
            if opened < restore and key(other) == key(record):
                pairs.append((abs(opened - parse_iso(other["at"])), other,
                              f"{entry_text(record)} in these rows opened before the restore at {clock(restore)} ET, "
                              f"and {entry_text(other)}, which this journal holds, "
                              f"{hand if by_hand else 'was put back after that restore'}"))
        mark = put_back(record, row_restores)
        if mark is not None:
            restore, by_hand = mark
            done = (hand.replace("that restore", f"the restore at {clock(restore)} ET") if by_hand
                    else f"was put back after the restore at {clock(restore)} ET")
            for other in held.values():
                if (live(other) and other["id"] not in rows_ids and key(other) == key(record)
                        and parse_iso(other["at"]) < restore):
                    pairs.append((abs(opened - parse_iso(other["at"])), other,
                                  f"{entry_text(record)} in these rows {done}, and {entry_text(other)}, which this "
                                  "journal holds, opened before that restore"))
        if pairs:
            _, other, why = min(pairs, key=lambda pair: (pair[0], pair[1]["id"]))
            return f"{why}: they may be one trade logged twice.", True, record, other
    return "", False, None, None


def import_records(ctx: Context, incoming: "_Incoming", source: str, *, unchecked: bool) -> str:
    """Bring records from a mirror dump or a backup into the journal.

    The rules an import is held to:
    - every record must be one the engine could have written, and none may be
      dated after the moment of the import;
    - a void obeys the void command: no entry or exit of a session is voided
      before that session has closed, and no check that has an entry;
    - no entry logs a trade the journal may already hold: none stands in one
      chain with an entry held, or opened before a restore on the day,
      instrument and direction of an entry put back by hand after it;
    - settings, zones and removals that no matching digest vouches for count
      from the moment of the import, not from the time they carry;
    - rows no digest vouches for, taken in before the close, lock that day: a
      restore that may have lost a row cannot be trusted to count the day;
    - every import that adds a record leaves an `import` record of itself,
      which cannot be voided.
    The digest catches a row lost or changed on the way; it is not a seal.
    Anyone can compute one, so the co-pilot imports only rows it read itself.
    """
    records = incoming.records
    now = ctx.clock.wall
    for index, record in enumerate(records, 1):
        try:
            validate(record, f"imported record {index}")
        except RecordError as error:
            raise UsageError(f"nothing was imported: {error}") from None

    covered, verdict = 0, "none"
    message = "No digest came with these rows, so what they say was not checked against the journal they were copied from."
    if incoming.marks:
        last_covered, stamp = incoming.marks[-1]
        if digest(records) in {mark for _, mark in incoming.marks}:
            # Every record in the file, taken together, is a journal that was exported.
            covered, verdict = len(records), "verified"
            message = "The rows match the digest written with them."
        elif digest(records[:last_covered]) == stamp:
            covered, verdict = last_covered, "partial"
            message = (f"The rows match the digest written with them up to the last digest cell. "
                       f"{len(records) - last_covered} row(s) after it carry no digest and were not checked.")
        elif not unchecked:
            raise UsageError(
                "nothing was imported: the rows do not match the digest written with them. A row is missing, "
                "changed, or was never copied to the mirror. Read every row of the mirror again. If it still "
                "fails, the trader decides: `journal import FILE --unchecked` restores what is there and "
                "records that the check failed")
        else:
            verdict = "failed"
            message = "DIGEST CHECK FAILED and the rows were imported anyway."

    held = {record["id"]: record for record in ctx.state.records}
    fresh, seen = [], set(held)
    for record in records:  # a row copied twice is one record
        if record["id"] not in seen:
            seen.add(record["id"])
            fresh.append(record)
    vouched = {record["id"] for record in records[:covered]}
    for record in fresh:
        named = [target for target in record.get("late", []) + record.get("unvouched_entries", [])
                 if target in held]
        if record["type"] == "import" and named:
            raise UsageError(f"nothing was imported: {record['id']} would hold back {', '.join(named)}, which this "
                             "journal already holds. An import record can only describe the records it brought in")
    # The other way round: an import record already held says it brought a
    # record in, yet that record arrives only now. Rows of two copies of the
    # journal are being mixed, or a hand-made record is trying to reach
    # settings it never carried.
    claimed: Dict[str, str] = {}
    for record in held.values():
        if record["type"] == "import":
            for target in record.get("late", []) + record.get("unvouched_entries", []):
                claimed.setdefault(target, record["id"])
    arriving = [record["id"] for record in fresh if record["id"] in claimed]
    if arriving:
        first = arriving[0]
        raise UsageError(f"nothing was imported: {claimed[first]}, already in this journal, says it brought {first} "
                         f"in, yet {first} arrives only now. Restore from one complete copy instead: journal "
                         "set-aside --readable keeps this journal under a new name, then import the copy")
    for record in fresh:
        # A replay record's own time is the practice clock: only when it was
        # written is a fact. One written before the engine refused a practice
        # time in the future still restores. Settings, imports, set-asides,
        # confirmations and reconciliations are written on the real clock in
        # every mode, so both of their times must have passed.
        stamps = ("wall",) if record["mode"] == "replay" and record["type"] in PRACTICE_CLOCK_TYPES else ("at", "wall")
        for stamp in stamps:
            if parse_iso(record[stamp]) > now:
                raise UsageError(f"nothing was imported: {record['id']} is dated {record[stamp]}, after now. "
                                 "A journal cannot hold a record from the future")

    known = dict(held)
    known.update({record["id"]: record for record in records})
    voided = {record["target"] for record in known.values() if record["type"] == "void"}
    used_checks: Dict[str, List[str]] = {}  # a check's id -> the entries logged on it
    parts: Dict[str, List[Dict]] = {}  # a trade's id -> its entries, exits and stop moves
    for record in known.values():
        if record["type"] == "entry" and record.get("check_id"):
            used_checks.setdefault(record["check_id"], []).append(record["id"])
        if record["type"] in TRADE_PARTS:
            parts.setdefault(record["trade_id"], []).append(record)
    trade_voids: Dict[str, List[Dict]] = {}  # a trade's id -> the voids of its records
    for record in known.values():
        target = known.get(record["target"]) if record["type"] == "void" else None
        if target is not None and target["type"] in TRADE_PARTS:
            trade_voids.setdefault(target["trade_id"], []).append(record)
    for record in fresh:
        if record["type"] != "void" or record["target"] not in known:
            continue
        target = known[record["target"]]
        if target["type"] in ("entry", "exit") and target["mode"] == "live":
            # Judged as the void command judged it: on the trade as the journal
            # held it when the void was written. A record the trade gained
            # later cannot make an accepted void wrong after the fact.
            stamps = (parse_iso(record["at"]), parse_iso(record["wall"]))
            made, cutoff = min(stamps), max(stamps)
            view = [part for part in parts.get(target["trade_id"], []) if parse_iso(part["wall"]) <= cutoff]
            undone = {void["target"] for void in trade_voids.get(target["trade_id"], [])
                      if void["id"] != record["id"] and parse_iso(void["wall"]) <= cutoff}
            moment = min(made, now)
            close = void_close(view, {}, target, moment, open_then=_open_then(view, target["trade_id"], moment, undone))
            if close is not None and (made < close or now < close):
                raise UsageError(
                    f"nothing was imported: {record['id']} voids {target['id']} ({target['type']}) before its "
                    "session closed (the last session its trade counts in). The day's count cannot shrink while "
                    "the window is open")
        if target["type"] == "check" and any(other not in voided for other in used_checks.get(target["id"], ())):
            raise UsageError(f"nothing was imported: {record['id']} voids check {target['id']}, which has an entry")

    doubled, either, mine, theirs = doubled_entry(held, fresh, known, voided, records)
    if doubled:
        # A trade on a check this journal lacks keeps its check only by coming in with the rows.
        lacks = mine is not None and bool(mine.get("check_id")) and mine["check_id"] not in held
        raise UsageError(f"nothing was imported: {doubled} "
                         f"{copy_route(verdict == 'verified', either, theirs if lacks else None)}")

    late = [record["id"] for record in fresh if record["id"] not in vouched and record["type"] in LATE_TYPES]
    unvouched_entries = [record["id"] for record in fresh
                         if record["id"] not in vouched and record["type"] == "entry"]
    incoming_ids = {record["id"] for record in records}
    kept = [record["id"] for record in ctx.state.records if record["id"] not in incoming_ids]
    payload = {"added": len(fresh), "checked": verdict, "digest": digest(records),
               "note": "imported with --unchecked after the digest check failed" if verdict == "failed" else ""}
    lists = {"late": late, "unvouched_entries": unvouched_entries, "kept": kept if fresh else []}
    if fresh:
        traces = import_parts(payload, lists, now)
        if traces is None:
            raise UsageError("nothing was imported: the record of this import cannot be written in parts that fit "
                             "a mirror cell. Import the rows with their digest, or in smaller parts")
    try:
        added = len(ctx.journal.merge(records))
    except JournalError as error:
        hint = ""
        if "marks a second zone" in str(error):
            hint = (". Two different zones carry that id: one marked here, one in the rows. Restore before marking "
                    "anything: journal set-aside --readable keeps this journal under a new name (nothing is "
                    "deleted), then import the rows again and mark the zone again under a name they do not use")
        raise UsageError(f"nothing was imported: {error}{hint}") from None
    ctx.reload()
    lines = [f"{added} record(s) added from {source}; {len(records) - added} were already present.", message]
    if added:
        for trace in traces:
            trace["added"] = added
        ctx.write_all("import", traces, mode="live", at=now)
        if late:
            late_ids = set(late)
            held = [record for record in fresh if record["id"] in late_ids]
            checks = sum(1 for record in held if record["type"] == "check")
            if len(held) > checks:
                lines.append(f"{len(held) - checks} setting, zone or removal record(s) came without a digest: they "
                             f"count from now ({et_clock(now)}), not from the time they carry.")
            if checks:
                lines.append(f"{checks} check(s) came without a digest: they can approve only a fill made from now "
                             f"({et_clock(now)}) on.")
        locked = lock_line(ctx.day()) if verdict != "verified" else None
        if locked:
            lines.append(locked)
        elif verdict != "verified":
            lines.append("Reconcile with the broker before relying on these records.")
        if kept:
            lines.append(f"This journal also holds {len(kept)} record(s) the rows did not. If the rows came from the "
                         "mirror, it lacks them: journal export --after (the mirror's last row) includes them.")
        newest = max(parse_iso(record["wall"]) for record in records).astimezone(ET)
        when = (et_clock(newest) if newest.date() == now.astimezone(ET).date()
                else f"{newest:%a %b %d %H:%M} ET")
        if locked:
            lines.append(f"The newest row imported was written {when}.")
        elif ctx.day().unconfirmed_restore is not None:
            lines.append(restore_line(ctx.day().unconfirmed_restore, ctx.day().locked_for_session)
                         + f". The newest row imported was written {when}.")
        else:
            lines.append(f"The newest row imported was written {when}. Log any fill, stop move or exit the broker "
                         "shows after that (--backfill --at the time it happened) before the next check.")
    lines.append(fingerprint(ctx.state.records))
    return "\n".join(lines)


# The records the engine writes on the practice clock in a replay. A void is
# written on the real clock, as are settings, imports, set-asides,
# confirmations and reconciliations.
PRACTICE_CLOCK_TYPES = ("zone", "zone_remove", "event", "event_remove", "check", "entry", "stop_move", "exit",
                        "review", "note", "mark")


class _Incoming:
    """What a mirror dump held: its records, and each digest written with
    them together with how many of the records came before it."""

    def __init__(self) -> None:
        self.records: List[Dict] = []
        self.marks: List[Tuple[int, str]] = []

    def mark(self, value: str) -> None:
        self.marks.append((len(self.records), value))


def _parse_import(raw: str) -> _Incoming:
    """Records from a mirror dump or a copy of the journal file.

    Accepted: one JSON document, or one JSON value per line. A value may be a
    record, a mirror row, a record_json cell, a list of any of those, or a
    spreadsheet answer of the form {"values": [row, ...]}, bare or wrapped the
    way a connector hands it over. The header row is skipped. Anything else
    stops the import before a single record is written.
    """
    found = _Incoming()
    if not raw:
        return found
    try:
        try:
            items = [json.loads(raw)]
        except ValueError:  # not one document; a number too long to read lands here too
            items = []
            for line in raw.splitlines():
                text = line.strip()
                if not text or text in MIRROR_COLUMNS:
                    continue
                items.append(_loads(text, "the import file is not JSON"))
        for item in items:
            _collect(item, found)
    except RecursionError:
        raise UsageError("the import file is nested too deeply to be a mirror") from None
    return found


WRAPPERS = ("content", "result", "structuredContent", "data")  # how connectors wrap a spreadsheet answer


def _is_filler(cell) -> bool:
    """A blank cell or a header cell."""
    return cell is None or (isinstance(cell, str) and cell.strip() in ("",) + MIRROR_COLUMNS)


def _opens_record(cell) -> bool:
    return isinstance(cell, str) and cell.lstrip().startswith("{")


def _loads(text: str, refusal: str):
    """One JSON value, or a refusal. A malformed value and one holding a number
    too long for Python to read both raise ValueError."""
    try:
        return json.loads(text)
    except ValueError as error:
        if "digits" in str(error):
            raise UsageError(f"{refusal}: it holds a number too long to be a price, an amount or a time") from None
        raise UsageError(refusal) from None


def _collect(item, found: _Incoming) -> None:
    if isinstance(item, dict):
        if "id" in item and "type" in item:
            found.records.append(item)
        elif isinstance(item.get("values"), list):
            for row in item["values"]:
                _collect(row, found)
        elif isinstance(item.get("text"), str) and item.get("type") == "text":
            inner = _loads(item["text"], "the import file is not JSON")  # a text block holding the answer
            if not isinstance(inner, (dict, list)):
                raise UsageError("the import file holds something that is not a record")
            _collect(inner, found)
        else:
            wrapped = [item[key] for key in WRAPPERS if isinstance(item.get(key), (dict, list))]
            if len(wrapped) != 1:
                raise UsageError("the import file holds something that is not a record")
            _collect(wrapped[0], found)
    elif isinstance(item, str):
        if _is_filler(item):
            return
        loaded = _loads(item, "a row's record_json is not JSON")
        if not isinstance(loaded, dict):
            raise UsageError("a row's record_json is not a record")
        _collect(loaded, found)
    elif isinstance(item, list):
        cells = [cell for cell in item if not _is_filler(cell)]
        if not cells:
            return
        if any(isinstance(cell, (list, dict)) for cell in cells):
            for cell in cells:  # a list of rows or of records
                _collect(cell, found)
        elif all(_opens_record(cell) for cell in cells):
            for cell in cells:  # a column of record_json cells
                _collect(cell, found)
        else:  # one mirror row: the record, then perhaps the digest cell
            stamp = DIGEST_CELL.fullmatch(cells[-1].strip()) if isinstance(cells[-1], str) else None
            if stamp:
                cells = cells[:-1]
            if not cells or not _opens_record(cells[-1]):
                raise UsageError("a row does not end in a record_json cell")
            _collect(cells[-1], found)
            if stamp:
                found.mark(stamp.group(1))
    else:
        raise UsageError("the import file holds something that is not a record")


# --- parser -----------------------------------------------------------------


class ParseRefusal(Exception):
    """A command line that does not parse. Carries the parser whose usage applies."""

    def __init__(self, parser: argparse.ArgumentParser, message: str):
        super().__init__(message)
        self.parser = parser


class _Parser(argparse.ArgumentParser):
    """Refuses with an exception instead of exiting, so the refusal can be
    printed as JSON under --json. Subcommand parsers are of the same class."""

    def error(self, message):  # noqa: D401 - argparse's own name
        raise ParseRefusal(self, message)


# The words after a command's action, in order. Python before 3.12 stops
# filling them once an option comes between two of them, so `zone add --id R1
# 7010 7013` would fail there and work on 3.13; main() fills them itself.
TRAILING_WORDS = {"config": ("key", "value"), "zone": ("low", "high"), "event": ("time", "name"),
                  "journal": ("file",)}


def _looks_like_option(word: str) -> bool:
    if not word.startswith("-") or word == "-":
        return False
    try:
        float(word)
    except ValueError:
        return True
    return False


def parse_command_line(parser: argparse.ArgumentParser, argv: List[str]):
    args, extra = parser.parse_known_args(argv)
    if not extra:
        return args
    leftover = list(extra)
    if not any(_looks_like_option(word) for word in leftover):
        for name in TRAILING_WORDS.get(getattr(args, "command", None), ()):
            if leftover and getattr(args, name, None) is None:
                setattr(args, name, leftover.pop(0))
    if leftover:
        raise ParseRefusal(parser, "unrecognized arguments: " + " ".join(leftover))
    return args


def _common_options(for_subcommand: bool) -> argparse.ArgumentParser:
    """The options every command takes, accepted before or after the command
    name. On a subcommand they carry no default, so an option given before the
    command name is not wiped out by the subcommand's own parser."""
    extra = {"default": argparse.SUPPRESS} if for_subcommand else {}
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--home", help="journal folder (default ~/.futures_copilot or $FUTURES_COPILOT_HOME)",
                        **extra)
    common.add_argument("--at", help='clock time "YYYY-MM-DD HH:MM", New York time; needs --replay or --backfill',
                        **extra)
    common.add_argument("--replay", action="store_true", help="simulated clock, for practice on old data", **extra)
    common.add_argument("--backfill", action="store_true", help="log a real trade after the fact", **extra)
    common.add_argument("--json", action="store_true", help="print JSON instead of text", **extra)
    return common


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="futures_copilot", parents=[_common_options(False)],
                     description="Futures Co-Pilot: the plan's rules, enforced.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    common = _common_options(True)

    def add(name: str, helptext: str):
        return sub.add_parser(name, parents=[common], help=helptext)

    add("status", "clock, window, settings, the day's counters, zones")

    config = add("config", "show or change settings")
    config.add_argument("action", choices=("show", "set"))
    config.add_argument("key", nargs="?")
    config.add_argument("value", nargs="?")

    zone = add("zone", "mark, list or remove 15-minute zones")
    zone.add_argument("action", choices=("add", "list", "remove"))
    zone.add_argument("low", nargs="?")
    zone.add_argument("high", nargs="?")
    zone.add_argument("--id", dest="zone_id")
    zone.add_argument("--label")
    zone.add_argument("--reason")

    event = add("event", "register scheduled releases inside the window")
    event.add_argument("action", choices=("add", "list", "remove"))
    event.add_argument("time", nargs="?")
    event.add_argument("name", nargs="?")
    event.add_argument("--date")
    event.add_argument("--tier", type=int, choices=(1, 2, 3), default=1)
    event.add_argument("--id", dest="event_id")

    size = add("size", "calculator only: stop distance, contracts, R levels")
    size.add_argument("--entry", required=True)
    size.add_argument("--stop", required=True)
    size.add_argument("--target")
    size.add_argument("--risk")
    size.add_argument("--instrument", choices=sorted(INSTRUMENTS), default=DEFAULT_INSTRUMENT)

    check = add("check", "run the 5-point pre-trade checklist")
    check.add_argument("--direction", required=True, choices=("long", "short"))
    check.add_argument("--instrument", choices=sorted(INSTRUMENTS), default=DEFAULT_INSTRUMENT)
    check.add_argument("--setup", choices=(ALLOWED_SETUP,) + REJECTED_SETUPS, default=ALLOWED_SETUP)
    check.add_argument("--zone", help="id of the pre-marked zone price is reacting at")
    for name in PRICE_FIELDS:
        check.add_argument("--" + name.replace("_", "-"), dest=name)
    for number in (1, 2, 3, 4):
        check.add_argument(f"--c{number}", choices=("pass", "fail", "unclear"),
                           help=f"the co-pilot's reading of criterion {number}")
        check.add_argument(f"--c{number}-note", dest=f"c{number}_note")
    check.add_argument("--note")

    enter = add("enter", "log a fill")
    enter.add_argument("--check", help="id of the check that approved this trade")
    enter.add_argument("--unapproved", action="store_true", help="the trade was taken without a valid check")
    enter.add_argument("--fill", required=True)
    enter.add_argument("--contracts", type=int)
    enter.add_argument("--direction", choices=("long", "short"))
    enter.add_argument("--instrument", choices=sorted(INSTRUMENTS),
                       help=f"for an unapproved entry; {DEFAULT_INSTRUMENT} when left out")
    enter.add_argument("--stop")
    enter.add_argument("--target")
    enter.add_argument("--note")
    enter.add_argument("--relogs", metavar="TRADE", help="the voided trade this entry logs again, numbers corrected")
    enter.add_argument("--again", action="store_true",
                       help="a second position at the same fill, size and minute as one already open")

    stop = add("stop", "log a stop move")
    stop.add_argument("--price", required=True)
    stop.add_argument("--trade")
    stop.add_argument("--reason")

    manage = add("manage", "where an open trade stands and what the plan says to do")
    manage.add_argument("--best", help="the best price the trade has reached since the entry, if better than now")
    manage.add_argument("--price", required=True)
    manage.add_argument("--trade")
    manage.add_argument("--behind", help="the last candle structure to trail the stop behind "
                                         "(a low for a long, a high for a short)")

    exit_ = add("exit", "log an exit")
    exit_.add_argument("--price", required=True)
    exit_.add_argument("--trade")
    exit_.add_argument("--contracts", type=int)
    exit_.add_argument("--fees")
    exit_.add_argument("--reason", choices=EXIT_REASONS)

    review = add("review", "post-trade review")
    review.add_argument("--trade")
    review.add_argument("--grade", required=True, type=str.upper, choices=GRADES)
    review.add_argument("--adherence", required=True, type=str.upper, choices=("Y", "N"))
    review.add_argument("--note", required=True)

    note = add("note", "free-text journal note")
    note.add_argument("text", nargs="+")

    debrief = add("debrief", "post-session review of a day: checks, trades, violations, what is owed")
    debrief.add_argument("--date", help="YYYY-MM-DD; default is the latest session")
    debrief.add_argument("--reconciled", help="yes or no: does the broker's statement match the journal")
    debrief.add_argument("--note")

    add("stats", "expectancy, drawdown, adherence, milestone progress")

    void = add("void", "cancel a mistaken record (never deletes it)")
    void.add_argument("record_id")
    void.add_argument("--reason", required=True)

    journal = add("journal", "inspect, export or restore the journal")
    journal.add_argument("action", choices=("path", "verify", "tail", "export", "import", "set-aside", "confirm"))
    journal.add_argument("file", nargs="?")
    journal.add_argument("-n", dest="count", type=int, default=10)
    journal.add_argument("--after", help="export only records written after this record id")
    journal.add_argument("--out", help="write the export to this file")
    journal.add_argument("--unchecked", action="store_true",
                         help="import rows that fail their digest check, and record that they did")
    journal.add_argument("--readable", action="store_true",
                         help="set-aside: also move a journal that reads (before a restore it clashes with)")
    journal.add_argument("--note", help="confirm: what the trader checked at the broker")
    return parser


COMMANDS = {
    "status": cmd_status,
    "config": cmd_config,
    "zone": cmd_zone,
    "event": cmd_event,
    "size": cmd_size,
    "check": cmd_check,
    "enter": cmd_enter,
    "stop": cmd_stop,
    "manage": cmd_manage,
    "exit": cmd_exit,
    "review": cmd_review,
    "note": cmd_note,
    "debrief": cmd_debrief,
    "stats": cmd_stats,
    "void": cmd_void,
    "journal": cmd_journal,
}

# In plain output a verdict comes twice: the market-hours form the co-pilot
# relays to the trader, then this line, then every detail behind it.
DETAIL_MARKER = "--- detail for the co-pilot (not part of the market-hours reply) ---"

# Commands that may be stamped with a past time. Everything else is either
# read-only or would let the past be rewritten in the trader's favour.
BACKFILLABLE = ("enter", "stop", "exit", "note")


def main(argv: Optional[List[str]] = None, *, now: Optional[datetime] = None,
         out=None, home: Optional[Path] = None) -> int:
    out = out or sys.stdout
    parser = build_parser()
    words = list(sys.argv[1:] if argv is None else argv)
    try:
        args = parse_command_line(parser, words)
    except ParseRefusal as refusal:
        if "--json" in words:
            out.write(json.dumps({"ok": False, "text": f"Cannot do that: {refusal}", "written": []}) + "\n")
        else:
            refusal.parser.print_usage(sys.stderr)
            sys.stderr.write(f"{refusal.parser.prog}: error: {refusal}\n")
        return 2
    except SystemExit as stop:
        return int(stop.code or 0)

    def emit(text: str, code: int, written: Optional[List[Dict]] = None, brief: Optional[str] = None) -> int:
        if args.json:
            payload = {"ok": code == 0, "text": text, "written": written or []}
            if brief:
                payload["brief"] = brief
            out.write(json.dumps(payload) + "\n")
        else:
            if brief:
                out.write(brief + "\n" + DETAIL_MARKER + "\n")
            out.write(text + "\n")
            if written:
                ids = ", ".join(record["id"] for record in written)
                out.write(f"[journal +{len(written)}: {ids}]\n")
        return code

    ctx: Optional[Context] = None
    journal: Optional[Journal] = None
    try:
        real_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)
        clock = resolve_clock(args, real_now)
        if clock.backfilled and args.command not in BACKFILLABLE:
            raise UsageError(f"{args.command} cannot be backfilled")
        journal = Journal(Path(args.home).expanduser() if args.home else home)
        if args.command == "journal" and args.action == "path":
            return emit(str(journal.path), 0)
        with journal.lock():
            if args.command == "journal" and args.action == "set-aside":
                # Must work when the journal cannot be read.
                text, moved = set_aside(journal, clock.wall, readable=args.readable)
                return emit(text, 0, moved)
            ctx = Context(journal, clock)
            text = COMMANDS[args.command](ctx, args)
        return emit(text, 0, ctx.written, ctx.brief)
    except JournalBusy as busy:
        return emit(f"Cannot do that: {busy}", 2)
    except JournalError as error:
        where = journal.path if journal is not None else "the journal"
        return emit(f"**NO TRADE — JOURNAL UNREADABLE**\n{error}. The day's trade count cannot be verified, "
                    "so nothing can be approved until the journal is repaired or restored from its mirror.\n"
                    f"To restore: `journal set-aside` keeps the damaged file ({where}) under a new name, "
                    "then `journal import FILE` brings back the mirror rows or a backup.",
                    2, ctx.written if ctx is not None else None)
    except (UsageError, PriceError, ContractError) as error:
        return emit(f"Cannot do that: {error}", 2, ctx.written if ctx is not None else None)
    except Exception as error:  # noqa: BLE001 - fail closed: an answer, never a traceback
        written = ctx.written if ctx is not None else []
        text = (f"**NO TRADE — ENGINE ERROR**\n{type(error).__name__}: {error}. Nothing is approved on this "
                "answer.")
        if written:
            text += (" The command wrote " + ", ".join(record["id"] for record in written)
                     + " before it failed: check them with journal tail.")
        return emit(text, 2, written)


if __name__ == "__main__":
    sys.exit(main())
