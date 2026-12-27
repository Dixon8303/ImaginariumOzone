"""The pre-trade gate.

The co-pilot reads the chart and grades criteria 1 to 4. This module then does
three things the model must never be trusted to do alone:

  1. checks that the prices behind each grade are consistent with one another
     and with a reversal (a PASS with contradictory or missing prices is
     downgraded);
  2. derives the target from the zones marked before the open, instead of
     accepting whatever target makes the ratio work;
  3. does the arithmetic for criterion 5 and for the day's guardrails.

Any FAIL or UNCLEAR anywhere is NO TRADE. There is no override.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Dict, List, Optional, Tuple

from . import contracts
from .config import (
    ALLOWED_SETUP,
    BREAKEVEN_TRIGGER_R,
    BRIEF_WORD_BUDGET,
    COST_DRAG_WARN,
    DAILY_LOSS_MULTIPLE,
    INSTRUMENTS,
    LATE_ENTRY_TICKS,
    MIN_REWARD_TO_RISK,
    PHASE_INSTRUMENTS,
    RESUBMIT_WARN,
    RISK_OF_BALANCE_WARN,
    SLIPPAGE_SHARE_WARN,
    STOP_BUFFER_TICKS,
    TRIGGER_BREAK_TICKS,
    WEEKLY_SETUPS_EXPECTED,
    WINDOW_ENDING_MINUTES,
    Instrument,
)
from .market_calendar import CLOSED, ET, NO_SESSION, PRE_OPEN, Session
from .sizing import CostEstimate, Sizing, compute, estimate_costs, favour, round_trip_cost_cents
from .state import DayState, Event, Settings, Zone
from .ticks import points_str, price_str, r_str, ratio_floor, usd_str

PASS, FAIL, UNCLEAR = "PASS", "FAIL", "UNCLEAR"
TRADE, NO_TRADE = "TRADE", "NO_TRADE"

CRITERIA = {
    1: "Extended morning move",
    2: "Major 15m zone",
    3: "Structure shift (1m)",
    4: "Confirmation trigger",
    5: "1:3 R:R and size",
}

# Blocks that are also rule violations when a trade is taken through them.
ENTRY_FLAG_CODES = ("outside_window", "day_locked", "position_already_open", "instrument_locked",
                    "news_blackout", "entry_cutoff", "week_locked")


@dataclass
class Setup:
    """A proposed trade. Prices are whole ticks; None means not given."""

    direction: str
    instrument: str = "MES"
    setup: str = ALLOWED_SETUP
    entry: Optional[int] = None
    stop: Optional[int] = None
    target: Optional[int] = None
    zone_id: Optional[str] = None
    impulse_from: Optional[int] = None
    impulse_to: Optional[int] = None
    swing: Optional[int] = None  # lower high for a short, higher low for a long
    trigger: Optional[int] = None  # trigger candle low for a short, high for a long
    trigger_open: Optional[int] = None
    trigger_high: Optional[int] = None
    trigger_low: Optional[int] = None
    trigger_close: Optional[int] = None
    break_level: Optional[int] = None  # prior higher low (short) or lower high (long)
    shift_extreme: Optional[int] = None  # the lower low (short) or higher high (long)
    grades: Dict[int, str] = field(default_factory=dict)  # the co-pilot's reading of 1-4
    notes: Dict[int, str] = field(default_factory=dict)
    problems: Dict[str, str] = field(default_factory=dict)  # field -> why it was unusable


@dataclass
class Criterion:
    number: int
    grade: str
    detail: str

    @property
    def name(self) -> str:
        return CRITERIA[self.number]


@dataclass
class Decision:
    verdict: str
    headline: str
    blocks: List[str]
    criteria: List[Criterion]
    sizing: Optional[Sizing]
    costs: Optional[CostEstimate]
    target_from: str
    advisories: List[str]
    max_risk_cents: Optional[int]
    phase: str
    budget_cents: Optional[int] = None  # what this trade was sized against
    worst_fill: Optional[int] = None  # last fill price that keeps 1:3 and the risk limit
    # What was left of the daily limit, when a stop-out with its estimated
    # costs was measured against it apart from the cap, and the costs per
    # contract the cap itself counted when that is not the same.
    day_left_cents: Optional[int] = None
    cost_in_cap_cents: Optional[int] = None
    setup_rejected: bool = False  # a breakout or continuation: refused before any grading matters

    @property
    def is_trade(self) -> bool:
        return self.verdict == TRADE


def _merge(engine: Tuple[str, str], flag: Optional[str], note: str) -> Tuple[str, str]:
    """Combine the engine's consistency check with the co-pilot's grade. The
    worse of the two wins, and a grade that was never given is UNCLEAR."""
    grade, detail = engine
    if grade == FAIL:
        return FAIL, detail
    if flag == FAIL:
        return FAIL, note or "graded FAIL on the chart"
    if grade == UNCLEAR:
        return UNCLEAR, detail
    if flag != PASS:
        return UNCLEAR, note or "not graded on the chart"
    return PASS, detail


# --- releases ---------------------------------------------------------------


def hhmm(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def release_window(event: Event) -> Tuple[int, int]:
    """The minutes (after midnight, New York time) between which a new entry
    is discouraged or refused around a release. Start included, end not."""
    return event.window()


def todays_releases(events: List[Event], session: Session) -> List[Event]:
    """The releases that count today. One removed after the open still does."""
    return sorted((event for event in events
                   if event.day == session.session_date and event.counts(session.now, session.open_at)),
                  key=lambda event: event.minute)


def active_releases(events: List[Event], session: Session) -> List[Event]:
    """Releases whose window holds the session's current minute."""
    minute = session.now.hour * 60 + session.now.minute
    found = []
    for event in todays_releases(events, session):
        start, end = release_window(event)
        if start <= minute < end:
            found.append(event)
    return found


# --- blocks that do not depend on the chart ----------------------------------


def standing_blocks(settings: Settings, session: Session, day: DayState, events: List[Event],
                    instrument: str) -> List[Tuple[str, str, str]]:
    """(code, headline, sentence) for everything that stops a new entry before
    the chart is even considered, most important first."""
    found: List[Tuple[str, str, str]] = []
    if session.status == NO_SESSION:
        found.append(("outside_window", "NO SESSION TODAY",
                      f"{session.reason}; there is no 09:30 open to trade"))
    elif session.status == PRE_OPEN:
        found.append(("outside_window", "OUTSIDE THE TRADING WINDOW",
                      f"the window opens at 09:30 ET, in {session.minutes_to_open} min"))
    elif session.status == CLOSED:
        found.append(("outside_window", "OUTSIDE THE TRADING WINDOW",
                      "the window closed at 11:30 ET. Stop trading"))
    if day.locked:
        # The trades a journal set aside today showed, alone, lock the day
        # only until each is logged.
        end = ". Done for the day" if day.locked_for_session else ". No new trade until each one is logged"
        found.append(("day_locked", "DAY LOCKED", "; ".join(day.lock_reasons) + end))
    if day.unconfirmed_restore is not None:
        # A locked day approves nothing: a fill made after the lock goes in
        # as unapproved, whatever check it was taken on.
        after = ("on its check, or with --unapproved once made after the day locked" if day.locked_for_session
                 else "on its check, before any new check")
        found.append(("restored", "RESTORED: CONFIRM TODAY WITH THE BROKER",
                      f"the journal was restored at {day.unconfirmed_restore.astimezone(ET):%H:%M} ET, inside the "
                      "window. Log each fill, stop move and exit made before it (--backfill --at its time), then "
                      f"journal confirm, then each fill made after it {after}"))
    if settings.one_position and day.open_trades:
        ids = ", ".join(trade.trade_id for trade in day.open_trades)
        found.append(("position_already_open", "POSITION ALREADY OPEN", f"{ids} is still open"))
    if instrument not in PHASE_INSTRUMENTS[settings.phase]:
        found.append(("instrument_locked", f"{instrument} LOCKED",
                      f"{instrument} is not allowed in phase {settings.phase}"))
    if not settings.max_risk_cents:
        found.append(("risk_cap_not_set", "RISK CAP NOT SET",
                      "set the maximum risk per trade before anything can be sized"))
    if settings.contract and session.now >= contracts.expiry_moment(settings.contract):
        last = contracts.expiry_day(settings.contract)
        found.append(("contract_expired", "CONTRACT EXPIRED",
                      f"{contracts.code(instrument, settings.contract)} stopped trading {last:%a %Y-%m-%d}; "
                      f"set the contract being traded (the current one is "
                      f"{contracts.code(instrument, contracts.front(session.session_date))})"))
    if session.is_open:
        if settings.news_blackout:
            for event in active_releases(events, session):
                start, end = release_window(event)
                # The window first: a long release name is what a short brief cuts.
                found.append(("news_blackout", "NEWS BLACKOUT",
                              f"no new entry from {hhmm(start)} to {hhmm(end)} ET: {event.name} at {event.clock} ET"))
        if settings.last_entry_minutes and session.in_last_minutes(settings.last_entry_minutes):
            found.append(("entry_cutoff", "ENTRY CUT-OFF",
                          f"{session.minutes_left} min left in the window; no new entry in the last "
                          f"{settings.last_entry_minutes} min"))
    if settings.weekly_trade_cap and day.week_trades >= settings.weekly_trade_cap:
        found.append(("week_locked", "WEEK LOCKED",
                      f"{day.week_trades} of {settings.weekly_trade_cap} trades taken this week"))
    return found


def contract_in_force(settings: Settings, day) -> str:
    """The contract month zones are measured against: the one on record, or
    else the front month of the day."""
    return settings.contract or contracts.front(day)


def zone_contract_text(zone: Zone, symbol: str) -> str:
    """Where a zone was marked, for a zone that is on another contract month."""
    if zone.contract:
        return f"was marked on {contracts.code(symbol, zone.contract)}"
    return (f"was marked while {contracts.code(symbol, zone.marked_on)} was the front month and no contract "
            "month was on record")



@dataclass(frozen=True)
class RiskMeasure:
    """How a trade is measured on a set of rules and a day (section 5,
    reading 4): the most it may risk and the estimated costs per contract
    counted against that, and, once the day has lost or holds open risk while
    the cap or more is left, what a stop-out with its costs must fit in."""
    budget: Optional[int]  # the most the trade may risk: the cap, or what is left when less
    cost_in_cap: int  # estimated costs per contract counted against the budget
    day_left: Optional[int]  # what a stop-out must fit in, when measured apart from the cap
    cost_in_risk: int  # estimated costs per contract of a stop-out the size makes room for
    reserve: bool  # the day has lost or holds open risk: costs are kept back


def risk_measure(settings: Settings, day: DayState, inst: Instrument) -> RiskMeasure:
    """The measure the size gate sizes a trade on, and a fill is held to."""
    cap = settings.max_risk_cents
    budget = day.risk_budget(cap, settings.size_to_daily_limit)
    left = day.budget_cents if settings.size_to_daily_limit else None
    loss_cost = round_trip_cost_cents(inst, settings.commission_side_cents(inst.symbol), settings.slippage_ticks, 2)
    cap_cost = loss_cost if settings.size_includes_costs else 0
    spent = bool(cap) and left is not None and left < DAILY_LOSS_MULTIPLE * cap
    reserve = bool(cap and budget is not None and left is not None and (budget < cap or spent))
    in_risk = loss_cost if settings.size_includes_costs or reserve else 0
    if reserve and budget >= cap:
        return RiskMeasure(budget, cap_cost, max(0, left), in_risk, reserve)
    return RiskMeasure(budget, in_risk, None, in_risk, reserve)


def worst_fill_held(direction: str, inst: Instrument, stop: int, target: int, contracts: int,
                    measures: List[RiskMeasure]) -> int:
    """The last fill price at which `contracts` still give 1:3 to the target
    and fit every measure: the price a fill of that size is held to. A fill
    past it is recorded over_risk_cap, or below_min_rr_at_fill when the
    ratio is what binds."""
    f_stop = favour(direction, stop)
    worst = (favour(direction, target) + MIN_REWARD_TO_RISK * f_stop) // (MIN_REWARD_TO_RISK + 1)
    for measure in measures:
        rooms = []
        if measure.budget:
            rooms.append(measure.budget // contracts - measure.cost_in_cap)
        if measure.day_left is not None:
            # A stop-out at the fill, with its costs, stays inside what is left.
            rooms.append(measure.day_left // contracts - measure.cost_in_risk)
        for room in rooms:
            worst = min(worst, f_stop + room // inst.tick_value_cents)
    return favour(direction, worst)


class _Gate:
    """One evaluation. Holds the pieces the five criteria share."""

    def __init__(self, setup: Setup, settings: Settings, session: Session, day: DayState,
                 zones: List[Zone], events: List[Event], prior_checks: int):
        self.s = setup
        self.settings = settings
        self.session = session
        self.day = day
        self.zones = zones
        self.events = events
        self.prior_checks = prior_checks
        self.inst = INSTRUMENTS[setup.instrument]
        self.short = setup.direction == "short"
        self.advisories: List[str] = []
        self.sizing: Optional[Sizing] = None
        self.costs: Optional[CostEstimate] = None
        self.target_from = ""
        self.entry_zone: Optional[Zone] = None
        self.too_wide = ""  # "cap", "daily" or ""
        self.budget: Optional[int] = day.risk_budget(settings.max_risk_cents, settings.size_to_daily_limit)
        self.cost_in_risk = 0  # estimated costs per contract the size made room for
        self.cost_in_cap: Optional[int] = None  # the part of them the cap counts, when not all
        self.day_left: Optional[int] = None  # what is left of the daily limit, when measured apart
        self.daily_reserve = False
        # The contract month the zones are measured against: the one on
        # record, or else the front month of the session.
        self.contract = contract_in_force(settings, session.session_date)

    # helpers -----------------------------------------------------------

    def f(self, ticks: int) -> int:
        return favour(self.s.direction, ticks)

    def p(self, ticks: int) -> str:
        return price_str(ticks, self.inst)

    def pts(self, ticks: int) -> str:
        return points_str(abs(ticks), self.inst)

    def missing(self, *names: str) -> Optional[str]:
        """Why a criterion cannot be checked, if any of its prices is absent."""
        labels = {
            "impulse_from": "where the impulse started",
            "impulse_to": "the impulse extreme",
            "swing": "the lower high" if self.short else "the higher low",
            "break_level": "the prior higher low" if self.short else "the prior lower high",
            "shift_extreme": "the lower low" if self.short else "the higher high",
            "trigger": "the trigger candle's low" if self.short else "the trigger candle's high",
            "entry": "the entry",
            "stop": "the stop",
        }
        for name in names:
            if getattr(self.s, name) is None:
                problem = self.s.problems.get(name)
                return problem or f"{labels.get(name, name)} was not given"
        return None

    def unreadable(self, *names: str) -> Optional[str]:
        """What was wrong with the first of these prices that was typed but
        could not be read. A price typed wrong is not a price left out: a
        criterion that reads it cannot pass on the prices that remain."""
        for name in names:
            problem = self.s.problems.get(name)
            if problem:
                return problem
        return None

    # pre-gates ---------------------------------------------------------

    def blocks(self) -> List[Tuple[str, str, str]]:
        found: List[Tuple[str, str, str]] = []
        if self.s.setup != ALLOWED_SETUP:
            found.append(("setup", "REVERSALS ONLY", f"a {self.s.setup} is not in the plan"))
        found.extend(standing_blocks(self.settings, self.session, self.day, self.events, self.s.instrument))
        return found

    # criterion 1 -------------------------------------------------------

    def extended_move(self) -> Tuple[str, str]:
        s = self.s
        bad = self.unreadable("impulse_from", "impulse_to")
        if bad:
            return UNCLEAR, bad
        gap = self.missing("impulse_from", "impulse_to")
        if gap:
            return UNCLEAR, gap
        against = self.f(s.impulse_from) - self.f(s.impulse_to)
        if against <= 0:
            way = "down" if self.short else "up"
            return FAIL, (f"the move since the open runs {way} ({self.p(s.impulse_from)} -> "
                          f"{self.p(s.impulse_to)}): a {s.direction} goes with it, which is a continuation")
        way = "up" if self.short else "down"
        return PASS, f"{way} {self.pts(against)} pts ({self.p(s.impulse_from)} -> {self.p(s.impulse_to)})"

    # criterion 2 -------------------------------------------------------

    def major_zone(self) -> Tuple[str, str]:
        s, now = self.s, self.session.now
        if not s.zone_id:
            return UNCLEAR, "no pre-marked zone was named"
        zone = next((z for z in self.zones if z.zone_id.lower() == s.zone_id.lower()), None)
        if zone is None or not zone.registered(now):
            return UNCLEAR, f"zone {s.zone_id} is not registered"
        if zone.removed(now):
            return FAIL, f"zone {zone.zone_id} was removed"
        band = f"{zone.zone_id} {self.p(zone.low)}-{self.p(zone.high)}"
        bad = self.unreadable("impulse_to", "entry")
        if bad:
            return UNCLEAR, bad
        if s.entry is not None and min(self.f(zone.low), self.f(zone.high)) > self.f(s.entry):
            # A zone the trade has still to cross lies in its path. Naming it as
            # the zone of the reversal would take it off the path, and the ratio
            # would be measured to a zone further away.
            side = "below" if self.short else "above"
            return FAIL, (f"{band} is {side} the entry {self.p(s.entry)}, in the trade's path: a level "
                          "the trade has still to cross, not the zone it turned at")
        self.entry_zone = zone
        if not zone.on_contract(self.contract):
            return FAIL, (f"{band} {zone_contract_text(zone, s.instrument)}, not the current "
                          f"{contracts.code(s.instrument, self.contract)}: remove it before an open and mark the "
                          "level again on this contract")
        marked = zone.registered_at.astimezone(ET)
        when = f"marked {marked:%b %d %H:%M} ET"
        if not zone.premarked(self.session.open_at):
            if self.settings.require_premarked_zone:
                return FAIL, f"{band} was {when}, after the open: not pre-marked"
            self.advisories.append(f"{zone.zone_id} was marked after the open; the pre-marking rule is switched off")
        gap = self.missing("impulse_to")
        if gap:
            return UNCLEAR, f"{gap}: cannot tell whether price reached {zone.zone_id}"
        near = zone.low if self.short else zone.high
        far = zone.high if self.short else zone.low
        if self.f(s.impulse_to) > self.f(near):
            return FAIL, f"price never reached {band}: the extreme was {self.p(s.impulse_to)}"
        through = self.f(far) - self.f(s.impulse_to)
        detail = f"{band}, {when}"
        if through > 0:
            detail += f"; price pushed {self.pts(through)} pts through it"
            if through > zone.high - zone.low:
                self.advisories.append(
                    f"price went {self.pts(through)} pts beyond {zone.zone_id}, more than the zone is tall: "
                    "it may have failed rather than held")
        return PASS, detail

    # criterion 3 -------------------------------------------------------

    def structure_shift(self) -> Tuple[str, str]:
        """The plan's own definition, in prices. Short: higher highs and higher
        lows give way to a lower low (the prior higher low breaks) and then a
        lower high. Long: the mirror image. All four prices are required."""
        s = self.s
        bad = self.unreadable("impulse_from", "impulse_to", "break_level", "shift_extreme", "swing", "entry")
        if bad:
            return UNCLEAR, bad
        gap = self.missing("impulse_to", "break_level", "shift_extreme", "swing")
        if gap:
            return UNCLEAR, gap
        swing_name = "lower high" if self.short else "higher low"
        extreme_name = "high" if self.short else "low"
        prior = "higher low" if self.short else "lower high"
        broke = "lower low" if self.short else "higher high"
        beyond = "below" if self.short else "above"
        if self.f(s.break_level) <= self.f(s.impulse_to):
            return FAIL, f"the prior {prior} {self.p(s.break_level)} is not inside the move"
        if s.impulse_from is not None and self.f(s.break_level) >= self.f(s.impulse_from):
            return FAIL, (f"the prior {prior} {self.p(s.break_level)} is not inside the move: it is at or "
                          f"{beyond} where the move started ({self.p(s.impulse_from)})")
        if self.f(s.shift_extreme) <= self.f(s.break_level):
            return FAIL, (f"no break of structure: {self.p(s.shift_extreme)} did not take out "
                          f"the prior {prior} {self.p(s.break_level)}")
        if self.f(s.swing) <= self.f(s.impulse_to):
            return FAIL, (f"no {swing_name}: {self.p(s.swing)} is not {beyond} the {extreme_name} "
                          f"{self.p(s.impulse_to)}")
        if self.f(s.swing) >= self.f(s.shift_extreme):
            return FAIL, (f"the {swing_name} {self.p(s.swing)} is not "
                          f"{'above' if self.short else 'below'} the {broke} {self.p(s.shift_extreme)}")
        if s.entry is not None and self.f(s.entry) <= self.f(s.swing):
            return FAIL, (f"the entry {self.p(s.entry)} is not {beyond} the {swing_name} {self.p(s.swing)}")
        return PASS, (f"{prior} {self.p(s.break_level)} broken to {self.p(s.shift_extreme)}, then "
                      f"{swing_name} {self.p(s.swing)} {'under' if self.short else 'over'} the "
                      f"{extreme_name} {self.p(s.impulse_to)}")

    # criterion 4 -------------------------------------------------------

    def trigger_price(self) -> Tuple[Optional[int], Optional[str]]:
        s = self.s
        from_candle = s.trigger_low if self.short else s.trigger_high
        if s.trigger is not None and from_candle is not None and s.trigger != from_candle:
            return None, (f"the trigger price {self.p(s.trigger)} and the candle's "
                          f"{'low' if self.short else 'high'} {self.p(from_candle)} disagree")
        return (s.trigger if s.trigger is not None else from_candle), None

    def confirmation(self) -> Tuple[str, str]:
        """All four prices of the trigger candle are needed: its open and close
        say whether it was a momentum candle in the reversal direction, its
        high and low whether it broke and whether it was decisive."""
        s = self.s
        bad = self.unreadable("trigger", "trigger_open", "trigger_high", "trigger_low", "trigger_close",
                              "entry", "swing")
        if bad:
            return UNCLEAR, bad
        trigger, conflict = self.trigger_price()
        if conflict:
            return UNCLEAR, conflict
        edge_name = "low" if self.short else "high"
        absent = [part for part in ("open", "high", "low", "close") if getattr(s, f"trigger_{part}") is None]
        if absent:
            return UNCLEAR, (f"the trigger candle's {', '.join(absent)} {'was' if len(absent) == 1 else 'were'} "
                             "not given: all four prices of the candle are needed")
        if s.trigger_high < s.trigger_low or not (
                s.trigger_low <= s.trigger_open <= s.trigger_high and s.trigger_low <= s.trigger_close <= s.trigger_high):
            return UNCLEAR, (f"the trigger candle's prices do not make a candle (open {self.p(s.trigger_open)}, "
                             f"high {self.p(s.trigger_high)}, low {self.p(s.trigger_low)}, "
                             f"close {self.p(s.trigger_close)})")
        gap = self.missing("entry")
        if gap:
            return UNCLEAR, gap
        swing_name = "lower high" if self.short else "higher low"
        if s.swing is not None and self.f(trigger) <= self.f(s.swing):
            return FAIL, (f"the trigger candle's {edge_name} {self.p(trigger)} is not "
                          f"{'below' if self.short else 'above'} the {swing_name} {self.p(s.swing)}")
        sign = -1 if self.short else 1
        break_at = trigger + sign * TRIGGER_BREAK_TICKS
        if self.f(s.entry) < self.f(break_at):
            return FAIL, (f"the candle's {edge_name} {self.p(trigger)} has not broken: the entry "
                          f"{self.p(s.entry)} must be {self.p(break_at)} or {'lower' if self.short else 'higher'}")
        if self.f(s.trigger_close) <= self.f(s.trigger_open):
            return FAIL, (f"the trigger candle closed {'up' if self.short else 'down'} or flat "
                          f"({self.p(s.trigger_open)} -> {self.p(s.trigger_close)}): "
                          "not a momentum candle in the reversal direction")
        adverse = s.trigger_high if self.short else s.trigger_low
        if adverse is not None and s.swing is not None and self.f(adverse) < self.f(s.swing):
            return FAIL, (f"the trigger candle's {'high' if self.short else 'low'} {self.p(adverse)} is beyond "
                          f"the {swing_name} {self.p(s.swing)}: that swing no longer stands")
        detail = f"candle {edge_name} {self.p(trigger)} broken at {self.p(s.entry)}"
        spread = s.trigger_high - s.trigger_low
        if spread > 0:
            body = Fraction(abs(s.trigger_close - s.trigger_open), spread)
            detail += f"; body {int(body * 100)}% of the range"
            if body < Fraction(1, 2):
                self.advisories.append(
                    f"the trigger candle's body is {int(body * 100)}% of its range: weak for a decisive candle")
        late = self.f(s.entry) - self.f(break_at)
        if late >= LATE_ENTRY_TICKS:
            self.advisories.append(f"the entry is {late} ticks past the trigger break: late")
        return PASS, detail

    # criterion 5 -------------------------------------------------------

    def stop_reference(self) -> Tuple[Optional[int], str]:
        """The structure the stop must sit beyond, under the stop_anchor
        setting, and what to call it."""
        s, anchor = self.s, self.settings.stop_anchor
        if anchor == "extreme":
            return s.impulse_to, "the high of the move" if self.short else "the low of the move"
        if anchor == "trigger":
            if self.short:
                return s.trigger_high, "the trigger candle's high"
            return s.trigger_low, "the trigger candle's low"
        return s.swing, "the lower high" if self.short else "the higher low"

    def first_zone_in_path(self) -> Optional[Tuple[Zone, int]]:
        """The nearest marked zone ahead of the entry, and the price where the
        trade first meets it. Any zone counts, whatever it was drawn as: a
        zone below price is support and a zone above price is resistance."""
        now, open_at = self.session.now, self.session.open_at
        here = self.f(self.s.entry)
        best: Optional[Tuple[Zone, int]] = None
        for zone in self.zones:
            if zone is self.entry_zone or not zone.is_obstacle(now, open_at):
                continue
            if not zone.on_contract(self.contract):
                continue  # reported separately: a level at the wrong price
            near, far = sorted((self.f(zone.low), self.f(zone.high)))
            if far <= here:
                continue  # wholly behind the entry
            meet = max(near, here)  # an entry inside the zone meets it at once
            if best is None or meet < best[1]:
                best = (zone, meet)
        if best is None:
            return None
        zone, meet = best
        return zone, (-meet if self.short else meet)

    def stale_zones(self) -> List[Zone]:
        now, open_at = self.session.now, self.session.open_at
        return [zone for zone in self.zones
                if zone is not self.entry_zone and zone.is_obstacle(now, open_at)
                and not zone.on_contract(self.contract)]

    def anchor_field(self) -> str:
        """The input the stop_anchor setting measures the stop against."""
        anchor = self.settings.stop_anchor
        if anchor == "extreme":
            return "impulse_to"
        if anchor == "trigger":
            return "trigger_high" if self.short else "trigger_low"
        return "swing"

    def ratio_and_size(self) -> Tuple[str, str]:
        s, inst, settings = self.s, self.inst, self.settings
        cap, budget = settings.max_risk_cents, self.budget
        bad = self.unreadable("entry", "stop", "target", self.anchor_field())
        if bad:
            return UNCLEAR, bad
        gap = self.missing("entry", "stop")
        if gap:
            return UNCLEAR, gap
        if self.f(s.stop) >= self.f(s.entry):
            return FAIL, (f"the stop {self.p(s.stop)} must be "
                          f"{'above' if self.short else 'below'} the entry {self.p(s.entry)}")

        failures: List[str] = []
        unclear: List[str] = []

        reference, reference_name = self.stop_reference()
        if reference is None:
            unclear.append(f"{reference_name} was not given, so the stop cannot be checked against structure")
        else:
            limit = reference + (1 if self.short else -1) * STOP_BUFFER_TICKS
            if self.f(s.stop) > self.f(limit):
                failures.append(
                    f"the stop {self.p(s.stop)} is inside structure: it must be {self.p(limit)} or "
                    f"{'higher' if self.short else 'lower'} (beyond {reference_name} {self.p(reference)})")

        stop_ticks = self.f(s.entry) - self.f(s.stop)
        if settings.min_stop_ticks and stop_ticks < settings.min_stop_ticks:
            failures.append(f"the stop is {stop_ticks} ticks; the minimum set is {settings.min_stop_ticks}")

        if self.day.open_without_stop and settings.size_to_daily_limit:
            # Its risk is not known, so neither is what is left of the daily
            # limit the next trade is sized against.
            ids = ", ".join(trade.trade_id for trade in self.day.open_without_stop)
            unclear.append(f"{ids} is open with no stop recorded, so what is left of the daily limit is not known: "
                           "log its stop first (stop --trade ID --price PRICE)")

        target = None
        stale = self.stale_zones()
        if stale:
            ids = ", ".join(zone.zone_id for zone in stale)
            unclear.append(f"{ids} marked on another contract month: remove each before the open (and mark its "
                           "level again on this contract), or nothing can be measured against the zones")
        path = self.first_zone_in_path()
        if path is None:
            unclear.append("no zone is marked beyond the entry, so there is no opposing zone to measure 1:3 against")
        else:
            zone, meet = path
            where = f"{zone.zone_id} at {self.p(meet)}"
            target = meet
            self.target_from = f"first zone in the way: {where}"
            if s.target is not None:
                if self.f(s.target) <= self.f(s.entry):
                    failures.append(f"the target {self.p(s.target)} is not on the profit side of the entry")
                elif self.f(s.target) > self.f(meet):
                    failures.append(f"the target {self.p(s.target)} is beyond the first zone in the way ({where})")
                else:
                    target = s.target
                    self.target_from = f"stated target, inside {where}"

        # Once the day has booked a loss or holds an open trade, a stop filled
        # at its price must leave the day inside the daily limit once the
        # estimated costs are booked. When less than the cap is left, what is
        # left sizes the trade and the costs come out of it. When the cap or
        # more is left, the cap measures the trade as the plan's formula does
        # (with costs only when size_includes_costs says so) and what is left
        # measures a stop-out with its costs: the size is the smaller of the
        # two. The day's first trade is sized by the plan's formula alone.
        risk = compute(inst, s.direction, s.entry, s.stop, None, None).risk_per_contract_cents
        left = self.day.budget_cents if settings.size_to_daily_limit else None
        measure = risk_measure(settings, self.day, inst)
        self.daily_reserve = measure.reserve
        self.cost_in_risk = measure.cost_in_risk
        sizing = compute(inst, s.direction, s.entry, s.stop, target, budget, cost_in_risk_cents=self.cost_in_risk)
        if measure.day_left is not None:
            self.day_left = measure.day_left
            if measure.cost_in_cap != self.cost_in_risk:
                self.cost_in_cap = measure.cost_in_cap
            fits = min(budget // (risk + measure.cost_in_cap), self.day_left // (risk + self.cost_in_risk))
            sizing = replace(sizing, contracts=fits, total_risk_cents=fits * risk)
        held = False
        if settings.max_contracts and sizing.contracts > settings.max_contracts:
            held = True
            sizing = replace(sizing, contracts=settings.max_contracts,
                             total_risk_cents=settings.max_contracts * sizing.risk_per_contract_cents)
        self.sizing = sizing
        self.costs = estimate_costs(
            inst, sizing, settings.commission_side_cents(inst.symbol), settings.slippage_ticks)

        if target is not None and not sizing.meets_minimum:
            ratio = max(sizing.reward_to_risk, Fraction(0))
            failures.append(f"1:{ratio_floor(ratio)} to {self.target_from} (the plan needs 1:{MIN_REWARD_TO_RISK})")

        per = sizing.risk_per_contract_cents + self.cost_in_risk
        # The cap alone counts costs only when size_includes_costs says so.
        per_cap = sizing.risk_per_contract_cents + (self.cost_in_risk if settings.size_includes_costs else 0)
        if not cap:
            unclear.append("the risk cap is not set")
        elif sizing.contracts < 1:
            if cap // per_cap >= 1:
                self.too_wide = "daily"
                with_costs = " with estimated costs" if self.cost_in_risk else ""
                shown = max(0, left) if left is not None else budget
                failures.append(
                    f"STOP TOO WIDE FOR WHAT IS LEFT OF THE DAILY LIMIT: {self.pts(sizing.stop_ticks)} pts is "
                    f"{usd_str(per)} per contract{with_costs} against {usd_str(shown)} left today "
                    f"(cap {usd_str(cap)})")
            else:
                self.too_wide = "cap"
                failures.append(
                    f"STOP TOO WIDE FOR RISK CAP: {self.pts(sizing.stop_ticks)} pts is {usd_str(per_cap)} per "
                    f"contract against a {usd_str(cap)} cap")

        if failures:
            return FAIL, "; ".join(failures)
        if unclear:
            return UNCLEAR, "; ".join(unclear)
        room = usd_str(cap)
        if budget < cap:
            room = f"{usd_str(budget)} left under the daily limit (cap {usd_str(cap)})"
        detail = (f"1:{ratio_floor(sizing.reward_to_risk)}; {sizing.contracts} {inst.symbol} risks "
                  f"{usd_str(sizing.total_risk_cents)} of {room}")
        if held:
            detail += f"; size held to {settings.max_contracts} by max_contracts"
        kept = self.cost_in_cap if self.cost_in_cap is not None else self.cost_in_risk
        if kept:
            detail += f"; {usd_str(kept)} per contract kept back for estimated costs"
        if self.day_left is not None:
            detail += (f"; stopped out with estimated costs it loses {usd_str(sizing.contracts * per)} of the "
                       f"{usd_str(self.day_left)} left under the daily limit")
        return PASS, detail

    def worst_fill(self) -> Optional[int]:
        """The last fill price that still gives 1:3 to the target and keeps
        the approved size inside the risk limit."""
        sizing = self.sizing
        if sizing is None or sizing.target is None or sizing.contracts < 1 or not self.budget:
            return None
        in_cap = self.cost_in_cap if self.cost_in_cap is not None else self.cost_in_risk
        measure = RiskMeasure(self.budget, in_cap, self.day_left, self.cost_in_risk, self.daily_reserve)
        return worst_fill_held(self.s.direction, self.inst, sizing.stop, sizing.target, sizing.contracts, [measure])

    # advisories --------------------------------------------------------

    def general_advisories(self) -> None:
        session, day, settings = self.session, self.day, self.settings
        if session.early_close:
            self.advisories.append(f"NYSE closes early today ({session.early_close}): thin session")
        if session.is_open:
            minute = session.now.hour * 60 + session.now.minute
            for event in todays_releases(self.events, session):
                start, end = release_window(event)
                if start <= minute < end:
                    if not settings.news_blackout:
                        self.advisories.append(
                            f"inside the release window for {event.name} ({event.clock} ET, tier {event.tier}): "
                            f"the proposed rule is no new entry from {hhmm(start)} to {hhmm(end)} ET")
                elif event.tier < 3 and event.minute > minute:
                    self.advisories.append(
                        f"release ahead: {event.clock} ET {event.name} (tier {event.tier}), in "
                        f"{event.minute - minute} min; a trade opened now may be open through it")
            left = session.minutes_left
            if left is not None and left < WINDOW_ENDING_MINUTES:
                self.advisories.append(f"{left} min left in the window: little time for a 3R trade to work")
        if day.week_trades >= WEEKLY_SETUPS_EXPECTED[1]:
            self.advisories.append(
                f"this would be trade {day.week_trades + 1} this week; the plan expects "
                f"{WEEKLY_SETUPS_EXPECTED[0]} to {WEEKLY_SETUPS_EXPECTED[1]}")
        if self.prior_checks + 1 >= RESUBMIT_WARN and self.s.zone_id:
            self.advisories.append(
                f"this is check {self.prior_checks + 1} for a {self.s.direction} at {self.s.zone_id} today: "
                "an A+ setup rarely needs re-submitting")
        sizing, costs = self.sizing, self.costs
        if sizing is not None and costs is not None:
            if Fraction(1, sizing.stop_ticks) > SLIPPAGE_SHARE_WARN:
                self.advisories.append(
                    f"the stop is {sizing.stop_ticks} ticks: one tick of slippage is "
                    f"{int(Fraction(100, sizing.stop_ticks))}% of the risk")
            if costs.share_of_r > COST_DRAG_WARN:
                note = (f"estimated costs on a losing trade are {usd_str(costs.loss_cents)} per contract, "
                        f"{int(costs.share_of_r * 100)}% of 1R")
                if costs.net_reward_to_risk is not None:
                    note += f"; after costs the ratio is about 1:{ratio_floor(max(costs.net_reward_to_risk, Fraction(0)))}"
                self.advisories.append(note)
            if (not settings.size_to_daily_limit and day.budget_cents is not None and sizing.contracts >= 1
                    and sizing.total_risk_cents > day.budget_cents):
                limit = DAILY_LOSS_MULTIPLE * settings.max_risk_cents
                self.advisories.append(
                    f"a full loss here ({usd_str(sizing.total_risk_cents)}) would take the day past the "
                    f"-{usd_str(limit)} limit: {usd_str(max(0, day.budget_cents))} is left")
        if settings.max_risk_cents and settings.balance_cents:
            share = Fraction(settings.max_risk_cents, settings.balance_cents)
            if share > RISK_OF_BALANCE_WARN:
                self.advisories.append(
                    f"the risk cap is {float(share) * 100:.1f}% of the stated balance")
        tracked = contract_in_force(settings, session.session_date)
        if (session.now < contracts.expiry_moment(tracked)
                and contracts.in_roll_window(tracked, session.session_date)):
            symbol = self.s.instrument
            self.advisories.append(
                f"roll window: {contracts.code(symbol, tracked)} stops trading "
                f"{contracts.expiry_day(tracked):%a %b %d} at 09:30 ET and volume is moving to "
                f"{contracts.code(symbol, contracts.next_after(tracked))}; zones do not carry from one "
                "contract to the next")


def evaluate(setup: Setup, *, settings: Settings, session: Session, day: DayState,
             zones: List[Zone], events: List[Event], prior_checks: int = 0) -> Decision:
    """Grade a setup. Returns TRADE only when nothing blocks the day and all
    five criteria pass. `prior_checks` is how many checks were already run
    today for this direction at this zone."""
    gate = _Gate(setup, settings, session, day, zones, events, prior_checks)
    blocks = gate.blocks()

    graded: List[Criterion] = []
    checks = {1: gate.extended_move, 2: gate.major_zone, 3: gate.structure_shift, 4: gate.confirmation}
    for number in (1, 2, 3, 4):
        grade, detail = _merge(checks[number](), setup.grades.get(number), setup.notes.get(number, ""))
        graded.append(Criterion(number, grade, detail))
    grade, detail = gate.ratio_and_size()
    graded.append(Criterion(5, grade, detail))
    gate.general_advisories()

    all_pass = all(criterion.grade == PASS for criterion in graded)
    worst = None
    if not blocks and all_pass:
        sizing = gate.sizing
        headline = f"TRADE VALID — {setup.direction.upper()} {sizing.contracts} {setup.instrument}"
        verdict = TRADE
        worst = gate.worst_fill()
    else:
        verdict = NO_TRADE
        if blocks:
            headline = f"NO TRADE — {blocks[0][1]}"
        elif gate.too_wide == "cap":
            headline = "NO TRADE — STOP TOO WIDE FOR RISK CAP"
        elif gate.too_wide == "daily":
            headline = "NO TRADE — STOP TOO WIDE FOR WHAT IS LEFT OF THE DAILY LIMIT"
        else:
            headline = "NO TRADE"

    return Decision(
        verdict=verdict,
        headline=headline,
        blocks=[sentence for _, _, sentence in blocks],
        criteria=graded,
        sizing=gate.sizing,
        costs=gate.costs,
        target_from=gate.target_from,
        advisories=gate.advisories,
        max_risk_cents=settings.max_risk_cents,
        phase=settings.phase,
        budget_cents=gate.budget,
        worst_fill=worst,
        day_left_cents=gate.day_left,
        cost_in_cap_cents=gate.cost_in_cap,
        setup_rejected=setup.setup != ALLOWED_SETUP,
    )


def render(decision: Decision) -> str:
    """The verdict as the co-pilot relays it: bold headline first."""
    lines = [f"**{decision.headline}**"]
    for block in decision.blocks:
        lines.append(f"BLOCKED: {block}.")
    for criterion in decision.criteria:
        lines.append(f"{criterion.number}. {criterion.name}: {criterion.grade} - {criterion.detail}")
    sizing, costs = decision.sizing, decision.costs
    if decision.is_trade and sizing is not None:
        inst = INSTRUMENTS[sizing.instrument]
        lines.append(
            f"Entry {price_str(sizing.entry, inst)} | Stop {price_str(sizing.stop, inst)} "
            f"({points_str(sizing.stop_ticks, inst)} pts, {usd_str(sizing.risk_per_contract_cents)} per contract) | "
            f"Target {price_str(sizing.target, inst)} (1:{ratio_floor(sizing.reward_to_risk)})")
        limit = usd_str(decision.max_risk_cents)
        if decision.budget_cents is not None and decision.budget_cents < decision.max_risk_cents:
            limit = f"{usd_str(decision.budget_cents)} left today (cap {usd_str(decision.max_risk_cents)})"
        lines.append(
            f"Size {sizing.contracts} {sizing.instrument}: {usd_str(sizing.total_risk_cents)} at risk, limit {limit}")
        if costs is not None:
            loss = sizing.contracts * (sizing.risk_per_contract_cents + costs.loss_cents)
            text = (f"If stopped out, with estimated costs: about -{usd_str(loss)} "
                    f"({r_str(Fraction(-loss, sizing.total_risk_cents))})")
            if costs.net_reward_to_risk is not None:
                text += f" | ratio after costs about 1:{ratio_floor(max(costs.net_reward_to_risk, Fraction(0)))}"
            lines.append(text)
        lines.append(
            f"+{BREAKEVEN_TRIGGER_R}R at {price_str(sizing.level(BREAKEVEN_TRIGGER_R), inst)}: move the stop to entry | "
            f"+2R {price_str(sizing.level(2), inst)} | +3R {price_str(sizing.level(3), inst)}")
        if decision.worst_fill is not None:
            lines.append(f"Worst acceptable fill {price_str(decision.worst_fill, inst)}: past it the trade no "
                         "longer fits 1:3 and the risk limit. Skip it.")
        lines.append("Place the hard stop with the entry order. No stop, no trade.")
    for advisory in decision.advisories:
        lines.append(f"Note: {advisory}.")
    return "\n".join(lines)


def _words(lines: List[str]) -> int:
    return sum(len(line.split()) for line in lines)


def render_brief(decision: Decision, footer: str = "") -> str:
    """The verdict in its market-hours form: the bold headline, then bullets
    only, inside BRIEF_WORD_BUDGET words. What does not fit is cut in this
    order: notes, the length of each reason, the reasons themselves, then all
    but the first block. The verdict, the numbers of the trade and the stop
    reminder are never cut."""
    head = [f"**{decision.headline}**"]
    blocks = [f"- BLOCKED: {block}." for block in decision.blocks]
    plan: List[str] = []
    reasons: List[str] = []
    closing: List[str] = []
    sizing = decision.sizing
    if decision.is_trade and sizing is not None:
        inst = INSTRUMENTS[sizing.instrument]
        limit = usd_str(decision.max_risk_cents)
        if decision.budget_cents is not None and decision.budget_cents < decision.max_risk_cents:
            limit = f"{usd_str(decision.budget_cents)} left today"
        plan.append(f"- Checklist: 5 of 5 PASS, 1:{ratio_floor(sizing.reward_to_risk)} to the target")
        plan.append(f"- Entry {price_str(sizing.entry, inst)} | Stop {price_str(sizing.stop, inst)} "
                    f"({points_str(sizing.stop_ticks, inst)} pts) | Target {price_str(sizing.target, inst)}")
        plan.append(f"- Size {sizing.contracts} {sizing.instrument}: {usd_str(sizing.total_risk_cents)} at risk, "
                    f"limit {limit}")
        if decision.worst_fill is not None:
            plan.append(f"- Skip any fill past {price_str(decision.worst_fill, inst)}")
        plan.append("- Place the hard stop with the entry order. No stop, no trade.")
        plan.append(f"- At +{BREAKEVEN_TRIGGER_R}R ({price_str(sizing.level(BREAKEVEN_TRIGGER_R), inst)}): "
                    "move the stop to entry")
    elif decision.setup_rejected:
        # "Reject all breakout and continuation trade ideas immediately": the
        # refusal stands alone, with no checklist to argue about.
        closing.append("- Do not take this trade.")
    else:
        failing = [criterion for criterion in decision.criteria if criterion.grade != PASS]
        reasons = [f"- {criterion.number}. {criterion.name}: {criterion.grade} - {criterion.detail}"
                   for criterion in failing]
        passed = [str(criterion.number) for criterion in decision.criteria if criterion.grade == PASS]
        if passed:
            closing.append(f"- PASS: {', '.join(passed)}")
        closing.append("- Do not take this trade.")
    notes = [] if decision.setup_rejected else [f"- Note: {advisory}." for advisory in decision.advisories]
    tail = [f"- {footer}"] if footer else []
    dropped_notes = dropped_blocks = 0

    def lines() -> List[str]:
        more = []
        if dropped_blocks:
            more.append(f"- {dropped_blocks} more block(s) in the detail.")
        if dropped_notes:
            more.append(f"- {dropped_notes} more note(s) in the detail.")
        return head + blocks + plan + reasons + closing + notes + more + tail

    def over() -> int:
        return _words(lines()) - BRIEF_WORD_BUDGET

    while notes and over() > 0:
        notes.pop()
        dropped_notes += 1
    while over() > 0:
        index = max(range(len(reasons)), key=lambda i: len(reasons[i].split()), default=None)
        if index is None:
            break
        words = reasons[index].split()
        keep = max(8, len(words) - over() - 1)
        if keep + 1 >= len(words):
            break  # the cut line, with its "...", would be no shorter: cutting is done
        reasons[index] = " ".join(words[:keep]) + " ..."
    if over() > 0 and reasons:
        failing = [criterion for criterion in decision.criteria if criterion.grade != PASS]
        reasons = ["- Not passed: " + ", ".join(f"{c.number} {c.grade}" for c in failing)
                   + " (reasons in the detail)"]
    while over() > 0 and len(blocks) > 1:
        blocks.pop()
        dropped_blocks += 1
    if over() > 0 and blocks:
        # The block that stays can quote typed text (a release's name): cut it
        # to the words left, the way the reasons are cut.
        words = blocks[0].split()
        keep = max(6, len(words) - over() - 1)
        if keep + 1 < len(words):
            blocks[0] = " ".join(words[:keep]) + " ..."
    return "\n".join(lines())


def decision_payload(decision: Decision, setup: Setup) -> Dict:
    """The journal form of a decision: every input and every grade, as text."""
    inst = INSTRUMENTS[setup.instrument]

    def price(ticks: Optional[int]) -> Optional[str]:
        return None if ticks is None else price_str(ticks, inst)

    inputs = {
        name: price(getattr(setup, name))
        for name in ("entry", "stop", "target", "impulse_from", "impulse_to", "swing", "trigger",
                     "trigger_open", "trigger_high", "trigger_low", "trigger_close",
                     "break_level", "shift_extreme")
        if getattr(setup, name) is not None
    }
    if setup.zone_id:
        inputs["zone"] = setup.zone_id
    payload = {
        "verdict": decision.verdict,
        "headline": decision.headline,
        "direction": setup.direction,
        "instrument": setup.instrument,
        "setup": setup.setup,
        "phase": decision.phase,
        "max_risk": decision.max_risk_cents,
        "budget": decision.budget_cents,
        "inputs": inputs,
        "grades_given": {str(number): grade for number, grade in sorted(setup.grades.items())},
        "notes": {str(number): note for number, note in sorted(setup.notes.items()) if note},
        "problems": dict(setup.problems),
        "blocks": list(decision.blocks),
        "criteria": [
            {"n": criterion.number, "grade": criterion.grade, "detail": criterion.detail}
            for criterion in decision.criteria
        ],
        "advisories": list(decision.advisories),
        "target_from": decision.target_from,
    }
    sizing = decision.sizing
    if sizing is not None:
        payload["sizing"] = {
            "entry": price(sizing.entry),
            "stop": price(sizing.stop),
            "target": price(sizing.target),
            "stop_ticks": sizing.stop_ticks,
            "reward_ticks": sizing.reward_ticks,
            "risk_per_contract": sizing.risk_per_contract_cents,
            "contracts": sizing.contracts,
            "total_risk": sizing.total_risk_cents,
            "worst_fill": price(decision.worst_fill),
        }
        if sizing.cost_in_risk_cents:
            payload["sizing"]["cost_in_risk"] = sizing.cost_in_risk_cents
        if decision.day_left_cents is not None:
            payload["sizing"]["day_left"] = decision.day_left_cents
        if decision.cost_in_cap_cents is not None:
            payload["sizing"]["cost_in_cap"] = decision.cost_in_cap_cents
    return payload
