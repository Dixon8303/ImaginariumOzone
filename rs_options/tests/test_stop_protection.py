"""Stops and targets were live for one day. These pin the fix (2026-12-10).

Every stock entry was a `day` bracket. Alpaca gives a bracket's stop and
target legs the parent's time-in-force, so both expired at the close of
the session the entry filled. From day two each position had no stop and
no target, and ran until the 15-day time exit sold it at whatever the
price was. The forward record said so plainly and nobody read it that
way: "stop" exits at -2R to -5R, which a working stop cannot produce.
"""
import io
import json
import pathlib

import pandas as pd
import pytest

from paper import daily
from paper.daily import (STOPS_LIVE_FROM, audit_protection, exit_position,
                         exit_reason, load_ledger, protective_stops,
                         record_lines, run, save_ledger)

ROOT = pathlib.Path(daily.__file__).resolve().parents[1]
TODAY = "2026-12-14"


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(daily, "_sleep", lambda s: None)


# ── the evidence, from the committed record ───────────────────────────
def first_24():
    led = json.loads((ROOT / "docs" / "reports" / "paper_ledger.json")
                     .read_text())
    return [t for t in led["closed"] if t["entry_date"] < STOPS_LIVE_FROM][:24]


def test_the_record_that_gave_the_dead_stops_away():
    """A stop that works loses about 1R. Six "stops" lost 2R to 5R."""
    trades = first_24()
    assert len(trades) == 24
    blown = [t for t in trades if t["reason"] == "stop" and t["r"] <= -2.0]
    assert {t["ticker"] for t in blown} == {"F", "BAC", "JPM", "DAL",
                                            "AMZN", "IWM"}
    assert min(t["r"] for t in blown) == pytest.approx(-5.115)


def test_almost_every_trade_ran_to_the_time_exit():
    """22 of 24 were held 15+ business days — the time exit — because
    nothing else could end them. The two that were not stopped out on
    their ENTRY day, the only day the legs were alive."""
    held = [daily.bdays_between(t["entry_date"], t["exit_date"])
            for t in first_24()]
    assert sum(1 for h in held if h >= 15) == 22
    assert sorted(h for h in held if h < 15) == [1, 1]


# ── the broker now sends orders that last ─────────────────────────────
@pytest.fixture
def real_broker(monkeypatch):
    from paper import alpaca_paper
    monkeypatch.setenv("RS_PAPER_ARMED", "YES")
    monkeypatch.setenv("APCA_API_KEY_ID", "k")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "s")
    sent = []

    def fake_urlopen(req, timeout=30):
        sent.append((req.get_method(), req.full_url,
                     json.loads(req.data) if req.data else None))
        return io.BytesIO(b'{"id": "x", "is_open": true}')

    monkeypatch.setattr(alpaca_paper.urllib.request, "urlopen", fake_urlopen)
    return alpaca_paper.PaperBroker(), sent


def test_bracket_legs_are_good_till_cancelled(real_broker):
    broker, sent = real_broker
    broker.submit_bracket("KO", 47, 95.67, 108.80, limit_price=100.93)
    _, url, body = sent[-1]
    assert url.endswith("/v2/orders")
    assert body["time_in_force"] == "gtc", \
        "a `day` bracket's stop and target expire at the first close"
    assert body["order_class"] == "bracket" and body["type"] == "limit"
    assert body["stop_loss"] == {"stop_price": "95.67"}
    assert body["take_profit"] == {"limit_price": "108.80"}


def test_oco_exit_is_a_gtc_sell_with_both_legs(real_broker):
    broker, sent = real_broker
    broker.submit_oco_exit("KO", 47, 95.67, 108.80)
    body = sent[-1][2]
    assert body == {"symbol": "KO", "qty": "47", "side": "sell",
                    "type": "limit", "time_in_force": "gtc",
                    "order_class": "oco",
                    "take_profit": {"limit_price": "108.80"},
                    "stop_loss": {"stop_price": "95.67"}}


def test_market_clock(real_broker):
    broker, sent = real_broker
    assert broker.market_is_open() is True
    assert sent[-1][1].endswith("/v2/clock")


# ── the nightly audit ─────────────────────────────────────────────────
class Broker:
    def __init__(self, open_orders=None, fail=()):
        self.open_orders = open_orders or []
        self.fail = set(fail)
        self.cancelled, self.closed, self.ocos = [], [], []

    def orders(self, status="open", symbols=None, limit=50):
        if "orders" in self.fail:
            raise RuntimeError("503")
        return [o for o in self.open_orders
                if symbols in (None, o.get("symbol"))]

    def cancel_symbol_orders(self, symbol):
        self.cancelled.append(symbol)

    def close_position(self, symbol):
        if "close" in self.fail:
            raise RuntimeError("insufficient qty available")
        self.closed.append(symbol)

    def submit_oco_exit(self, symbol, qty, stop_price, target_price):
        if "oco" in self.fail:
            raise RuntimeError("rejected")
        self.ocos.append((symbol, qty, stop_price, target_price))
        return {"id": "oco"}


def rec(**extra):
    r = dict(entry_date="2026-12-11", entry=98.95, entry_estimated=False,
             stop=95.67, target=108.80, qty=47, order_id="o", setup="RS-02")
    r.update(extra)
    return r


def bars(close, sym="KO"):
    return {sym: pd.DataFrame({"trade_date": [TODAY], "close": [close]})}


POS = {"KO": {"qty": "47", "unrealized_pl": "0"}}
STOP_LEG = {"symbol": "KO", "side": "sell", "type": "stop", "qty": "47",
            "status": "held"}
TARGET_LEG = {"symbol": "KO", "side": "sell", "type": "limit", "qty": "47",
              "status": "new"}


def test_a_position_with_no_stop_is_rearmed_at_the_ledgers_levels():
    """The exact state of every position after its entry day, Sept-Dec."""
    ledger = {"open": {"KO": rec()}, "closed": []}
    broker = Broker()
    out = audit_protection(broker, POS, ledger, bars(99.0), TODAY)
    assert broker.ocos == [("KO", 47, 95.67, 108.80)]
    assert broker.closed == []
    assert out["KO"].startswith("stop RE-ARMED")
    assert ledger["open"]["KO"]["rearmed"] == TODAY


@pytest.mark.parametrize("orders", [
    [TARGET_LEG, STOP_LEG],                                # legs listed flat
    [{"symbol": "KO", "side": "buy", "type": "limit", "status": "filled",
      "legs": [TARGET_LEG, STOP_LEG]}],                    # legs nested
], ids=["flat", "nested"])
def test_a_live_stop_is_left_alone(orders):
    ledger = {"open": {"KO": rec()}, "closed": []}
    broker = Broker(orders)
    out = audit_protection(broker, POS, ledger, bars(99.0), TODAY)
    assert broker.ocos == [] and broker.cancelled == [] and broker.closed == []
    assert out["KO"] == "stop LIVE at the broker"


def test_a_target_leg_alone_is_not_protection():
    ledger = {"open": {"KO": rec()}, "closed": []}
    broker = Broker([TARGET_LEG])
    audit_protection(broker, POS, ledger, bars(99.0), TODAY)
    assert broker.cancelled == ["KO"], "free the shares the stale leg holds"
    assert broker.ocos == [("KO", 47, 95.67, 108.80)]


def test_a_stop_covering_part_of_the_position_is_topped_up_not_dropped():
    """The 20-share stop stays; an OCO for the uncovered 27 joins it.
    Cancelling first would leave nothing while the cancel settles — the
    re-arm race the post-merge review of #202 found."""
    ledger = {"open": {"KO": rec()}, "closed": []}
    broker = Broker([dict(STOP_LEG, qty="20")])
    out = audit_protection(broker, POS, ledger, bars(99.0), TODAY)
    assert broker.cancelled == []
    assert broker.ocos == [("KO", 27, 95.67, 108.80)]
    assert out["KO"].startswith("stop TOPPED UP")


class Racing(Broker):
    """The broker as it really behaves: a cancel is only a request, and
    a sell sent before it settles is refused for insufficient qty."""
    def __init__(self, refusals, open_orders=None):
        super().__init__(open_orders)
        self.refusals = refusals

    def submit_oco_exit(self, symbol, qty, stop_price, target_price):
        if self.refusals:
            self.refusals -= 1
            raise RuntimeError("insufficient qty available for order")
        return super().submit_oco_exit(symbol, qty, stop_price, target_price)


def test_rearm_waits_out_a_cancel_that_has_not_settled():
    ledger = {"open": {"KO": rec()}, "closed": []}
    broker = Racing(2, [TARGET_LEG])
    out = audit_protection(broker, POS, ledger, bars(99.0), TODAY)
    assert broker.cancelled == ["KO"]
    assert broker.ocos == [("KO", 47, 95.67, 108.80)]
    assert out["KO"].startswith("stop RE-ARMED")


def test_a_refused_top_up_falls_back_to_replacing_everything():
    """Shares held by some other sell order make the top-up fail; then
    the symbol's orders are cancelled and one OCO covers all 47."""
    ledger = {"open": {"KO": rec()}, "closed": []}
    broker = Racing(1, [dict(STOP_LEG, qty="20")])
    audit_protection(broker, POS, ledger, bars(99.0), TODAY)
    assert broker.cancelled == ["KO"]
    assert broker.ocos == [("KO", 47, 95.67, 108.80)]


def test_rearm_that_never_succeeds_is_reported_unprotected():
    ledger = {"open": {"KO": rec()}, "closed": []}
    broker = Racing(99)
    out = audit_protection(broker, POS, ledger, bars(99.0), TODAY)
    assert out["KO"].startswith("UNPROTECTED — re-arm failed")
    assert "rearmed" not in ledger["open"]["KO"]


def test_a_partly_filled_entry_gets_a_stop_sized_to_what_filled():
    """settle_partial_entries sets `rearm` after cancelling the rest: the
    bracket's legs were sized for the whole order, so they are replaced
    even though they 'cover' the held shares."""
    ledger = {"open": {"KO": rec(qty=6, rearm=True)}, "closed": []}
    broker = Broker([STOP_LEG])                       # leg for 47 shares
    out = audit_protection(broker, {"KO": {"qty": "6"}}, ledger,
                           bars(99.0), TODAY)
    assert broker.cancelled == ["KO"]
    assert broker.ocos == [("KO", 6, 95.67, 108.80)]
    assert "rearm" not in ledger["open"]["KO"]
    assert out["KO"].startswith("stop RE-ARMED")


@pytest.mark.parametrize("close,word", [(95.40, "stop"), (95.67, "stop"),
                                        (108.80, "target"), (112.0, "target")])
def test_closed_through_the_level_and_still_held_is_sold(close, word):
    """BAC closed at 59.66 against a 61.37 stop on 2026-09-14 and was
    held seven more sessions, down to 56.26. This is the backstop."""
    ledger = {"open": {"KO": rec()}, "closed": []}
    broker = Broker()
    out = audit_protection(broker, POS, ledger, bars(close), TODAY)
    assert broker.cancelled == ["KO"] and broker.closed == ["KO"]
    assert broker.ocos == []
    r = ledger["open"]["KO"]
    assert r["closing"] == TODAY and r["exit_hint"].startswith(word)
    assert out["KO"].startswith("EXIT SENT")


def test_an_exit_already_queued_tonight_is_not_sent_twice():
    ledger = {"open": {"KO": rec(closing=TODAY)}, "closed": []}
    broker = Broker()
    out = audit_protection(broker, POS, ledger, bars(90.0), TODAY)
    assert broker.closed == [] and broker.ocos == []
    assert out["KO"].startswith("exit queued")


def test_an_exit_from_an_earlier_session_that_never_completed_is_resent():
    ledger = {"open": {"KO": rec(closing="2026-12-11")}, "closed": []}
    broker = Broker()
    out = audit_protection(broker, POS, ledger, bars(99.0), TODAY)
    assert broker.closed == ["KO"]
    assert ledger["open"]["KO"]["closing"] == TODAY
    assert out["KO"].startswith("EXIT RE-SENT")


def test_unreadable_order_book_is_reported_not_guessed():
    ledger = {"open": {"KO": rec()}, "closed": []}
    broker = Broker(fail={"orders"})
    out = audit_protection(broker, POS, ledger, bars(99.0), TODAY)
    assert broker.ocos == [] and broker.cancelled == []
    assert out["KO"].startswith("protection UNVERIFIED")


def test_a_failed_rearm_is_called_unprotected():
    ledger = {"open": {"KO": rec()}, "closed": []}
    out = audit_protection(Broker(fail={"oco"}), POS, ledger, bars(99.0),
                           TODAY)
    assert out["KO"].startswith("UNPROTECTED — re-arm failed (rejected)")
    assert "rearmed" not in ledger["open"]["KO"]


def test_a_failed_exit_is_called_unprotected_and_retried_next_run():
    ledger = {"open": {"KO": rec()}, "closed": []}
    out = audit_protection(Broker(fail={"close"}), POS, ledger, bars(90.0),
                           TODAY)
    assert out["KO"].startswith("UNPROTECTED — exit failed")
    assert "closing" not in ledger["open"]["KO"]


@pytest.mark.parametrize("extra", [dict(entry_estimated=True),
                                   dict(fractional=True)],
                         ids=["unfilled-entry", "micro-fractional"])
def test_audit_skips_what_it_must_not_touch(extra):
    ledger = {"open": {"KO": rec(**extra)}, "closed": []}
    broker = Broker()
    assert audit_protection(broker, POS, ledger, bars(90.0), TODAY) == {}
    assert broker.closed == [] and broker.ocos == []


def test_missing_bars_still_get_a_stop():
    ledger = {"open": {"KO": rec()}, "closed": []}
    broker = Broker()
    audit_protection(broker, POS, ledger, {}, TODAY)
    assert broker.ocos == [("KO", 47, 95.67, 108.80)]


def test_protective_stops_ignores_other_symbols_and_sides():
    broker = Broker([STOP_LEG, dict(STOP_LEG, symbol="PFE"),
                     dict(STOP_LEG, side="buy"), TARGET_LEG])
    assert protective_stops(broker, "KO") == [STOP_LEG]
    assert protective_stops(Broker(fail={"orders"}), "KO") is None


# ── closing a position whose legs are still live ──────────────────────
def test_exit_retries_while_the_cancel_is_still_settling():
    class Slow(Broker):
        attempts = 0

        def close_position(self, symbol):
            Slow.attempts += 1
            if Slow.attempts < 3:
                raise RuntimeError("insufficient qty available")
            self.closed.append(symbol)

    broker = Slow()
    exit_position(broker, "KO")
    assert broker.cancelled == ["KO"] and broker.closed == ["KO"]
    assert Slow.attempts == 3


def test_exit_gives_up_loudly():
    with pytest.raises(RuntimeError):
        exit_position(Broker(fail={"close"}), "KO")


# ── what a trade's exit is called ─────────────────────────────────────
@pytest.mark.parametrize("order,record,expected", [
    ({"type": "stop"}, {}, "stop"),
    ({"type": "stop_limit"}, {}, "stop"),
    ({"type": "limit"}, {}, "target"),
    ({"type": "market"}, {"closing": "2026-12-11"}, "time"),
    ({"type": "market"}, {"closing": TODAY,
                          "exit_hint": "stop (enforced at the close)"},
     "stop (enforced at the close)"),
    ({"type": "market"}, {}, "other"),
])
def test_exit_reason_comes_from_the_order_that_sold(order, record, expected):
    assert exit_reason(rec(**record), order, 90.0) == expected


def test_a_time_exit_far_below_the_stop_is_no_longer_called_a_stop():
    """BAC, 2026-09-28: sold at market at 56.26 by the time exit, stop
    61.37, booked as "stop" at -5.1R."""
    bac = dict(entry=62.61, stop=61.37, target=66.34, closing="2026-09-25")
    assert exit_reason(bac, {"type": "market"}, 56.26) == "time"


def test_without_an_order_type_the_old_inference_still_applies():
    assert exit_reason(rec(), {}, 95.0) == "stop"
    assert exit_reason(rec(), None, 109.0) == "target"
    assert exit_reason(rec(), None, 100.0) == "time/other"


# ── the record is split, never rewritten ──────────────────────────────
def trade(entry_date, r):
    return dict(ticker="X", entry_date=entry_date, exit_date=entry_date,
                entry=1.0, exit=1.0, r=r, reason="x")


def test_record_is_split_at_the_fix_and_keeps_the_total():
    closed = [trade("2026-09-03", -5.115), trade("2026-10-05", 1.943),
              trade("2026-12-15", 1.0)]
    lines = record_lines(closed)
    assert lines[0].startswith("CUMULATIVE RECORD: 3 closed")
    assert "total -2.17R" in lines[0], "the old trades are not erased"
    assert f"entered before {STOPS_LIVE_FROM}: 2 closed" in lines[1]
    assert "NOT live after the entry day" in lines[1]
    assert "entered since (stops live for the whole hold): 1 closed" in lines[2]


def test_record_with_only_old_trades_says_none_since():
    lines = record_lines([trade("2026-09-03", -1.0)])
    assert lines[2].endswith("no closed trades yet")


def test_record_with_no_trades():
    assert record_lines([]) == ["CUMULATIVE RECORD: no closed trades yet"]


def test_real_ledger_reports_all_24_as_the_unprotected_era():
    led = json.loads((ROOT / "docs" / "reports" / "paper_ledger.json")
                     .read_text())
    before = [t for t in led["closed"] if t["entry_date"] < STOPS_LIVE_FROM]
    assert len(before) == 24
    assert f"entered before {STOPS_LIVE_FROM}: 24 closed" in \
        record_lines(before)[1]


# ── inside a real run ─────────────────────────────────────────────────
@pytest.fixture
def run_files(tmp_path, monkeypatch):
    monkeypatch.setattr(daily, "LEDGER_PATH", str(tmp_path / "ledger.json"))
    monkeypatch.setattr(daily, "REARM_PATH", str(tmp_path / "rearm.json"))
    from paper import growth_tracker, option_costs
    monkeypatch.setattr(growth_tracker, "GROWTH_LOG_PATH",
                        str(tmp_path / "growth.jsonl"))
    monkeypatch.setattr(option_costs, "COSTS_PATH",
                        str(tmp_path / "costs.jsonl"))


def held_ledger(sym="AAPL", **extra):
    r = dict(entry_date="2026-08-12", entry=500.0, entry_estimated=False,
             stop=480.0, target=560.0, qty=10, order_id="o", setup="H-25")
    r.update(extra)
    return {"open": {sym: r}, "closed": []}


def test_run_rearms_an_unprotected_position_and_says_so(run_files):
    from tests.test_paper_daily import FakeBroker, TODAY as T, breakout_universe
    save_ledger(held_ledger(), daily.LEDGER_PATH)
    broker = FakeBroker(positions={"AAPL": {"qty": "10",
                                            "unrealized_pl": "5"}})
    report = run(broker, breakout_universe(), T)
    assert ("AAPL", 10, 480.0, 560.0) in broker.ocos
    assert "[stop RE-ARMED tonight" in report
    assert "WITHOUT a confirmed live stop" not in report


def test_run_warns_loudly_when_a_position_cannot_be_protected(run_files):
    from tests.test_paper_daily import FakeBroker, TODAY as T, breakout_universe

    class NoOco(FakeBroker):
        def submit_oco_exit(self, *a):
            raise RuntimeError("rejected")

    save_ledger(held_ledger(), daily.LEDGER_PATH)
    broker = NoOco(positions={"AAPL": {"qty": "10", "unrealized_pl": "5"}})
    report = run(broker, breakout_universe(), T)
    assert "WARNING: 1 position(s) WITHOUT a confirmed live stop" in report
    assert "AAPL (UNPROTECTED — re-arm failed" in report


def test_run_survives_a_time_exit_the_broker_refuses(run_files):
    """Before, one refused close in the time-exit step ended the run."""
    from tests.test_paper_daily import FakeBroker, TODAY as T, breakout_universe

    class Refuses(FakeBroker):
        def close_position(self, symbol):
            raise RuntimeError("insufficient qty available")

    save_ledger(held_ledger(entry_date="2026-07-01"), daily.LEDGER_PATH)
    broker = Refuses(positions={"AAPL": {"qty": "10", "unrealized_pl": "5"}})
    report = run(broker, breakout_universe(), T)
    assert "EXIT FAILED — time exit" in report
    assert broker.brackets, "the rest of the run still happened"
    assert "closing" not in load_ledger(daily.LEDGER_PATH)["open"]["AAPL"]


def test_closed_record_carries_setup_and_the_real_exit_reason(run_files):
    from tests.test_paper_daily import FakeBroker, TODAY as T, breakout_universe

    class StoppedOut(FakeBroker):
        def orders(self, status="open", symbols=None, limit=50):
            if status == "closed" and symbols == "AAPL":
                return [{"side": "sell", "type": "stop",
                         "filled_avg_price": "479.50"}]
            return []

    save_ledger(held_ledger(), daily.LEDGER_PATH)
    run(StoppedOut(), breakout_universe(), T)
    (t,) = load_ledger(daily.LEDGER_PATH)["closed"]
    assert t["setup"] == "H-25" and t["reason"] == "stop"
    assert t["exit_order_type"] == "stop"
    assert t["r"] == pytest.approx(-1.025)


def test_digest_carries_the_protection_warning_and_the_split_record(
        tmp_path, monkeypatch):
    from datetime import datetime, timezone

    import paper.notify as notify
    reports = tmp_path / "docs" / "reports"
    reports.mkdir(parents=True)
    (reports / "paper_trading.txt").write_text(
        "generated: 2026-12-14\n\n"
        "  WARNING: 1 position(s) WITHOUT a confirmed live stop: KO (x)\n"
        "CUMULATIVE RECORD: 25 closed | win rate 36% | expectancy -0.71R | "
        "total -17.80R\n"
        "  entered before 2026-12-11: 24 closed | ...\n"
        "  entered since (stops live for the whole hold): 1 closed | win "
        "rate 100% | expectancy +1.000R | total +1.00R\n")
    (reports / "paper_growth.jsonl").write_text(
        '{"date": "2026-12-14", "equity": 91000.0}\n')
    monkeypatch.chdir(tmp_path)
    text = notify.digest(datetime(2026, 12, 14, 22, 0, tzinfo=timezone.utc))
    assert "WARNING: 1 position(s) have NO confirmed live stop" in text
    assert "since stops went live: 1 closed" in text
