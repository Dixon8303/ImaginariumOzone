"""Order handling found wanting by the post-merge review of #202.

Making the bracket legs good-till-cancelled kept the stops alive, but a
GTC order also outlives the run that is meant to end it. These pin the
fixes: re-arming without a window with no stop, cancels that tolerate a
leg already gone, entries cancelled once their one session is over even
when the evening run is late or missed, the unfilled rest of a partly
filled entry, a rejected bracket that must not crash the run, micro exit
labels, and the order audit's dates in New York time.
"""
import io
import json
import urllib.error

import pandas as pd
import pytest

from paper import daily
from paper.alpaca_paper import PaperBroker
from paper.daily import (entry_session_over, exit_position, exit_reason,
                         preopen_report, settle_partial_entries)
from paper.order_audit import _day, bracket_rows, verdict
from tests.test_paper_daily import (TODAY, FakeBroker, breakout_universe,
                                    ledger_in_tmp)  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(daily, "_sleep", lambda s: None)


def bench(*dates):
    return {daily.BENCHMARK: pd.DataFrame({"trade_date": list(dates)})}


# ── when is an entry's one session over? ──────────────────────────────
FRI, MON, TUE = "2026-08-14", "2026-08-17", "2026-08-18"


@pytest.mark.parametrize("bars,today,open_,over", [
    (bench(FRI), "2026-08-15", False, False),   # Fri entry, Saturday run
    (bench(FRI), MON, False, False),            # Monday bars not published
    (bench(FRI, MON), MON, True, False),        # Monday's bar still forming
    (bench(FRI, MON), MON, False, True),        # Monday closed: it is over
    (bench(FRI, MON), TUE, False, True),        # a late run sees Monday ran
    (bench(FRI, MON, TUE), TUE, True, True),    # mid-session, Monday is done
    ({}, MON, False, False),                    # no bars: never guess
])
def test_entry_session_over(bars, today, open_, over):
    assert entry_session_over(FRI, bars, today, open_) is over


# ── the evening run with stale bars still ends finished entries ───────
def stale_entry(entry_date):
    return {"open": {"WORK": dict(
        entry_date=entry_date, entry=100.0, entry_estimated=True,
        entry_cap=102.0, signal_close=100.0, stop=95.0, target=115.0,
        qty=10, order_id="ord-WORK", setup="RS-02")}, "closed": []}


class Working(FakeBroker):
    def order(self, order_id):
        return {"id": order_id, "status": "new"}


def test_stale_bars_run_cancels_an_entry_whose_session_ran():
    """Placed Thursday for Friday; Friday's bars are in but this is
    Monday's run before Monday's bars exist. Friday's session is over."""
    broker = Working()
    daily.save_ledger(stale_entry("2026-08-13"))
    report = daily.run(broker, breakout_universe(), MON)
    assert "No session today" in report
    assert "WORK" in broker.cancelled
    assert "WORK" not in daily.load_ledger()["open"]
    assert "Cancelled unfilled entries" in report


def test_weekend_run_leaves_fridays_entry_for_mondays_open():
    broker = Working()
    daily.save_ledger(stale_entry(FRI))
    daily.run(broker, breakout_universe(), "2026-08-15")
    assert broker.cancelled == []
    assert "WORK" in daily.load_ledger()["open"]


# ── the pre-open run gets there before the bell ───────────────────────
class Cancels(Working):
    def __init__(self):
        super().__init__()
        self.cancelled_ids = []

    def cancel_order(self, order_id):
        self.cancelled_ids.append(order_id)
        return True


def test_preopen_cancels_a_stale_entry_by_id_and_writes_no_ledger():
    broker = Cancels()
    ledger = stale_entry("2026-08-13")              # session: Friday, over
    ledger["open"]["NEW"] = dict(ledger["open"]["WORK"], entry_date=FRI,
                                 order_id="ord-NEW")   # for Monday's open
    daily.save_ledger(ledger)
    before = daily.load_ledger()
    text = preopen_report(broker, breakout_universe(), MON)
    assert broker.cancelled_ids == ["ord-WORK"]
    assert broker.cancelled == []                    # never by symbol
    assert broker.brackets == []
    assert daily.load_ledger() == before
    assert "CANCELLED THIS MORNING (1)" in text
    assert "ORDERS QUEUED FOR THE OPEN (1): NEW" in text


# ── a partly filled entry ─────────────────────────────────────────────
def held(qty):
    return {"KO": {"qty": str(qty), "unrealized_pl": "0"}}


def ko(**extra):
    r = dict(entry_date="2026-08-13", entry=98.0, entry_estimated=False,
             stop=95.0, target=110.0, qty=10, order_id="ord-KO",
             setup="RS-02")
    r.update(extra)
    return {"open": {"KO": r}, "closed": []}


class Partial(FakeBroker):
    def __init__(self, status, filled):
        super().__init__(positions=held(filled))
        self.status, self.filled, self.lookups = status, filled, 0
        self.cancelled_ids = []

    def order(self, order_id):
        self.lookups += 1
        return {"id": order_id, "status": self.status,
                "filled_qty": str(self.filled), "filled_avg_price": "98.40"}

    def cancel_order(self, order_id):
        self.cancelled_ids.append(order_id)
        return True


def test_the_unfilled_rest_of_a_partial_entry_is_cancelled():
    broker = Partial("partially_filled", 6)
    ledger = ko()
    notes = settle_partial_entries(broker, ledger, held(6), bench(FRI), FRI,
                                   session_open=False)
    rec = ledger["open"]["KO"]
    assert broker.cancelled_ids == ["ord-KO"]        # that order only
    assert broker.cancelled == []                    # legs left in place
    assert rec["qty"] == 6 and rec["rearm"] is True
    assert rec["entry"] == pytest.approx(98.40)
    assert "filled 6 of 10" in notes["KO"]


def test_a_partial_entry_inside_its_session_is_left_working():
    broker = Partial("partially_filled", 6)
    ledger = ko(entry_date="2026-08-13")
    settle_partial_entries(broker, ledger, held(6), bench("2026-08-13", FRI),
                           FRI, session_open=True)
    assert broker.cancelled_ids == [] and ledger["open"]["KO"]["qty"] == 10


def test_a_fully_filled_entry_is_marked_and_never_looked_up_again():
    broker = Partial("filled", 10)
    ledger = ko()
    for _ in range(3):
        settle_partial_entries(broker, ledger, held(10), bench(FRI), FRI,
                               session_open=False)
    assert broker.lookups == 1
    assert ledger["open"]["KO"]["entry_complete"] is True
    assert broker.cancelled_ids == []


def test_partial_fill_through_the_whole_run_resizes_the_stop():
    broker = Partial("partially_filled", 6)
    daily.save_ledger(ko(stop=480.0, target=560.0))   # fixture KO ~515
    report = daily.run(broker, breakout_universe(), TODAY)
    rec = daily.load_ledger()["open"]["KO"]
    assert broker.ocos == [("KO", 6, 480.0, 560.0)]
    assert "rearm" not in rec and rec["qty"] == 6
    assert "filled 6 of 10" in report


# ── cancels that meet a leg already gone ──────────────────────────────
def http_error(code):
    return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(b"{}"))


@pytest.fixture
def alpaca(monkeypatch):
    monkeypatch.setenv("RS_PAPER_ARMED", "YES")
    monkeypatch.setenv("APCA_API_KEY_ID", "k")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "s")
    calls, script = [], {}

    def fake_urlopen(req, timeout=30):
        calls.append((req.get_method(), req.full_url))
        script.setdefault("bodies", []).append(
            json.loads(req.data) if req.data else None)
        result = script.get((req.get_method(), req.full_url.split("?")[0]
                             .rsplit("/", 1)[-1]))
        if isinstance(result, Exception):
            raise result

        class R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(result).encode() if result is not None \
                    else b""
        return R()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    return PaperBroker(), calls, script


def test_cancel_order_treats_404_and_422_as_already_gone(alpaca):
    broker, calls, script = alpaca
    script[("DELETE", "a")] = http_error(422)
    script[("DELETE", "b")] = http_error(404)
    assert broker.cancel_order("a") is False
    assert broker.cancel_order("b") is False
    script[("DELETE", "c")] = http_error(500)
    with pytest.raises(urllib.error.HTTPError):
        broker.cancel_order("c")


def test_cancelling_a_bracket_survives_the_sibling_leg_already_gone(alpaca):
    """GET open orders lists both legs; cancelling the first takes the
    second with it, whose DELETE then answers 422."""
    broker, calls, script = alpaca
    script[("GET", "orders")] = [{"id": "tp"}, {"id": "sl"}]
    script[("DELETE", "sl")] = http_error(422)
    assert broker.cancel_symbol_orders("KO") == 1
    assert [c for c in calls if c[0] == "DELETE"] == [
        ("DELETE", daily_url("tp")), ("DELETE", daily_url("sl"))]


def test_a_real_cancel_error_is_raised_after_trying_every_order(alpaca):
    broker, calls, script = alpaca
    script[("GET", "orders")] = [{"id": "x"}, {"id": "y"}]
    script[("DELETE", "x")] = http_error(500)
    with pytest.raises(urllib.error.HTTPError):
        broker.cancel_symbol_orders("KO")
    assert ("DELETE", daily_url("y")) in calls


def daily_url(order_id):
    from paper.alpaca_paper import PAPER_URL
    return f"{PAPER_URL}/v2/orders/{order_id}"


def test_exit_still_closes_when_the_cancel_fails():
    class CancelFails(FakeBroker):
        def cancel_symbol_orders(self, symbol):
            raise RuntimeError("422 order is not cancelable")

    broker = CancelFails()
    exit_position(broker, "KO")
    assert broker.closed_syms == ["KO"]


# ── a rejected bracket ────────────────────────────────────────────────
def test_a_rejected_bracket_is_a_skip_and_the_ledger_is_still_saved():
    class Rejects(FakeBroker):
        def submit_bracket(self, *a, **k):
            raise RuntimeError("take_profit.limit_price must be >= base")

    report = daily.run(Rejects(), breakout_universe(), TODAY)
    assert "bracket rejected by the broker" in report
    assert "NVDA" not in daily.load_ledger()["open"]


# ── micro exits keep their reason ─────────────────────────────────────
def test_micro_exit_is_booked_with_its_reason_not_as_time():
    rec = dict(stop=95.67, target=108.8, closing=TODAY,
               exit_hint="stop (micro, enforced at the close)")
    assert exit_reason(rec, {"type": "market"}, 95.10).startswith("stop")


# ── order audit dates ─────────────────────────────────────────────────
def test_audit_dates_are_new_york_trading_days():
    assert _day("2026-09-03T00:30:00Z") == "2026-09-02"    # 20:30 EDT
    assert _day("2026-12-03T01:30:00.123456789Z") == "2026-12-02"
    assert _day("2026-09-02T13:30:00Z") == "2026-09-02"
    assert _day(None) is None


def test_a_late_expiry_stamp_still_reads_as_the_entry_day():
    order = {"order_class": "bracket", "side": "buy", "symbol": "KO",
             "time_in_force": "day", "filled_at": "2026-09-02T13:31:00Z",
             "legs": [{"type": "stop", "time_in_force": "day",
                       "expired_at": "2026-09-03T00:05:00Z"},
                      {"type": "limit", "time_in_force": "day",
                       "expired_at": "2026-09-03T00:05:00Z"}]}
    rows = bracket_rows([order])
    assert rows[0]["stop"] == ("expired", "2026-09-02")
    assert verdict(rows)[0].startswith("CONFIRMED")


# ── backstops from the state-machine review ───────────────────────────
def test_doctrine_entries_carry_the_tag_the_sweep_looks_for(alpaca):
    from paper.alpaca_paper import ENTRY_TAG
    broker, calls, script = alpaca
    broker.submit_bracket("KO", 10, 95.0, 110.0, limit_price=102.0)
    broker.submit_bracket("KO", 10, 95.0, 110.0, limit_price=102.0)
    a, b = (body["client_order_id"] for body in script["bodies"])
    assert a.startswith(ENTRY_TAG) and a != b      # unique per order


class Sweepable(Cancels):
    def __init__(self, rows):
        super().__init__()
        self.rows = rows

    def orders(self, status="open", symbols=None, limit=50):
        return self.rows if status == "open" and symbols is None else []


def test_an_entry_of_ours_with_no_record_is_cancelled_and_nothing_else():
    rows = [{"id": "x", "side": "buy", "symbol": "MSFT",
             "client_order_id": "rs-entry-abc"},              # orphan: ours
            {"id": "h", "side": "buy", "symbol": "AAPL",
             "client_order_id": "my-own-order"},              # by hand
            {"id": "ord-WORK", "side": "buy", "symbol": "WORK",
             "client_order_id": "rs-entry-def"},              # has a record
            {"id": "s", "side": "sell", "symbol": "KO",
             "client_order_id": "rs-entry-ghi"}]              # not an entry
    broker = Sweepable(rows)
    assert daily.cancel_orphan_entries(broker, stale_entry(FRI)) == ["MSFT"]
    assert broker.cancelled_ids == ["x"]


def test_a_crashed_runs_orphan_is_cancelled_by_the_next_run():
    broker = Sweepable([{"id": "x", "side": "buy", "symbol": "MSFT",
                         "client_order_id": "rs-entry-abc"}])
    report = daily.run(broker, breakout_universe(), TODAY)
    assert "x" in broker.cancelled_ids
    assert "ORDER HOUSEKEEPING" in report and "MSFT" in report


class LateFill(FakeBroker):
    def __init__(self):
        super().__init__(positions={"KO": {"qty": "10",
                                           "unrealized_pl": "0"}})

    def order(self, order_id):
        return {"id": order_id, "status": "filled", "filled_qty": "10",
                "filled_avg_price": "101.00",
                "filled_at": "2026-08-14T14:05:00Z"}


def test_an_entry_that_filled_after_its_session_is_sold_off_the_record():
    """Placed on the 12th for the 13th; filled on the 14th."""
    broker = LateFill()
    daily.save_ledger(ko(entry_date="2026-08-12", entry_estimated=True,
                         stop=480.0, target=560.0))
    report = daily.run(broker, breakout_universe(), TODAY)
    rec = daily.load_ledger()["open"]["KO"]
    assert broker.closed_syms == ["KO"]
    assert rec["off_record"].startswith("filled 2026-08-14")
    assert rec["closing"] == TODAY and "LATE FILL" in report


def test_a_fill_inside_its_session_is_an_ordinary_trade():
    broker = LateFill()
    daily.save_ledger(ko(entry_date="2026-08-13", entry_estimated=True,
                         stop=480.0, target=560.0))
    daily.run(broker, breakout_universe(), TODAY)
    rec = daily.load_ledger()["open"]["KO"]
    assert broker.closed_syms == [] and "off_record" not in rec


def test_off_record_trades_stay_out_of_the_doctrine_numbers():
    t = dict(ticker="KO", entry_date="2026-12-15", r=-1.0)
    lines = daily.record_lines([dict(t, r=2.0),
                                dict(t, r=-5.0, off_record="late")])
    assert "1 closed" in lines[0] and "+2.00R" in lines[0]
    assert any("off the record: 1 late fill" in l for l in lines)


def test_closing_a_partial_entry_cancels_its_working_remainder():
    class StoppedOut(Partial):
        def __init__(self):
            super().__init__("partially_filled", 6)
            self._positions = {}                   # the 6 shares stopped out

    broker = StoppedOut()
    daily.save_ledger(ko())
    report = daily.run(broker, breakout_universe(), TODAY)
    assert broker.cancelled_ids == ["ord-KO"]
    assert "KO" not in daily.load_ledger()["open"]
    assert "unfilled rest of its entry was cancelled" in report


# ── second review round: stops being cancelled, splits ────────────────
from paper.daily import adjust_for_splits, protective_stops  # noqa: E402


@pytest.mark.parametrize("status,counts", [
    ("held", True), ("new", True), ("accepted", True),
    ("pending_cancel", False), ("canceled", False), ("expired", False)])
def test_a_stop_being_cancelled_is_not_protection(status, counts):
    class B(FakeBroker):
        def orders(self, status="open", symbols=None, limit=50):
            return [{"symbol": "KO", "side": "sell", "type": "stop",
                     "qty": "47", "status": leg_status}]
    leg_status = status
    assert bool(protective_stops(B(), "KO")) is counts


def split_case(broker_qty, broker_px):
    ledger = ko(qty=47, entry=98.0, stop=95.0, target=104.0)
    positions = {"KO": {"qty": str(broker_qty),
                        "avg_entry_price": str(broker_px)}}
    return ledger, positions


def test_a_two_for_one_split_rescales_the_levels():
    ledger, positions = split_case(94, 49.0)
    notes = adjust_for_splits(ledger, positions, TODAY)
    rec = ledger["open"]["KO"]
    assert (rec["entry"], rec["stop"], rec["target"]) == (49.0, 47.5, 52.0)
    assert rec["qty"] == 94 and rec["rearm"] is True
    assert "split detected" in notes["KO"]


def test_a_reverse_split_rescales_too():
    ledger, positions = split_case(4, 1176.0)      # 1-for-12, cash in lieu
    adjust_for_splits(ledger, positions, TODAY)
    assert ledger["open"]["KO"]["stop"] == pytest.approx(95.0 * 12)


@pytest.mark.parametrize("qty,px", [
    (47, 98.40),       # an ordinary fill difference
    (47, 60.0),        # price far off but shares unchanged: not a split
    (94, 98.0),        # shares doubled at the same price: not a split
])
def test_nothing_that_is_not_a_split_is_rescaled(qty, px):
    ledger, positions = split_case(qty, px)
    assert adjust_for_splits(ledger, positions, TODAY) == {}
    assert ledger["open"]["KO"]["stop"] == 95.0


def test_split_through_the_run_rearms_instead_of_selling():
    """Bars are split-adjusted, so without the rescale the close (~515 in
    the fixture) would be read against pre-split levels."""
    broker = FakeBroker(positions={"KO": {"qty": "20",
                                          "avg_entry_price": "500.0",
                                          "unrealized_pl": "0"}})
    daily.save_ledger(ko(qty=10, entry=1000.0, stop=960.0, target=1120.0,
                         entry_complete=True))
    report = daily.run(broker, breakout_universe(), TODAY)
    rec = daily.load_ledger()["open"]["KO"]
    assert broker.closed_syms == []
    assert rec["stop"] == pytest.approx(480.0) and rec["qty"] == 20
    assert broker.ocos == [("KO", 20, 480.0, 560.0)]
    assert "split detected" in report
