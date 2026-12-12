"""Did the stops outlive the entry day? Ask the broker's own order history.

    python -m paper.order_audit

Read-only: GET /v2/orders on the paper endpoint, nothing else. It needs
no RS_PAPER_ARMED interlock because it cannot place, change or cancel
anything. Standard library only, so a dependency failure cannot stand
between the operator and the answer.

Why it exists. On 2026-12-10 the forward record showed stock positions
held for days after closing below their stop, and "stop" exits at -2R to
-5R. The inference was that each bracket's stop and target legs expired
at the close of the session the entry filled, because the bracket was
sent `day` and Alpaca gives the legs the parent's time-in-force. That is
an inference from prices. This reads the legs' recorded fate directly.

It reports counts and renders a verdict only when its own control holds:
it must have found filled bracket entries with legs to look at. Finding
none is NO VERDICT, never "the stops were fine".
"""
from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date, datetime
from zoneinfo import ZoneInfo

PAPER_URL = "https://paper-api.alpaca.markets"   # hard-coded, never overridden
SINCE = "2026-08-20T00:00:00Z"                   # before the track began
PAGE = 500
REPORT = os.path.join("docs", "reports", "order_audit.txt")


NEW_YORK = ZoneInfo("America/New_York")

def fetch_orders(headers: dict, since: str = SINCE) -> list:
    """Every order since `since`, oldest first, legs nested under their
    parent. Pages on submitted_at until a short page comes back."""
    out, after = [], since
    while True:
        qs = urllib.parse.urlencode({
            "status": "all", "limit": PAGE, "direction": "asc",
            "nested": "true", "after": after})
        req = urllib.request.Request(f"{PAPER_URL}/v2/orders?{qs}",
                                     headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=30) as resp:
            page = json.loads(resp.read()) or []
        out.extend(page)
        if len(page) < PAGE:
            return out
        after = page[-1]["submitted_at"]


def ny_trading_day(ts) -> str | None:
    """The New York trading date of a broker timestamp. Comparing UTC
    calendar dates would put an expiry stamped after 19:00/20:00 New
    York time on the NEXT day and reverse the verdict this probe gives."""
    if not ts:
        return None
    try:
        t = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return str(ts)[:10]
    if t.tzinfo is None:
        return str(ts)[:10]
    return t.astimezone(NEW_YORK).date().isoformat()


_day = ny_trading_day


def leg_fate(leg: dict) -> tuple:
    """(what happened, on which day) for one stop or target leg."""
    for field, word in (("filled_at", "filled"), ("expired_at", "expired"),
                        ("canceled_at", "canceled")):
        if leg.get(field):
            return word, _day(leg[field])
    return str(leg.get("status", "unknown")).lower(), None


def bracket_rows(orders: list) -> list:
    """One row per FILLED stock bracket entry: its fill day and what
    became of its stop leg and target leg."""
    rows = []
    for o in orders:
        if o.get("order_class") != "bracket" or o.get("side") != "buy":
            continue
        if not o.get("filled_at"):
            continue                      # an entry that never filled
        stop = next((l for l in o.get("legs") or []
                     if str(l.get("type", "")).startswith("stop")), None)
        target = next((l for l in o.get("legs") or []
                       if l.get("type") == "limit"), None)
        rows.append(dict(
            symbol=o.get("symbol"), tif=o.get("time_in_force"),
            filled=_day(o["filled_at"]),
            stop=leg_fate(stop) if stop else ("missing", None),
            stop_tif=(stop or {}).get("time_in_force"),
            target=leg_fate(target) if target else ("missing", None)))
    return rows


def verdict(rows: list) -> tuple:
    """(headline, detail). Speaks only when there is something to read."""
    if not rows:
        return ("NO VERDICT — no filled bracket entries were found.",
                "Either the account has none in this window or the legs "
                "were not returned. This is not evidence the stops worked.")
    with_stop = [r for r in rows if r["stop"][0] != "missing"]
    if not with_stop:
        return ("NO VERDICT — bracket entries were found but none came "
                "back with a stop leg attached.",
                "The legs may not be nested in this response. This is not "
                "evidence either way.")
    died_unfilled_same_day = [
        r for r in with_stop
        if r["stop"][0] in ("expired", "canceled")
        and r["stop"][1] == r["filled"]]
    stopped = [r for r in with_stop if r["stop"][0] == "filled"]
    took_target = [r for r in with_stop if r["target"][0] == "filled"]
    survived = [r for r in with_stop
                if r["stop"][0] in ("expired", "canceled")
                and r["stop"][1] and r["stop"][1] > r["filled"]]
    n = len(with_stop)
    head = (f"{len(died_unfilled_same_day)} of {n} stop legs ended "
            "unfilled on the SAME day the entry filled.")
    if len(died_unfilled_same_day) >= 0.5 * n:
        head = ("CONFIRMED — the stops did not outlive the entry day. "
                + head)
    elif not died_unfilled_same_day:
        head = "NOT CONFIRMED — " + head
    detail = (f"Stop legs: {len(stopped)} filled (a real stop-out), "
              f"{len(died_unfilled_same_day)} expired or cancelled unfilled "
              f"on the entry day, {len(survived)} ended unfilled on a later "
              f"day. Target legs filled: {len(took_target)}.")
    return head, detail


def format_audit(orders: list, today: str) -> str:
    rows = bracket_rows(orders)
    classes = Counter(str(o.get("order_class") or "simple") for o in orders)
    tifs = Counter(r["tif"] for r in rows)
    head, detail = verdict(rows)
    lines = [
        "ORDER AUDIT — did the stops outlive the entry day?",
        f"as of {today}   orders since {SINCE[:10]}: {len(orders)}   "
        f"by class: {dict(classes)}",
        f"filled stock bracket entries: {len(rows)}   "
        f"time-in-force sent: {dict(tifs)}",
        "", head, detail, "",
        f"{'symbol':6} {'filled':10} {'tif':4}  {'stop leg':22} "
        f"{'target leg':22}"]
    for r in rows:
        stop = f"{r['stop'][0]} {r['stop'][1] or ''}".strip()
        target = f"{r['target'][0]} {r['target'][1] or ''}".strip()
        lines.append(f"{str(r['symbol']):6} {r['filled']:10} "
                     f"{str(r['tif']):4}  {stop:22} {target:22}")
    lines += ["", "Read-only. Counts, dates and order states only — no "
              "order ids, no account identifiers."]
    return "\n".join(lines)


def main() -> None:
    key = os.environ.get("APCA_API_KEY_ID")
    secret = os.environ.get("APCA_API_SECRET_KEY")
    if not key or not secret:
        raise SystemExit("APCA_API_KEY_ID / APCA_API_SECRET_KEY not set.")
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    text = format_audit(fetch_orders(headers), str(date.today()))
    os.makedirs(os.path.dirname(REPORT), exist_ok=True)
    with open(REPORT, "w") as f:
        f.write(f"generated: {date.today()}\n\n{text}\n")
    print(text)
    print(f"\nReport saved: {REPORT}", file=sys.stderr)


if __name__ == "__main__":
    main()
