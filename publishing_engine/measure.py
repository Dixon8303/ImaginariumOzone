"""Measurement: what the platform says happened.

Analytics reach the engine two ways, and both land in the same tables:

  - directly from Metricool's API, when the plan includes it
  - as files in `analytics/inbox/`, in the shape Metricool's connector
    returns (`{"headers": [{"columns": [...]}], "rows": [...]}`), written by
    whatever agent holds that connection

A post becomes `published` here and nowhere else: when a video with its
caption shows up in the platform's own list. Each published post is read
again at 48 hours, 7 days and 30 days so that every video is compared at
the same age.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import config, db, metricool, publish

# Metricool field ids for TikTok videos and for the daily account series.
POST_FIELDS = {
    "TKPO02": "created", "TKPO03": "share_url", "TKPO05": "description",
    "TKPO06": "duration_sec", "TKPO07": "views", "TKPO08": "likes",
    "TKPO09": "comments", "TKPO10": "shares", "TKPO11": "reach",
    "TKPO13": "full_watch_rate", "TKPO15": "avg_watch_sec", "TKPO23": "saves",
}
ACCOUNT_FIELDS = {"TKEV07": "followers", "TKEV08": "new_followers",
                  "TKEV09": "profile_views", "TKEV12": "video_views"}
REST_ALIASES = {
    "created": ("created", "publishedat", "date", "createtime"),
    "share_url": ("shareurl", "url", "link"),
    "description": ("description", "text", "title", "videodescription"),
    "duration_sec": ("duration",), "views": ("views", "viewcount", "videoviews"),
    "likes": ("likes", "likecount"), "comments": ("comments", "commentcount"),
    "shares": ("shares", "sharecount"), "reach": ("reach",),
    "saves": ("saves", "favorites"),
    "full_watch_rate": ("fullvideowatchedrate",),
    "avg_watch_sec": ("averagetimewatched", "avgtimewatched"),
}


def _num(v):
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def from_table(data: dict) -> tuple:
    """Split a connector reply into (posts, account_days)."""
    posts, days, at = [], [], 0
    rows = data.get("rows", [])
    for head in data.get("headers", []):
        cols = head.get("columns", [])
        chunk = rows[at:at + head.get("rowCount", len(rows))] \
            if "rowCount" in head else rows
        at += head.get("rowCount", 0)
        if any(c.startswith("TKPO") for c in cols):
            for r in chunk:
                posts.append({POST_FIELDS[c]: r[i] for i, c in enumerate(cols)
                              if c in POST_FIELDS and i < len(r)})
        elif "evdate" in cols:
            for r in chunk:
                d = {ACCOUNT_FIELDS[c]: _num(r[i]) for i, c in enumerate(cols)
                     if c in ACCOUNT_FIELDS and i < len(r)}
                raw = str(r[cols.index("evdate")])
                d["day"] = "%s-%s-%s" % (raw[:4], raw[4:6], raw[6:8])
                days.append(d)
    return posts, days


def from_rest(items: list) -> list:
    posts = []
    for it in items:
        low = {str(k).lower(): v for k, v in it.items()}
        posts.append({name: next((low[a] for a in aliases if a in low), None)
                      for name, aliases in REST_ALIASES.items()})
    return posts


def _created_utc(value):
    """Best-effort parse of a platform timestamp to UTC."""
    if value in (None, ""):
        return None
    if isinstance(value, dict):
        value = value.get("dateTime", "")
    text = str(value)
    if text.isdigit():
        n = int(text)
        return datetime.fromtimestamp(n / 1000 if n > 10**11 else n, timezone.utc)
    for fmt, size in (("%Y-%m-%dT%H:%M:%S", 19), ("%Y-%m-%d %H:%M:%S", 19),
                      ("%Y%m%d", 8), ("%Y-%m-%d", 10)):
        try:
            local = datetime.strptime(text[:size], fmt)
            return local.replace(tzinfo=ZoneInfo(config.timezone())).astimezone(
                timezone.utc)
        except ValueError:
            continue
    return None


def _match(con, p: dict):
    """Find the engine's post for a platform video: by URL, then by caption."""
    url = str(p.get("share_url") or "")
    if url:
        row = con.execute("SELECT * FROM posts WHERE share_url=?",
                          (url,)).fetchone()
        if row:
            return row
    desc = " ".join(str(p.get("description") or "").split())
    if len(desc) < 12:
        return None
    for row in con.execute(
            "SELECT * FROM posts WHERE network='tiktok' AND state IN "
            "('scheduled','unconfirmed','published','requested') "
            "ORDER BY id DESC LIMIT 200"):
        mine = " ".join(row["caption"].split())
        if mine and (mine[:60] == desc[:60] or desc[:60] in mine):
            return row
    return None


def record_posts(con, posts: list) -> dict:
    matched = snaps = 0
    now = datetime.now(timezone.utc)
    for p in posts:
        row = _match(con, p)
        if row is None:
            continue
        matched += 1
        created = _created_utc(p.get("created")) or now
        if row["state"] != "published":
            con.execute(
                "UPDATE posts SET state='published', share_url=?, "
                "published_at=?, last_error='' WHERE id=?",
                (str(p.get("share_url") or ""),
                 created.strftime("%Y-%m-%dT%H:%M:%SZ"), row["id"]))
            con.execute("UPDATE content SET state='published', updated_at=? "
                        "WHERE id=?", (db.now(), row["content_id"]))
        age = max(0, int((now - created).total_seconds() // 3600))
        bucket = max([h for h in config.MEASURE_AT_HOURS if h <= age], default=0)
        vals = (row["id"], db.now(), bucket, _num(p.get("views")),
                _num(p.get("likes")), _num(p.get("comments")),
                _num(p.get("shares")), _num(p.get("saves")),
                _num(p.get("reach")), _num(p.get("full_watch_rate")),
                _num(p.get("avg_watch_sec")), _num(p.get("duration_sec")),
                db.j(p))
        # The first reading at or after each age is kept. The early reading
        # (bucket 0) is replaced until the video reaches 48 hours.
        verb = "INSERT OR REPLACE" if bucket == 0 else "INSERT OR IGNORE"
        cur = con.execute(
            verb + " INTO metric_snapshots (post_id, captured_at, age_hours, "
            "views, likes, comments, shares, saves, reach, full_watch_rate, "
            "avg_watch_sec, duration_sec, raw) VALUES "
            "(?,?,?,?,?,?,?,?,?,?,?,?,?)", vals)
        snaps += cur.rowcount
    return {"matched": matched, "snapshots": snaps, "seen": len(posts)}


def record_account(con, days: list, network: str = "tiktok",
                   source: str = "") -> int:
    n = 0
    for d in days:
        if not d.get("day"):
            continue
        con.execute(
            "INSERT INTO account_snapshots (day, network, followers, "
            "new_followers, profile_views, video_views, source) VALUES "
            "(?,?,?,?,?,?,?) ON CONFLICT(day, network) DO UPDATE SET "
            "followers=COALESCE(excluded.followers, followers), "
            "new_followers=COALESCE(excluded.new_followers, new_followers), "
            "profile_views=COALESCE(excluded.profile_views, profile_views), "
            "video_views=COALESCE(excluded.video_views, video_views)",
            (d["day"], network, d.get("followers"), d.get("new_followers"),
             d.get("profile_views"), d.get("video_views"), source))
        n += 1
    return n


def ingest_inbox(con) -> dict:
    """Read every analytics file an agent or a person dropped in the inbox."""
    inbox = config.path("analytics/inbox")
    done = config.path("analytics") / "ingested"
    done.mkdir(parents=True, exist_ok=True)
    out = {"files": 0, "matched": 0, "snapshots": 0, "account_days": 0}
    for f in sorted(inbox.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            db.log_error(con, "ingest_inbox", "%s: %s" % (f.name, exc))
            continue
        posts, days = [], []
        if isinstance(data, dict) and "headers" in data:
            posts, days = from_table(data)
        elif isinstance(data, list):
            posts = from_rest(data)
        elif isinstance(data, dict) and isinstance(data.get("data"), list):
            posts = from_rest(data["data"])
        r = record_posts(con, posts)
        out["matched"] += r["matched"]
        out["snapshots"] += r["snapshots"]
        out["account_days"] += record_account(con, days, source=f.name)
        out["files"] += 1
        f.rename(done / f.name)
    return out


def pull(con) -> dict:
    """Everything measurable right now: the inbox, then the API if there is one."""
    out = ingest_inbox(con)
    if metricool.configured():
        today = datetime.now(ZoneInfo(config.timezone())).date()
        posts = from_rest(metricool.tiktok_posts(
            (today - timedelta(days=35)).isoformat(), today.isoformat()))
        r = record_posts(con, posts)
        out["matched"] += r["matched"]
        out["snapshots"] += r["snapshots"]
        out["api"] = True
    out["unconfirmed"] = publish.mark_unconfirmed(con)
    return out


def latest(con, post_id: int, at_least_hours: int = 0):
    """The most mature snapshot for a post."""
    return con.execute(
        "SELECT * FROM metric_snapshots WHERE post_id=? AND age_hours>=? "
        "ORDER BY age_hours DESC LIMIT 1", (post_id, at_least_hours)).fetchone()
