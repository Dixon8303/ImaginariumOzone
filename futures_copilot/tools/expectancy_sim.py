"""What the plan's payoff shape does to a sample of trades.

The numbers behind the proposed scaling milestones and the "how many trades
before the results mean anything" section of PLAYBOOK.md. Run it to reproduce
them:

    python3 -m futures_copilot.tools.expectancy_sim

The model is deliberately plain. Every trade risks 1R. The stop goes to entry
at +1R and the target is +3R, so a trade ends at +3R (win), 0R (scratch) or
-1R (loss). Costs are left out. A trader with no edge is a coin flip at every
step: half the trades lose before +1R, and a third of the rest reach +3R,
which gives win 1/6, scratch 1/3, loss 1/2 and an expectancy of zero. An edge
is modelled by keeping the scratch share at 1/3 and moving trades from the
loss column to the win column.

This is a model, not a market. It says how much of what a trader sees over
30 or 100 trades is luck. It says nothing about whether this plan has an edge.
"""

from __future__ import annotations

import argparse
import math
import random
from typing import Dict, List, Sequence, Tuple

WIN_R, SCRATCH_R, LOSS_R = 3, 0, -1
SCRATCH_SHARE = 1 / 3
Z_95_ONE_SIDED = 1.6449
Z_BY_POWER = {0.5: 0.0, 0.8: 0.8416}


def mix(edge: float) -> Tuple[float, float, float]:
    """(win, scratch, loss) probabilities with the given expectancy in R."""
    # win + loss = 2/3 and 3*win - loss = edge
    win = (edge + (1 - SCRATCH_SHARE)) / (WIN_R - LOSS_R)
    loss = (1 - SCRATCH_SHARE) - win
    if not (0 <= win <= 1 and 0 <= loss <= 1):
        raise ValueError(f"an edge of {edge}R does not fit this payoff shape")
    return win, SCRATCH_SHARE, loss


def spread(edge: float) -> float:
    """Standard deviation of one trade's result, in R."""
    win, _, loss = mix(edge)
    second_moment = win * WIN_R ** 2 + loss * LOSS_R ** 2
    return math.sqrt(second_moment - edge ** 2)


def one_run(trades: int, win: float, scratch: float, rng: random.Random) -> Tuple[int, int, int, float]:
    """(total R, worst drawdown in R, longest losing run, sum of squares)."""
    total = peak = drawdown = losing = longest = 0
    squares = 0.0
    for _ in range(trades):
        draw = rng.random()
        if draw < win:
            total += WIN_R
            squares += WIN_R ** 2
            losing = 0
        elif draw < win + scratch:
            losing = 0
        else:
            total += LOSS_R
            squares += LOSS_R ** 2
            losing += 1
            longest = max(longest, losing)
        peak = max(peak, total)
        drawdown = max(drawdown, peak - total)
    return total, drawdown, longest, squares


def percentile(values: Sequence[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


def sample_table(edges: Sequence[float], sizes: Sequence[int], trials: int, rng: random.Random) -> List[Dict]:
    rows = []
    for edge in edges:
        win, scratch, loss = mix(edge)
        for trades in sizes:
            runs = [one_run(trades, win, scratch, rng) for _ in range(trials)]
            totals = [run[0] for run in runs]
            drawdowns = [run[1] for run in runs]
            losing_runs = [run[2] for run in runs]
            rows.append({
                "edge": edge,
                "trades": trades,
                "mix": (win, scratch, loss),
                "ahead": sum(total > 0 for total in totals) / trials,
                "behind": sum(total < 0 for total in totals) / trials,
                "looks_like_edge": sum(total / trades > 0.2 for total in totals) / trials,
                "dd_median": percentile(drawdowns, 0.5),
                "dd_p90": percentile(drawdowns, 0.9),
                "dd_p95": percentile(drawdowns, 0.95),
                "dd_10": sum(dd >= 10 for dd in drawdowns) / trials,
                "dd_12": sum(dd >= 12 for dd in drawdowns) / trials,
                "dd_20": sum(dd >= 20 for dd in drawdowns) / trials,
                "run_median": percentile(losing_runs, 0.5),
                "run_p95": percentile(losing_runs, 0.95),
            })
    return rows


def trades_needed(edge: float, power: float) -> int:
    """Trades before a one-sided 95% lower bound on the average clears zero
    with the given probability, by the usual sample-size formula."""
    z = Z_95_ONE_SIDED + Z_BY_POWER[power]
    return math.ceil((z * spread(edge) / edge) ** 2)


def weeks_at(trades: int, per_week: int) -> int:
    return math.ceil(trades / per_week)


def measured_power(edge: float, trades: int, trials: int, rng: random.Random) -> float:
    """Share of samples whose lower bound (mean - 1.645 standard errors) is
    above zero: the test the engine's `stats` command applies, in its
    textbook form."""
    win, scratch, _ = mix(edge)
    cleared = 0
    for _ in range(trials):
        total, _, _, squares = one_run(trades, win, scratch, rng)
        mean = total / trades
        variance = (squares - trades * mean ** 2) / (trades - 1)
        if variance > 0 and mean - Z_95_ONE_SIDED * math.sqrt(variance / trades) > 0:
            cleared += 1
    return cleared / trials


def hit_before(up: float, down: float, drift: float) -> float:
    """Chance a random walk with constant drift reaches +up before -down."""
    if abs(drift) < 1e-12:
        return down / (up + down)
    return (1 - math.exp(2 * drift * down)) / (math.exp(-2 * drift * up) - math.exp(2 * drift * down))


def breakeven_cost(drift: float) -> Tuple[float, float]:
    """(expectancy holding for +3R or -1R, expectancy with the stop moved to
    entry at +1R) under constant drift."""
    plain = WIN_R * hit_before(3, 1, drift) + LOSS_R * (1 - hit_before(3, 1, drift))
    to_one = hit_before(1, 1, drift)
    on_to_three = hit_before(2, 1, drift)
    with_rule = WIN_R * to_one * on_to_three + LOSS_R * (1 - to_one)
    return plain, with_rule


def report(trials: int, seed: int) -> str:
    rng = random.Random(seed)
    lines = [f"Payoff shape: +3R win, 0R scratch, -1R loss. {trials:,} simulated traders per row, seed {seed}.", ""]
    lines.append("1. What luck alone does (no costs)")
    for row in sample_table((0.0, 0.2, 0.4), (30, 100), trials, rng):
        win, scratch, loss = row["mix"]
        lines.append(
            f"  edge {row['edge']:+.2f}R, {row['trades']:3d} trades "
            f"(win {win:.3f} scratch {scratch:.3f} loss {loss:.3f}): "
            f"ahead {row['ahead']:.1%}, behind {row['behind']:.1%}, average above +0.20R {row['looks_like_edge']:.1%} | "
            f"worst drawdown median {row['dd_median']:.0f}R, 90th pct {row['dd_p90']:.0f}R, 95th pct {row['dd_p95']:.0f}R | "
            f"drawdown of 10R+ {row['dd_10']:.1%}, 12R+ {row['dd_12']:.1%}, 20R+ {row['dd_20']:.1%} | "
            f"longest losing run median {row['run_median']:.0f}, 95th pct {row['run_p95']:.0f}")
    lines.append("")
    lines.append("2. Trades needed before a 95% lower bound on the average clears zero")
    power_trials = max(2000, trials // 10)
    for edge in (0.2, 0.3, 0.5):
        parts = []
        for power in (0.5, 0.8):
            needed = trades_needed(edge, power)
            article = "an" if f"{power:.0%}".startswith("8") else "a"
            parts.append(f"{needed} trades for {article} {power:.0%} chance "
                         f"(simulated: {measured_power(edge, needed, power_trials, rng):.0%}; "
                         f"{weeks_at(needed, 2)} weeks at 2 trades a week)")
        lines.append(f"  true edge {edge:+.2f}R: " + "; ".join(parts))
    lines.append("")
    lines.append("3. What the break-even rule costs if price drifts at a constant rate")
    for drift in (0.05, 0.1, 0.2):
        plain, with_rule = breakeven_cost(drift)
        lines.append(f"  hold for +3R or -1R: {plain:+.3f}R per trade | stop to entry at +1R: {with_rule:+.3f}R "
                     f"({with_rule / plain:.0%} of it)")
    return "\n".join(lines)


def main(argv: Sequence[str] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--trials", type=int, default=200_000, help="simulated traders per row")
    parser.add_argument("--seed", type=int, default=12345)
    args = parser.parse_args(argv)
    if args.trials < 100:
        parser.error("--trials must be 100 or more")
    print(report(args.trials, args.seed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
