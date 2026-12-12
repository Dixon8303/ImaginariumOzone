"""H-30 / H-31 / H-32: the judges and statistics are pure functions of
the trades; pin them, and pin that every arm is run with exactly the
switches its registration froze (docs/PREREGISTERED.md)."""
import math
from types import SimpleNamespace as T

import pytest

import mve.realism_study as rs
from mve.realism_study import (BASELINE, CLEAN_BEFORE, H30_MIN_TRADES,
                               H31_MARGIN_R, H31_MIN_TRADES, H32_MARGIN_PCT,
                               H32_MIN_TRADES, LIVE, MIN_WINDOW_TRADES,
                               RUNNER, SECONDARY, STOP_FLOOR_ATR, UNFILTERED,
                               arm_stats, cr1, judge_h30, judge_h31,
                               judge_h32, net_pct, paired, percent_profile)

_n = iter(range(10**6))


def trade(r=0.1, ticker=None, sig=None, reason="time", bars=5, entry=100.0,
          exit=None, year="2010", setup="RS-02", r_denom=3.0):
    k = next(_n)
    return T(r_multiple=r, ticker=ticker or f"T{k}", signal_date=sig or
             f"{year}-03-01#{k}", exit_reason=reason, bars_held=bars,
             entry=entry, exit=exit if exit is not None else entry + r * r_denom,
             entry_date=f"{year}-03-02", exit_date=f"{year}-03-09",
             setup=setup, r_denom=r_denom)


def arm(per_window, **kw):
    """{year: [r, ...]} -> an arm dict as walk()/continuous() return."""
    return dict(windows=[(y, [trade(r, year=y, **kw) for r in rs_])
                         for y, rs_ in sorted(per_window.items())],
                thin=0, dropped=0, suspect=[])


def test_frozen_constants():
    assert LIVE is None and UNFILTERED == ("RS-02", "H-25")
    assert SECONDARY == ("H-24",)
    assert RUNNER == dict(target_r=None, max_hold=60, trail_lookback=10)
    assert STOP_FLOOR_ATR == 2.0 and CLEAN_BEFORE == "2021"
    assert (H30_MIN_TRADES, H31_MIN_TRADES, H32_MIN_TRADES,
            MIN_WINDOW_TRADES) == (50, 300, 300, 10)
    assert (H31_MARGIN_R, H32_MARGIN_PCT) == (0.05, 0.20)
    assert rs.TEST_YEARS == tuple(range(2009, 2027))
    assert (rs.LAST_SIGNAL, rs.HISTORY_BY) == ("2026-12-31", "2007-01-31")
    assert BASELINE == (2968, 0.123)
    assert rs.T_SIGNIFICANT == 2.0


# ── the clustered standard error ─────────────────────────────────────
def test_cr1_matches_the_registered_formula_by_hand():
    w = [("a", [trade(1.0), trade(3.0)]), ("b", [trade(-1.0)]),
         ("c", [trade(0.0), trade(2.0), trade(1.0)])]
    mean, se, t = cr1(w)
    vals = {"a": [1, 3], "b": [-1], "c": [0, 2, 1]}
    n, m = 6, 1.0
    s = sum(sum(v - m for v in g) ** 2 for g in vals.values())
    assert mean == pytest.approx(m)
    assert se == pytest.approx(math.sqrt(3 / 2 * s) / n)
    assert t == pytest.approx(m / se)


def test_cr1_needs_two_windows_and_ignores_empty_ones():
    assert cr1([("a", [trade(1.0)]), ("b", [])])[1:] == (None, None)
    assert cr1([]) == (None, None, None)


# ── arm statistics ───────────────────────────────────────────────────
def test_arm_stats_counts_judged_windows_and_position_days():
    a = arm({"2010": [0.2] * 10, "2011": [-0.1] * 10, "2012": [1.0] * 3})
    s = arm_stats(a)
    assert s["n"] == 23 and s["judged"] == 2 and s["positive"] == 1
    assert s["position_days"] == 23 * 6               # bars 5 + entry day
    assert s["per_pday"] == pytest.approx(s["total"] / (23 * 6))
    assert s["best_window"] == "2012"                 # largest total (+3.0)
    assert s["without_best"] == pytest.approx((2.0 - 1.0) / 20)


def test_day_one_exit_counts_one_position_day():
    a = dict(windows=[("2010", [trade(-1.0, reason="stop_day1", bars=0)])],
             thin=0, dropped=0, suspect=[])
    assert arm_stats(a)["position_days"] == 1


def test_percent_values_are_net_of_the_costed_prices():
    t = trade(entry=100.0, exit=103.0)
    assert net_pct(t) == pytest.approx(3.0)
    s = arm_stats(dict(windows=[("2010", [t])], thin=0, dropped=0,
                       suspect=[]), value=net_pct)
    assert s["exp"] == pytest.approx(3.0)


# ── paired comparisons ───────────────────────────────────────────────
def test_paired_uses_only_trades_both_arms_took():
    shared = [("X", "2010-01-04"), ("Y", "2010-02-01")]
    a = dict(windows=[("2010", [trade(1.0, ticker=k, sig=d) for k, d in shared]
                       + [trade(5.0, ticker="ONLY_A", sig="2010-05-05")])],
             thin=0, dropped=0, suspect=[])
    b = dict(windows=[("2010", [trade(0.5, ticker=k, sig=d) for k, d in shared])],
             thin=0, dropped=0, suspect=[])
    p = paired(a, b)
    assert p["n"] == 2 and p["mean"] == pytest.approx(0.5)
    assert (p["only_a"], p["only_b"]) == (1, 0)


def test_paired_windows_are_judged_only_when_both_arms_hold_ten():
    def both(year, ra, rb, n):
        keys = [(f"K{year}{i}", f"{year}-01-{i + 1:02d}") for i in range(n)]
        return ([trade(ra, ticker=k, sig=d, year=year) for k, d in keys],
                [trade(rb, ticker=k, sig=d, year=year) for k, d in keys])
    a1, b1 = both("2010", 1.0, 0.0, 10)       # judged, positive
    a2, b2 = both("2022", 0.0, 1.0, 10)       # judged, negative
    a3, b3 = both("2023", 2.0, 0.0, 4)        # too few: not judged
    a = dict(windows=[("2010", a1), ("2022", a2), ("2023", a3)], thin=0,
             dropped=0, suspect=[])
    b = dict(windows=[("2010", b1), ("2022", b2), ("2023", b3)], thin=0,
             dropped=0, suspect=[])
    p = paired(a, b)
    assert (p["judged"], p["positive"]) == (2, 1)
    assert p["before"] == pytest.approx(1.0)              # 2010 only
    assert p["after"] == pytest.approx((-10 + 8) / 14)    # 2022 + 2023


# ── H-30 ─────────────────────────────────────────────────────────────
def h30_stats(exp, n=60, judged=6, positive=4, t=3.0):
    return dict(n=n, exp=exp, judged=judged, positive=positive, t=t,
                se=0.01)


def test_h30_verdicts():
    assert judge_h30(h30_stats(0.02))[0] == "SURVIVES"
    assert judge_h30(h30_stats(-0.01))[0] == "FAILS"
    assert judge_h30(h30_stats(0.02, positive=2))[0] == "FAILS"
    assert judge_h30(h30_stats(0.02, n=49))[0] == "INCONCLUSIVE"
    assert judge_h30(h30_stats(0.02, judged=0))[0] == "INCONCLUSIVE"


def test_h30_small_t_changes_the_words_never_the_verdict():
    v, why = judge_h30(h30_stats(0.01, t=1.2))
    assert v == "SURVIVES — not distinguishable from zero"
    assert v.startswith("SURVIVES") and "t=+1.20" in why
    assert judge_h30(h30_stats(-0.01, t=-0.5))[0] == \
        "FAILS — not distinguishable from zero"
    assert judge_h30(h30_stats(0.02, t=None))[0] == \
        "SURVIVES — not distinguishable from zero"      # fewer than 2 windows


# ── H-31 and H-32: every clause can fail on its own ──────────────────
def arm_s(exp, total, per_pday, n=400):
    return dict(n=n, exp=exp, total=total, per_pday=per_pday)


GOOD_PAIR = dict(n=350, mean=0.08, t=2.5, judged=12, positive=8,
                 before=0.05, after=0.1)


@pytest.mark.parametrize("change,word", [
    ({}, "CONFIRMED"),
    ({"runner": arm_s(0.16, 500, 0.012)}, "FAILED"),     # < control + 0.05
    ({"runner": arm_s(-0.01, 500, 0.012),
      "control": arm_s(-0.08, 400, 0.010)}, "FAILED"),    # below 0R floor
    ({"runner": arm_s(0.20, 300, 0.012)}, "FAILED"),     # total lower
    ({"runner": arm_s(0.20, 500, 0.009)}, "FAILED"),     # per position-day
    ({"pair": dict(GOOD_PAIR, t=1.9)}, "FAILED"),        # not significant
    ({"pair": dict(GOOD_PAIR, positive=5)}, "FAILED"),   # 5/12 windows
    ({"pair": dict(GOOD_PAIR, before=-0.01)}, "FAILED"),  # not pre-2021
    ({"runner": arm_s(0.20, 500, 0.012, n=299)}, "INCONCLUSIVE"),
    ({"pair": dict(GOOD_PAIR, judged=0)}, "INCONCLUSIVE"),
])
def test_h31_each_clause(change, word):
    args = dict(runner=arm_s(0.20, 500, 0.012),
                control=arm_s(0.12, 400, 0.010), pair=GOOD_PAIR)
    args.update(change)
    assert judge_h31(args["runner"], args["control"], args["pair"])[0] == word


@pytest.mark.parametrize("change,word", [
    ({}, "CONFIRMED"),
    ({"variant": arm_s(0.54, 200, 0.05)}, "FAILED"),     # < +0.20pp
    ({"variant": arm_s(0.60, 150, 0.05)}, "FAILED"),     # total lower
    ({"variant": arm_s(0.60, 200, 0.03)}, "FAILED"),     # per position-day
    ({"pair": dict(GOOD_PAIR, t=1.0)}, "FAILED"),
    ({"pair": dict(GOOD_PAIR, positive=5)}, "FAILED"),
    ({"pair": dict(GOOD_PAIR, before=-1.0)}, "CONFIRMED"),  # H-31 only
    ({"variant": arm_s(0.60, 200, 0.05, n=299)}, "INCONCLUSIVE"),
])
def test_h32_each_clause(change, word):
    args = dict(variant=arm_s(0.60, 200, 0.05),
                control=arm_s(0.35, 180, 0.04), pair=GOOD_PAIR)
    args.update(change)
    assert judge_h32(args["variant"], args["control"], args["pair"])[0] == word


def test_percent_profile_reports_frequency_and_medians():
    ts = [trade(entry=100.0, exit=x) for x in (112.0, 104.0, 99.0, 97.0)]
    p = percent_profile(ts)
    assert p["share_10pct_plus"] == 0.25 and p["win_rate"] == 0.5
    assert p["median_win_pct"] == pytest.approx(8.0)      # (4 + 12) / 2
    assert p["median_loss_pct"] == pytest.approx(-2.0)    # (-3 + -1) / 2
    assert p["worst_pct"] == pytest.approx(-3.0)


def test_stop_distance_is_initial_risk_over_entry():
    assert rs.stop_distance_pct([trade(entry=100.0, r_denom=4.0),
                                 trade(entry=50.0, r_denom=1.0)]) == \
        pytest.approx(3.0)


def test_time_adjusted_difference_removes_what_extra_days_earn():
    """Control in 2010: two trades, +0.4R over 10 position-days, so
    rho = 0.04R/day. A paired runner trade held 9 bars longer and +0.5R
    better has a time-adjusted difference of 0.5 - 0.04 x 9 = +0.14R."""
    c1 = trade(0.1, ticker="A", sig="2010-01-04", bars=4, year="2010")
    c2 = trade(0.3, ticker="B", sig="2010-02-01", bars=4, year="2010")
    r1 = trade(0.6, ticker="A", sig="2010-01-04", bars=13, year="2010")
    a = dict(windows=[("2010", [r1])], thin=0, dropped=0, suspect=[])
    b = dict(windows=[("2010", [c1, c2])], thin=0, dropped=0, suspect=[])
    assert rs.control_rates(b)["2010"] == pytest.approx(0.04)
    assert paired(a, b)["mean"] == pytest.approx(0.5)
    assert paired(a, b, adjust=True)["mean"] == pytest.approx(0.14)


def test_a_longer_hold_with_no_skill_shows_no_time_adjusted_edge():
    """A variant that earns exactly the control's daily rate on its extra
    days has a raw edge and a time-adjusted edge of zero."""
    rate = 0.02
    keys = [(f"K{i}", f"2010-01-{i + 1:02d}") for i in range(12)]
    ctl = [trade(rate * 6, ticker=k, sig=d, bars=5, year="2010")
           for k, d in keys]
    var = [trade(rate * 16, ticker=k, sig=d, bars=15, year="2010")
           for k, d in keys]
    a = dict(windows=[("2010", var)], thin=0, dropped=0, suspect=[])
    b = dict(windows=[("2010", ctl)], thin=0, dropped=0, suspect=[])
    assert paired(a, b)["mean"] == pytest.approx(0.2)
    assert paired(a, b, adjust=True)["mean"] == pytest.approx(0.0, abs=1e-12)


def test_a_quarantined_trade_removes_its_pair_from_both_arms():
    bad = trade(-60.0, ticker="Q", sig="2010-05-05", year="2010")
    keep = trade(0.2, ticker="K", sig="2010-06-06", year="2010")
    partner = trade(-6.0, ticker="Q", sig="2010-05-05", year="2010")
    control = dict(windows=[("2010", [keep])], thin=0, dropped=0,
                   suspect=[bad])
    variant = dict(windows=[("2010", [partner, keep])], thin=0, dropped=0,
                   suspect=[])
    v2, c2, rv, rc, keys = rs.drop_quarantined_pairs(variant, control)
    assert [t.ticker for _, ts in v2["windows"] for t in ts] == ["K"]
    assert (rv, rc) == (1, 0) and keys == [("Q", "2010-05-05")]


def test_history_must_reach_back_before_2009(tmp_path):
    import pandas as pd
    from mve.store import DataStore
    st = DataStore(str(tmp_path))

    def spy(first):
        days = pd.bdate_range(first, periods=40).date.astype(str)
        return pd.DataFrame({"trade_date": days, "open": 1.0, "high": 1.0,
                             "low": 1.0, "close": 1.0, "volume": 1,
                             "ticker": "SPY"})
    st.ingest_bars(spy("2007-02-01"))
    assert "re-run the backfill deeper" in rs.history_problem(st)
    st2 = DataStore(str(tmp_path / "b"))
    st2.ingest_bars(spy("2006-12-12"))
    assert rs.history_problem(st2) is None


def test_concurrency_counts_every_session_including_empty_ones():
    """One position Mon-Fri, three empty weeks, one more Mon-Fri: 10
    position-sessions over 25 sessions is 0.4 open on average, not 1.0."""
    import pandas as pd
    sessions = list(pd.bdate_range("2010-01-04", "2010-02-05")
                    .date.astype(str))
    a = T(entry_date="2010-01-04", exit_date="2010-01-08")
    b = T(entry_date="2010-02-01", exit_date="2010-02-05")
    avg, p95 = rs.concurrency([a, b], sessions)
    assert avg == pytest.approx(10 / 25) and p95 == 1
    # a holiday is not a session, so it is never counted as a day open
    no_mlk = [d for d in sessions if d != "2010-01-18"]
    c = T(entry_date="2010-01-15", exit_date="2010-01-19")
    # sessions Jan 4 - Jan 19 without the 18th: 11; open on 2 of them
    assert rs.concurrency([c], no_mlk)[0] == pytest.approx(2 / 11)


# ── wiring: each arm gets exactly its registered switches ────────────
def test_run_study_wires_the_registered_arms(monkeypatch):
    calls = []

    def fake_bt(store, **kw):
        calls.append(kw)
        y = (kw.get("start") or "2010")[:4]
        ts = [trade(0.1, year=y, ticker=f"S{i}", sig=f"{y}-01-{i + 1:02d}")
              for i in range(12)]
        return T(trades=ts, thin_stop_signals=0, dropped_at_end=0,
                 suspect_trades=[])
    monkeypatch.setattr(rs, "run_backtest", fake_bt)
    monkeypatch.setattr(rs, "test_splits", lambda: [
        (None, None, "2009-01-01", "2009-12-31"),
        (None, None, "2010-01-01", "2010-12-31")])
    res = rs.run_study(store=None)

    def arms(**want):
        return [c for c in calls
                if all(c.get(k, None) == v for k, v in want.items())]
    bps = rs.REALISTIC_BPS
    # H-30, house windows: per-year calls, live path, managed and control
    live_years = [c for c in calls if c["active"] is None
                  and not c.get("close_at_end")]
    assert {(c["start"], c.get("manage_entry_day", False),
             c.get("cost_bps", 0.0)) for c in live_years} == {
        (s, m, b) for s in ("2009-01-01", "2010-01-01")
        for m in (True, False) for b in (bps, 0.0)}
    assert all(c["max_gap_pct"] == rs.MAX_ENTRY_GAP for c in calls)
    # unfiltered context: gross and net, both arms
    unf = arms(active=UNFILTERED)
    assert {(c.get("manage_entry_day", False), c.get("cost_bps", 0.0))
            for c in unf} == {(True, bps), (False, bps), (True, 0.0),
                              (False, 0.0)}
    assert {(c.get("manage_entry_day", False), c.get("cost_bps", 0.0))
            for c in arms(active=SECONDARY)} == {
        (m, b) for m in (True, False) for b in (bps, 0.0)}
    # H-31 / H-32: continuous from the first test window, closed at end
    cont = [c for c in calls if c.get("close_at_end")]
    assert len(cont) == 3
    assert all(c["start"] == "2009-01-01" and c["end"] == "2010-12-31"
               and c["runout"] and c["active"] is None
               and c["cost_bps"] == bps and c["manage_entry_day"]
               for c in cont)
    assert sorted((c.get("exit_policy") is not None,
                   c.get("stop_floor_atr") or 0.0) for c in cont) == \
        sorted([(False, 0.0), (True, 0.0), (False, STOP_FLOOR_ATR)])
    assert [c.get("exit_policy") for c in cont
            if c.get("exit_policy")] == [RUNNER]
    # caches: one per population, shared across its arms
    by_pop = {}
    for c in calls:
        by_pop.setdefault(c["active"], set()).add(id(c["detect_cache"]))
    assert all(len(v) == 1 for v in by_pop.values())
    assert len({next(iter(v)) for v in by_pop.values()}) == 3
    for key in ("h30_primary", "h30_secondary", "h30_unfiltered", "h31",
                "h32"):
        assert key in res
    text = rs.format_study(res)
    for phrase in ("H-30", "H-31", "H-32", "committed baseline",
                   "end_of_data", "time-adjusted paired difference",
                   "raw paired difference", "license nothing",
                   "pairs removed", "quarantined runner", "worst trade",
                   "difference"):
        assert phrase in text


def test_continuous_assigns_trades_to_their_signal_year(monkeypatch):
    """A signal on 2009-12-31 that fills in 2010 counts in 2009."""
    late = trade(year="2010", sig="2009-12-31")
    def fake_bt(store, **kw):
        return T(trades=[late, trade(year="2010", sig="2010-02-02"),
                         trade(year="2010", sig="2010-03-03")],
                 thin_stop_signals=2, dropped_at_end=0, suspect_trades=[])
    monkeypatch.setattr(rs, "run_backtest", fake_bt)
    arm_ = rs.continuous(None, [("a", "b", "2009-01-01", "2009-12-31"),
                                ("a", "b", "2010-01-01", "2010-12-31")], None)
    assert [(y, len(ts)) for y, ts in arm_["windows"]] == [("2009", 1),
                                                           ("2010", 2)]
    assert arm_["thin"] == 2
