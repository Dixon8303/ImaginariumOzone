"""What the journal is allowed to claim about an edge.

These tests build closed trades directly, so a hundred of them cost nothing.
Each is a one-contract MES short that risked 20 ticks ($25), so a result of
r times the risk is an exit r x 20 ticks from the entry.
"""

from datetime import datetime, timedelta, timezone
from fractions import Fraction

import pytest

from futures_copilot.config import PROPOSED_MILESTONES
from futures_copilot.review import compute_stats, lower_bound, milestone_report, render_stats
from futures_copilot.state import Fill, Trade

FIRST_MONDAY = datetime(2026, 1, 5, 15, 0, tzinfo=timezone.utc)
ENTRY, RISK_TICKS = 28000, 20


def closed(index: int, r, *, adherence="Y", grade="A", flags=(), reason="target", mode="live",
           phase="DEMO", planned=None, exit_ticks=None, fees=0, per_week=2) -> Trade:
    opened = FIRST_MONDAY + timedelta(days=7 * (index // per_week), hours=index % per_week)
    trade = Trade(
        trade_id=f"T-{index:04d}", record_id=f"N-{index:04d}", mode=mode, phase=phase,
        session_date=opened.date().isoformat(), instrument="MES", direction="short", contracts=1,
        entry=ENTRY, initial_stop=ENTRY + RISK_TICKS, stop=ENTRY + RISK_TICKS, target=ENTRY - 3 * RISK_TICKS,
        approved=True, check_id=f"C-{index:04d}", opened_at=opened, max_risk_cents=5000,
        flags=list(flags), planned_entry=planned,
    )
    price = exit_ticks if exit_ticks is not None else ENTRY - int(Fraction(r) * RISK_TICKS)
    trade.exits.append(Fill(record_id=f"X-{index:04d}", contracts=1, price=price,
                            at=opened + timedelta(minutes=10), fees_cents=fees, reason=reason))
    if adherence:
        trade.review = {"grade": grade, "adherence": adherence}
    return trade


def sample(results, **kwargs):
    return [closed(index, r, **kwargs) for index, r in enumerate(results)]


def wins_and_losses(wins: int, losses: int, scratches: int = 0):
    """Spread evenly, so the equity curve has no long run in it."""
    results = [3] * wins + [-1] * losses + [0] * scratches
    assert len(results) % 7, "a stride of 7 only visits every trade when the count is not a multiple of 7"
    return [results[(index * 7) % len(results)] for index in range(len(results))]


# --- the arithmetic ------------------------------------------------------------------


def test_expectancy_drawdown_and_runs_on_a_known_sequence():
    stats = compute_stats(sample([3, -1, -1, -1, 0, -1, 3]), "known")
    assert (stats.closed, stats.wins, stats.scratches, stats.losses) == (7, 2, 1, 4)
    assert stats.total_r == 2 and stats.expectancy_r == Fraction(2, 7)
    assert stats.max_drawdown_r == 4  # from +3 down to -1
    assert stats.longest_losing_run == 3  # the scratch breaks the run
    assert stats.profit_factor == Fraction(6, 4)
    assert stats.net_cents == 5000  # 2R at $25 a risk
    text = render_stats(stats)
    assert "Trades 7 closed (2 win, 1 scratch, 4 loss)" in text
    assert "Expectancy +0.29R per trade" in text and "total +2.00R | net $50.00" in text
    assert "Max drawdown 4.00R | longest losing run 3 | profit factor 1.50" in text


def test_a_trade_with_no_losses_has_no_profit_factor():
    stats = compute_stats(sample([3, 3]), "wins only")
    assert stats.profit_factor is None and "profit factor n/a" in render_stats(stats)


def test_open_trades_are_counted_apart():
    trades = sample([3, -1])
    still_open = closed(2, 0)
    still_open.exits.clear()
    stats = compute_stats(trades + [still_open], "one open")
    assert (stats.closed, stats.still_open) == (2, 1)
    assert "Trades 2 closed (1 win, 0 scratch, 1 loss), 1 open" in render_stats(stats)


def test_the_lower_bound_is_repeatable_and_needs_two_trades():
    values = [Fraction(r) for r in wins_and_losses(10, 20)]
    assert lower_bound(values) == lower_bound(values)  # seeded: the same journal gives the same answer
    assert lower_bound(values) < float(sum(values) / len(values))
    assert lower_bound(values[:1]) is None and lower_bound([]) is None


def test_stopped_at_breakeven_is_counted():
    stats = compute_stats(sample([0, 0], reason="breakeven") + [closed(2, 3)], "be")
    assert stats.breakeven_exits == 2 and "stopped at breakeven 2" in render_stats(stats)


# --- how much the sample is allowed to say -----------------------------------------------


@pytest.mark.parametrize("trades, verdict", [
    ([], "NO CLOSED TRADES"),
    (sample([3] * 29), "INSUFFICIENT SAMPLE: 29 of the 30 trades needed before these numbers mean anything"),
    (sample(wins_and_losses(5, 25)), "NO EDGE SHOWN: the average trade is flat or negative"),
    (sample(wins_and_losses(6, 17, 7)), "EDGE NOT ESTABLISHED: the average is positive, but a trader with no edge "
                                        "shows this result often"),
    (sample(wins_and_losses(20, 20)), "PROMISING, NOT ESTABLISHED: the lower bound is above zero on 40 trades; "
                                      "100 are needed"),
    (sample(wins_and_losses(50, 50)), "POSITIVE EXPECTANCY SUPPORTED on 100 trades (95% lower bound above zero)"),
])
def test_the_verdict_never_outruns_the_sample(trades, verdict):
    assert compute_stats(trades, "x").verdict == verdict


def test_thirty_winners_in_a_row_are_still_not_an_edge():
    stats = compute_stats(sample([3] * 30), "hot streak")
    assert stats.verdict.startswith("PROMISING, NOT ESTABLISHED")


def test_a_flat_average_is_no_edge():
    stats = compute_stats(sample(wins_and_losses(10, 30)), "flat")  # 10 x +3R and 30 x -1R
    assert stats.expectancy_r == 0 and stats.verdict.startswith("NO EDGE SHOWN")


# --- rule adherence ------------------------------------------------------------------------


def test_adherence_comes_from_the_journal_before_the_review():
    trades = [
        closed(0, 3, adherence="Y"),
        closed(1, -1, adherence="N"),
        closed(2, 3, adherence="Y", flags=["unapproved"]),  # the review says Y, the journal says otherwise
        closed(3, -1, adherence=None),
    ]
    stats = compute_stats(trades, "mixed")
    assert (stats.adherent, stats.non_adherent, stats.unreviewed) == (1, 2, 1)
    assert stats.adherence == Fraction(1, 3)
    assert stats.expectancy_adherent == 3 and stats.expectancy_non_adherent == 1
    assert stats.violations == {"unapproved": 1}
    text = render_stats(stats)
    assert "Rule adherence 33% (1 yes, 2 no, 1 not reviewed) | by the rules +3.00R | off the rules +1.00R" in text
    assert "Recorded violations: unapproved x1" in text


def test_results_by_setup_grade():
    trades = sample([3, -1], grade="A") + [closed(2, -1, grade="C")]
    stats = compute_stats(trades, "grades")
    assert stats.by_grade == {"A": (2, Fraction(1)), "C": (1, Fraction(-1))}
    assert "By setup grade: A: 2 at +1.00R, C: 1 at -1.00R" in render_stats(stats)


def test_weeks_with_more_trades_than_the_plan_expects():
    stats = compute_stats(sample([0] * 8, per_week=4), "busy")
    assert (stats.weeks, stats.busy_weeks) == (2, 2)
    assert compute_stats(sample([0] * 6, per_week=3), "normal").busy_weeks == 0


# --- measured costs ------------------------------------------------------------------------------


def test_slippage_and_fees_are_measured_from_the_fills():
    on_plan = closed(0, 3, planned=ENTRY)
    slipped_in = closed(1, 3, planned=ENTRY + 1)  # a short filled one tick below the plan
    stopped = closed(2, -1, reason="stop", exit_ticks=ENTRY + RISK_TICKS + 1, fees=250)  # one tick past the stop
    stats = compute_stats([on_plan, slipped_in, stopped], "costs")
    assert stats.entry_slip == [0, 1] and stats.stop_slip == [1]
    assert (stats.fee_cents, stats.fee_contracts) == (250, 1)
    text = render_stats(stats)
    assert ("Measured costs: entry slippage +0.50 ticks over 2 fill(s) | stop-exit slippage +1.00 ticks over "
            "1 fill(s) | fees $2.50 per contract round trip") in text


def test_a_stop_exit_is_measured_against_the_stop_in_force():
    trade = closed(0, 0, reason="breakeven", exit_ticks=ENTRY + 2)  # stopped two ticks past the entry
    trade.stop_moves.append((trade.opened_at + timedelta(minutes=5), ENTRY))  # the stop was at the entry by then
    assert compute_stats([trade], "be").stop_slip == [2]


def test_a_target_exit_is_not_a_stop_fill():
    assert compute_stats(sample([3]), "target").stop_slip == []


# --- the proposed scaling milestones ----------------------------------------------------------------


def report(phase, forward, practice=None):
    replay = compute_stats(practice, "replay") if practice is not None else None
    return milestone_report(phase, compute_stats(forward, "forward"), replay)


def test_thirty_demo_trades_alone_do_not_open_the_live_account():
    lines = report("DEMO", sample(wins_and_losses(20, 10)))
    assert lines[0].startswith("Phase DEMO -> LIVE_MICRO: NOT ELIGIBLE for the move (proposed milestones;")
    assert "  [met] closed trades in this phase: 30 of 30" in lines
    assert "  [met] rule adherence: 100% of 90%" in lines
    assert "  [not met] replay sample: 0 of 100 closed trades, 95% lower bound on expectancy above zero: n/a" in lines


def test_demo_passes_with_a_tested_replay_sample_and_a_clean_forward_sample():
    lines = report("DEMO", sample(wins_and_losses(20, 10)), sample(wins_and_losses(50, 50), mode="replay"))
    assert lines[0].startswith("Phase DEMO -> LIVE_MICRO: ELIGIBLE to propose the move")
    assert all(line.startswith("  [met]") for line in lines[1:])
    assert "the trader has not adopted them, and moving phase is always the trader's call" in lines[0]


def test_a_replay_sample_with_no_edge_does_not_count():
    lines = report("DEMO", sample(wins_and_losses(20, 10)), sample(wins_and_losses(25, 75), mode="replay"))
    assert lines[0].startswith("Phase DEMO -> LIVE_MICRO: NOT ELIGIBLE")
    assert any(line.startswith("  [not met] replay sample: 100 of 100 closed trades") for line in lines)


@pytest.mark.parametrize("problem, forward", [
    ("adherence", sample(wins_and_losses(20, 10), adherence="N")),
    ("expectancy", sample(wins_and_losses(0, 3, 27))),
    ("drawdown", sample([3] * 10 + [-1] * 13 + [3] * 7)),
    ("sample", sample(wins_and_losses(20, 9))),
])
def test_each_demo_milestone_can_fail_on_its_own(problem, forward):
    lines = report("DEMO", forward, sample(wins_and_losses(50, 50), mode="replay"))
    assert lines[0].startswith("Phase DEMO -> LIVE_MICRO: NOT ELIGIBLE")
    failed = [line for line in lines[1:] if line.startswith("  [not met]")]
    assert len(failed) == 1, lines
    assert {"adherence": "rule adherence", "expectancy": "expectancy above zero",
            "drawdown": "max drawdown: 13.00R, limit 12R", "sample": "closed trades"}[problem] in failed[0]


def test_the_step_to_the_e_mini_needs_the_statistics_on_real_trades():
    promising = report("LIVE_MICRO", sample(wins_and_losses(20, 20), phase="LIVE_MICRO"))
    assert promising[0].startswith("Phase LIVE_MICRO -> LIVE_EMINI: NOT ELIGIBLE")
    assert "  [not met] closed trades in this phase: 40 of 100" in promising
    assert not any("replay sample" in line for line in promising)

    proven = report("LIVE_MICRO", sample(wins_and_losses(50, 50), phase="LIVE_MICRO"))
    assert proven[0].startswith("Phase LIVE_MICRO -> LIVE_EMINI: ELIGIBLE to propose the move")
    assert any(line.startswith("  [met] 95% lower bound on expectancy above zero: +") for line in proven)
    assert report("LIVE_EMINI", []) == ["Phase LIVE_EMINI: no further milestone."]


def test_no_trades_means_nothing_is_met():
    lines = report("DEMO", [])
    assert "  [not met] closed trades in this phase: 0 of 30" in lines
    assert "  [not met] rule adherence: n/a of 90%" in lines
    assert "  [not met] max drawdown: n/a, limit 12R" in lines
    assert "  [not met] expectancy above zero: n/a" in lines


def test_the_drawdown_limits_leave_room_for_a_real_edge():
    # A trader with a real +0.20R edge meets an 11R drawdown inside 30 trades and
    # a 19R drawdown inside 100 about one time in twenty (see config.py).
    assert PROPOSED_MILESTONES["DEMO"]["max_drawdown_r"] >= 11
    assert PROPOSED_MILESTONES["LIVE_MICRO"]["max_drawdown_r"] >= 19
