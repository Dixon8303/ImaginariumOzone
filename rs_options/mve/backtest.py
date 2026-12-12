"""Underlying-signal backtester for RS-01/RS-02 (spec §44, §47, §57).

Walks history day by day with point-in-time information only (§49):
features are computed from bars up to the signal day, entries fill at the
NEXT day's open, exits are evaluated bar by bar with conservative fills.

What this validates: the RS setup signal on the UNDERLYING, in R-multiples.
What it cannot validate: options P&L (needs historical chains — paid data),
slippage/fees on contracts, IV behavior. Results here are a necessary
first hurdle, not a green light (LAW 19, LAW 20).

Exit model (CALIBRATE — these are the §41 research hypotheses):
  stop   invalidation price; gap-through fills at the open (worse than 1R)
  target +2R; if stop and target are both touched in one bar, STOP WINS
  time   close out at the close after MAX_HOLD_BARS
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field

import pandas as pd

from .rs_features import compute_features
from .setups import detect_all
from .store import DataStore
from .universe import BENCHMARK, SECTOR_ETF, UNIVERSE

# Exit doctrine per the 2026-08-15 exit-policy study (150 real signals):
# "wide" won on TRAIN (+0.384R vs baseline +0.295R) and CONFIRMED on TEST
# (+0.181R vs baseline +0.026R). ATR-trail scored best on test but was not
# the train winner — watch-list only, per the pre-registered discipline.
TARGET_R = 3.0          # CALIBRATE — study-selected
MAX_HOLD_BARS = 15      # CALIBRATE — study-selected
MIN_HISTORY = 60        # bars required before a ticker is eligible

# Free 20-year history contains corrupt bars (unadjusted splits,
# near-zero prices). One such bar puts the stop a fraction of a cent
# from entry and the R-math explodes — the 2026-08-21 deep-backfill run
# printed an RS-01 "average loss" of -6,911R from exactly this. Two
# defenses, both LOUD (counted and reported, never silently absorbed):
MIN_R_DENOM_FRAC = 0.005   # stop must sit >=0.5% below entry to be real
SUSPECT_R = 50.0           # |R| beyond this is data corruption, not a trade
DATA_ROOT = "data/parquet"


@dataclass
class Position:
    ticker: str
    setup: str
    signal_date: str
    entry_date: str
    entry: float
    stop: float
    target: float
    r_denom: float
    bars_held: int = 0
    score: int = 0
    gap_pct: float = 0.0    # open vs signal close (H15 dose-response)


@dataclass
class Trade:
    ticker: str
    setup: str
    entry_date: str
    exit_date: str
    entry: float
    exit: float
    r_multiple: float
    exit_reason: str
    bars_held: int
    score: int = 0          # opportunity score at signal (H17 sizing study)
    gap_pct: float = 0.0    # how far the fill opened above the signal close
    signal_date: str = ""   # joins signal-time measurements (H19 confluence)
    r_denom: float = 0.0    # entry - initial stop (1R in price), H-32 context


@dataclass
class BacktestResult:
    trades: list = field(default_factory=list)
    skipped_signals: int = 0
    filtered_signals: int = 0      # rejected by an entry_filter (no silent caps)
    gapped_signals: int = 0        # cancelled at the open by max_gap_pct (H15)
    signal_dates: list = field(default_factory=list)   # for clustering (H16)
    thin_stop_signals: int = 0     # r_denom below the sanity floor (bad data)
    suspect_trades: list = field(default_factory=list)  # |R| beyond SUSPECT_R
    dropped_at_end: int = 0        # positions still open when the run ended

    def per_score(self) -> dict:
        """Expectancy by opportunity-score bucket (H17). If conviction
        carries information, higher scores should earn more per trade —
        which is the precondition for sizing by score meaning anything."""
        buckets = {"<=7": [], "8": [], "9": [], "10": []}
        for t in self.trades:
            key = ("10" if t.score >= 10 else "9" if t.score == 9
                   else "8" if t.score == 8 else "<=7")
            buckets[key].append(t.r_multiple)
        return {k: {"trades": len(v),
                    "expectancy_r": round(sum(v) / len(v), 3) if v else 0.0}
                for k, v in buckets.items()}

    def per_setup(self) -> dict:
        out = {}
        for setup in sorted({t.setup for t in self.trades}):
            rs = [t.r_multiple for t in self.trades if t.setup == setup]
            wins = [r for r in rs if r > 0]
            out[setup] = {
                "trades": len(rs),
                "win_rate": round(len(wins) / len(rs), 3) if rs else 0.0,
                "avg_win_r": round(sum(wins) / len(wins), 3) if wins else 0.0,
                "avg_loss_r": round(sum(r for r in rs if r <= 0)
                                    / max(1, len(rs) - len(wins)), 3),
                "expectancy_r": round(sum(rs) / len(rs), 3) if rs else 0.0,
                "max_drawdown_r": round(_max_drawdown(rs), 3),
                "avg_hold_bars": round(sum(t.bars_held for t in self.trades
                                           if t.setup == setup) / len(rs), 1),
            }
        return out

    def per_ticker(self, setup: str = "RS-02") -> dict:
        """{ticker: {trades, expectancy_r}} for one setup.

        Aggregate expectancy can be carried by two or three lucky names.
        Breadth across tickers separates real structure from that — a
        filter worth adopting should help most names, not just the mean.
        """
        out = {}
        for ticker in sorted({t.ticker for t in self.trades
                              if t.setup == setup}):
            rs = [t.r_multiple for t in self.trades
                  if t.setup == setup and t.ticker == ticker]
            out[ticker] = {"trades": len(rs),
                           "expectancy_r": round(sum(rs) / len(rs), 3)}
        return out

    def summary(self) -> str:
        lines = ["BACKTEST — RS setups on the UNDERLYING (options P&L NOT modeled)",
                 f"trades: {len(self.trades)}   signals skipped (no valid R): "
                 f"{self.skipped_signals}", ""]
        for setup, s in self.per_setup().items():
            verdict = ("POSITIVE expectancy" if s["expectancy_r"] > 0
                       else "NEGATIVE expectancy")
            lines += [f"{setup}: {s['trades']} trades | win rate {s['win_rate']:.0%} | "
                      f"avg win +{s['avg_win_r']}R / avg loss {s['avg_loss_r']}R",
                      f"       expectancy {s['expectancy_r']:+}R per trade "
                      f"({verdict}) | max DD {s['max_drawdown_r']}R | "
                      f"avg hold {s['avg_hold_bars']} bars", ""]
        if not self.trades:
            lines.append("No trades triggered — setups never fired on this history.")
        if self.thin_stop_signals or self.suspect_trades:
            lines.append("DATA QUALITY — excluded from every number above:")
            if self.thin_stop_signals:
                lines.append(f"  {self.thin_stop_signals} signals skipped: stop "
                             f"within {MIN_R_DENOM_FRAC:.1%} of entry (a real "
                             "swing low is never that close — bad bar).")
            for t in self.suspect_trades:
                lines.append(f"  QUARANTINED {t.ticker} {t.entry_date}: "
                             f"{t.r_multiple:+.0f}R is a corrupt price print, "
                             "not a trade. Inspect this ticker's history.")
            lines.append("")
        lines.append("Reminder: LAW 19 — winning trades do not prove an edge. "
                     "This is one in-sample pass; walk-forward comes next.")
        return "\n".join(lines)


def _max_drawdown(rs: list) -> float:
    peak = equity = dd = 0.0
    for r in rs:
        equity += r
        peak = max(peak, equity)
        dd = min(dd, equity - peak)
    return dd


def manage_position(pos: Position, bar) -> tuple:
    """One bar of exit logic. Returns (exit_price, reason) or (None, None).
    Conservative ordering: gap-through-stop, then stop, then target, then
    time stop. Stop wins any same-bar tie with the target."""
    if bar["open"] <= pos.stop:
        return float(bar["open"]), "gap_stop"
    if bar["low"] <= pos.stop:
        return pos.stop, "stop"
    if bar["high"] >= pos.target:
        return pos.target, "target"
    if pos.bars_held + 1 >= MAX_HOLD_BARS:
        return float(bar["close"]), "time"
    return None, None


def atr14(bars) -> float | None:
    """Simple mean of true range over the last 14 bars (Cutler's ATR,
    the same formula as mve.exit_study.atr). None when too short."""
    if len(bars) < 15:
        return None
    h, l, c = bars["high"], bars["low"], bars["close"]
    prev = c.shift()
    tr = pd.concat([h - l, (h - prev).abs(), (l - prev).abs()],
                   axis=1).max(axis=1)
    return float(tr.iloc[-14:].mean())


def manage_with_policy(pos: Position, bar, policy: dict,
                       trail_level: float | None = None) -> tuple:
    """manage_position for a non-default exit policy (H-31).

    `policy`: target_r (None = no target), max_hold, trail_lookback
    (None = no trailing stop). `trail_level` is the lowest low of the
    `trail_lookback` COMPLETED bars before this one, computed by the
    caller, so the bar being examined never sets its own stop (LAW 11).
    The stop only ever moves up. Same conservative ordering as
    manage_position: gap-through, stop, target, time."""
    if (policy.get("trail_lookback") and trail_level is not None
            and trail_level == trail_level          # not NaN
            and trail_level > pos.stop):
        pos.stop = float(trail_level)
    if bar["open"] <= pos.stop:
        return float(bar["open"]), "gap_stop"
    if bar["low"] <= pos.stop:
        return pos.stop, "stop"
    if policy.get("target_r") and bar["high"] >= pos.target:
        return pos.target, "target"
    if pos.bars_held + 1 >= policy["max_hold"]:
        return float(bar["close"]), "time"
    return None, None


def manage_entry_day_bar(pos: Position, bar, has_target: bool = True) -> tuple:
    """The entry day's own bar, examined once after the fill at the
    open (H-30). Stop first, so a bar that touches both is a loss
    (LAW 14). No gap-stop — the entry IS the open — and no time exit."""
    if bar["low"] <= pos.stop:
        return pos.stop, "stop_day1"
    if has_target and bar["high"] >= pos.target:
        return pos.target, "target_day1"
    return None, None


def run_backtest(store: DataStore, universe: list | None = None,
                 benchmark: str = BENCHMARK, sector_map: dict | None = None,
                 start: str | None = None, end: str | None = None,
                 active: tuple = ("RS-01", "RS-02"),
                 entry_filter=None, max_gap_pct: float | None = None,
                 cost_bps: float = 0.0,
                 manage_entry_day: bool = False,
                 exit_policy: dict | None = None,
                 runout: bool = False,
                 stop_floor_atr: float | None = None,
                 close_at_end: bool = False,
                 detect_cache: dict | None = None,
                 ) -> BacktestResult:
    # The parameters from manage_entry_day on default to the behaviour
    # every earlier verdict was produced under, so those verdicts stay
    # reproducible. The live scanner's signal path (ACTIVE_SETUPS with
    # ENTRY_FILTERS) is reached with active=None, exactly as
    # paper.daily calls detect_all.
    #   manage_entry_day   H-30: examine the entry day's own bar after
    #                      the fill (the default loop skips it entirely,
    #                      so no trade can be stopped out on day one).
    #   exit_policy        H-31: dict(target_r, max_hold, trail_lookback)
    #                      instead of the adopted +3R / 15-bar exit.
    #   runout             positions and pending entries from signals
    #                      inside [start, end] are followed past `end`
    #                      to their exit; no NEW signals after `end`.
    #                      Without it a position still open at `end` is
    #                      dropped, which would bias a long-hold policy.
    #   stop_floor_atr     H-32: stop = min(invalidation, signal close -
    #                      k x ATR14 at the signal bar), never closer.
    #   close_at_end       H-31/H-32 continuous run: a position still open
    #                      on the last session exits at that session's
    #                      close as `end_of_data` instead of vanishing.
    #                      Without it the count is kept in dropped_at_end.
    #   detect_cache       a dict shared by runs over the SAME store and
    #                      `active`: signal detection is a pure function of
    #                      the bars up to the day, so arms that differ only
    #                      in how positions are managed can reuse it.
    # Research evaluates ALL setups, including disabled ones — that is how
    # a killed setup earns its way back (LAW 20). The live scanner honors
    # setups.ACTIVE_SETUPS instead.
    # entry_filter: optional callable(ticker, bars, bench_slice) -> bool,
    # applied point-in-time at the signal bar (hypothesis studies, §72).
    universe = [t for t in (universe or list(UNIVERSE)) if t != benchmark]
    sector_map = sector_map if sector_map is not None else SECTOR_ETF

    all_bars = {t: store.bars(t) for t in
                set(universe) | {benchmark} | set(sector_map.values())}
    bench = all_bars[benchmark]
    dates = [d for d in bench["trade_date"]
             if (not start or d >= start)
             and (runout or not end or d <= end)]
    policy = exit_policy
    target_r = (policy.get("target_r") if policy else TARGET_R)
    trail_n = policy.get("trail_lookback") if policy else None

    by_date = {t: df.set_index("trade_date") for t, df in all_bars.items()}
    # Lowest low of the N completed bars BEFORE each date (shift(1)).
    trail = ({t: idx["low"].rolling(trail_n).min().shift(1)
              for t, idx in by_date.items()} if trail_n else {})

    def book(pos, d, exit_price, reason):
        if cost_bps:
            exit_price *= (1.0 - cost_bps / 10_000.0)
        trade = Trade(
            ticker=pos.ticker, setup=pos.setup, entry_date=pos.entry_date,
            exit_date=d, entry=pos.entry, exit=exit_price,
            r_multiple=round((exit_price - pos.entry) / pos.r_denom, 3),
            exit_reason=reason, bars_held=pos.bars_held,
            score=getattr(pos, "score", 0),
            gap_pct=getattr(pos, "gap_pct", 0.0),
            signal_date=pos.signal_date, r_denom=pos.r_denom)
        # An |R| this size is a corrupt bar, not a market outcome.
        # Quarantine rather than let one bad print poison every
        # aggregate downstream — but keep it visible in summary().
        if abs(trade.r_multiple) > SUSPECT_R:
            result.suspect_trades.append(trade)
        else:
            result.trades.append(trade)
    result = BacktestResult()
    open_pos: dict = {}          # ticker -> Position
    pending: list = []           # signals awaiting next-open entry

    for d in dates:
        past_end = bool(end) and d > end
        if past_end and not open_pos and not pending:
            break                      # runout finished: nothing left open
        # ── fill pending entries at today's open ─────────────────────
        still_pending = []
        for sig in pending:
            idx = by_date.get(sig["ticker"])
            if idx is None or d not in idx.index:
                still_pending.append(sig)      # holiday for this ticker
                continue
            entry = float(idx.loc[d, "open"])
            # H15 gap guard: the order is cancelled if the open gaps too
            # far above the signal close. This is an EXECUTION cost, not a
            # prediction — you would be paying up before the trade starts.
            if (max_gap_pct is not None
                    and entry > sig["close"] * (1.0 + max_gap_pct)):
                result.gapped_signals += 1
                continue
            # Costs are charged AFTER the gap check, not before. The
            # H15a rule tests what the MARKET did — live it is a limit
            # at close x 1.02, and whether that limit is breached is a
            # fact about the open, not about your slippage. Charging
            # first cancelled fills that would really have filled just
            # under the cap. You pay UP at entry, which also widens
            # r_denom: a worse fill is more risk to the same stop.
            if cost_bps:
                entry *= (1.0 + cost_bps / 10_000.0)
            # Both fill checks run against the signal's INVALIDATION,
            # whatever protective stop follows (H-32): a fill at or below
            # it is an invalidated entry, and a bar within 0.5% of it is
            # suspect whichever stop is used afterwards.
            check = entry - sig["invalidation"]
            if check <= 0 or sig["ticker"] in open_pos:
                result.skipped_signals += 1
                continue
            if check < entry * MIN_R_DENOM_FRAC:
                result.thin_stop_signals += 1
                continue
            stop = sig.get("stop", sig["invalidation"])
            r_denom = entry - stop
            pos = Position(
                ticker=sig["ticker"], setup=sig["setup"],
                signal_date=sig["date"], entry_date=d, entry=entry,
                stop=stop,
                target=(entry + target_r * r_denom if target_r
                        else float("inf")),
                r_denom=r_denom)
            pos.score = sig.get("score", 0)
            pos.gap_pct = (entry / sig["close"] - 1.0) if sig["close"] else 0.0
            if manage_entry_day:
                exit_price, reason = manage_entry_day_bar(
                    pos, idx.loc[d], has_target=bool(target_r))
                if exit_price is not None:
                    book(pos, d, exit_price, reason)
                    continue           # never becomes an open position
            open_pos[sig["ticker"]] = pos
        pending = still_pending

        # ── manage open positions on today's bar ─────────────────────
        for ticker, pos in list(open_pos.items()):
            idx = by_date[ticker]
            if d not in idx.index or d == pos.entry_date:
                continue
            bar = idx.loc[d]
            if policy:
                level = trail[ticker].get(d) if trail_n else None
                exit_price, reason = manage_with_policy(pos, bar, policy,
                                                        level)
            else:
                exit_price, reason = manage_position(pos, bar)
            pos.bars_held += 1
            if exit_price is not None:
                book(pos, d, exit_price, reason)
                del open_pos[ticker]

        if past_end:
            continue                   # runout: no new signals after `end`

        # ── detect new signals (point-in-time), enter at NEXT open ───
        bench_slice = bench[bench["trade_date"] <= d]
        if len(bench_slice) < MIN_HISTORY:
            continue
        for ticker in universe:
            if ticker in open_pos:
                continue
            key = (ticker, d, active, sector_map.get(ticker))
            cached = detect_cache.get(key) if detect_cache is not None \
                else None
            if cached is not None:
                hits, bars = cached, None
            else:
                df = all_bars.get(ticker)
                if df is None:
                    continue
                bars = df[df["trade_date"] <= d]
                if len(bars) < MIN_HISTORY or \
                        bars["trade_date"].iloc[-1] != d:
                    hits = []
                else:
                    sector_ticker = sector_map.get(ticker)
                    sector = (all_bars[sector_ticker][
                        all_bars[sector_ticker]["trade_date"] <= d]
                        if sector_ticker in all_bars else None)
                    features = compute_features(bars, bench_slice, sector)
                    hits = [dict(h, atr14=atr14(bars)) for h in
                            detect_all(bars, features, active=active)]
                if detect_cache is not None:
                    detect_cache[key] = hits
            if hits and entry_filter is not None and bars is None:
                df = all_bars[ticker]
                bars = df[df["trade_date"] <= d]
            for hit in hits:
                if entry_filter is not None and not entry_filter(
                        ticker, bars, bench_slice):
                    result.filtered_signals += 1
                    break
                result.signal_dates.append(d)
                stop = hit["invalidation_price"]
                if stop_floor_atr and hit.get("atr14"):
                    stop = min(stop, hit["close"] - stop_floor_atr * hit["atr14"])
                pending.append({"ticker": ticker, "setup": hit["setup_id"],
                                "invalidation": hit["invalidation_price"],
                                "stop": stop,
                                "close": hit["close"],
                                "score": hit.get("opportunity_score", 0),
                                "date": d})
                break                          # one signal per ticker per day

    if close_at_end and dates:
        last = dates[-1]
        for ticker, pos in list(open_pos.items()):
            idx = by_date[ticker]
            held = idx.loc[:last]
            if held.empty:
                continue
            book(pos, str(held.index[-1]), float(held["close"].iloc[-1]),
                 "end_of_data")
            del open_pos[ticker]
    result.dropped_at_end = len(open_pos)
    return result


if __name__ == "__main__":
    args = sys.argv[1:]
    store = DataStore(DATA_ROOT)
    if not store.tickers():
        raise SystemExit("No data found. Run:  python -m mve.backfill")
    res = run_backtest(store, start=args[0] if args else None,
                       end=args[1] if len(args) > 1 else None)
    from .report import save_and_print
    save_and_print("backtest", res.summary())
    with open("data/backtest_results.json", "w") as f:
        json.dump({"per_setup": res.per_setup(),
                   "trades": [vars(t) for t in res.trades]}, f, indent=2)
    print("Full trade list: data/backtest_results.json")
