"""paper.journal_export (read-only Alpaca export) and paper.journal_rows
(export -> trading-journal rows)."""
from __future__ import annotations

from datetime import date

import pytest

from paper import journal_export as je
from paper import journal_rows as jr


# ─── a small fake account ──────────────────────────────────────────────
def fill(i, sym, side, qty, price, time, order):
    return {"id": f"act{i}", "order_id": order, "symbol": sym, "side": side,
            "qty": str(qty), "price": str(price), "time": time, "type": "fill",
            "order_status": "filled"}


ORDERS = {
    # bracket: entry o1, target leg o1t, stop leg o1s (stop leg filled)
    "o1": {"id": "o1", "symbol": "NVDA", "order_class": "bracket", "tag": "rs-entry",
           "legs": [{"id": "o1t", "type": "limit", "limit_price": "230.00"},
                    {"id": "o1s", "type": "stop", "stop_price": "215.00"}]},
    # bracket whose legs expired; closed later at market (o2x)
    "o2": {"id": "o2", "symbol": "BAC", "order_class": "bracket", "tag": "",
           "legs": [{"id": "o2t", "type": "limit", "limit_price": "66.00"},
                    {"id": "o2s", "type": "stop", "stop_price": "61.00"}]},
    "o2x": {"id": "o2x", "symbol": "BAC", "order_class": "simple", "legs": []},
    # fractional entry without legs, partial exits by market orders
    "o3": {"id": "o3", "symbol": "F", "order_class": "simple", "legs": []},
    "o3x": {"id": "o3x", "symbol": "F", "order_class": "simple", "legs": []},
    "o3y": {"id": "o3y", "symbol": "F", "order_class": "simple", "legs": []},
    # option bought and still open
    "o4": {"id": "o4", "symbol": "NVDA260918C00220000", "order_class": "simple", "legs": []},
}
FILLS = [
    fill(1, "NVDA", "buy", 10, 220.00, "2026-09-02T13:30:05Z", "o1"),
    fill(2, "NVDA", "sell", 10, 215.00, "2026-09-03T15:00:00Z", "o1s"),
    fill(3, "BAC", "buy", 20, 62.50, "2026-09-02T13:30:07Z", "o2"),
    fill(4, "BAC", "sell", 20, 56.25, "2026-09-28T19:55:00Z", "o2x"),
    fill(5, "F", "buy", "3.5", 14.00, "2026-09-04T13:31:00Z", "o3"),
    fill(6, "F", "sell", "1.5", 15.00, "2026-09-05T14:00:00Z", "o3x"),
    fill(7, "F", "sell", "2", 13.00, "2026-09-08T14:00:00Z", "o3y"),
    fill(8, "NVDA260918C00220000", "buy", 2, 5.10, "2026-09-10T14:00:00Z", "o4"),
]
LEDGER = {"closed": [
    {"ticker": "BAC", "entry_date": "2026-09-02", "entry": 62.5, "exit": 56.25,
     "exit_date": "2026-09-28", "r": -4.1667, "reason": "stop"},
    {"ticker": "F", "entry_date": "2026-09-04", "entry": 14.0, "exit": 13.5714,
     "exit_date": "2026-09-08", "r": -0.4286, "reason": "time/other"},
]}


def export(**over):
    base = {"generated_at": "2026-12-28T22:30:00+00:00", "fills": list(FILLS),
            "cash": [{"id": "c1", "activity_type": "CSD", "date": "2026-09-15",
                      "net_amount": "5000", "description": "deposit"},
                     {"id": "c2", "activity_type": "DIV", "date": "2026-09-20",
                      "net_amount": "3.21", "description": "dividend"}],
            "orders": ORDERS,
            "positions": [{"symbol": "NVDA260918C00220000", "qty": "2",
                           "current_price": "6.00"}],
            "account": {"equity": "104000.00"},
            "portfolio_history": {"timestamp": [], "equity": [], "base_value": None},
            "errors": {}}
    base.update(over)
    return base


def rows(**over):
    return jr.build_rows(export(**over), LEDGER, today=date(2026, 12, 28))


def by_id(table, tid):
    return [r for r in table if r[0] == tid]


# ─── grouping ──────────────────────────────────────────────────────────
def test_trade_ids_and_count():
    out = rows()
    ids = [r[0] for r in out["trades"]]
    assert ids == ["AP-20260902-NVDA", "AP-20260902-BAC", "AP-20260904-F",
                   "AP-20260910-NVDA260918C00220000"]
    assert out["summary"]["closed"] == 3 and out["summary"]["open"] == 1


def test_partial_exits_are_one_trade_with_three_fills():
    x = by_id(rows()["executions"], "AP-20260904-F")
    assert [r[3] for r in x] == ["Entry", "Exit", "Exit"]
    assert [r[4] for r in x] == [3.5, 1.5, 2]


def test_fill_times_are_new_york_time():
    x = by_id(rows()["executions"], "AP-20260902-NVDA")
    assert x[0][1:3] == ["2026-09-02", "09:30:05"]      # 13:30Z = 09:30 EDT


def test_reversal_splits_the_crossing_fill():
    f = [fill(1, "TSLA", "buy", 5, 100, "2026-10-01T14:00:00Z", "a"),
         fill(2, "TSLA", "sell", 8, 101, "2026-10-01T15:00:00Z", "b"),
         fill(3, "TSLA", "buy", 3, 99, "2026-10-02T15:00:00Z", "c")]
    out = jr.build_rows(export(fills=f, positions=[]), {}, today=date(2026, 12, 28))
    t = {r[0]: r for r in out["trades"]}
    assert t["AP-20261001-TSLA"][8] == "Long" and t["AP-20261001-TSLA-2"][8] == "Short"
    x = out["executions"]
    assert [(r[0][-6:], r[3], r[4]) for r in x] == [
        ("1-TSLA", "Entry", 5), ("1-TSLA", "Exit", 5),
        ("TSLA-2", "Entry", 3), ("TSLA-2", "Exit", 3)]
    assert out["summary"]["realized_net"] == 5 + 6          # +1 x 5 long, +2 x 3 short


# ─── stops, targets, exit reasons ──────────────────────────────────────
def test_bracket_levels_and_stop_leg_exit():
    t = by_id(rows()["trades"], "AP-20260902-NVDA")[0]
    assert t[10] == 215.0 and t[11] == 230.0 and t[18] == "Stop hit"
    c = by_id(rows()["compliance"], "AP-20260902-NVDA")[0]
    assert c[4] == "Yes" and c[7] == "Yes" and c[8] == "Yes"


def test_expired_legs_market_close_is_stop_per_ledger_but_not_per_plan():
    t = by_id(rows()["trades"], "AP-20260902-BAC")[0]
    assert t[10] == 61.0 and t[18] == "Stop hit"
    c = by_id(rows()["compliance"], "AP-20260902-BAC")[0]
    assert c[8] == "No"          # filled 4.75 below a 1.50-wide stop: the plan failed


def test_fractional_entry_stop_derived_from_ledger_r():
    t = by_id(rows()["trades"], "AP-20260904-F")[0]
    assert t[10] == pytest.approx(13.0, abs=0.01)    # 14 - (13.5714-14)/-0.4286
    assert t[11] == "" and t[18] == "Time exit"
    assert "derived from the paper ledger" in t[21]


def test_option_row_shape_and_mark():
    t = by_id(rows()["trades"], "AP-20260910-NVDA260918C00220000")[0]
    assert t[2:5] == ["Options", "NVDA", "SEP26 220C"]
    assert t[6] == "RS Options (bot)" and t[13] == 6.0 and t[18] == ""
    assert rows()["summary"]["unrealized"] == pytest.approx((6.0 - 5.1) * 2 * 100)


def test_realized_pnl_total():
    s = rows()["summary"]
    expected = (215 - 220) * 10 + (56.25 - 62.5) * 20 + (1.5 * 15 + 2 * 13 - 3.5 * 14)
    assert s["realized_net"] == pytest.approx(expected)


# ─── cash, starting balance, reconciliation ────────────────────────────
def test_cash_flows_are_separate_and_typed():
    c = rows()["cash"]
    assert c[0][:3] == ["2026-09-15", "Deposit", 5000]
    assert c[1][1] == "Adjustment" and c[1][2] == pytest.approx(3.21)


def test_start_balance_from_history_day_before_first_fill():
    ph = {"timestamp": [1788235200, 1788321600], "equity": [100000.0, 100100.0],
          "base_value": 100000}                     # 2026-09-01, 2026-09-02 (NY)
    out = rows(portfolio_history=ph)
    assert out["settings"]["start_balance"] == 100000
    assert out["settings"]["start_date"] == "2026-09-02"


def test_start_balance_derived_when_no_history():
    out = rows()
    s = out["summary"]
    assert out["settings"]["start_balance"] == pytest.approx(
        104000 - s["realized_net"] - s["unrealized"] - s["net_cash_flows"])


def test_statements_only_on_flat_days():
    f = [fill(1, "KO", "buy", 10, 60, "2026-10-01T14:00:00Z", "a"),
         fill(2, "KO", "sell", 10, 61, "2026-10-02T15:00:00Z", "b")]
    ts = [1790827200 + 86400 * i for i in range(4)]   # 2026-10-01 .. 10-04 (NY)
    ph = {"timestamp": ts, "equity": [100000, 100005, 100010, 100010], "base_value": 1e5}
    out = jr.build_rows(export(fills=f, positions=[], portfolio_history=ph), {},
                        today=date(2026, 10, 4))
    assert [s[0] for s in out["statements"]] == ["2026-10-02", "2026-10-03", "2026-10-04"]


# ─── merge keeps the operator's words ─────────────────────────────────
def test_merge_keeps_operator_columns_and_manual_rows():
    new = rows()["trades"]
    old = [list(r) for r in new]
    old[0][15] = "Trending down"                     # operator's market conditions
    old[0][21] = "my own note"
    old.append(["MY-01", "", "Stock", "AAPL"] + [""] * 18)
    merged = jr.merge(old, new, jr.TRADE_OPERATOR_COLS)
    assert merged[0][15] == "Trending down" and merged[0][21] == "my own note"
    assert merged[-1][0] == "MY-01" and len(merged) == len(new) + 1


def test_merge_compliance_importer_owns_proven_answers():
    new = rows()["compliance"]
    old = [list(r) for r in new]
    old[0][1] = "Yes"            # operator answered "Valid setup?"
    old[0][4] = "No"             # but cannot override what the broker proves
    merged = jr.merge(old, new, set(), jr.COMPLIANCE_IMPORTER_COLS)
    assert merged[0][1] == "Yes" and merged[0][4] == new[0][4]


# ─── the exporter: GET only, no identifiers ───────────────────────────
class FakeAlpaca:
    def __init__(self):
        self.calls = []

    def __call__(self, path, params=None):
        self.calls.append((path, dict(params or {})))
        if path == "/v2/account/activities":
            if params["activity_types"] == "FILL":
                if params.get("page_token") is None:
                    return [{"id": f"f{i}", "order_id": "o1", "symbol": "NVDA", "side": "buy",
                             "qty": "1", "price": "1", "transaction_time": "2026-09-02T13:30:00Z"}
                            for i in range(je.PAGE)]
                return [{"id": "flast", "order_id": "o9", "symbol": "NVDA", "side": "sell",
                         "qty": "1", "price": "1", "transaction_time": "2026-09-03T13:30:00Z"}]
            return []
        if path == "/v2/account":
            return {"equity": "100000", "account_number": "PA123SECRET", "id": "uuid-secret",
                    "created_at": "2026-08-01T00:00:00Z"}
        if path == "/v2/orders":
            return [{"id": "o1", "symbol": "NVDA", "client_order_id": "rs-entry-abc",
                     "legs": [], "submitted_at": "2026-09-02T13:00:00Z"},
                    {"id": "zz", "symbol": "SPY", "legs": [], "submitted_at": "2026-09-02"}]
        if path == "/v2/positions":
            return []
        if path == "/v2/account/portfolio/history":
            return {"timestamp": [1], "equity": [100000], "profit_loss": [0], "base_value": 1e5}
        raise AssertionError(path)


def test_exporter_pages_drops_identifiers_and_keeps_only_traded_orders():
    fake = FakeAlpaca()
    out = je.build_export(fake, "2026-12-28T00:00:00+00:00")
    assert len(out["fills"]) == je.PAGE + 1
    fill_calls = [p for path, p in fake.calls if path == "/v2/account/activities"
                  and p["activity_types"] == "FILL"]
    assert fill_calls[1]["page_token"] == f"f{je.PAGE - 1}"
    blob = repr(out)
    assert "PA123SECRET" not in blob and "uuid-secret" not in blob
    assert "rs-entry-abc" not in blob and out["orders"]["o1"]["tag"] == "rs-entry"
    assert set(out["orders"]) == {"o1"}
    assert out["errors"] == {}


def test_exporter_has_no_write_path():
    src = open(je.__file__).read()
    assert 'method="GET"' in src
    for verb in ('"POST"', '"PATCH"', '"DELETE"', '"PUT"'):
        assert verb not in src
    assert je.PAPER_URL == "https://paper-api.alpaca.markets"


def test_option_expiry_closes_the_trade_at_zero():
    ev = [{"id": "e1", "activity_type": "OPEXP", "date": "2026-09-18",
           "symbol": "NVDA260918C00220000", "qty": "-2", "net_amount": "0"}]
    out = jr.build_rows(export(option_events=ev, positions=[]), LEDGER, today=date(2026, 12, 28))
    t = by_id(out["trades"], "AP-20260910-NVDA260918C00220000")[0]
    assert t[18] == "Time exit"
    x = by_id(out["executions"], "AP-20260910-NVDA260918C00220000")
    assert [(r[1], r[2], r[3], r[4], r[5]) for r in x][-1] == ("2026-09-18", "16:00:00", "Exit", 2, 0)
    assert "expired worthless" in x[-1][10]
    assert out["summary"]["open"] == 0


def test_assignment_is_a_warning_not_a_guess():
    ev = [{"id": "e2", "activity_type": "OPASN", "date": "2026-09-18",
           "symbol": "NVDA260918C00220000", "qty": "-2"}]
    out = jr.build_rows(export(option_events=ev), LEDGER, today=date(2026, 12, 28))
    assert out["summary"]["open"] == 1 and "close this option trade by hand" in out["summary"]["warnings"][0]


def test_refused_activity_type_is_skipped_not_fatal():
    import urllib.error

    def get(path, params=None):
        types = params["activity_types"]
        if "," in types or types == "PTC":
            raise urllib.error.HTTPError(path, 422, "bad type", {}, None)
        return [{"id": types, "activity_type": types, "date": "2026-09-01"}] if types == "CSD" else []

    got, refused = je.fetch_types(get, ("CSD", "PTC", "CSW"))
    assert [a["id"] for a in got] == ["CSD"] and refused == ["PTC"]


def test_exercised_call_carries_premium_into_the_shares():
    f = [fill(1, "KO261016C00087500", "buy", 3, 2.00, "2026-10-01T14:00:00Z", "a"),
         fill(2, "KO", "sell", 300, 95.00, "2026-11-03T14:30:00Z", "b")]
    ev = [{"id": "x1", "activity_type": "OPEXC", "date": "2026-10-16",
           "symbol": "KO261016C00087500", "qty": "-3"}]
    out = jr.build_rows(export(fills=f, option_events=ev, positions=[], cash=[]), {},
                        today=date(2026, 12, 28))
    t = {r[0]: r for r in out["trades"]}
    assert set(t) == {"AP-20261001-KO261016C00087500", "AP-20261016-KO"}
    x = by_id(out["executions"], "AP-20261016-KO")
    assert (x[0][3], x[0][4], x[0][5]) == ("Entry", 300, 89.5)       # 87.50 strike + 2.00
    assert out["summary"]["open"] == 0
    # the whole position's result: 300 x 95 - 300 x 87.5 - 3 x 100 x 2.00
    assert out["summary"]["realized_net"] == pytest.approx(300 * 95 - 300 * 87.5 - 600)
    assert t["AP-20261001-KO261016C00087500"][18] == "Other"


def test_delivered_shares_are_their_own_trade_beside_open_shares():
    # 53 shares open from a bracket entry; an exercised call then delivers
    # 300 more; one broker fill sells all 353
    f = [fill(1, "KO", "buy", 53, 90.00, "2026-10-13T13:32:00Z", "o1"),
         fill(2, "KO261016C00087500", "buy", 3, 2.77, "2026-09-15T14:00:00Z", "a"),
         fill(3, "KO", "sell", 353, 94.77, "2026-11-03T14:30:55Z", "x")]
    ev = [{"id": "x1", "activity_type": "OPEXC", "date": "2026-10-16",
           "symbol": "KO261016C00087500", "qty": "-3"}]
    out = jr.build_rows(export(fills=f, option_events=ev, positions=[], cash=[]), {},
                        today=date(2026, 12, 28))
    t = {r[0]: r for r in out["trades"]}
    assert set(t) == {"AP-20260915-KO261016C00087500", "AP-20261013-KO", "AP-20261016-KO"}
    # the delivery belongs to the option bot and is marked for the session rule
    assert t["AP-20261016-KO"][6] == jr.STRAT_OPTION and t["AP-20261016-KO"][7] == "Exercise delivery"
    assert t["AP-20261013-KO"][6] == jr.STRAT_STOCK and t["AP-20261013-KO"][7] == jr.SETUP
    # the one sell is split oldest first: 53 close the bracket trade, 300 the delivery
    exits = {r[0]: r[4] for r in out["executions"] if r[3] == "Exit" and r[1] == "2026-11-03"}
    assert exits == {"AP-20261013-KO": 53, "AP-20261016-KO": 300}
    assert out["summary"]["open"] == 0
    # the option leaves at its own premium; the delivery is priced at strike + premium
    assert out["summary"]["realized_net"] == pytest.approx(
        53 * (94.77 - 90.00) + 300 * (94.77 - (87.5 + 2.77)))


def test_a_fill_split_between_two_trades_keeps_its_fee():
    f = [fill(1, "KO", "buy", 53, 90.00, "2026-10-13T13:32:00Z", "o1"),
         fill(2, "KO261016C00087500", "buy", 3, 2.77, "2026-09-15T14:00:00Z", "a"),
         fill(3, "KO", "sell", 353, 94.77, "2026-11-03T14:30:55Z", "x"),
         fill(4, "PFE", "sell", 5, 30.00, "2026-11-03T14:31:00Z", "y"),
         fill(5, "PFE", "buy", 5, 29.00, "2026-11-02T14:31:00Z", "z")]
    ev = [{"id": "x1", "activity_type": "OPEXC", "date": "2026-10-16",
           "symbol": "KO261016C00087500", "qty": "-3"}]
    fees = [{"id": "f1", "activity_type": "FEE", "date": "2026-11-03", "net_amount": "-0.77",
             "description": "REG fee for proceed of $33600 on 2026-11-03 by [account]"},
            {"id": "f2", "activity_type": "FEE", "date": "2026-11-03", "net_amount": "-0.05",
             "description": "CAT fee for proceed of 2 trades on 2026-11-03 by [account]"}]
    whole = jr.build_rows(export(fills=[f[0], f[2], f[3], f[4]], positions=[], cash=fees), {},
                          today=date(2026, 12, 28))
    split = jr.build_rows(export(fills=f, option_events=ev, positions=[], cash=fees), {},
                          today=date(2026, 12, 28))
    fee = lambda out, note: sum(r[7] for r in out["executions"] if r[10].startswith(note))  # noqa: E731
    ko = [r[7] for r in split["executions"] if r[1] == "2026-11-03" and r[0].endswith("KO")]
    assert len(ko) == 2 and sum(ko) == pytest.approx(fee(whole, "alpaca fill act3"))
    assert fee(split, "alpaca fill act4") == fee(whole, "alpaca fill act4")
    assert sum(r[7] for r in split["executions"]) == pytest.approx(0.82)


def test_scale_in_while_a_delivery_is_open_adds_to_the_bot_trade():
    f = [fill(1, "KO", "buy", 10, 90.00, "2026-10-13T13:32:00Z", "o1"),
         fill(2, "KO261016C00087500", "buy", 1, 2.00, "2026-09-15T14:00:00Z", "a"),
         fill(3, "KO", "buy", 5, 91.00, "2026-10-19T13:40:00Z", "o5")]
    ev = [{"id": "x1", "activity_type": "OPEXC", "date": "2026-10-16",
           "symbol": "KO261016C00087500", "qty": "-1"}]
    out = jr.build_rows(export(fills=f, option_events=ev, positions=[], cash=[]), {},
                        today=date(2026, 12, 28))
    entries = [(r[0], r[4]) for r in out["executions"] if r[3] == "Entry" and "KO2610" not in r[0]]
    assert entries == [("AP-20261013-KO", 10), ("AP-20261013-KO", 5), ("AP-20261016-KO", 100)]


def test_long_option_stop_is_not_applicable_short_option_is_answered():
    c = {r[0]: r for r in rows()["compliance"]}
    opt = c["AP-20260910-NVDA260918C00220000"]
    assert (opt[4], opt[7]) == ("N/A", "")               # premium is the risk; target unknown
    stock = c["AP-20260904-F"]
    assert stock[4] in ("Yes", "No") and stock[7] in ("Yes", "No")
    f = [fill(1, "AAPL260923P00330000", "sell", 2, 0.02, "2026-09-23T14:01:10Z", "s")]
    out = jr.build_rows(export(fills=f, positions=[], cash=[]), {}, today=date(2026, 12, 28))
    assert (out["compliance"][0][4], out["compliance"][0][7]) == ("No", "No")


def test_statements_keep_changes_and_the_latest_day_only():
    f = [fill(1, "KO", "buy", 10, 60, "2026-10-01T14:00:00Z", "a"),
         fill(2, "KO", "sell", 10, 61, "2026-10-02T15:00:00Z", "b")]
    ts = [1790827200 + 86400 * i for i in range(6)]   # 2026-10-01 .. 10-06 (NY)
    ph = {"timestamp": ts, "equity": [100000, 100010, 100010, 100010, 100013, 100013],
          "base_value": 1e5}
    out = jr.build_rows(export(fills=f, positions=[], portfolio_history=ph,
                               account={"equity": "100013"}), {}, today=date(2026, 10, 8))
    assert out["statements"] == [["2026-10-02", 100010], ["2026-10-05", 100013],
                                 ["2026-10-08", 100013]]


def test_rows_are_dated_by_the_export_not_the_clock():
    ex = export(generated_at="2026-12-28T19:37:18+00:00", positions=[])
    assert jr.export_day(ex) == date(2026, 12, 28)
    assert jr.build_rows(ex, LEDGER) == jr.build_rows(ex, LEDGER, today=date(2026, 12, 28))


def test_fees_spread_over_the_days_fills_to_the_cent():
    f = [fill(1, "KO", "buy", 10, 60, "2026-10-01T14:00:00Z", "a"),
         fill(2, "KO", "sell", 10, 61, "2026-10-02T15:00:00Z", "b"),
         fill(3, "XOM", "sell", 5, 100, "2026-10-02T15:01:00Z", "c"),
         fill(4, "XOM", "buy", 5, 101, "2026-10-01T15:01:00Z", "d")]
    fees = [{"id": "f1", "activity_type": "FEE", "date": "2026-10-02", "net_amount": "-0.03",
             "description": "REG fee for proceed of $1110 on 2026-10-02 by [account]"},
            {"id": "f2", "activity_type": "FEE", "date": "2026-10-02", "net_amount": "-0.01",
             "description": "CAT fee for proceed of 2 trades on 2026-10-02 by [account]"},
            {"id": "f3", "activity_type": "FEE", "date": "2026-12-01", "net_amount": "-0.02",
             "description": "Monthly fee"}]
    out = jr.build_rows(export(fills=f, positions=[], cash=fees), {}, today=date(2026, 12, 28))
    allocated = sum(r[7] for r in out["executions"])
    assert allocated == pytest.approx(0.04)
    assert all(r[7] == 0 for r in out["executions"] if r[1] == "2026-10-01")
    assert out["cash"] == [["2026-12-01", "Adjustment", -0.02, "ALPACA-PAPER", "Fee: Monthly fee"]]
    assert out["summary"]["realized_net"] == pytest.approx(10 * 1 - 5 * 1 - 0.04)


def test_cash_before_the_first_fill_is_inside_the_starting_balance():
    cash = [{"id": "j", "activity_type": "JNLC", "date": "2026-06-15", "net_amount": "100000"}]
    out = jr.build_rows(export(cash=cash, account={}), LEDGER, today=date(2026, 12, 28))
    assert out["cash"] == []
    assert out["settings"]["start_balance"] == 100000


def test_account_number_in_any_string_is_redacted():
    class Fees(FakeAlpaca):
        def __call__(self, path, params=None):
            if path == "/v2/account/activities" and params["activity_types"] != "FILL" \
                    and "FEE" in params["activity_types"]:
                return [{"id": "c", "activity_type": "FEE", "date": "2026-09-02",
                         "net_amount": "-0.01",
                         "description": "CAT fee for 1 trades on 2026-09-02 by PA123SECRET"},
                        {"id": "d", "activity_type": "FEE", "date": "2026-09-02",
                         "net_amount": "-0.01", "description": "by PAZZ99XX88 other"}]
            return super().__call__(path, params)

    out = je.build_export(Fees(), "2026-12-28T00:00:00+00:00")
    blob = repr(out)
    assert "PA123SECRET" not in blob and "PAZZ99XX88" not in blob
    assert out["cash"][0]["description"].endswith("by [account]")


def test_exit_per_strategy_judges_only_the_adverse_side_of_the_stop():
    """A stop exit the bot sent is No only when it filled more than half the
    planned risk BEYOND the stop; a fill well short of the stop is Partial."""
    def answer(direction, avg_in, stop, avg_out):
        t = {"id": "T", "symbol": "XYZ", "dir": direction, "closed": True,
             "legs": [({"order_id": "o1"}, None, "Entry"), ({"order_id": "o2"}, None, "Exit")]}
        s = {"avg_in": avg_in, "avg_out": avg_out}
        return jr.compliance_row(t, stop, None, "Stop hit", {}, s)[8]

    assert answer(1, 100, 98, 96.9) == "No"          # long, 0.55R past the stop
    assert answer(1, 100, 98, 97.2) == "Partial"     # long, 0.4R past the stop
    assert answer(1, 100, 98, 99.5) == "Partial"     # long, out 0.75R short of the stop
    assert answer(-1, 100, 102, 103.2) == "No"       # short, 0.6R past the stop
    assert answer(-1, 100, 102, 100.5) == "Partial"  # short, out well before the stop
