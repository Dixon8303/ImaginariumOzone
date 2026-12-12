"""H-30, H-31 and H-32 — registered in docs/PREREGISTERED.md on
2026-12-12, BEFORE this module or the backtester switches it uses
existed; the registration commit precedes the implementation commit
(git history is the timestamp). Every constant below is frozen by those
entries; read them before changing anything here.

H-30 asks whether the doctrine's validation survives a stop that is
live on the ENTRY day. `run_backtest` has always skipped that day's
bar, so no historical trade could be stopped out on the day it was
bought, while the live account was, twice in 24 trades.

H-31 asks whether letting winners run (a 10-bar-low trailing stop, no
target, 60-session cap) beats the adopted +3R / 15-bar exit on the same
entries. H-32 asks whether a stop no closer than 2 x ATR14 earns more
per trade than the doctrine's stop.

All three are judged NET of costs, out of sample, on the live scanner's
own signals (`detect_all` with active=None). H-30 keeps the house
per-year windows; H-31 and H-32 run one continuous backtest so that a
long hold is never cut off at a year end. This module decides nothing:
the verdicts are read against the registrations and recorded there.

    python -m mve.backfill --years 20 <tickers>
    python -m mve.realism_study

or Actions -> "RS Setup Study" -> Run workflow -> study: realism.
"""
from __future__ import annotations

import math
import os
from bisect import bisect_left, bisect_right

from .backtest import DATA_ROOT, run_backtest
from .expansion_study import coverage_check
from .robustness import REALISTIC_BPS
from .setups import ACTIVE_SETUPS, MAX_ENTRY_GAP
from .significance import T_SIGNIFICANT
from .store import DataStore
from .universe import BENCHMARK, UNIVERSE

REPORT_PATH = "docs/reports/realism_study.txt"

# ── frozen by the registrations ──────────────────────────────────────
LIVE = None                       # detect_all(active=None): the live path
UNFILTERED = tuple(ACTIVE_SETUPS)  # context: the H-26 baseline population
SECONDARY = ("H-24",)             # H-30 secondary, as 2026-09-02 ran it
RUNNER = dict(target_r=None, max_hold=60, trail_lookback=10)   # H-31
STOP_FLOOR_ATR = 2.0                                           # H-32
H30_MIN_TRADES = 50
H31_MIN_TRADES = 300
H32_MIN_TRADES = 300
MIN_WINDOW_TRADES = 10
H31_MARGIN_R = 0.05
H32_MARGIN_PCT = 0.20
CLEAN_BEFORE = "2021"             # H-31 clause 5: signalled 2009-2020
TEST_YEARS = tuple(range(2009, 2027))   # H-30: fixed now, 2009-2026
LAST_SIGNAL = "2026-12-31"        # no new signal after this
HISTORY_BY = "2007-01-31"         # the pull must begin on or before this
BASELINE = (2968, 0.123)          # docs/reports/h26_study.txt, gross
STOP_REASONS = ("stop", "gap_stop", "stop_day1")


# ── running the arms ─────────────────────────────────────────────────
def test_splits() -> list:
    """H-30's fixed test years as (train_start, train_end, test_start,
    test_end). Nothing is trained here, so only the test half is used."""
    return [(None, None, f"{y}-01-01", f"{y}-12-31") for y in TEST_YEARS]


def history_problem(store: DataStore) -> str | None:
    """The pull must reach back to HISTORY_BY (LAW 18): a later start
    leaves 2009 without the history its signals need."""
    bars = store.bars(BENCHMARK)
    if bars is None or bars.empty:
        return f"no {BENCHMARK} bars on disk"
    first = str(bars["trade_date"].min())
    if first > HISTORY_BY:
        return (f"{BENCHMARK} history starts {first}, after {HISTORY_BY}: "
                "re-run the backfill deeper (H-30, fixed test years)")
    return None


def _caches() -> dict:
    """One detection cache per population; arms of the same population
    share it (detection does not depend on how positions are managed)."""
    return {}


def walk(store: DataStore, splits: list, active, cache: dict | None = None,
         **kw) -> dict:
    """H-30's house windows: each test year run on its own; a position
    still open on its last bar is dropped (and counted)."""
    windows, counts = [], dict(thin=0, dropped=0, suspect=[])
    for _, _, test_start, test_end in splits:
        res = run_backtest(store, start=test_start, end=test_end,
                           active=active, max_gap_pct=MAX_ENTRY_GAP,
                           detect_cache=cache, **kw)
        windows.append((test_start[:4], list(res.trades)))
        counts["thin"] += res.thin_stop_signals
        counts["dropped"] += res.dropped_at_end
        counts["suspect"] += res.suspect_trades
    return dict(windows=windows, **counts)


def continuous(store: DataStore, splits: list, active,
               cache: dict | None = None, **kw) -> dict:
    """H-31/H-32's design: ONE run over the fixed test years, no new
    signal after the last; positions carry across year ends and are
    followed past it; each trade belongs to the year of its signal;
    anything open on the pull's last session closes there as
    `end_of_data`."""
    res = run_backtest(store, start=splits[0][2], end=splits[-1][3],
                       active=active, max_gap_pct=MAX_ENTRY_GAP,
                       runout=True, close_at_end=True, detect_cache=cache,
                       **kw)
    by_year = {t[2][:4]: [] for t in splits}
    for t in res.trades:                 # the window of its SIGNAL date
        by_year.setdefault(str(t.signal_date)[:4], []).append(t)
    return dict(windows=sorted(by_year.items()), thin=res.thin_stop_signals,
                dropped=res.dropped_at_end, suspect=list(res.suspect_trades))


# ── statistics ───────────────────────────────────────────────────────
def net_pct(t) -> float:
    return (t.exit / t.entry - 1.0) * 100.0


def r_of(t) -> float:
    return t.r_multiple


def cr1(windows: list, value=r_of) -> tuple:
    """(mean, SE, t) of the pooled per-trade mean, clustered by window
    (CR1): SE = sqrt(G/(G-1) * sum_g (sum_{i in g} (v_i - mean))^2) / N
    over the G windows holding at least one trade."""
    groups = [[value(t) for t in ts] for _, ts in windows if ts]
    n = sum(len(g) for g in groups)
    if not n:
        return None, None, None
    mean = sum(sum(g) for g in groups) / n
    g_count = len(groups)
    if g_count < 2:
        return mean, None, None
    s = sum(sum(v - mean for v in g) ** 2 for g in groups)
    se = math.sqrt(g_count / (g_count - 1) * s) / n
    return mean, se, (mean / se if se > 0 else None)


def arm_stats(arm: dict, value=r_of) -> dict:
    """Everything one arm needs for its verdict line and context."""
    windows = arm["windows"]
    trades = [t for _, ts in windows for t in ts]
    n = len(trades)
    vals = [value(t) for t in trades]
    judged = [(y, ts) for y, ts in windows if len(ts) >= MIN_WINDOW_TRADES]
    positive = sum(1 for _, ts in judged
                   if sum(value(t) for t in ts) / len(ts) > 0)
    mean, se, t = cr1(windows, value)
    pdays = sum(t.bars_held + 1 for t in trades)
    # The one window whose removal lowers the pooled mean the most.
    total_v, best, best_mean = sum(vals), (None,), None
    for y, ts in windows:
        if not ts or len(ts) == n:
            continue
        m = (total_v - sum(value(x) for x in ts)) / (n - len(ts))
        if best_mean is None or m < best_mean:
            best, best_mean = (y,), m
    rest = [value(x) for y, ts in windows if y != best[0] for x in ts]
    return dict(
        n=n, exp=(sum(vals) / n) if n else None, total=sum(vals),
        judged=len(judged), positive=positive, se=se, t=t,
        position_days=pdays, per_pday=(sum(vals) / pdays) if pdays else None,
        without_best=(sum(rest) / len(rest)) if rest else None,
        best_window=best[0], trades=trades, windows=windows,
        thin=arm["thin"], dropped=arm["dropped"],
        suspect_n=len(arm["suspect"]),
        suspect_r=sum(x.r_multiple for x in arm["suspect"]),
        suspect_names=[f"{x.ticker} {x.signal_date}" for x in arm["suspect"]],
        end_of_data=sum(1 for x in trades if x.exit_reason == "end_of_data"))


def control_rates(b: dict, value=r_of) -> dict:
    """rho_g: the control arm's net result over all its trades in window
    g divided by their position-days (H-30, time-adjusted difference)."""
    out = {}
    for y, ts in b["windows"]:
        days = sum(t.bars_held + 1 for t in ts)
        if days:
            out[y] = sum(value(t) for t in ts) / days
    return out


def paired(a: dict, b: dict, value=r_of, adjust: bool = False) -> dict:
    """Per-trade differences a - b on the trades both arms took (same
    ticker, same signal date), clustered by the window of the signal.
    With `adjust`, each difference is time-adjusted: less what a's extra
    position-days would have earned at b's own rate that window."""
    def keyed(arm):
        return {(t.ticker, t.signal_date): (y, t)
                for y, ts in arm["windows"] for t in ts}
    ka, kb = keyed(a), keyed(b)
    rho = control_rates(b, value) if adjust else {}
    both = sorted(set(ka) & set(kb))
    by_window: dict = {}
    for k in both:
        y, ta = ka[k]
        tb = kb[k][1]
        d = value(ta) - value(tb)
        if adjust:
            d -= rho.get(y, 0.0) * (ta.bars_held - tb.bars_held)
        by_window.setdefault(y, []).append(d)
    windows = sorted(by_window.items())
    mean, se, t = cr1([(y, ds) for y, ds in windows], value=lambda d: d)
    counts_a = {y: len(ts) for y, ts in a["windows"]}
    counts_b = {y: len(ts) for y, ts in b["windows"]}
    judged = [(y, ds) for y, ds in windows
              if counts_a.get(y, 0) >= MIN_WINDOW_TRADES
              and counts_b.get(y, 0) >= MIN_WINDOW_TRADES]
    positive = sum(1 for _, ds in judged if sum(ds) / len(ds) > 0)

    def pooled(pred):
        ds = [d for y, dd in windows if pred(y) for d in dd]
        return (sum(ds) / len(ds)) if ds else None
    return dict(n=len(both), mean=mean, se=se, t=t, judged=len(judged),
                positive=positive,
                before=pooled(lambda y: y < CLEAN_BEFORE),
                after=pooled(lambda y: y >= CLEAN_BEFORE),
                only_a=len(set(ka) - set(kb)), only_b=len(set(kb) - set(ka)))


def drop_quarantined_pairs(a: dict, b: dict) -> tuple:
    """H-32: a trade quarantined (|R| > SUSPECT_R) in either arm removes
    its pair from BOTH arms' figures, because the quarantine is measured
    in each arm's own R. Returns (a', b', removed_from_a, removed_from_b,
    sorted removed pair keys)."""
    bad = {(t.ticker, t.signal_date)
           for arm in (a, b) for t in arm["suspect"]}

    def strip(arm):
        kept, removed = [], 0
        for y, ts in arm["windows"]:
            keep = [t for t in ts if (t.ticker, t.signal_date) not in bad]
            removed += len(ts) - len(keep)
            kept.append((y, keep))
        return dict(arm, windows=kept), removed
    a2, ra = strip(a)
    b2, rb = strip(b)
    return a2, b2, ra, rb, sorted(bad)


def _t_words(t) -> str:
    if t is None:
        return "t n/a"
    return f"t={t:+.2f}" + ("" if abs(t) >= T_SIGNIFICANT
                            else " — not distinguishable from zero")


# ── verdicts (pure functions of the stats; pinned by tests) ──────────
def judge_h30(s: dict) -> tuple:
    """SURVIVES: net exp >= 0R at n >= 50 AND positive in >= half of
    judged windows. FAILS: n >= 50 and either clause missed.
    INCONCLUSIVE: n < 50 or no judged window. |t| < 2 changes only the
    wording, never the verdict."""
    if s["n"] < H30_MIN_TRADES:
        return "INCONCLUSIVE", f"n={s['n']} < {H30_MIN_TRADES}"
    if not s["judged"]:
        return "INCONCLUSIVE", (f"n={s['n']} but no window holds >= "
                                f"{MIN_WINDOW_TRADES} trades")
    ok = s["exp"] >= 0 and s["positive"] * 2 >= s["judged"]
    word = "SURVIVES" if ok else "FAILS"
    if s["t"] is None or abs(s["t"]) < T_SIGNIFICANT:
        word += " — not distinguishable from zero"
    se = f"{s['se']:.3f}" if s["se"] is not None else "n/a"
    return word, (f"net {s['exp']:+.3f}R at n={s['n']} (SE {se}, "
                  f"{_t_words(s['t'])}), positive in {s['positive']}/"
                  f"{s['judged']} judged windows")


def _clauses_verdict(n: int, floor: int, judged: int, clauses: list) -> tuple:
    if n < floor:
        return "INCONCLUSIVE", f"n={n} < {floor}"
    if not judged:
        return "INCONCLUSIVE", "no window can be judged"
    verdict = "CONFIRMED" if all(ok for ok, _ in clauses) else "FAILED"
    return verdict, "; ".join(f"({i}) " + ("met: " if ok else "MISSED: ")
                              + why for i, (ok, why) in
                              enumerate(clauses, 1))


def judge_h31(runner: dict, control: dict, pair: dict) -> tuple:
    clauses = [
        (runner["exp"] is not None and runner["exp"] >= 0
         and runner["exp"] >= (control["exp"] or 0) + H31_MARGIN_R,
         f"runner {_fmt(runner['exp'], '{:+.3f}R')} >= 0 and >= control "
         f"{_fmt(control['exp'], '{:+.3f}R')} + {H31_MARGIN_R}"),
        (runner["total"] >= control["total"],
         f"total {runner['total']:+.1f}R vs {control['total']:+.1f}R"),
        (runner["per_pday"] is not None and control["per_pday"] is not None
         and runner["per_pday"] >= control["per_pday"],
         f"per position-day {_fmt(runner['per_pday'], '{:+.4f}R')} vs "
         f"{_fmt(control['per_pday'], '{:+.4f}R')}"),
        (pair["t"] is not None and pair["t"] >= T_SIGNIFICANT,
         f"time-adjusted paired difference "
         f"{_fmt(pair['mean'], '{:+.3f}R')}, {_t_words(pair['t'])} on "
         f"{pair['n']} pairs"),
        (pair["judged"] > 0 and pair["positive"] * 2 >= pair["judged"]
         and pair["before"] is not None and pair["before"] > 0,
         f"time-adjusted difference positive in {pair['positive']}/"
         f"{pair['judged']} judged windows, signalled 2009-2020 "
         f"{_fmt(pair['before'], '{:+.3f}R')}"),
    ]
    return _clauses_verdict(runner["n"], H31_MIN_TRADES, pair["judged"],
                            clauses)


def judge_h32(variant: dict, control: dict, pair: dict) -> tuple:
    clauses = [
        (variant["exp"] is not None
         and variant["exp"] >= (control["exp"] or 0) + H32_MARGIN_PCT,
         f"per trade {_fmt(variant['exp'], '{:+.3f}%')} vs control "
         f"{_fmt(control['exp'], '{:+.3f}%')} + {H32_MARGIN_PCT}pp"),
        (variant["total"] >= control["total"],
         f"total {variant['total']:+.1f}% vs {control['total']:+.1f}%"),
        (variant["per_pday"] is not None and control["per_pday"] is not None
         and variant["per_pday"] >= control["per_pday"],
         f"per position-day {_fmt(variant['per_pday'], '{:+.4f}%')} vs "
         f"{_fmt(control['per_pday'], '{:+.4f}%')}"),
        (pair["t"] is not None and pair["t"] >= T_SIGNIFICANT,
         f"time-adjusted paired difference "
         f"{_fmt(pair['mean'], '{:+.3f}%')}, {_t_words(pair['t'])} on "
         f"{pair['n']} pairs"),
        (pair["judged"] > 0 and pair["positive"] * 2 >= pair["judged"],
         f"time-adjusted difference positive in {pair['positive']}/"
         f"{pair['judged']} judged windows"),
    ]
    return _clauses_verdict(variant["n"], H32_MIN_TRADES, pair["judged"],
                            clauses)


# ── context (never criteria) ─────────────────────────────────────────
def _fmt(v, fmt="{:+.3f}") -> str:
    return fmt.format(v) if v is not None else "n/a"


def entry_day_share(trades: list) -> tuple:
    day1 = [t for t in trades if t.exit_reason.endswith("_day1")]
    avg = sum(t.r_multiple for t in day1) / len(day1) if day1 else None
    return len(day1), (len(day1) / len(trades) if trades else None), avg


def percent_profile(trades: list) -> dict:
    """Reported because the operator asked in percent — context only,
    and never quoted without the average per trade and the win rate."""
    pct = [net_pct(t) for t in trades if t.entry]
    wins = sorted(p for p in pct if p > 0)
    losses = sorted(p for p in pct if p <= 0)
    rs = sorted((t.r_multiple for t in trades), reverse=True)
    top = rs[:max(1, len(rs) // 20)]
    total = sum(rs)

    def median(xs):
        n = len(xs)
        if not n:
            return None
        return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2
    return dict(
        win_rate=len(wins) / len(pct) if pct else None,
        avg_pct=sum(pct) / len(pct) if pct else None,
        avg_win_pct=sum(wins) / len(wins) if wins else None,
        median_win_pct=median(wins),
        avg_loss_pct=sum(losses) / len(losses) if losses else None,
        median_loss_pct=median(losses),
        worst_pct=min(pct) if pct else None,
        share_10pct_plus=(sum(1 for p in pct if p >= 10.0) / len(pct)
                          if pct else None),
        stop_share=(sum(1 for t in trades if t.exit_reason in STOP_REASONS)
                    / len(trades) if trades else None),
        avg_bars=(sum(t.bars_held for t in trades) / len(trades)
                  if trades else None),
        top5_share=(sum(top) / total if total > 0 else None))


def stop_distance_pct(trades: list) -> float | None:
    """Average distance from entry to the initial stop, in percent."""
    ds = [t.r_denom / t.entry * 100.0 for t in trades
          if t.entry and t.r_denom > 0]
    return sum(ds) / len(ds) if ds else None


def concurrency(trades: list, sessions: list) -> tuple:
    """(average, 95th percentile) positions open per trading session,
    over EVERY session from the first test day to the last exit, the
    sessions with nothing open included. Only trading sessions are
    counted, so a holiday inside a hold is not a day."""
    if not trades:
        return None, None
    last = max(str(t.exit_date) for t in trades)
    days = [d for d in sessions if d <= last]
    if not days:
        return None, None
    counts = dict.fromkeys(days, 0)
    for t in trades:
        a, b = str(t.entry_date), str(t.exit_date)
        for d in days[bisect_left(days, a):bisect_right(days, b)]:
            counts[d] += 1
    vals = sorted(counts.values())
    return sum(vals) / len(vals), vals[int(0.95 * (len(vals) - 1))]


def per_setup(trades: list) -> dict:
    out: dict = {}
    for t in trades:
        out.setdefault(t.setup, []).append(t.r_multiple)
    return {k: (len(v), sum(v) / len(v)) for k, v in sorted(out.items())}


# ── the study ────────────────────────────────────────────────────────
def run_study(store: DataStore) -> dict:
    splits = test_splits()
    bps = REALISTIC_BPS
    caches = {"live": _caches(), "unfiltered": _caches(), "h24": _caches()}
    bench = store.bars(BENCHMARK) if store is not None else None
    sessions = sorted(str(d) for d in bench["trade_date"]
                      if str(d) >= splits[0][2]) \
        if bench is not None and not bench.empty else []
    out = {"splits": len(splits), "universe": len(UNIVERSE), "bps": bps,
           "years": f"{TEST_YEARS[0]}-{TEST_YEARS[-1]}"}

    # H-30 — managed vs control, house per-year windows; judged NET,
    # gross of both arms reported beside (context).
    def h30(active, cache):
        m = arm_stats(walk(store, splits, active, cache, cost_bps=bps,
                           manage_entry_day=True))
        c = arm_stats(walk(store, splits, active, cache, cost_bps=bps))
        return dict(
            managed=m, control=c, verdict=judge_h30(m), pair=paired(m, c),
            day1=entry_day_share(m["trades"]), setups=per_setup(m["trades"]),
            managed_gross=arm_stats(walk(store, splits, active, cache,
                                         manage_entry_day=True)),
            control_gross=arm_stats(walk(store, splits, active, cache)))
    out["h30_primary"] = h30(LIVE, caches["live"])
    out["h30_secondary"] = h30(SECONDARY, caches["h24"])
    out["h30_unfiltered"] = h30(UNFILTERED, caches["unfiltered"])

    # H-31 / H-32 — one continuous run per arm, NET, entry day managed.
    control_arm = continuous(store, splits, LIVE, caches["live"],
                             cost_bps=bps, manage_entry_day=True)
    runner_arm = continuous(store, splits, LIVE, caches["live"],
                            cost_bps=bps, manage_entry_day=True,
                            exit_policy=RUNNER)
    floor_arm = continuous(store, splits, LIVE, caches["live"],
                           cost_bps=bps, manage_entry_day=True,
                           stop_floor_atr=STOP_FLOOR_ATR)

    runner, control = arm_stats(runner_arm), arm_stats(control_arm)
    pair31 = paired(runner_arm, control_arm, adjust=True)
    out["h31"] = dict(
        runner=runner, control=control, pair=pair31,
        raw_pair=paired(runner_arm, control_arm),
        verdict=judge_h31(runner, control, pair31),
        runner_pct_day=arm_stats(runner_arm, value=net_pct)["per_pday"],
        control_pct_day=arm_stats(control_arm, value=net_pct)["per_pday"],
        runner_pct=percent_profile(runner["trades"]),
        control_pct=percent_profile(control["trades"]),
        runner_conc=concurrency(runner["trades"], sessions),
        control_conc=concurrency(control["trades"], sessions))

    v_arm, c_arm, removed_v, removed_c, removed_keys = \
        drop_quarantined_pairs(floor_arm, control_arm)
    variant = arm_stats(v_arm, value=net_pct)
    control_pct = arm_stats(c_arm, value=net_pct)
    pair32 = paired(v_arm, c_arm, value=net_pct, adjust=True)
    out["h32"] = dict(
        variant=variant, control=control_pct, pair=pair32,
        raw_pair=paired(v_arm, c_arm, value=net_pct),
        verdict=judge_h32(variant, control_pct, pair32),
        removed=(removed_v, removed_c),
        removed_names=[f"{k[0]} {k[1]}" for k in removed_keys],
        variant_r=arm_stats(v_arm), control_r=arm_stats(c_arm),
        variant_pct=percent_profile(variant["trades"]),
        control_profile=percent_profile(control_pct["trades"]),
        stop_dist=(stop_distance_pct(variant["trades"]),
                   stop_distance_pct(control_pct["trades"])))
    return out


# ── report ───────────────────────────────────────────────────────────
def _line(name: str, s: dict, unit: str = "R", prof: dict | None = None) -> str:
    if not s["n"]:
        return f"  {name:<26} no trades"
    line = (f"  {name:<26} n={s['n']:>5}  exp={s['exp']:+.3f}{unit}  "
            f"total={s['total']:+9.1f}{unit}  positive {s['positive']}/"
            f"{s['judged']} windows  SE {_fmt(s['se'], '{:.3f}')}  "
            f"{_t_words(s['t'])}")
    if unit == "%" and prof is not None:       # percent-quoting rule
        line += f"  win rate {_fmt(prof['win_rate'], '{:.0%}')}"
    return line


def _quarantine(name: str, s: dict) -> str:
    """Quarantined trades, counted, summed and named (H-31/H-32)."""
    names = ", ".join(s["suspect_names"]) or "none"
    return (f"quarantined {name} {s['suspect_n']} ({s['suspect_r']:+.1f}R: "
            f"{names})")


def _counts(name: str, s: dict) -> str:
    return (f"    {name}: thin-stop skips {s['thin']}, dropped at a "
            f"window's end {s['dropped']}, end_of_data {s['end_of_data']}, "
            f"quarantined {s['suspect_n']} ({s['suspect_r']:+.1f}R)")


def _avg_wr(p: dict) -> str:
    """The pair every percent return must travel with."""
    return (f"avg/trade {_fmt(p['avg_pct'], '{:+.2f}%')}, win rate "
            f"{_fmt(p['win_rate'], '{:.0%}')}")


def _profile(name: str, p: dict) -> list:
    return [f"    {name:<8} {_avg_wr(p)}  winners mean "
            f"{_fmt(p['avg_win_pct'], '{:+.2f}%')} / median "
            f"{_fmt(p['median_win_pct'], '{:+.2f}%')}  losers mean "
            f"{_fmt(p['avg_loss_pct'], '{:+.2f}%')} / median "
            f"{_fmt(p['median_loss_pct'], '{:+.2f}%')}  worst "
            f"{_fmt(p['worst_pct'], '{:+.1f}%')}",
            f"             trades >= +10%: "
            f"{_fmt(p['share_10pct_plus'], '{:.1%}')}  stopped out "
            f"{_fmt(p['stop_share'], '{:.0%}')}  avg hold "
            f"{_fmt(p['avg_bars'], '{:.1f}')} bars  best 5% carry "
            f"{_fmt(p['top5_share'], '{:.0%}')} of R"]


def _pair_line(label: str, p: dict, unit: str, suffix: str = "") -> str:
    return (f"  {label}: {_fmt(p['mean'], '{:+.3f}' + unit)} on "
            f"{p['n']} pairs, {_t_words(p['t'])}; positive in "
            f"{p['positive']}/{p['judged']} judged windows; signalled "
            f"2009-2020 {_fmt(p['before'], '{:+.3f}' + unit)}, 2021-2026 "
            f"{_fmt(p['after'], '{:+.3f}' + unit)}; unpaired "
            f"{p['only_a']} / {p['only_b']}{suffix}")


def format_study(res: dict) -> str:
    lines = [
        "H-30 / H-31 / H-32 REALISM STUDY — out of sample",
        f"fixed test years {res['years']} ({res['splits']} windows)   "
        f"universe: {res['universe']} names   H15a entry cap   live "
        f"scanner signals   judged NET at {res['bps']:.0f}bp per side",
        "",
        "══ H-30: does the edge survive a stop that is live on day one? ══",
        "(house windows: each test year alone; positions open at its end "
        "are dropped, in both arms)",
    ]
    for key, title in (("h30_primary", "PRIMARY — live doctrine (RS-02 "
                        "under H2b+H4b, H-25)"),
                       ("h30_secondary", "SECONDARY — H-24 alone"),
                       ("h30_unfiltered", "UNFILTERED POOL — context only "
                        "(the H-26 baseline's population)")):
        h = res[key]
        lines += ["", title,
                  _line("entry day managed, net", h["managed"]),
                  _line("control, net", h["control"]),
                  _line("entry day managed, GROSS", h["managed_gross"]),
                  _line("control, GROSS", h["control_gross"])]
        if key != "h30_unfiltered":
            lines.append(f"  VERDICT: {h['verdict'][0]} — {h['verdict'][1]}"
                         f" (control net {_fmt(h['control']['exp'], '{:+.3f}R')})")
        else:
            n0, e0 = BASELINE
            cg = h["control_gross"]
            diff = (f"{cg['n'] - n0:+d} trades, "
                    + (f"{cg['exp'] - e0:+.3f}R" if cg["exp"] is not None
                       else "n/a"))
            lines.append(f"  beside the committed baseline (n={n0}, {e0:+.3f}R "
                         f"gross, 2026-09-15): this run n={cg['n']}, "
                         f"{_fmt(cg['exp'], '{:+.3f}R')}; difference {diff}. "
                         "It cannot match exactly (longer 2026 window, fresh "
                         "pull); reported, never adjusted.")
        n1, share, avg = h["day1"]
        lines += ["  context, never criteria:",
                  f"    trades ending on the entry day: {n1} "
                  f"({_fmt(share, '{:.1%}')}), average {_fmt(avg, '{:+.2f}R')}",
                  "  " + _pair_line("managed - control (raw)", h["pair"],
                                    "R").strip(),
                  f"    without the window whose removal lowers it most "
                  f"({h['managed']['best_window']}): "
                  f"{_fmt(h['managed']['without_best'], '{:+.3f}R')}",
                  "    per setup: " + (", ".join(
                      f"{k} n={n} {e:+.3f}R" for k, (n, e) in
                      h["setups"].items()) or "none"),
                  "    per window: " + (", ".join(
                      f"{y} {sum(t.r_multiple for t in ts) / len(ts):+.2f}"
                      for y, ts in h["managed"]["windows"] if ts) or "none"),
                  _counts("managed", h["managed"]),
                  _counts("control", h["control"])]

    h = res["h31"]
    rp, cp = h["runner_pct"], h["control_pct"]
    lines += ["", "══ H-31: does letting winners run beat the adopted exit? ══",
              "(one continuous run over the fixed years; trades belong to "
              "their signal year; open at the pull's end = end_of_data)",
              _line("runner (10-bar trail)", h["runner"]),
              _line("control (+3R / 15 bars)", h["control"]),
              f"  per position-day: runner "
              f"{_fmt(h['runner']['per_pday'], '{:+.4f}R')}, control "
              f"{_fmt(h['control']['per_pday'], '{:+.4f}R')}",
              _pair_line("time-adjusted paired difference", h["pair"], "R"),
              f"  VERDICT: {h['verdict'][0]} — {h['verdict'][1]}; "
              + _quarantine("runner", h["runner"]) + ", "
              + _quarantine("control", h["control"]),
              "  context only, never criteria (LAW 19/20):",
              "  " + _pair_line("raw paired difference", h["raw_pair"],
                                "R").strip(),
              f"    net percent per position-day: runner "
              f"{_fmt(h['runner_pct_day'], '{:+.4f}%')} ({_avg_wr(rp)}); "
              f"control {_fmt(h['control_pct_day'], '{:+.4f}%')} "
              f"({_avg_wr(cp)})"]
    lines += _profile("runner", rp)
    lines += _profile("control", cp)
    for name, conc in (("runner", h["runner_conc"]),
                       ("control", h["control_conc"])):
        lines.append(f"    {name:<8} open at once: "
                     + (f"{conc[0]:.1f} avg / {conc[1]} p95"
                        if conc[0] is not None else "n/a")
                     + "  (the live book holds at most 8)")
    lines += [_counts("runner", h["runner"]), _counts("control", h["control"])]

    h = res["h32"]
    vp, cp = h["variant_pct"], h["control_profile"]
    both = f"  [variant {_avg_wr(vp)}; control {_avg_wr(cp)}]"
    lines += ["", "══ H-32: does a stop >= 2 ATR below the close earn more "
              "per trade? ══",
              _line("variant (2-ATR floor)", h["variant"], "%", vp),
              _line("control (doctrine stop)", h["control"], "%", cp),
              f"  per position-day: variant "
              f"{_fmt(h['variant']['per_pday'], '{:+.4f}%')}, control "
              f"{_fmt(h['control']['per_pday'], '{:+.4f}%')}" + both,
              _pair_line("time-adjusted paired difference", h["pair"], "%",
                         both),
              f"  VERDICT: {h['verdict'][0]} — {h['verdict'][1]}; "
              + _quarantine("variant", h["variant"]) + ", "
              + _quarantine("control", h["control"])
              + f"; pairs removed: variant {h['removed'][0]}, control "
              f"{h['removed'][1]} ({', '.join(h['removed_names']) or 'none'})"
              f"; worst trade: variant {_fmt(vp['worst_pct'], '{:+.1f}%')}, "
              f"control {_fmt(cp['worst_pct'], '{:+.1f}%')}" + both,
              "  context only, never criteria (LAW 19/20):",
              "  " + _pair_line("raw paired difference", h["raw_pair"], "%",
                                both).strip(),
              f"    average stop distance: variant "
              f"{_fmt(h['stop_dist'][0], '{:.2f}%')}, control "
              f"{_fmt(h['stop_dist'][1], '{:.2f}%')}; expectancy in "
              f"each policy's own R: variant "
              f"{_fmt(h['variant_r']['exp'], '{:+.3f}R')}, control "
              f"{_fmt(h['control_r']['exp'], '{:+.3f}R')}"]
    lines += _profile("variant", vp)
    lines += _profile("control", cp)
    lines += [_counts("variant", h["variant"]),
              _counts("control", h["control"]),
              "",
              "Each verdict is read against its registration and recorded "
              "there. H-30 is read on the wide exit only; if its primary "
              "line FAILS, H-31 and H-32 license nothing."]
    return "\n".join(lines)


def main() -> None:
    store = DataStore(DATA_ROOT)
    problems = coverage_check(store)
    history = history_problem(store)
    if history:
        problems = list(problems or []) + [history]
    if problems:
        print("STUDY NOT RUN — data coverage problems (LAW 18):")
        for p in problems:
            print(f"  {p}")
        raise SystemExit(1)
    text = format_study(run_study(store))
    print(text)
    os.makedirs(os.path.dirname(REPORT_PATH), exist_ok=True)
    with open(REPORT_PATH, "w") as f:
        f.write(text + "\n")
    print(f"\nReport saved: {REPORT_PATH}")


if __name__ == "__main__":
    main()
