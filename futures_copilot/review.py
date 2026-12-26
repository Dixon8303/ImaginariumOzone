"""What the journal says about the plan and about the trader.

The plan's own standard for a market edge is tested expectancy, drawdown and
sample size. This module reports those and refuses to call a small or
ambiguous sample an edge.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
from typing import Dict, List, Optional, Tuple

from .config import (
    BOOTSTRAP_RESAMPLES,
    BOOTSTRAP_SEED,
    GRADES,
    MIN_SAMPLE_FOR_EDGE,
    MIN_SAMPLE_FOR_READ,
    PROPOSED_MILESTONES,
    WEEKLY_SETUPS_EXPECTED,
)
from .sizing import favour
from .state import Trade
from .ticks import r_str, usd_str

# Exits that were stop orders, so the fill can be compared with the stop price.
STOP_EXIT_REASONS = ("stop", "breakeven", "trail")


@dataclass
class Stats:
    label: str
    closed: int = 0
    still_open: int = 0
    unmeasured: int = 0  # closed, but with no risk to measure R against
    wins: int = 0
    losses: int = 0
    scratches: int = 0
    breakeven_exits: int = 0  # closed by the stop after it was moved to entry
    total_r: Fraction = Fraction(0)
    expectancy_r: Optional[Fraction] = None
    stdev_r: Optional[float] = None
    lower_bound_r: Optional[float] = None  # one-sided 95% bound on the mean
    profit_factor: Optional[Fraction] = None
    max_drawdown_r: Fraction = Fraction(0)
    longest_losing_run: int = 0
    net_cents: int = 0
    adherent: int = 0
    non_adherent: int = 0
    unreviewed: int = 0
    expectancy_adherent: Optional[Fraction] = None
    expectancy_non_adherent: Optional[Fraction] = None
    by_grade: Dict[str, Tuple[int, Fraction]] = field(default_factory=dict)
    violations: Dict[str, int] = field(default_factory=dict)
    voided_broken: int = 0  # voided trades that had broken a rule; counted as not adherent
    weeks: int = 0
    busy_weeks: int = 0  # weeks with more trades than the plan expects
    # Measured friction, in ticks lost (a negative number is a better fill).
    entry_slip: List[int] = field(default_factory=list)
    stop_slip: List[int] = field(default_factory=list)
    fee_cents: int = 0
    fee_contracts: int = 0  # contracts on the trades that recorded fees

    @property
    def adherence(self) -> Optional[Fraction]:
        judged = self.adherent + self.non_adherent
        return Fraction(self.adherent, judged) if judged else None

    @property
    def verdict(self) -> str:
        if self.closed == 0:
            return "NO CLOSED TRADES"
        if self.closed < MIN_SAMPLE_FOR_READ:
            return (f"INSUFFICIENT SAMPLE: {self.closed} of the {MIN_SAMPLE_FOR_READ} trades needed "
                    "before these numbers mean anything")
        if self.expectancy_r is None or self.expectancy_r <= 0:
            return "NO EDGE SHOWN: the average trade is flat or negative"
        if self.lower_bound_r is None or self.lower_bound_r <= 0:
            return ("EDGE NOT ESTABLISHED: the average is positive, but a trader with no edge "
                    "shows this result often")
        if self.closed < MIN_SAMPLE_FOR_EDGE:
            return (f"PROMISING, NOT ESTABLISHED: the lower bound is above zero on {self.closed} trades; "
                    f"{MIN_SAMPLE_FOR_EDGE} are needed")
        return f"POSITIVE EXPECTANCY SUPPORTED on {self.closed} trades (95% lower bound above zero)"


def _mean(values: List[Fraction]) -> Optional[Fraction]:
    return sum(values, Fraction(0)) / len(values) if values else None


def lower_bound(values: List[Fraction]) -> Optional[float]:
    """One-sided 95% bootstrap lower bound on the mean. The outcomes are
    skewed (many small losses, a few large wins), so the bound is resampled
    rather than taken from a normal approximation."""
    if len(values) < 2:
        return None
    numbers = [float(value) for value in values]
    rng = random.Random(BOOTSTRAP_SEED)
    count = len(numbers)
    means = sorted(sum(rng.choices(numbers, k=count)) / count for _ in range(BOOTSTRAP_RESAMPLES))
    return means[int(0.05 * BOOTSTRAP_RESAMPLES)]


def compute_stats(trades: List[Trade], label: str, voided: Optional[List] = None) -> Stats:
    """`voided` are trades whose entry was voided after they broke a rule:
    each counts as one trade that did not follow the plan, with no result."""
    stats = Stats(label=label)
    ordered = sorted(trades, key=lambda trade: trade.order)
    measured: List[Tuple[Trade, Fraction]] = []

    for trade in ordered:
        if trade.is_open():
            stats.still_open += 1
            continue
        stats.net_cents += trade.realized_cents()
        for flag in trade.violations:
            stats.violations[flag] = stats.violations.get(flag, 0) + 1
        # A fill before the trigger broke is an early entry, not slippage: it
        # would teach the cost settings a price no order at the break can get.
        if trade.approved and trade.planned_entry is not None and "entry_before_break" not in trade.violations:
            stats.entry_slip.append(
                favour(trade.direction, trade.entry) - favour(trade.direction, trade.planned_entry))
        for fill in trade.exits:
            resting = trade.stop_at(fill.at)
            if fill.reason in STOP_EXIT_REASONS and resting is not None:
                stats.stop_slip.append(
                    favour(trade.direction, resting) - favour(trade.direction, fill.price))
        fees = sum(fill.fees_cents for fill in trade.exits)
        if fees:
            stats.fee_cents += fees
            stats.fee_contracts += trade.contracts
        multiple = trade.r_multiple
        if multiple is None:
            stats.unmeasured += 1
            continue
        measured.append((trade, multiple))

    stats.closed = len(measured)
    values = [multiple for _, multiple in measured]
    stats.total_r = sum(values, Fraction(0))
    stats.expectancy_r = _mean(values)
    stats.lower_bound_r = lower_bound(values)
    if len(values) >= 2:
        mean = float(stats.expectancy_r)
        stats.stdev_r = (sum((float(v) - mean) ** 2 for v in values) / (len(values) - 1)) ** 0.5

    gains = sum((v for v in values if v > 0), Fraction(0))
    pains = -sum((v for v in values if v < 0), Fraction(0))
    if pains > 0:
        stats.profit_factor = gains / pains

    equity = peak = Fraction(0)
    run = 0
    for trade, multiple in measured:
        outcome = trade.outcome
        if outcome == "win":
            stats.wins += 1
            run = 0
        elif outcome == "loss":
            stats.losses += 1
            run += 1
            stats.longest_losing_run = max(stats.longest_losing_run, run)
        else:
            stats.scratches += 1
            run = 0
        if trade.exits and trade.exits[-1].reason == "breakeven":
            stats.breakeven_exits += 1
        equity += multiple
        peak = max(peak, equity)
        stats.max_drawdown_r = max(stats.max_drawdown_r, peak - equity)

    followed = [m for trade, m in measured if trade.adherent is True]
    broken = [m for trade, m in measured if trade.adherent is False]
    stats.adherent, stats.non_adherent = len(followed), len(broken)
    for gone in voided or []:
        stats.voided_broken += 1
        stats.non_adherent += 1
        for flag in gone.violations:
            stats.violations[flag] = stats.violations.get(flag, 0) + 1
    stats.unreviewed = len(measured) - len(followed) - len(broken)
    stats.expectancy_adherent, stats.expectancy_non_adherent = _mean(followed), _mean(broken)

    for grade in GRADES:
        graded = [m for trade, m in measured if trade.review and trade.review.get("grade") == grade]
        if graded:
            stats.by_grade[grade] = (len(graded), _mean(graded))

    per_week: Dict[Tuple[int, int], int] = {}
    for trade in ordered:
        week = date.fromisoformat(trade.session_date).isocalendar()[:2]
        per_week[week] = per_week.get(week, 0) + 1
    stats.weeks = len(per_week)
    stats.busy_weeks = sum(1 for count in per_week.values() if count > WEEKLY_SETUPS_EXPECTED[1])
    return stats


def _pct(value: Optional[Fraction]) -> str:
    return "n/a" if value is None else f"{float(value) * 100:.0f}%"


def _r(value: Optional[Fraction]) -> str:
    return "n/a" if value is None else r_str(value)


def render_stats(stats: Stats) -> str:
    lines = [f"{stats.label}: {stats.verdict}"]
    if stats.closed == 0 and not stats.still_open and not stats.unmeasured and not stats.voided_broken:
        return lines[0]
    lines.append(
        f"  Trades {stats.closed} closed ({stats.wins} win, {stats.scratches} scratch, {stats.losses} loss)"
        + (f", {stats.still_open} open" if stats.still_open else "")
        + (f", {stats.unmeasured} with no risk recorded" if stats.unmeasured else ""))
    if stats.closed:
        bound = "n/a" if stats.lower_bound_r is None else f"{stats.lower_bound_r:+.2f}R"
        spread = "n/a" if stats.stdev_r is None else f"{stats.stdev_r:.2f}R"
        factor = "n/a" if stats.profit_factor is None else f"{float(stats.profit_factor):.2f}"
        lines.append(
            f"  Expectancy {_r(stats.expectancy_r)} per trade | 95% lower bound {bound} | "
            f"spread {spread} | total {_r(stats.total_r)} | net {usd_str(stats.net_cents)}")
        lines.append(
            f"  Max drawdown {float(stats.max_drawdown_r):.2f}R | longest losing run {stats.longest_losing_run} | "
            f"profit factor {factor} | stopped at breakeven {stats.breakeven_exits}")
        lines.append(
            f"  Rule adherence {_pct(stats.adherence)} ({stats.adherent} yes, {stats.non_adherent} no, "
            f"{stats.unreviewed} not reviewed) | by the rules {_r(stats.expectancy_adherent)} | "
            f"off the rules {_r(stats.expectancy_non_adherent)}")
        if stats.by_grade:
            grades = ", ".join(f"{grade}: {count} at {_r(mean)}" for grade, (count, mean) in stats.by_grade.items())
            lines.append(f"  By setup grade: {grades}")
    if stats.violations:
        found = ", ".join(f"{name} x{count}" for name, count in sorted(stats.violations.items()))
        lines.append(f"  Recorded violations: {found}")
    if stats.voided_broken:
        lines.append(f"  Voided trades that had broken a rule: {stats.voided_broken}. Each counts as not adherent: "
                     "a void does not clear a broken rule.")
    measured = []
    if stats.entry_slip:
        mean = sum(stats.entry_slip) / len(stats.entry_slip)
        measured.append(f"entry slippage {mean:+.2f} ticks over {len(stats.entry_slip)} fill(s)")
    if stats.stop_slip:
        mean = sum(stats.stop_slip) / len(stats.stop_slip)
        measured.append(f"stop-exit slippage {mean:+.2f} ticks over {len(stats.stop_slip)} fill(s)")
    if stats.fee_contracts:
        per = (2 * stats.fee_cents + stats.fee_contracts) // (2 * stats.fee_contracts)
        measured.append(f"fees {usd_str(per)} per contract round trip")
    if measured:
        lines.append("  Measured costs: " + " | ".join(measured)
                     + " (set slippage_ticks and the commission settings from these)")
    if stats.weeks:
        lines.append(
            f"  Weeks traded {stats.weeks}; weeks above {WEEKLY_SETUPS_EXPECTED[1]} trades: {stats.busy_weeks}")
    return "\n".join(lines)


def milestone_report(phase: str, stats: Stats, replay: Optional[Stats] = None) -> List[str]:
    """Progress against the PROPOSED scaling milestones for this phase.
    `replay` is the bar-replay practice sample, where a milestone asks for one."""
    target = PROPOSED_MILESTONES.get(phase)
    if target is None:
        return [f"Phase {phase}: no further milestone."]

    def line(ok: bool, text: str) -> str:
        return f"  [{'met' if ok else 'not met'}] {text}"

    adherence = stats.adherence
    rows = [
        line(stats.closed >= target["min_trades"],
             f"closed trades in this phase: {stats.closed} of {target['min_trades']}"),
        line(adherence is not None and adherence >= target["min_adherence"],
             f"rule adherence: {_pct(adherence)} of {_pct(target['min_adherence'])}"),
        line(stats.closed > 0 and stats.max_drawdown_r <= target["max_drawdown_r"],
             (f"max drawdown: {float(stats.max_drawdown_r):.2f}R" if stats.closed else "max drawdown: n/a")
             + f", limit {target['max_drawdown_r']}R"),
    ]
    met = [stats.closed >= target["min_trades"],
           adherence is not None and adherence >= target["min_adherence"],
           stats.closed > 0 and stats.max_drawdown_r <= target["max_drawdown_r"]]
    if target["require_lower_bound_above_zero"]:
        ok = stats.lower_bound_r is not None and stats.lower_bound_r > 0
        bound = "n/a" if stats.lower_bound_r is None else f"{stats.lower_bound_r:+.2f}R"
        rows.append(line(ok, f"95% lower bound on expectancy above zero: {bound}"))
        met.append(ok)
    else:
        ok = stats.expectancy_r is not None and stats.expectancy_r > 0
        rows.append(line(ok, f"expectancy above zero: {_r(stats.expectancy_r)}"))
        met.append(ok)
    wanted = target.get("min_replay_trades", 0)
    if wanted:
        closed = replay.closed if replay is not None else 0
        bound_value = replay.lower_bound_r if replay is not None else None
        ok = closed >= wanted and bound_value is not None and bound_value > 0
        bound = "n/a" if bound_value is None else f"{bound_value:+.2f}R"
        rows.append(line(ok, f"replay sample: {closed} of {wanted} closed trades, "
                             f"95% lower bound on expectancy above zero: {bound}"))
        met.append(ok)
    verdict = "ELIGIBLE to propose" if all(met) else "NOT ELIGIBLE for"
    head = (f"Phase {phase} -> {target['next']}: {verdict} the move "
            "(proposed milestones; the trader has not adopted them, and moving phase is always the trader's call)")
    return [head] + rows
