"""Export the paper account's trading record for the trading journal.

    python -m paper.journal_export

Read-only: GET requests on the hard-coded paper endpoint, nothing else.
It needs no RS_PAPER_ARMED interlock because it cannot place, change or
cancel anything. Standard library only, so a dependency failure cannot
stand between the operator and the record.

What it writes, to docs/reports/journal_export.json:

  fills            every FILL activity (one row per partial fill), oldest
                   first: activity id, order id, symbol, side, qty, price,
                   transaction time
  cash             every non-trade cash activity (deposits, withdrawals,
                   journals, dividends, interest, fees)
  option_events    option expirations, assignments and exercises, which
                   close a contract without a FILL
  orders           the orders those fills belong to, with any bracket or
                   OCO legs, so the journal can read each trade's initial
                   stop and target, and how it exited
  positions        what is open now, with the broker's current price
  account          equity, cash and last equity now
  portfolio_history daily equity, for the journal's reconciliation column

This file is committed to a PUBLIC repository, so it carries metadata
only. The account number, account id and anything that identifies the
account are dropped here, before anything is written. Order ids and
activity ids stay: they are what lets a later sync skip fills the
journal already holds.

A fill page that fails is fatal (a partial fill list would understate the
record). Every other section that fails is recorded under `errors` and
the rest is still written.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

PAPER_URL = "https://paper-api.alpaca.markets"   # hard-coded, never overridden
REPORT = os.path.join("docs", "reports", "journal_export.json")
PAGE = 100            # activities page size (Alpaca's maximum)
ORDER_PAGE = 500      # orders page size (Alpaca's maximum)
EARLIEST = "2000-01-01T00:00:00Z"
CASH_TYPES = ("CSD", "CSW", "JNLC", "JNLS", "DIV", "DIVCGL", "DIVCGS",
              "DIVNRA", "DIVROC", "DIVTXEX", "INT", "FEE", "PTC", "REORG",
              "MA", "SPIN", "SPLIT", "ACATC", "ACATS")
# Option lifecycle events are not FILLs: a contract that expires worthless
# leaves only an OPEXP activity, so the journal needs these to close it.
OPTION_EVENT_TYPES = ("OPEXP", "OPASN", "OPEXC")
# Alpaca writes the account number into fee descriptions ("CAT fee ... by
# PA1234ABCD"). Anything shaped like one is replaced before writing.
ACCOUNT_NO_RE = re.compile(r"\bPA[0-9A-Z]{6,}\b")
REDACTED = "[account]"
ACCOUNT_KEYS = ("equity", "cash", "last_equity", "long_market_value",
                "short_market_value", "buying_power", "currency", "status")
ORDER_KEYS = ("id", "symbol", "side", "type", "order_class", "qty",
              "filled_qty", "filled_avg_price", "limit_price", "stop_price",
              "status", "time_in_force", "submitted_at", "filled_at",
              "canceled_at", "expired_at", "asset_class", "position_intent")


def _headers() -> dict:
    key = os.environ.get("APCA_API_KEY_ID")
    secret = os.environ.get("APCA_API_SECRET_KEY")
    if not key or not secret:
        raise SystemExit("APCA_API_KEY_ID / APCA_API_SECRET_KEY not set.")
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}


def _get(headers: dict, path: str, params: dict | None = None):
    url = PAPER_URL + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = resp.read()
    return json.loads(payload) if payload else None


def fetch_activities(get, activity_types: str) -> list:
    """Every activity of the given types, oldest first. Pages with
    page_token = the last id seen, until a short page comes back."""
    out, token = [], None
    while True:
        params = {"activity_types": activity_types, "direction": "asc",
                  "page_size": PAGE}
        if token:
            params["page_token"] = token
        page = get("/v2/account/activities", params) or []
        out.extend(page)
        if len(page) < PAGE:
            return out
        token = page[-1]["id"]


def fetch_orders(get, since: str = EARLIEST) -> list:
    """Every order since `since`, oldest first, legs nested under their
    parent. Pages on submitted_at; an order already seen (same id) is not
    added twice, because the page boundary repeats the boundary time."""
    out, seen, after = [], set(), since
    while True:
        page = get("/v2/orders", {"status": "all", "limit": ORDER_PAGE,
                                  "direction": "asc", "nested": "true",
                                  "after": after}) or []
        for o in page:
            if o.get("id") not in seen:
                seen.add(o.get("id"))
                out.append(o)
        if len(page) < ORDER_PAGE:
            return out
        after = page[-1]["submitted_at"]


def fetch_types(get, types) -> tuple[list, list]:
    """Activities of several types in one call; if the broker refuses the
    combined call (an unknown type name), ask type by type and skip only
    the refused ones. Returns (activities, refused type names)."""
    try:
        return fetch_activities(get, ",".join(types)), []
    except urllib.error.HTTPError:
        out, refused = [], []
        for t in types:
            try:
                out.extend(fetch_activities(get, t))
            except urllib.error.HTTPError:
                refused.append(t)
        out.sort(key=lambda a: (str(a.get("date") or a.get("transaction_time")), str(a.get("id"))))
        return out, refused


def slim_event(a: dict) -> dict:
    return {"id": a.get("id"), "activity_type": a.get("activity_type"),
            "date": a.get("date"), "symbol": a.get("symbol"), "qty": a.get("qty"),
            "net_amount": a.get("net_amount"), "description": a.get("description")}


def slim_fill(a: dict) -> dict:
    return {"id": a.get("id"), "order_id": a.get("order_id"),
            "symbol": a.get("symbol"), "side": a.get("side"),
            "qty": a.get("qty"), "price": a.get("price"),
            "time": a.get("transaction_time"), "type": a.get("type"),
            "order_status": a.get("order_status")}


def slim_cash(a: dict) -> dict:
    return {"id": a.get("id"), "activity_type": a.get("activity_type"),
            "date": a.get("date"), "net_amount": a.get("net_amount"),
            "symbol": a.get("symbol"), "description": a.get("description"),
            "status": a.get("status")}


def slim_order(o: dict) -> dict:
    out = {k: o.get(k) for k in ORDER_KEYS}
    # The bot's own entries carry a client_order_id prefix; keep only the
    # classification, never the id itself.
    cid = str(o.get("client_order_id") or "")
    out["tag"] = "rs-entry" if cid.startswith("rs-entry-") else ""
    out["legs"] = [slim_order(leg) for leg in (o.get("legs") or [])]
    return out


def slim_position(p: dict) -> dict:
    return {k: p.get(k) for k in ("symbol", "qty", "side", "avg_entry_price",
                                  "current_price", "market_value",
                                  "unrealized_pl", "asset_class")}


def scrub(value, secrets: set):
    """The same structure with every account identifier replaced."""
    if isinstance(value, dict):
        return {k: scrub(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, secrets) for v in value]
    if isinstance(value, str):
        for s in secrets:
            value = value.replace(s, REDACTED)
        return ACCOUNT_NO_RE.sub(REDACTED, value)
    return value


def build_export(get, now: str, today: str | None = None) -> dict:
    """Everything the journal needs, from one GET function. `get(path,
    params)` returns parsed JSON; tests pass a fake. Every string in the
    result is scrubbed of the account number and account id."""
    errors, secrets = {}, set()
    try:
        account_raw = get("/v2/account") or {}
        secrets = {str(account_raw[k]) for k in ("account_number", "id")
                   if account_raw.get(k)}
        account = {k: account_raw.get(k) for k in ACCOUNT_KEYS}
        account["created_date"] = str(account_raw.get("created_at") or "")[:10]
    except (urllib.error.URLError, ValueError) as e:
        account, errors["account"] = {}, str(e)
    fills = [slim_fill(a) for a in fetch_activities(get, "FILL")]
    try:
        got, refused = fetch_types(get, CASH_TYPES)
        cash = [slim_cash(a) for a in got]
        if refused:
            errors["cash_types_refused"] = ",".join(refused)
    except (urllib.error.URLError, KeyError, ValueError) as e:
        cash, errors["cash"] = [], str(e)
    try:
        got, refused = fetch_types(get, OPTION_EVENT_TYPES)
        option_events = [slim_event(a) for a in got]
        if refused:
            errors["option_event_types_refused"] = ",".join(refused)
    except (urllib.error.URLError, KeyError, ValueError) as e:
        option_events, errors["option_events"] = [], str(e)
    since = (account.get("created_date") or "2000-01-01") + "T00:00:00Z"
    wanted = {f["order_id"] for f in fills}
    try:
        orders = {}
        for o in fetch_orders(get, since):
            ids = {o.get("id")} | {leg.get("id") for leg in o.get("legs") or []}
            if ids & wanted:
                orders[o["id"]] = slim_order(o)
    except (urllib.error.URLError, KeyError, ValueError) as e:
        orders, errors["orders"] = {}, str(e)
    try:
        positions = [slim_position(p) for p in get("/v2/positions") or []]
    except (urllib.error.URLError, ValueError) as e:
        positions, errors["positions"] = [], str(e)
    try:
        # start AND end: with start alone the broker returns one month.
        params = {"timeframe": "1D", "period": "1A"}
        if account.get("created_date"):
            end = (today or now[:10]) + "T23:59:59Z"
            params = {"timeframe": "1D", "start": since, "end": end}
        ph = get("/v2/account/portfolio/history", params) or {}
        history = {"timestamp": ph.get("timestamp") or [],
                   "equity": ph.get("equity") or [],
                   "profit_loss": ph.get("profit_loss") or [],
                   "base_value": ph.get("base_value")}
    except (urllib.error.URLError, ValueError) as e:
        history, errors["portfolio_history"] = {}, str(e)
    return scrub({"generated_at": now, "source": "alpaca-paper",
            "fills": fills, "cash": cash, "option_events": option_events,
            "orders": orders,
            "positions": positions, "account": account,
            "portfolio_history": history, "errors": errors}, secrets)


def main() -> int:
    headers = _headers()
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    export = build_export(lambda p, q=None: _get(headers, p, q), now)
    os.makedirs(os.path.dirname(REPORT), exist_ok=True)
    with open(REPORT, "w") as fh:
        json.dump(export, fh, indent=1, sort_keys=True)
        fh.write("\n")
    print(f"journal export: {len(export['fills'])} fills, "
          f"{len(export['cash'])} cash activities, "
          f"{len(export['option_events'])} option events, "
          f"{len(export['orders'])} orders, "
          f"{len(export['positions'])} open positions"
          + (f"; errors in {sorted(export['errors'])}" if export["errors"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
