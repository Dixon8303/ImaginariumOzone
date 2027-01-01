"""Book commerce: links that work, sales that are counted, and an honest
answer to "did this video sell a book".

A sale is `tracked` only when the order itself carries a code that names a
video (a utm_content value, or a coupon). Everything else is `unattributed`.
The engine reports sales that happened near a video's release as a
coincidence to investigate, never as that video's result (§18: "Do not
attribute a sale to TikTok without a defensible tracking mechanism").
"""

from __future__ import annotations

import csv
import hashlib
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config, db

_CODE = re.compile(r"c(\d{5})$")
ALIASES = {
    "date": ("date", "sale_date", "order date", "royalty date", "day"),
    "title": ("title", "product", "book", "item", "product name"),
    "units": ("units", "quantity", "qty", "net units sold", "units sold"),
    "revenue": ("revenue", "amount", "royalty", "net", "total", "earnings"),
    "currency": ("currency",),
    "utm_source": ("utm_source", "source"),
    "utm_content": ("utm_content", "content", "campaign content"),
    "coupon": ("coupon", "coupon code", "discount code"),
}


def _pick(row: dict, name: str) -> str:
    for alias in ALIASES[name]:
        if alias in row and str(row[alias]).strip():
            return str(row[alias]).strip()
    return ""


def _cents(text: str) -> int:
    clean = re.sub(r"[^0-9.\-]", "", text or "")
    return int(round(float(clean) * 100)) if clean not in ("", "-", ".") else 0


def _title_for(con, name: str):
    if not name:
        return None
    low = name.lower()
    for t in con.execute("SELECT id, property_id, title, detail FROM titles"):
        if low == t["id"] or t["title"].lower() in low or low in t["detail"].lower():
            return t
    return None


def import_sales(con, csv_path, channel: str) -> dict:
    """Load a sales export (Payhip, KDP, Amazon Attribution, any CSV with a
    date, a title and units). Re-importing the same file adds nothing."""
    added = skipped = tracked = 0
    seen = {}
    with open(csv_path, newline="", encoding="utf-8-sig") as fh:
        for raw in csv.DictReader(fh):
            row = {(k or "").strip().lower(): (v or "") for k, v in raw.items()}
            date, units = _pick(row, "date"), _pick(row, "units") or "1"
            if not date:
                skipped += 1
                continue
            try:
                n_units = int(float(units))
            except ValueError:
                skipped += 1
                continue
            title = _title_for(con, _pick(row, "title"))
            code = _pick(row, "utm_content") or _pick(row, "coupon")
            m = _CODE.search(code.lower())
            content_id = int(m.group(1)) if m else None
            if content_id and not con.execute(
                    "SELECT 1 FROM content WHERE id=?", (content_id,)).fetchone():
                content_id = None
            # Two identical orders on one day are two sales, so the nth
            # copy of a row within a file hashes differently from the first;
            # the same file imported again still adds nothing.
            body = channel + "|" + "|".join("%s=%s" % kv for kv in sorted(
                row.items()))
            seen[body] = seen.get(body, 0) + 1
            digest = hashlib.sha256(("%s#%d" % (body, seen[body])).encode()
                                    ).hexdigest()
            cur = con.execute(
                "INSERT OR IGNORE INTO sales (sale_date, title_id, property_id, "
                "channel, units, revenue_cents, currency, utm_source, "
                "utm_content, coupon, attribution, content_id, source_file, "
                "row_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (date[:10], title["id"] if title else None,
                 title["property_id"] if title else None, channel, n_units,
                 _cents(_pick(row, "revenue")),
                 _pick(row, "currency") or "USD", _pick(row, "utm_source"),
                 _pick(row, "utm_content"), _pick(row, "coupon"),
                 "tracked" if content_id else "unattributed", content_id,
                 Path(csv_path).name, digest))
            added += cur.rowcount
            tracked += cur.rowcount if content_id else 0
    return {"added": added, "tracked": tracked, "skipped": skipped}


def import_clicks(con, csv_path) -> int:
    """Landing-page visits by tracking code. Columns: day, utm_content, clicks."""
    n = 0
    with open(csv_path, newline="", encoding="utf-8-sig") as fh:
        for raw in csv.DictReader(fh):
            row = {(k or "").strip().lower(): (v or "").strip()
                   for k, v in raw.items()}
            if not row.get("day") or not row.get("utm_content"):
                continue
            con.execute(
                "INSERT INTO clicks (day, utm_content, clicks, source_file) "
                "VALUES (?,?,?,?) ON CONFLICT(day, utm_content) DO UPDATE SET "
                "clicks=excluded.clicks",
                (row["day"][:10], row["utm_content"],
                 int(float(row.get("clicks") or 0)), Path(csv_path).name))
            n += 1
    return n


def ingest_inbox(con) -> dict:
    """sales_data/inbox/<channel>__anything.csv, e.g. payhip__december.csv."""
    inbox = config.path("sales_data/inbox")
    done = config.path("sales_data") / "ingested"
    done.mkdir(parents=True, exist_ok=True)
    out = {"files": 0, "added": 0, "tracked": 0, "clicks": 0}
    for f in sorted(inbox.glob("*.csv")):
        channel = f.name.split("__")[0].lower() if "__" in f.name else "unknown"
        try:
            if channel == "clicks":
                out["clicks"] += import_clicks(con, f)
            else:
                r = import_sales(con, f, channel)
                out["added"] += r["added"]
                out["tracked"] += r["tracked"]
        except Exception as exc:
            db.log_error(con, "sales_inbox", "%s: %s" % (f.name, exc))
            continue
        out["files"] += 1
        f.rename(done / f.name)
    return out


# A check counts against a link only when the answer means "gone".
from .catalog import BROKEN  # noqa: E402


def probe(url: str) -> int:
    """The status a destination answers with; 0 when it cannot be reached."""
    try:
        req = urllib.request.Request(url, method="GET", headers={
            "user-agent": "Mozilla/5.0 (link check)"})
        with urllib.request.urlopen(req, timeout=25) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (urllib.error.URLError, OSError):
        return 0


def link_check(con) -> dict:
    """§15 stage 7: 'functional sales link'. Checked daily.

    A destination counts as broken only when its own server says it is gone,
    or when it cannot be reached while other destinations can. If nothing
    answers at all the fault is this machine's network, and nothing is
    recorded: an outage here must not mark every sales link dead.
    """
    results = [(d, probe(d["url"])) for d in
               con.execute("SELECT * FROM destinations").fetchall()]
    if results and all(status == 0 for _, status in results):
        db.log_error(con, "link_check", "no destination could be reached; "
                     "treated as a network fault, nothing recorded")
        return {"ok": 0, "broken": 0, "network": "unreachable",
                "recorded": False}
    ok = broken = 0
    for d, status in results:
        con.execute("UPDATE destinations SET last_status=?, last_checked_at=? "
                    "WHERE id=?", (status, db.now(), d["id"]))
        if status in BROKEN:
            broken += 1
            db.log_error(con, "link_check", "%s answered %s" % (d["url"], status))
        else:
            ok += 1
    return {"ok": ok, "broken": broken}


def funnel(con, days: int = 30) -> list:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    out = []
    for p in con.execute("SELECT id, name FROM properties ORDER BY id"):
        views = con.execute(
            "SELECT COALESCE(SUM(m.views),0) v, COUNT(*) n FROM posts po JOIN "
            "content c ON c.id=po.content_id JOIN metric_snapshots m ON "
            "m.post_id=po.id AND m.age_hours=48 WHERE c.property_id=? AND "
            "po.published_at>=?", (p["id"], since)).fetchone()
        clicks = con.execute(
            "SELECT COALESCE(SUM(k.clicks),0) n FROM clicks k JOIN content c "
            "ON k.utm_content = printf('c%05d', c.id) WHERE c.property_id=? "
            "AND k.day>=?", (p["id"], since)).fetchone()["n"]
        sales = {r["attribution"]: r for r in con.execute(
            "SELECT attribution, COALESCE(SUM(units),0) u, "
            "COALESCE(SUM(revenue_cents),0) c FROM sales WHERE property_id=? "
            "AND sale_date>=? GROUP BY attribution", (p["id"], since))}
        t = sales.get("tracked")
        u = sales.get("unattributed")
        row = {"property": p["id"], "name": p["name"], "posts": views["n"],
               "views_48h": int(views["v"] or 0), "clicks": int(clicks),
               "tracked_units": t["u"] if t else 0,
               "tracked_revenue": (t["c"] if t else 0) / 100,
               "unattributed_units": u["u"] if u else 0,
               "unattributed_revenue": (u["c"] if u else 0) / 100}
        row["tracked_revenue_per_1000_views"] = round(
            1000 * row["tracked_revenue"] / row["views_48h"], 2) \
            if row["views_48h"] and row["tracked_units"] else None
        out.append(row)
    return out


def funnel_lines(con, days: int = 30) -> list:
    rows = [r for r in funnel(con, days) if r["posts"] or r["tracked_units"]
            or r["unattributed_units"] or r["clicks"]]
    if not rows:
        return ["No sales, clicks or measured posts recorded in this window. "
                "Drop store exports in `sales_data/inbox/` to fill this in."]
    lines = ["| Property | Posts | Views (48h) | Clicks | Tracked units | "
             "Tracked revenue | Unattributed units | Unattributed revenue |",
             "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append("| %s | %d | %d | %d | %d | $%.2f | %d | $%.2f |" % (
            r["name"], r["posts"], r["views_48h"], r["clicks"],
            r["tracked_units"], r["tracked_revenue"], r["unattributed_units"],
            r["unattributed_revenue"]))
    lines += ["", "Tracked: the order carried a video's code. Unattributed: "
              "a sale with no code; it is counted here and credited to no video."]
    return lines
