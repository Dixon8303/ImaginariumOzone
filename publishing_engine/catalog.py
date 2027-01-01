"""The Publishing Catalog Master.

Loads the seed, keeps the operator's later edits, and answers the one
question the strategist asks every morning: which properties are ready to be
marketed today, and why are the others not.
"""

from __future__ import annotations

import json

from . import config, db
from .roles import SEED

PUBLISHED = ("published",)
BROKEN = (0, 404, 410)


def load_seed(con, seed_path=None) -> dict:
    """Insert what is missing. Never overwrites a row the operator changed:
    the seed is the starting point, the database is the record."""
    seed = json.loads((seed_path or SEED / "catalog.json").read_text("utf-8"))
    added = {"properties": 0, "titles": 0, "destinations": 0, "audiences": 0,
             "passages": 0}
    with db.tx(con):
        for p in seed["properties"]:
            cur = con.execute(
                "INSERT OR IGNORE INTO properties (id, name, classification, "
                "requires_claim_ledger, voice_direction, palette, pillars, "
                "series, notes) VALUES (?,?,?,?,?,?,?,?,?)",
                (p["id"], p["name"], p["classification"],
                 int(p["requires_claim_ledger"]), p["voice_direction"],
                 db.j(dict(p["palette"], tracked_base=p.get("tracked_base", ""))),
                 db.j(p["pillars"]), db.j(p["series"]), p.get("notes", "")))
            added["properties"] += cur.rowcount
            for t in p["titles"]:
                cur = con.execute(
                    "INSERT OR IGNORE INTO titles (id, property_id, title, "
                    "subtitle, author, genre, status, status_evidence, "
                    "core_promise, verified, detail) VALUES "
                    "(?,?,?,?,?,?,?,?,?,?,?)",
                    (t["id"], p["id"], t["title"], t["subtitle"], t["author"],
                     t["genre"], t["status"], t["status_evidence"],
                     t["core_promise"], int(t["verified"]), db.j(t["detail"])))
                added["titles"] += cur.rowcount
            for d in p["destinations"]:
                cur = con.execute(
                    "INSERT OR IGNORE INTO destinations (property_id, title_id, "
                    "kind, url, evidence) VALUES (?,?,?,?,?)",
                    (p["id"], d.get("title_id"), d["kind"], d["url"],
                     d["evidence"]))
                added["destinations"] += cur.rowcount
            for a in p["audiences"]:
                cur = con.execute(
                    "INSERT OR IGNORE INTO audiences (property_id, role, "
                    "description, situations, objections, source) "
                    "VALUES (?,?,?,?,?,?)",
                    (p["id"], a["role"], a["description"],
                     db.j(a["situations"]), db.j(a["objections"]), a["source"]))
                added["audiences"] += cur.rowcount
            for i, text in enumerate(p["site_copy"]):
                cur = con.execute(
                    "INSERT OR IGNORE INTO passages (property_id, tier, "
                    "source_file, ordinal, text) VALUES (?,?,?,?,?)",
                    (p["id"], "site_copy", "seed/catalog.json", i, text))
                added["passages"] += cur.rowcount
    return added


def readiness(con) -> list:
    """One row per property: can it be marketed, and if not, what is missing."""
    out = []
    for p in con.execute("SELECT * FROM properties ORDER BY id"):
        pid = p["id"]
        titles = con.execute("SELECT * FROM titles WHERE property_id=?",
                             (pid,)).fetchall()
        live = [t for t in titles if t["status"] in PUBLISHED and t["verified"]]
        dests = con.execute("SELECT * FROM destinations WHERE property_id=?",
                            (pid,)).fetchall()
        # A destination is usable until a check says it is gone. Stores
        # answer automated checks with 403 or 503 often enough that those
        # cannot count against a link.
        good = [d for d in dests if d["last_status"] not in BROKEN]
        buy = [d for d in good if d["kind"] in ("direct", "amazon", "landing")]
        tiers = {r["tier"] for r in con.execute(
            "SELECT DISTINCT tier FROM passages WHERE property_id=?", (pid,))}
        voice = con.execute("SELECT 1 FROM voice_profiles WHERE property_id=?",
                            (pid,)).fetchone()
        claims = con.execute(
            "SELECT COUNT(*) n FROM claims WHERE property_id=? AND "
            "status='verified'", (pid,)).fetchone()["n"]
        missing = []
        if not live:
            missing.append("no published, verified title")
        if not buy:
            missing.append("no working purchase destination")
        if not tiers:
            missing.append("no source text")
        if p["classification"] == "development":
            missing.append("classified as development")
        if p["requires_claim_ledger"] and not claims:
            # History is made from sourced claims or not at all.
            missing.append("claim ledger empty: import sourced claims before "
                           "any history video is made")
        if not p["requires_claim_ledger"] and tiers and not any(
                db.unj(a["situations"], []) for a in con.execute(
                    "SELECT situations FROM audiences WHERE property_id=?",
                    (pid,))):
            # Topics come from the moments in a reader's life the book
            # speaks to. With none recorded there is nothing to plan.
            missing.append("no reader situations: nothing to make videos "
                           "about until a reader profile is written on the "
                           "shelf or drafted")
        notes = []
        if "manuscript" not in tiers and tiers:
            notes.append("manuscript not loaded: scripts use sales-page copy "
                         "and cannot quote the book. List it on the shelf "
                         "and run `library sync`")
        if not voice:
            notes.append("voice profile not built")
        out.append({
            "property": pid, "name": p["name"],
            "classification": p["classification"],
            "ready": not missing, "missing": missing, "notes": notes,
            "published_titles": [t["id"] for t in live],
            "source_tiers": sorted(tiers), "verified_claims": claims,
        })
    return out


def publishable(con) -> list:
    return [r["property"] for r in readiness(con) if r["ready"]]


def reclassify(con, property_id: str, classification: str) -> None:
    if classification not in config.CLASSIFICATIONS:
        raise ValueError("classification must be one of %s"
                         % ", ".join(config.CLASSIFICATIONS))
    cur = con.execute("UPDATE properties SET classification=? WHERE id=?",
                      (classification, property_id))
    if not cur.rowcount:
        raise ValueError("no such property: " + property_id)


def write_master(con) -> str:
    """The catalog as a document the operator can read and correct."""
    lines = ["# Publishing Catalog Master", "",
             "Generated %s from the engine database. `verified: no` means no "
             "repository or store listing confirms the entry." % db.now(), ""]
    ready = {r["property"]: r for r in readiness(con)}
    for p in con.execute("SELECT * FROM properties ORDER BY classification, id"):
        r = ready[p["id"]]
        lines += ["## %s" % p["name"], "",
                  "- Classification: **%s**" % p["classification"],
                  "- Ready to market: **%s**%s" % (
                      "yes" if r["ready"] else "no",
                      "" if r["ready"] else " (" + "; ".join(r["missing"]) + ")")]
        for n in r["notes"]:
            lines.append("- Note: " + n)
        if p["notes"]:
            lines.append("- " + p["notes"])
        lines += ["", "| Title | Status | Verified | Evidence |", "|---|---|---|---|"]
        for t in con.execute("SELECT * FROM titles WHERE property_id=? "
                             "ORDER BY id", (p["id"],)):
            name = t["title"] + (": " + t["subtitle"] if t["subtitle"] else "")
            lines.append("| %s | %s | %s | %s |" % (
                name, t["status"], "yes" if t["verified"] else "no",
                t["status_evidence"].replace("|", "/")))
        dests = con.execute("SELECT * FROM destinations WHERE property_id=? "
                            "ORDER BY kind, url", (p["id"],)).fetchall()
        if dests:
            lines += ["", "| Destination | Kind | Last check |", "|---|---|---|"]
            for d in dests:
                lines.append("| %s | %s | %s |" % (
                    d["url"], d["kind"],
                    d["last_status"] if d["last_status"] is not None
                    else "not checked"))
        lines.append("")
    text = "\n".join(lines)
    out = config.path("catalog") / "CATALOG_MASTER.md"
    out.write_text(text, encoding="utf-8")
    return str(out)
