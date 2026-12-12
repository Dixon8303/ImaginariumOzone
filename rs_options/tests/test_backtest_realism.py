"""Backtester switches added for H-30, H-31 and H-32 (docs/PREREGISTERED.md).

Every switch defaults OFF, so every earlier verdict stays reproducible;
these tests pin both the defaults and what each switch changes.
"""
import pandas as pd
import pytest

import mve.backtest as bt
from mve.backtest import (Position, manage_entry_day_bar, manage_with_policy,
                          run_backtest)
from mve.store import DataStore

DAYS = pd.bdate_range("2025-01-01", periods=120).date.astype(str)
SIGNAL = DAYS[80]          # the detector fires on this bar's close
ENTRY = DAYS[81]           # filled at this bar's open


def frame(ticker, rows):
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"])
    df["trade_date"] = DAYS[:len(df)]
    df["volume"] = 1_000_000
    df["ticker"] = ticker
    return df


def flat(n=120, px=100.0):
    return [(px, px * 1.005, px * 0.995, px)] * n


@pytest.fixture
def store(tmp_path, monkeypatch):
    """SPY flat; TEST flat at 100 except where a test overrides bars.
    The detector is patched to fire once, on SIGNAL, with stop 95."""
    st = DataStore(str(tmp_path))

    def build(test_rows):
        st.ingest_bars(frame("SPY", flat()))
        st.ingest_bars(frame("TEST", test_rows))
        return st

    def fake_detect(bars, features, active=None):
        # universe=["TEST"], so only TEST's bars ever reach the detector
        if str(bars["trade_date"].iloc[-1]) == SIGNAL:
            return [{"setup_id": "RS-02", "invalidation_price": 95.0,
                     "close": 100.0, "opportunity_score": 8}]
        return []

    monkeypatch.setattr(bt, "detect_all", fake_detect)
    monkeypatch.setattr(bt, "compute_features", lambda *a, **k: {})
    return build


def rows_with(overrides):
    rows = flat()
    for i, r in overrides.items():
        rows[i] = r
    return rows


def run(st, **kw):
    return run_backtest(st, universe=["TEST"], sector_map={},
                        active=("RS-02",), **kw)


# ── H-30: the entry day ───────────────────────────────────────────────
DAY1_DIP = rows_with({81: (100.0, 101.0, 94.0, 99.0),    # entry day: through 95
                      82: (99.0, 116.0, 98.0, 115.0)})   # then +3R the next day


def test_default_loop_never_examines_the_entry_day(store):
    """The behaviour every earlier verdict was produced under: the dip
    through the stop on day one is invisible, and the trade is a +3R
    winner the next day."""
    (t,) = run(store(DAY1_DIP)).trades
    assert t.exit_reason == "target" and t.r_multiple == pytest.approx(3.0)


def test_managed_entry_day_stops_the_dip_out(store):
    (t,) = run(store(DAY1_DIP), manage_entry_day=True).trades
    assert t.exit_reason == "stop_day1"
    assert t.exit_date == ENTRY and t.r_multiple == pytest.approx(-1.0)


def test_entry_day_target_is_taken_when_the_stop_is_not_touched(store):
    rows = rows_with({81: (100.0, 116.0, 99.0, 112.0)})
    (t,) = run(store(rows), manage_entry_day=True).trades
    assert t.exit_reason == "target_day1" and t.r_multiple == pytest.approx(3.0)


def test_entry_day_bar_touching_both_is_a_loss(store):
    rows = rows_with({81: (100.0, 116.0, 94.0, 105.0)})
    (t,) = run(store(rows), manage_entry_day=True).trades
    assert t.exit_reason == "stop_day1"


def test_quiet_entry_day_changes_nothing(store):
    rows = rows_with({82: (100.0, 116.0, 99.0, 115.0)})
    a = run(store(rows)).trades
    b = run(store(rows), manage_entry_day=True).trades
    assert [(t.exit_date, t.r_multiple) for t in a] == \
        [(t.exit_date, t.r_multiple) for t in b]


def test_entry_day_bar_helper():
    p = Position("T", "RS-02", "d0", "d1", 100.0, 95.0, 115.0, 5.0)
    assert manage_entry_day_bar(p, {"low": 95.0, "high": 101.0}) == (95.0, "stop_day1")
    assert manage_entry_day_bar(p, {"low": 96.0, "high": 115.0}) == (115.0, "target_day1")
    assert manage_entry_day_bar(p, {"low": 96.0, "high": 114.0}) == (None, None)
    assert manage_entry_day_bar(p, {"low": 96.0, "high": 200.0},
                                has_target=False) == (None, None)


# ── H-31: the trailing exit ───────────────────────────────────────────
RUNNER = dict(target_r=None, max_hold=60, trail_lookback=10)


def test_trail_uses_completed_bars_only_and_never_loosens():
    p = Position("T", "RS-02", "d0", "d1", 100.0, 95.0, float("inf"), 5.0)
    bar = {"open": 110.0, "high": 112.0, "low": 108.0, "close": 111.0}
    assert manage_with_policy(p, bar, RUNNER, trail_level=104.0) == (None, None)
    assert p.stop == 104.0
    manage_with_policy(p, bar, RUNNER, trail_level=101.0)
    assert p.stop == 104.0, "a lower trail level never loosens the stop"
    assert manage_with_policy(p, {"open": 106.0, "high": 106.0, "low": 103.0,
                                  "close": 104.0}, RUNNER, 104.0) == (104.0, "stop")
    assert manage_with_policy(p, {"open": 102.0, "high": 103.0, "low": 101.0,
                                  "close": 102.0}, RUNNER, 104.0) == (102.0, "gap_stop")


def test_runner_has_no_target_and_rides_a_trend(store):
    """A steady climb: the adopted exit sells at +3R; the runner keeps
    going until the 10-bar low is broken."""
    rows = flat()
    for i in range(81, 110):
        px = 100.0 + 2.0 * (i - 80)
        rows[i] = (px - 1.0, px + 1.0, px - 2.0, px)
    rows[110] = (156.0, 156.0, 120.0, 121.0)          # trend breaks
    for i in range(111, 120):
        rows[i] = (121.0, 122.0, 120.0, 121.0)
    st = store(rows)
    (adopted,) = run(st).trades
    (runner,) = run(st, exit_policy=RUNNER).trades
    assert adopted.exit_reason == "target" and adopted.r_multiple == pytest.approx(3.0)
    assert runner.exit_reason in ("stop", "gap_stop")
    assert runner.r_multiple > 5.0


def test_runner_time_exit_at_max_hold(store):
    rows = flat()
    for i in range(81, 120):
        px = 100.0 + 0.5 * (i - 80)
        rows[i] = (px, px + 0.2, px - 0.1, px + 0.1)
    st = store(rows)
    (t,) = run(st, exit_policy=dict(target_r=None, max_hold=20,
                                    trail_lookback=10)).trades
    assert t.exit_reason == "time" and t.bars_held == 20


# ── runout: positions open at a window's end ──────────────────────────
def test_default_drops_a_position_open_at_the_window_end(store):
    rows = rows_with({81: (100.0, 101.0, 99.0, 100.0)})
    st = store(rows)
    assert run(st, end=DAYS[85]).trades == []


def test_runout_follows_it_to_its_exit_but_takes_no_new_signal(store, monkeypatch):
    rows = flat()
    st = store(rows)
    (t,) = run(st, end=DAYS[85], runout=True).trades
    assert t.exit_reason == "time" and t.exit_date > DAYS[85]
    assert t.bars_held == bt.MAX_HOLD_BARS


# ── live entry filters ────────────────────────────────────────────────
def test_active_none_reaches_the_live_scanner_path(store, monkeypatch):
    """The live population is detect_all(active=None): ACTIVE_SETUPS
    with ENTRY_FILTERS, the call paper.daily makes. run_backtest must
    pass None through untouched."""
    seen = []
    real = bt.detect_all

    def spy(bars, features, active=None):
        seen.append(active)
        return real(bars, features, active=active)
    st = store(flat())
    monkeypatch.setattr(bt, "detect_all", spy)
    run_backtest(st, universe=["TEST"], sector_map={}, active=None)
    assert seen and set(seen) == {None}


# ── continuous runs: what happens at the end ─────────────────────────
def test_open_position_is_dropped_and_counted_by_default(store):
    res = run(store(flat()), end=DAYS[90])     # entered day 81, still open
    assert res.trades == [] and res.dropped_at_end == 1


def test_close_at_end_books_it_as_end_of_data(store):
    res = run(store(flat()), end=DAYS[90], close_at_end=True)
    (t,) = res.trades
    assert t.exit_reason == "end_of_data" and t.exit_date == DAYS[90]
    assert t.bars_held == 9 and res.dropped_at_end == 0


# ── the shared detection cache ───────────────────────────────────────
def test_detection_cache_reuses_signals_and_changes_nothing(store,
                                                           monkeypatch):
    """Only (ticker, day) pairs the first run never evaluated are
    computed again: here the entry day, when TEST was held in the first
    run (detection skipped) but already stopped out in the second."""
    st = store(DAY1_DIP)
    cache = {}
    first = run(st, detect_cache=cache)
    before = len(cache)
    calls = []
    monkeypatch.setattr(bt, "compute_features",
                        lambda *a, **k: calls.append(1) or {})
    second = run(st, manage_entry_day=True, detect_cache=cache)
    assert len(calls) == len(cache) - before == 1
    monkeypatch.setattr(bt, "compute_features", lambda *a, **k: {})
    plain = run(st, manage_entry_day=True)
    assert [(t.exit, t.exit_reason) for t in second.trades] == \
           [(t.exit, t.exit_reason) for t in plain.trades]
    assert first.trades[0].exit_reason == "target"


def test_detection_cache_never_crosses_populations(store, monkeypatch):
    st = store(flat())
    cache = {}
    run(st, detect_cache=cache)
    assert {k[2] for k in cache} == {("RS-02",)}
    run_backtest(st, universe=["TEST"], sector_map={}, active=("H-24",),
                 detect_cache=cache)
    assert {k[2] for k in cache} == {("RS-02",), ("H-24",)}


# ── defaults are the old behaviour ────────────────────────────────────
# ── H-32: the stop floor ──────────────────────────────────────────────
def wide_then_dip():
    """Range 10 a day before the signal (ATR14 = 10, so the 2-ATR floor
    is 100 - 20 = 80); quiet after entry except a dip to 94 on day 2."""
    rows = [(100.0, 105.0, 95.0, 100.0)] * 81 + flat(39)
    rows[82] = (100.0, 100.5, 94.0, 99.0)
    return rows


def test_stop_floor_widens_a_tight_stop(store):
    st = store(wide_then_dip())
    (tight,) = run(st).trades
    assert tight.exit_reason == "stop" and tight.exit == pytest.approx(95.0)
    (wide,) = run(st, stop_floor_atr=2.0).trades
    assert wide.exit_reason == "time"          # 94 is far above 80
    assert wide.r_multiple == pytest.approx(0.0, abs=0.01)   # R is now 20


def test_stop_floor_never_tightens_a_stop(store):
    """Flat bars: ATR14 = 1, floor 98 sits above the 95 invalidation,
    so the stop stays at 95 and nothing changes."""
    st = store(DAY1_DIP)
    a = run(st, manage_entry_day=True).trades
    b = run(st, manage_entry_day=True, stop_floor_atr=2.0).trades
    assert [(t.exit, t.exit_reason) for t in a] == \
           [(t.exit, t.exit_reason) for t in b]


def test_entry_checks_stay_on_the_invalidation_in_both_arms(store):
    """H-32: the variant takes exactly the fills the control takes. An
    open 0.3% above the 95 invalidation is a thin-stop skip for the
    control; with the floor it would be a valid 20-point stop, but it is
    still skipped, because the check uses the invalidation."""
    rows = [(100.0, 105.0, 95.0, 100.0)] * 81 + flat(39)
    rows[81] = (95.3, 96.0, 95.1, 95.5)         # opens just above 95
    st = store(rows)
    a, b = run(st), run(st, stop_floor_atr=2.0)
    assert a.trades == [] and b.trades == []
    assert a.thin_stop_signals == b.thin_stop_signals == 1


def test_atr14_is_cutlers_mean_true_range():
    bars = frame("X", [(100.0, 105.0, 95.0, 100.0)] * 20)
    assert bt.atr14(bars) == pytest.approx(10.0)
    assert bt.atr14(bars.iloc[:14]) is None


def test_defaults_are_unchanged(store):
    import inspect
    sig = inspect.signature(run_backtest).parameters
    for name in ("manage_entry_day", "runout", "close_at_end"):
        assert sig[name].default is False
    assert sig["detect_cache"].default is None
    assert sig["stop_floor_atr"].default is None
    assert sig["exit_policy"].default is None
