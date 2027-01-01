"""Turn a paper.journal_export file into rows for the trading journal Sheet.

    python -m paper.journal_rows [export.json] [ledger.json] > rows.json

Pure transform: no network, no broker, no keys. It reads the export
(docs/reports/journal_export.json) and the paper ledger
(docs/reports/paper_ledger.json) and prints the rows the journal's input
blocks expect:

  trades       Master Trade Log A:V, one row per position
  executions   Trade Executions A:K, one row per broker fill
  cash         Account History cash ledger A:E (deposits, withdrawals,
               adjustments; never trading P&L)
  statements   Account History I:J, broker equity on days the account was
               flat, which is when the journal's realized-only closing
               equity and the broker's equity must agree to the cent
  compliance   Strategy Compliance A:AA, only the answers the broker record
               proves (stop set, target set, exit per plan); the rest is
               left for the operator
  settings     account name, starting balance and journal start date

How fills become trades. Fills are taken in time order per symbol and a
running position is kept. A fill that opens from flat starts a trade, a
fill in the same direction adds to it (scale-in), a fill against it is an
exit (a partial exit leaves the trade open), and a fill that crosses zero
is split: the part that closes the trade and the part that opens the next
one in the other direction. Trade ids are AP-<entry date>-<symbol>, with
-2, -3 for a second or third trade in one symbol on one day, so ids are
stable as new fills arrive.

Times are written in New York time, because the journal's sessions are
defined in Eastern Time.
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")
ACCOUNT = "ALPACA-PAPER"
PLATFORM = "Alpaca (paper)"
STRAT_STOCK = "RS Doctrine (bot)"
STRAT_OPTION = "RS Options (bot)"
SETUP = "RS signal"
SETUP_DELIVERY = "Exercise delivery"   # the Sheet's session rule skips these
OCC_RE = re.compile(r"^(?P<root>[A-Z.]+)(?P<ymd>\d{6})(?P<right>[CP])(?P<strike>\d{8})$")
ETFS = {"SPY", "QQQ", "IWM", "DIA", "XLF", "XLE", "XLK", "XLV", "XLY", "XLP",
        "XLI", "XLB", "XLU", "XLRE", "XLC", "GLD", "SLV", "TLT", "HYG", "EEM",
        "EFA", "SMH", "SOXX", "KRE", "XBI", "USO", "UNG", "ARKK", "VTI", "VOO",
        "IBIT", "TQQQ", "SQQQ"}
CASH_TYPE = {"CSD": "Deposit", "CSW": "Withdrawal"}
MONTHS = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()
EPS = Decimal("0.000000001")
STATEMENT_ROWS = 50                    # Account History I5:J54
# Bump whenever a change here alters the rows built from the same export:
# journal_sync then re-places every row instead of trusting its baseline.
ROWS_VERSION = 2

# Columns the operator owns on the Sheet: a sync never overwrites a value
# the operator typed there (0-based indexes into the A:V / A:AA rows).
TRADE_OPERATOR_COLS = {7, 15, 16, 17, 19, 20, 21}
# Compliance answers the broker record proves: these the importer owns.
COMPLIANCE_IMPORTER_COLS = {4, 7, 8}


def D(x) -> Decimal:
    return Decimal(str(x)) if x not in (None, "") else Decimal(0)


def num(x: Decimal):
    """A Decimal as a plain JSON number, without float noise."""
    f = float(x)
    return int(f) if f == int(f) and abs(f) < 1e15 else round(f, 9)


def ny(ts: str) -> datetime:
    t = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    return t.astimezone(NEW_YORK)


def occ(symbol: str) -> dict | None:
    m = OCC_RE.match(symbol or "")
    if not m:
        return None
    ymd = m.group("ymd")
    strike = int(m.group("strike")) / 1000.0
    return {"root": m.group("root"), "year": int(ymd[:2]), "month": int(ymd[2:4]),
            "day": int(ymd[4:6]), "right": m.group("right"),
            "strike": int(strike) if strike == int(strike) else strike}


def asset_class(symbol: str) -> str:
    if occ(symbol):
        return "Options"
    if "/" in symbol:
        return "Crypto"
    return "ETF" if symbol in ETFS else "Stock"


def display(symbol: str) -> tuple[str, str]:
    """(Symbol, Contract Month) as the journal shows them: an option is
    its underlying plus 'SEP26 220C', as the journal's own option rows."""
    o = occ(symbol)
    if not o:
        return symbol, ""
    return o["root"], f'{MONTHS[o["month"] - 1]}{o["year"]:02d} {o["strike"]}{o["right"]}'


def multiplier(symbol: str) -> int:
    return 100 if occ(symbol) else 1


# ─── order roles ────────────────────────────────────────────────────────
def order_index(orders: dict) -> dict:
    """order id -> (role, top-level order). role is entry | stop_leg |
    target_leg | oco_target | standalone."""
    idx = {}
    for o in orders.values():
        legs = o.get("legs") or []
        cls = o.get("order_class") or ""
        if cls == "oco":
            idx[o["id"]] = ("oco_target", o)
        elif legs:
            idx[o["id"]] = ("entry", o)
        else:
            idx[o["id"]] = ("standalone", o)
        for leg in legs:
            kind = "stop_leg" if str(leg.get("type", "")).startswith("stop") else "target_leg"
            idx[leg.get("id")] = (kind, o)
    return idx


def bracket_levels(order: dict) -> tuple[float | None, float | None]:
    stop = target = None
    for leg in order.get("legs") or []:
        if str(leg.get("type", "")).startswith("stop"):
            stop = leg.get("stop_price")
        elif leg.get("type") == "limit":
            target = leg.get("limit_price")
    return (float(stop) if stop else None, float(target) if target else None)


# ─── fills -> trades ────────────────────────────────────────────────────
def avg_entry(t: dict) -> Decimal:
    q = sum((q for _, q, k in t["legs"] if k == "Entry"), Decimal(0))
    v = sum((q * D(f["price"]) for f, q, k in t["legs"] if k == "Entry"), Decimal(0))
    return v / q if q else Decimal(0)


def exercise_fills(f: dict, t: dict) -> tuple[dict, dict | None]:
    """An exercised long option: the contract leaves at its own average
    premium (no P&L on the option trade) and the shares arrive at the
    strike plus that premium for a call (minus it for a put), so the
    whole result of the position lands on the share trade, as a cost
    basis would carry it. Returns (option exit fill, share fill)."""
    o = occ(t["symbol"])
    prem = avg_entry(t)
    contracts = min(abs(D(f["qty"])), abs(t["pos"]))
    opt = dict(f, price=str(prem), qty=str(contracts),
               side="sell" if t["dir"] > 0 else "buy")
    if t["dir"] < 0 or not o:
        return opt, None                       # assignment of a short: not priced here
    call = o["right"] == "C"
    when = datetime.fromisoformat(f["time"]) + timedelta(seconds=1)
    shares = dict(id=f'{f["id"]}-shares', order_id=None, symbol=o["root"],
                  side="buy" if call else "sell", qty=str(contracts * 100),
                  price=str(D(o["strike"]) + (prem if call else -prem)),
                  time=when.isoformat(), exercise_of=t["symbol"])
    return opt, shares


def group_trades(fills: list) -> list:
    """Trades in entry order; each holds its legs (fill, qty, kind).

    Shares delivered by an exercised option always open a trade of their
    own, even when shares of that symbol are already open: they were
    never a sizing decision of the share trade, and merging them would
    count their exposure as that trade's planned risk. While two trades
    in one symbol are open, a fill in their direction scales into the
    newest one that was not a delivery, and a fill against them closes
    them oldest first (the broker holds one position; this is how the
    journal splits its result)."""
    queue = sorted(fills, key=lambda f: (str(f.get("time")), str(f.get("id"))))
    open_by_sym, trades = defaultdict(list), []

    def new_trade(sym, sign, delivery=False):
        t = {"symbol": sym, "dir": 1 if sign > 0 else -1, "pos": Decimal(0),
             "legs": [], "closed": False, "delivery": delivery}
        trades.append(t)
        open_by_sym[sym].append(t)
        return t

    while queue:
        f = queue.pop(0)
        sym = f["symbol"]
        signed = D(f["qty"]) * (-1 if str(f.get("side", "")).startswith("sell") else 1)
        if f.get("expiry") or f.get("exercise"):
            if not open_by_sym[sym]:
                continue                       # nothing open to expire or exercise
            t = open_by_sym[sym][0]
            if f.get("exercise"):
                f, shares = exercise_fills(f, t)
                if shares:
                    queue.insert(0, shares)
            signed = min(abs(D(f["qty"])), abs(t["pos"])) * (-t["dir"])
        while abs(signed) > EPS:
            open_now = open_by_sym[sym]
            if not open_now or (signed > 0) == (open_now[0]["dir"] > 0):
                regular = [x for x in open_now if not x["delivery"]]
                if f.get("exercise_of") or not regular:
                    t = new_trade(sym, signed, delivery=bool(f.get("exercise_of")))
                else:
                    t = regular[-1]
                t["legs"].append((f, abs(signed), "Entry"))
                t["pos"] += signed
                signed = Decimal(0)
            else:
                t = open_now[0]
                part = min(abs(signed), abs(t["pos"]))
                t["legs"].append((f, part, "Exit"))
                step = part if signed > 0 else -part
                t["pos"] += step
                signed -= step
                if abs(t["pos"]) <= EPS:
                    t["closed"] = True
                    open_now.pop(0)
    seen = defaultdict(int)
    for t in trades:
        first = ny(t["legs"][0][0]["time"])
        key = (first.date(), t["symbol"])
        seen[key] += 1
        t["id"] = f'AP-{first:%Y%m%d}-{t["symbol"]}' + (f"-{seen[key]}" if seen[key] > 1 else "")
        t["entry_time"] = first
    return trades


# ─── regulatory fees ────────────────────────────────────────────────────
FEE_DATE_RE = re.compile(r"on (\d{4}-\d{2}-\d{2})")


def largest_remainder(cents: int, weights: list) -> list:
    """Split whole cents in proportion to weights; the leftover cents go
    to the largest fractions, so the parts add up exactly."""
    total = sum(weights)
    if not total:
        weights, total = [Decimal(1)] * len(weights), Decimal(len(weights))
    raw = [Decimal(cents) * w / total for w in weights]
    base = [int(r) for r in raw]
    for k in sorted(range(len(raw)), key=lambda k: raw[k] - base[k], reverse=True)[:cents - sum(base)]:
        base[k] += 1
    return base


def allocate_fees(fee_acts: list, legs: list) -> tuple[dict, list]:
    """Spread each day's FEE activities over that day's broker fills, in
    cents, so the journal's costs add up to the broker's exactly. REG and
    TAF are charged on sales (REG by proceeds, TAF by quantity); CAT and
    anything else on every fill that day. A broker fill split between two
    journal trades gets its share as one fill, then divides it by quantity.
    legs: (row index, fill, qty, multiplier). Returns ({row index: fee $},
    unallocated activities)."""
    by_day = defaultdict(dict)                 # day -> fill id -> [legs]
    for i, f, q, mult in legs:
        if not (f.get("expiry") or f.get("exercise") or f.get("exercise_of")):
            by_day[ny(f["time"]).date().isoformat()].setdefault(
                f.get("id") or f"row{i}", []).append((i, f, q, mult))
    out, left = defaultdict(Decimal), []
    for a in fee_acts:
        cents = int((-D(a.get("net_amount")) * 100).to_integral_value())
        desc = str(a.get("description") or "")
        m = FEE_DATE_RE.search(desc)
        day = m.group(1) if m else str(a.get("date"))[:10]
        pool = list((by_day.get(day) or {}).values())
        kind = desc.split(" ", 1)[0].upper()
        if kind in ("REG", "TAF"):
            sells = [g for g in pool if str(g[0][1].get("side", "")).startswith("sell")]
            pool = sells or pool
        if not pool or cents == 0:
            if cents:
                left.append(a)
            continue
        qty = [sum((q for _, _, q, _ in g), Decimal(0)) for g in pool]
        if kind == "REG":
            weights = [n * D(g[0][1]["price"]) * g[0][3] for n, g in zip(qty, pool)]
        elif kind == "TAF":
            weights = qty
        else:
            weights = [Decimal(1)] * len(pool)
        for g, c in zip(pool, largest_remainder(cents, weights)):
            for (i, _, _, _), part in zip(g, largest_remainder(c, [q for _, _, q, _ in g])):
                out[i] += Decimal(part) / 100
    return out, left


def ledger_match(t: dict, closed: list) -> dict | None:
    """The paper ledger's record of this stock trade, by ticker and entry
    date (the nearest within three days)."""
    if occ(t["symbol"]):
        return None
    d0 = t["entry_time"].date()
    best = None
    for rec in closed:
        if rec.get("ticker") != t["symbol"] or not rec.get("entry_date"):
            continue
        gap = abs((date.fromisoformat(rec["entry_date"]) - d0).days)
        if gap <= 3 and (best is None or gap < best[0]):
            best = (gap, rec)
    return best[1] if best else None


def summarize(t: dict) -> dict:
    """Weighted prices, realized P&L and quantities of one trade."""
    mult = multiplier(t["symbol"])
    qi = sum((q for _, q, k in t["legs"] if k == "Entry"), Decimal(0))
    qo = sum((q for _, q, k in t["legs"] if k == "Exit"), Decimal(0))
    vi = sum((q * D(f["price"]) for f, q, k in t["legs"] if k == "Entry"), Decimal(0))
    vo = sum((q * D(f["price"]) for f, q, k in t["legs"] if k == "Exit"), Decimal(0))
    avg_in = vi / qi if qi else Decimal(0)
    avg_out = vo / qo if qo else Decimal(0)
    realized = (avg_out - avg_in) * qo * mult * t["dir"] if qo else Decimal(0)
    return {"qty_in": qi, "qty_out": qo, "avg_in": avg_in, "avg_out": avg_out,
            "realized": realized, "open_qty": qi - qo, "mult": mult}


def levels(t: dict, oidx: dict, rec: dict | None) -> tuple:
    """(initial stop, initial target, source note)."""
    entry_fill = t["legs"][0][0]
    role, order = oidx.get(entry_fill.get("order_id"), (None, None))
    if role == "entry":
        stop, target = bracket_levels(order)
        if stop or target:
            return stop, target, "stop/target from the bracket order"
    if rec and rec.get("r") not in (None, 0) and rec.get("entry") and rec.get("exit"):
        entry, exitp, r = float(rec["entry"]), float(rec["exit"]), float(rec["r"])
        stop = entry - (exitp - entry) / r if t["dir"] > 0 else entry + (entry - exitp) / r
        return round(stop, 4), None, "stop derived from the paper ledger's R"
    return None, None, "no stop on record"


def exit_reason(t: dict, oidx: dict, rec: dict | None) -> str:
    if not t["closed"]:
        return ""
    last_fill = [f for f, _, k in t["legs"] if k == "Exit"][-1]
    role, _ = oidx.get(last_fill.get("order_id"), (None, None))
    if role == "stop_leg":
        return "Stop hit"
    if role in ("target_leg", "oco_target"):
        return "Target hit"
    if last_fill.get("expiry"):
        return "Time exit"
    if rec:
        return {"stop": "Stop hit", "target": "Target hit"}.get(rec.get("reason"), "Time exit")
    return "Other"


def compliance_row(t: dict, stop, target, reason: str, oidx: dict, s: dict) -> list:
    """Trade ID + 13 rule answers + 3 emotions + 9 behaviours + notes. Only
    what the broker record proves is answered."""
    row = [t["id"]] + [""] * 26
    last_exit = [f for f, _, k in t["legs"] if k == "Exit"]
    exit_role = oidx.get(last_exit[-1].get("order_id"), (None, None))[0] if last_exit else None
    if occ(t["symbol"]) and t["dir"] > 0 and not stop:
        # A long option's risk is the premium paid, so a stop order is
        # not part of the plan (N/A, left out of the score). Whether the
        # option bot planned a target the record cannot show: left blank.
        row[4] = "N/A"
    else:
        row[4] = "Yes" if stop else "No"                 # Stop-loss set?
        row[7] = "Yes" if target else "No"               # Profit target set?
    if t["closed"]:
        if exit_role in ("stop_leg", "target_leg", "oco_target"):
            row[8] = "Yes"                               # the broker's own leg closed it
        elif reason == "Stop hit" and stop:
            # A stop exit the bot sent itself: No when it filled more than
            # half the planned risk BEYOND the stop (the adverse side); a
            # fill at, short of, or only a little past the stop is Partial.
            risk = abs(float(s["avg_in"]) - stop)
            beyond = t["dir"] * (stop - float(s["avg_out"]))
            row[8] = "No" if risk and beyond > 0.5 * risk else "Partial"
    row[26] = ("Auto-filled from the Alpaca record: stop set, target set and, where the "
               "fills prove it, whether the exit followed the plan. Other answers are yours.")
    return row


def expiry_fills(events: list) -> tuple[list, list]:
    """Option lifecycle events, which close a contract without a FILL.
    OPEXP: a synthetic exit at price 0 at 16:00 New York on its date.
    OPEXC (exercise of a long option): a synthetic event that
    group_trades turns into the option's exit and the delivered shares.
    OPASN (assignment of a short option) is not priced here: it is
    returned as a warning and the trade is left open to close by hand."""
    fills, warnings = [], []
    for e in events:
        kind, sym = e.get("activity_type"), e.get("symbol") or ""
        qty = abs(D(e.get("qty")))
        when = datetime.fromisoformat(str(e.get("date"))[:10]).replace(hour=16, tzinfo=NEW_YORK)
        base = {"id": e.get("id"), "order_id": None, "symbol": sym, "side": "event",
                "qty": str(qty), "price": "0", "time": when.isoformat()}
        if kind == "OPEXP" and qty:
            fills.append(dict(base, expiry=True))
        elif kind == "OPEXC" and qty:
            fills.append(dict(base, exercise=True))
        elif kind in ("OPASN", "OPXRC"):
            warnings.append(f"{kind} {sym} {e.get('date')}: close this option trade by hand")
    return fills, warnings


def fill_note(f: dict) -> str:
    if f.get("expiry"):
        return f'alpaca expiry {f.get("id")} (expired worthless)'
    if f.get("exercise"):
        return f'alpaca exercise {f.get("id")} (premium carried into the shares)'
    if f.get("exercise_of"):
        return f'alpaca exercise of {f["exercise_of"]} (shares at strike + premium)'
    return f'alpaca fill {f.get("id")}'


def build_rows(export: dict, ledger: dict | None = None, today: date | None = None) -> dict:
    ledger = ledger or {}
    # "today" is the day the export was taken, so the same export always
    # gives the same rows (journal_sync rebuilds the last synced export to
    # see what changed) and a statement carries the date its equity was read
    today = today or export_day(export) or datetime.now(NEW_YORK).date()
    closed = ledger.get("closed") or []
    oidx = order_index(export.get("orders") or {})
    exp_fills, warnings = expiry_fills(export.get("option_events") or [])
    trades = group_trades(list(export.get("fills") or []) + exp_fills)
    marks = {p["symbol"]: p.get("current_price") for p in export.get("positions") or []}
    first_day = trades[0]["entry_time"].date() if trades else today
    cash_acts = sorted(export.get("cash") or [], key=lambda a: (str(a.get("date")), str(a.get("id"))))
    fee_acts = [a for a in cash_acts if a.get("activity_type") == "FEE"
                and str(a.get("date"))[:10] >= first_day.isoformat()]

    # executions first, so the day's fees can be spread over them
    x_rows, legs_for_fees, trade_rows_of = [], [], {}
    for t in trades:
        trade_rows_of[t["id"]] = []
        for f, q, kind in t["legs"]:
            when = ny(f["time"])
            trade_rows_of[t["id"]].append(len(x_rows))
            legs_for_fees.append((len(x_rows), f, q, multiplier(f["symbol"])))
            x_rows.append([t["id"], when.date().isoformat(), when.strftime("%H:%M:%S"),
                           kind, num(q), num(D(f["price"])), 0, 0, "", "", fill_note(f)])
    fee_by_row, unallocated = allocate_fees(fee_acts, legs_for_fees)
    for i, fee in fee_by_row.items():
        x_rows[i][7] = num(fee)

    t_rows, c_rows = [], []
    realized_total = unrealized_total = fees_total = Decimal(0)
    for t in trades:
        s = summarize(t)
        # a delivery is not the share trade the paper ledger recorded
        rec = None if t["delivery"] else ledger_match(t, closed)
        stop, target, src = levels(t, oidx, rec)
        reason = exit_reason(t, oidx, rec)
        sym, month = display(t["symbol"])
        tag = oidx.get(t["legs"][0][0].get("order_id"), (None, {}))[1] or {}
        notes = (f"Imported from Alpaca paper; {src}"
                 + ("; tagged bot entry" if tag.get("tag") == "rs-entry" else ""))
        if any(f.get("exercise") for f, _, _ in t["legs"]):
            reason = "Other"
            notes += "; exercised: premium carried into the share trade"
        if t["delivery"]:
            notes += ("; shares delivered by the exercise of "
                      f'{t["legs"][0][0]["exercise_of"]}: priced at strike + premium, '
                      "entry time is the exercise date at 16:00:01 New York")
        mark = marks.get(t["symbol"]) if not t["closed"] else None
        t_rows.append([
            t["id"], ACCOUNT, asset_class(t["symbol"]), sym, month, PLATFORM,
            STRAT_OPTION if occ(t["symbol"]) or t["delivery"] else STRAT_STOCK,
            SETUP_DELIVERY if t["delivery"] else SETUP,
            "Long" if t["dir"] > 0 else "Short", "",
            stop if stop is not None else "", target if target is not None else "",
            "", float(mark) if mark not in (None, "") else "", "",
            "", "Alpaca paper fill import", "", reason, "", "", notes])
        c_rows.append(compliance_row(t, stop, target, reason, oidx, s))
        fees = sum((fee_by_row.get(i, Decimal(0)) for i in trade_rows_of[t["id"]]), Decimal(0))
        realized_total += s["realized"] - fees
        fees_total += fees
        if mark not in (None, "") and s["open_qty"]:
            unrealized_total += (D(mark) - s["avg_in"]) * s["open_qty"] * s["mult"] * t["dir"]

    # cash flows on or after the journal start; earlier funding is inside
    # the starting balance. Fees that could not be tied to a fill are kept
    # as adjustments so the equity still reconciles.
    cash_rows, cash_total, before_total = [], Decimal(0), Decimal(0)
    for a in cash_acts:
        amt = D(a.get("net_amount"))
        if not amt or (a.get("activity_type") == "FEE" and a not in unallocated):
            continue
        if str(a.get("date"))[:10] < first_day.isoformat():
            before_total += amt
            continue
        kind = CASH_TYPE.get(a.get("activity_type"))
        if kind is None and a.get("activity_type") in ("JNLC", "JNLS"):
            kind = "Deposit" if amt > 0 else "Withdrawal"
        kind = kind or "Adjustment"
        signed = amt if kind == "Adjustment" else abs(amt)
        label = {"DIV": "Dividend", "INT": "Interest", "FEE": "Fee"}.get(a.get("activity_type"), "")
        cash_rows.append([str(a.get("date"))[:10], kind, num(signed), ACCOUNT,
                          f'{label or a.get("activity_type")}: {a.get("description") or ""}'
                          .strip(" :")[:120]])
        cash_total += amt

    history = export.get("portfolio_history") or {}
    days = []
    for ts, eq in zip(history.get("timestamp") or [], history.get("equity") or []):
        if eq is not None:
            days.append((datetime.fromtimestamp(int(ts), NEW_YORK).date(), D(eq)))
    before = [eq for d, eq in days if d < first_day]
    account = export.get("account") or {}
    equity_now = D(account.get("equity")) if account.get("equity") else None
    if before:
        start_bal, start_src = before[-1], "broker equity the day before the first fill"
    elif equity_now is not None:
        start_bal = equity_now - realized_total - unrealized_total - cash_total
        start_src = "current equity less all trading P&L and cash flows"
    elif before_total:
        start_bal, start_src = before_total, "cash funded before the first fill"
    else:
        start_bal, start_src = Decimal(100000), "Alpaca paper default"

    # Broker statements: equity on days the account was flat at the close,
    # when the journal's realized-only equity must agree to the cent. Only
    # the first flat day, each flat day whose equity changed, and the
    # latest one are kept: a run of identical days checks nothing new and
    # would fill the Sheet's 50 statement rows in a few months.
    flat_days = flat_dates(trades, today)
    snaps = [(d, eq) for d, eq in days if d >= first_day and d in flat_days]
    if equity_now is not None and today in flat_days and not any(d == today for d, _ in snaps):
        snaps.append((today, equity_now))          # equity read when the export ran
    kept = []
    for i, (d, eq) in enumerate(snaps):
        if not kept or eq != kept[-1][1] or i == len(snaps) - 1:
            kept.append((d, eq))
    statements = [[d.isoformat(), num(eq)] for d, eq in kept][-STATEMENT_ROWS:]

    expected_now = start_bal + realized_total + unrealized_total + cash_total
    return {
        "settings": {"account": "Alpaca paper (RS Options shadow track)",
                     "start_balance": num(start_bal), "start_balance_source": start_src,
                     "start_date": first_day.isoformat()},
        "trades": t_rows, "executions": x_rows, "cash": cash_rows,
        "statements": statements, "compliance": c_rows,
        "summary": {"trades": len(t_rows), "closed": sum(t["closed"] for t in trades),
                    "open": sum(not t["closed"] for t in trades), "fills": len(x_rows),
                    "cash_flows": len(cash_rows), "realized_net": num(realized_total),
                    "fees_allocated": num(fees_total), "unrealized": num(unrealized_total),
                    "net_cash_flows": num(cash_total),
                    "expected_equity_now": num(expected_now),
                    "broker_equity_now": num(equity_now) if equity_now is not None else None,
                    "export_generated_at": export.get("generated_at"),
                    "export_errors": export.get("errors") or {},
                    "warnings": warnings},
    }


def export_day(export: dict) -> date | None:
    """New York date on which the export was generated."""
    try:
        return datetime.fromisoformat(str(export.get("generated_at"))).astimezone(NEW_YORK).date()
    except ValueError:
        return None


def flat_dates(trades: list, today: date) -> set:
    """New York dates at whose close no position was open, from the first
    fill to the last fill date (and every date after it while flat)."""
    events = []
    for t in trades:
        for f, q, kind in t["legs"]:
            events.append((ny(f["time"]), t["symbol"],
                           q * (1 if (kind == "Entry") == (t["dir"] > 0) else -1)))
    if not events:
        return set()
    events.sort(key=lambda e: e[0])
    pos, flat, i = defaultdict(Decimal), set(), 0
    day, last = events[0][0].date(), max(today, events[-1][0].date())
    while day <= last:
        while i < len(events) and events[i][0].date() <= day:
            pos[events[i][1]] += events[i][2]
            i += 1
        if all(abs(v) <= EPS for v in pos.values()):
            flat.add(day)
        day += timedelta(days=1)
    return flat


def merge(existing: list, new: list, operator_cols: set, importer_cols: set | None = None) -> list:
    """Combine the Sheet's current rows with freshly built ones, keyed by
    the first column. Operator columns keep what the operator typed;
    importer columns always take the import; any other column takes the
    import unless the import left it blank. Rows the operator added by
    hand (ids the import does not know) are kept, after the import's."""
    have = {r[0]: r for r in existing if r and r[0]}
    out, used = [], set()
    for row in new:
        old = have.get(row[0])
        if old:
            used.add(row[0])
            row = list(row)
            for i in range(len(row)):
                prev = old[i] if i < len(old) else ""
                if importer_cols and i in importer_cols:
                    continue
                if prev not in ("", None) and (i in operator_cols or row[i] in ("", None)):
                    row[i] = prev
        out.append(row)
    out.extend(r for r in existing if r and r[0] and r[0] not in used
               and not str(r[0]).startswith("AP-"))
    return out


def main(argv: list) -> int:
    here = os.path.join(os.path.dirname(__file__), "..", "docs", "reports")
    exp_path = argv[1] if len(argv) > 1 else os.path.join(here, "journal_export.json")
    led_path = argv[2] if len(argv) > 2 else os.path.join(here, "paper_ledger.json")
    with open(exp_path) as fh:
        export = json.load(fh)
    ledger = {}
    if os.path.exists(led_path):
        with open(led_path) as fh:
            ledger = json.load(fh)
    json.dump(build_rows(export, ledger), sys.stdout, indent=1)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
