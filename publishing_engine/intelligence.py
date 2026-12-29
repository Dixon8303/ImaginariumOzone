"""Trend intelligence, audience comments and the opportunity list.

The engine has no private line into TikTok's trend data and does not pretend
to. Observations arrive as files in `trend_intelligence/inbox/` (written by
an agent with a browser, an export, or a person) and every one must say
where it came from and when it was seen. A record without a source or a
date is refused.

Evergreen opportunities need no trend: they come from each property's own
series and the recurring situations its readers are in.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from . import config, db, llm, roles, sources

TREND_MAX_AGE_DAYS = {1: 5, 2: 14, 3: 3650}


CLAIM_TOPIC_CHARS = 160


def ingest_trends(con) -> dict:
    """Read every .json file in the trend inbox.

    Each file: a list of {topic, source, observed_at, source_url?, format?,
    audience?, tier?, momentum?, lifespan_days?, licensed_audio?}.
    """
    inbox = config.path("trend_intelligence/inbox")
    done = config.path("trend_intelligence") / "ingested"
    done.mkdir(parents=True, exist_ok=True)
    added = refused = 0
    for f in sorted(inbox.glob("*.json")):
        try:
            items = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(items, dict):
                items = items.get("trends", [])
        except (ValueError, OSError) as exc:
            db.log_error(con, "ingest_trends", "%s: %s" % (f.name, exc))
            continue
        for it in items:
            topic = str(it.get("topic", "")).strip()
            source = str(it.get("source", "")).strip()
            seen = str(it.get("observed_at", "")).strip()
            if not topic or not source or not _valid_date(seen):
                refused += 1
                continue
            tier = it.get("tier", 3)
            tier = tier if tier in config.TREND_TIERS else 3
            cur = con.execute(
                "INSERT OR IGNORE INTO trends (observed_at, source, source_url, "
                "topic, format, audience, tier, momentum, lifespan_days, "
                "licensed_audio, raw) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (seen, source, str(it.get("source_url", "")), topic,
                 str(it.get("format", "")), str(it.get("audience", "")), tier,
                 str(it.get("momentum", "")), it.get("lifespan_days"),
                 int(bool(it.get("licensed_audio"))), db.j(it)))
            added += cur.rowcount
        f.rename(done / f.name)
    return {"added": added, "refused": refused}


def _valid_date(text: str) -> bool:
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            datetime.strptime(text, fmt)
            return True
        except ValueError:
            pass
    return False


def _age_days(observed_at: str) -> float:
    fmt = "%Y-%m-%dT%H:%M:%SZ" if "T" in observed_at else "%Y-%m-%d"
    seen = datetime.strptime(observed_at, fmt).replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - seen) / timedelta(days=1)


def seed_evergreen(con, properties: list) -> int:
    """One open opportunity per (series or pillar) x reader situation."""
    added = 0
    for pid in properties:
        p = con.execute("SELECT * FROM properties WHERE id=?", (pid,)).fetchone()
        series = db.unj(p["series"], []) or [""]
        pillars = db.unj(p["pillars"], []) or [""]
        if p["requires_claim_ledger"]:
            # A history property takes its subjects from the claim ledger,
            # so every idea starts with a sourced fact to stand on.
            kind = "claim"
            situations = [r["claim"][:CLAIM_TOPIC_CHARS] for r in con.execute(
                "SELECT claim FROM claims WHERE property_id=? AND "
                "status='verified' ORDER BY id", (pid,))]
        else:
            kind = "evergreen"
            situations = []
            for a in con.execute("SELECT situations FROM audiences WHERE "
                                 "property_id=? ORDER BY role", (pid,)):
                situations += db.unj(a["situations"], [])
        for i, sit in enumerate(situations):
            cur = con.execute(
                "INSERT OR IGNORE INTO opportunities (created_at, kind, "
                "property_id, topic, series, pillar) VALUES (?,?,?,?,?,?)",
                (db.now(), kind, pid, sit, series[i % len(series)],
                 pillars[i % len(pillars)]))
            added += cur.rowcount
    return added


def match_trends(con, properties: list) -> int:
    """Pair each fresh trend with each ready property as an unscored
    opportunity. The analyst's rating decides whether it is ever used."""
    added = 0
    for t in con.execute("SELECT * FROM trends"):
        if _age_days(t["observed_at"]) > TREND_MAX_AGE_DAYS[t["tier"]]:
            continue
        for pid in properties:
            cur = con.execute(
                "INSERT OR IGNORE INTO opportunities (created_at, kind, "
                "trend_id, property_id, topic) VALUES (?,?,?,?,?)",
                (db.now(), "trend", t["id"], pid, t["topic"]))
            added += cur.rowcount
    return added


def expire_trends(con) -> int:
    """A trend opportunity nobody used in time is closed, not left to rot."""
    n = 0
    for o in con.execute(
            "SELECT o.id, t.observed_at, t.tier FROM opportunities o JOIN "
            "trends t ON t.id=o.trend_id WHERE o.state='open'").fetchall():
        if _age_days(o["observed_at"]) > TREND_MAX_AGE_DAYS[o["tier"]]:
            con.execute("UPDATE opportunities SET state='expired' WHERE id=?",
                        (o["id"],))
            n += 1
    return n


def score_opportunity(con, opportunity_id: int) -> dict:
    """§9: relevance from six factors, each 0-5, scaled to 0-100."""
    o = con.execute("SELECT * FROM opportunities WHERE id=?",
                    (opportunity_id,)).fetchone()
    p = con.execute("SELECT * FROM properties WHERE id=?",
                    (o["property_id"],)).fetchone()
    aud = con.execute("SELECT description FROM audiences WHERE property_id=? "
                      "AND role='primary'", (p["id"],)).fetchone()
    if p["requires_claim_ledger"] and not sources.find_claims(
            con, p["id"], o["topic"]):
        # No sourced claim touches this subject, so nothing true could be
        # said about it yet. Closed without spending a model call.
        con.execute("UPDATE opportunities SET state='rejected', score_parts=? "
                    "WHERE id=?", (db.j({"why": "no sourced claim on this "
                                         "subject in the ledger"}),
                                   opportunity_id))
        return {"opportunity": opportunity_id, "score": 0, "state": "rejected",
                "why": "no sourced claim on this subject"}
    trend = None
    if o["trend_id"]:
        trend = con.execute("SELECT * FROM trends WHERE id=?",
                            (o["trend_id"],)).fetchone()
    user = (
        "TOPIC: %s\nBOOK PROPERTY: %s\nPRIMARY READER: %s\nKIND: %s\n%s\n"
        "Rate 0-5 each: %s. Add `why` (one sentence). JSON only."
        % (o["topic"], p["name"], aud["description"] if aud else "not recorded",
           o["kind"],
           ("OBSERVED: %s on %s, momentum '%s'" % (
               trend["source"], trend["observed_at"], trend["momentum"]))
           if trend else "No trend: this is an evergreen reader situation.",
           ", ".join(config.RELEVANCE_FACTORS)))
    rating, stub = llm.complete_json(roles.system("trend_analyst"), user,
                                     task="relevance", temperature=0.2,
                                     max_tokens=400)
    parts = {}
    for f in config.RELEVANCE_FACTORS:
        try:
            parts[f] = max(0, min(5, int(rating.get(f, 0))))
        except (TypeError, ValueError):
            parts[f] = 0
    score = round(100 * sum(parts.values()) / (5 * len(parts)))
    # No honest connection to the book: the trend is not an opportunity,
    # however popular it is (§6: "Do not force every book into every trend").
    state = "open" if parts["book_relevance"] >= 2 and score >= 50 else "rejected"
    parts["why"] = str(rating.get("why", ""))[:300]
    parts["stub"] = bool(stub)
    con.execute("UPDATE opportunities SET score=?, score_parts=?, state=? "
                "WHERE id=?", (score, db.j(parts), state, opportunity_id))
    return {"opportunity": opportunity_id, "score": score, "state": state}


def next_opportunities(con, property_id: str, n: int) -> list:
    """Best open, scored opportunities; trends first while they are fresh."""
    return con.execute(
        "SELECT o.* FROM opportunities o LEFT JOIN trends t ON t.id=o.trend_id "
        "WHERE o.property_id=? AND o.state='open' AND o.score>0 "
        "ORDER BY COALESCE(t.tier, 3), o.score DESC, o.id LIMIT ?",
        (property_id, n)).fetchall()


# --- comments ---------------------------------------------------------------

def ingest_comments(con, items: list, post_id=None, property_id=None) -> int:
    """Store comment text only. The commenter's name or handle is dropped
    before anything is written (§12: protect commenters' identities)."""
    added = 0
    for it in items:
        text = (it if isinstance(it, str) else str(it.get("text", ""))).strip()
        if len(text) < 3:
            continue
        cur = con.execute(
            "INSERT OR IGNORE INTO comments (observed_at, post_id, property_id, "
            "text) VALUES (?,?,?,?)", (db.now(), post_id, property_id, text[:500]))
        added += cur.rowcount
    return added


def classify_comments(con, limit: int = 20) -> int:
    rows = con.execute("SELECT * FROM comments WHERE kind='' LIMIT ?",
                       (limit,)).fetchall()
    for r in rows:
        out, _ = llm.complete_json(
            roles.system("audience_analyst"),
            "COMMENT: %s\nReturn {\"kind\": one of question, objection, "
            "purchase, experience, disagreement, other}." % r["text"],
            task="comment", temperature=0.0, max_tokens=60)
        kind = str(out.get("kind", "other"))
        if kind not in ("question", "objection", "purchase", "experience",
                        "disagreement", "other"):
            kind = "other"
        con.execute("UPDATE comments SET kind=? WHERE id=?", (kind, r["id"]))
        # A real question or objection is a content opportunity.
        if kind in ("question", "objection", "purchase") and r["property_id"]:
            con.execute(
                "INSERT OR IGNORE INTO opportunities (created_at, kind, "
                "property_id, topic) VALUES (?,?,?,?)",
                (db.now(), "comment", r["property_id"],
                 "Viewer %s: %s" % (kind, r["text"][:160])))
    return len(rows)
