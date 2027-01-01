"""The library: which books exist, which are on sale, and what each one says.

The catalog seed is where the engine started. The shelf is how the catalog
changes afterwards without a code change: one file in the engine home,
`catalog/shelf.json`, that lists the publisher's books, the proof that each is
on sale, where to buy it and where its manuscript is kept. `library sync`
applies the shelf to the database, copies each manuscript into the engine
home, reads the ones that changed and queues the work that follows (a voice
profile, and a marketing profile for a book that has none).

Three rules hold whatever the shelf says (SPEC R26):

  1. A book is marked on sale only with evidence and a place to buy it.
  2. A book that is not on sale gives the writers nothing: its manuscript is
     kept but not read.
  3. A history property still needs its claim ledger. Loading the book does
     not replace sourced claims.

The shelf lives in the engine home because it names files on the operator's
Mac. It never enters the repository.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path

from . import catalog, commerce, config, db, jobs, llm, roles, sources

_ID = re.compile(r"^[a-z][a-z0-9_]{1,47}$")
BUY_KINDS = ("direct", "amazon", "landing")
LINK_KINDS = BUY_KINDS + ("lead",)
META_PREFIX = "library:"
SHELF_SOURCE = "catalog/shelf.json"
REPLACED = "_replaced"


# --- the shelf file ---------------------------------------------------------

def shelf_path() -> Path:
    return config.path("catalog") / config.LIBRARY_SHELF


def read_shelf() -> dict:
    p = shelf_path()
    if not p.exists():
        return {"properties": [], "books": []}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError("the shelf file is not valid JSON (%s): %s" % (p, exc))
    if not isinstance(data, dict):
        raise ValueError("the shelf file must hold one JSON object: %s" % p)
    return {"properties": list(data.get("properties") or []),
            "books": list(data.get("books") or [])}


def write_shelf(data: dict) -> Path:
    """Save the shelf, keeping the file as it was beside it."""
    p = shelf_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        shutil.copy2(p, p.with_name(p.name + ".previous"))
    tmp = p.with_name(p.name + ".part")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                   encoding="utf-8")
    tmp.replace(p)
    return p


def slug(text: str) -> str:
    out = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    if not out or not out[0].isalpha():
        out = "book_" + out
    return out[:48].rstrip("_")


# --- applying the shelf -----------------------------------------------------

def _apply_property(con, p: dict, report: dict) -> None:
    pid = str(p.get("id") or "")
    if not _ID.match(pid):
        report["problems"].append("property id %r is not usable (lower-case "
                                  "letters, digits and underscores)" % pid)
        return
    row = con.execute("SELECT * FROM properties WHERE id=?", (pid,)).fetchone()
    cls = p.get("classification")
    if cls is not None and cls not in config.CLASSIFICATIONS:
        report["problems"].append("%s: classification must be one of %s"
                                  % (pid, ", ".join(config.CLASSIFICATIONS)))
        return
    if row is None:
        if not p.get("name"):
            report["problems"].append("%s: a new property needs a name" % pid)
            return
        con.execute(
            "INSERT INTO properties (id, name, classification, "
            "requires_claim_ledger, voice_direction, palette, pillars, "
            "series, notes) VALUES (?,?,?,?,?,?,?,?,?)",
            (pid, p["name"], cls or config.LIBRARY_NEW_CLASSIFICATION,
             int(bool(p.get("requires_claim_ledger"))),
             p.get("voice_direction", ""),
             db.j(p.get("palette") or config.LIBRARY_DEFAULT_PALETTE),
             db.j(p.get("pillars") or []), db.j(p.get("series") or []),
             p.get("notes", "")))
        report["properties"].append({"id": pid, "change": "added"})
    else:
        sets, args = [], []
        for key in ("name", "classification", "voice_direction", "notes"):
            if p.get(key) is not None and p[key] != row[key]:
                sets.append(key + "=?")
                args.append(p[key])
        for key in ("palette", "pillars", "series"):
            if p.get(key) is not None and db.j(p[key]) != row[key]:
                sets.append(key + "=?")
                args.append(db.j(p[key]))
        # The claim-ledger rule can be switched on from the shelf, never off:
        # a history property does not stop being one.
        if p.get("requires_claim_ledger") and not row["requires_claim_ledger"]:
            sets.append("requires_claim_ledger=1")
        if sets:
            con.execute("UPDATE properties SET %s WHERE id=?" % ", ".join(sets),
                        args + [pid])
            report["properties"].append({"id": pid, "change": "updated"})
    for a in p.get("audiences") or []:
        if not a.get("role") or not a.get("description"):
            continue
        con.execute(
            "INSERT INTO audiences (property_id, role, description, "
            "situations, objections, source) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(property_id, role) DO UPDATE SET "
            "description=excluded.description, situations=excluded.situations, "
            "objections=excluded.objections, source=excluded.source",
            (pid, a["role"], a["description"], db.j(a.get("situations") or []),
             db.j(a.get("objections") or []),
             a.get("source") or "the operator's shelf"))
    if p.get("site_copy") is not None:
        copy = [str(t).strip() for t in p["site_copy"] if str(t).strip()]
        have = [r["text"] for r in con.execute(
            "SELECT text FROM passages WHERE property_id=? AND source_file=? "
            "ORDER BY ordinal", (pid, SHELF_SOURCE))]
        if copy != have:
            con.execute("DELETE FROM passages WHERE property_id=? AND "
                        "source_file=?", (pid, SHELF_SOURCE))
            for i, text in enumerate(copy):
                con.execute(
                    "INSERT INTO passages (property_id, tier, source_file, "
                    "ordinal, text) VALUES (?,?,?,?,?)",
                    (pid, "site_copy", SHELF_SOURCE, i, text))


def _links(b: dict) -> list:
    out = []
    for link in b.get("links") or []:
        if isinstance(link, str):
            link = {"url": link}
        url = str(link.get("url") or "").strip()
        if not url.startswith("https://"):
            continue
        kind = link.get("kind") or ("amazon" if "amazon." in url else "direct")
        if kind in LINK_KINDS:
            out.append({"kind": kind, "url": url})
    return out


def _apply_book(con, b: dict, report: dict) -> None:
    """One book from the shelf. The shelf wins for what it says; what it
    leaves out of a book the catalog already holds stays as it was."""
    bid = str(b.get("id") or "")
    row = con.execute("SELECT * FROM titles WHERE id=?", (bid,)).fetchone()

    def said(key: str):
        if b.get(key) is not None:
            return b[key]
        return row[key] if row is not None else ""

    pid = str(b.get("property") or (row["property_id"] if row else ""))
    if not _ID.match(bid) or not said("title"):
        report["problems"].append("a book needs an id and a title: %r" % bid)
        return
    if not con.execute("SELECT 1 FROM properties WHERE id=?", (pid,)).fetchone():
        report["problems"].append("%s: its property %r is not in the catalog; "
                                  "add the property to the shelf" % (bid, pid))
        return
    status = b.get("status") or (row["status"] if row else "unknown")
    same = row is not None and status == row["status"]
    # Evidence belongs to the status it was given for: a changed status
    # starts with none.
    evidence = str(b.get("status_evidence")
                   or (row["status_evidence"] if same else "") or "").strip()
    links = _links(b)
    on_sale = status == sources.ON_SALE
    can_buy = any(k["kind"] in BUY_KINDS for k in links) or con.execute(
        "SELECT 1 FROM destinations WHERE title_id=? AND kind IN (%s)"
        % ",".join("?" * len(BUY_KINDS)), (bid,) + tuple(BUY_KINDS)).fetchone()
    if on_sale and not (evidence and can_buy):
        report["problems"].append(
            "%s is marked published without evidence and a place to buy it; "
            "left as it was" % bid)
        return
    if same and not b.get("status_evidence"):
        verified = int(row["verified"])
    else:
        verified = int(bool(evidence))
    detail = db.j(b["detail"]) if b.get("detail") is not None else (
        row["detail"] if row is not None else db.j({}))
    new = (pid, said("title"), said("subtitle"), said("author"),
           said("genre"), status, evidence, said("core_promise"),
           verified, detail)
    if row is None or tuple(row[k] for k in (
            "property_id", "title", "subtitle", "author", "genre", "status",
            "status_evidence", "core_promise", "verified", "detail")) != new:
        con.execute(
            "INSERT INTO titles (id, property_id, title, subtitle, author, "
            "genre, status, status_evidence, core_promise, verified, detail) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "property_id=excluded.property_id, title=excluded.title, "
            "subtitle=excluded.subtitle, author=excluded.author, "
            "genre=excluded.genre, status=excluded.status, "
            "status_evidence=excluded.status_evidence, "
            "core_promise=excluded.core_promise, verified=excluded.verified, "
            "detail=excluded.detail", (bid,) + new)
        report["books"].append({"id": bid, "status": status,
                                "change": "added" if row is None else "updated"})
        # A book that moves to a property of its own takes its links along.
        con.execute("UPDATE OR IGNORE destinations SET property_id=? WHERE "
                    "title_id=?", (pid, bid))
    for link in links:
        con.execute(
            "INSERT OR IGNORE INTO destinations (property_id, title_id, kind, "
            "url, evidence) VALUES (?,?,?,?,?)",
            (pid, bid, link["kind"], link["url"], "the operator's shelf"))
    _copy_manuscripts(pid, bid, b, report)


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _copy_manuscripts(pid: str, bid: str, b: dict, report: dict) -> None:
    """Bring the book's files into the engine home. The engine works from its
    own copy, so a renamed or unsynced original cannot break a render."""
    named = b.get("manuscript") or []
    if isinstance(named, str):
        named = [named]
    if not named:
        return
    dest = config.path("manuscripts") / pid / bid
    dest.mkdir(parents=True, exist_ok=True)
    kept = set()
    for src in (Path(n).expanduser() for n in named):
        if src.suffix.lower() not in sources.MANUSCRIPT_TYPES:
            report["problems"].append("%s: %s is not a kind of file the engine "
                                      "reads (%s)" % (bid, src.name, ", ".join(
                                          sources.MANUSCRIPT_TYPES)))
            continue
        target = dest / src.name
        kept.add(target.name)
        try:
            if not src.is_file():
                raise OSError("not found")
            if not target.exists() or _sha(src) != _sha(target):
                part = target.with_name(target.name + ".part")
                shutil.copyfile(src, part)
                part.replace(target)
        except OSError as exc:
            # An original that has moved, or that the cloud drive has not
            # brought down, is reported. The copy already here stays in use.
            report["problems"].append("%s: could not read %s (%s)%s" % (
                bid, src, exc, "; the copy already loaded stays in use"
                if target.exists() else ""))
    if not kept:
        return
    for old in sources.manuscript_files(dest):
        if old.name not in kept:
            aside = config.path("manuscripts") / REPLACED / pid / bid
            aside.mkdir(parents=True, exist_ok=True)
            old.replace(aside / old.name)


def _read_manuscripts(con, report: dict) -> set:
    """Read each manuscript file that is new or has changed. A file that is
    unchanged keeps its passages, so a script already written still points
    at the text it was written from."""
    root = config.path("manuscripts")
    changed, seen = set(), set()
    for prop in con.execute("SELECT id FROM properties ORDER BY id").fetchall():
        pid = prop["id"]
        folder = root / pid
        if not folder.is_dir():
            continue
        for f in sources.manuscript_files(folder):
            rel = str(f.relative_to(root))
            seen.add(rel)
            key = META_PREFIX + rel
            held = sources.held_title(con, pid, rel)
            if held:
                if sources.drop_file(con, pid, rel):
                    changed.add(pid)
                db.set_meta(con, key, "")
                report["held"].append({"book": held, "file": f.name})
                continue
            try:
                digest = _sha(f)
                if db.get_meta(con, key) == digest:
                    continue
                n = sources.ingest_file(con, pid, f, rel)
            except Exception as exc:
                db.log_error(con, "library_sync", "%s: %s" % (rel, exc))
                report["problems"].append("%s: %s" % (f.name, exc))
                continue
            db.set_meta(con, key, digest)
            changed.add(pid)
            report["read"].append({"property": pid, "file": f.name,
                                   "passages": n})
    # A file that has left the folder takes its passages with it.
    for row in con.execute("SELECT DISTINCT property_id, source_file FROM "
                           "passages WHERE tier='manuscript'").fetchall():
        if row["source_file"] not in seen:
            sources.drop_file(con, row["property_id"], row["source_file"])
            db.set_meta(con, META_PREFIX + row["source_file"], "")
            changed.add(row["property_id"])
    return changed


def needs_profile(con, property_id: str) -> bool:
    """A property with text but no reader situations has nothing to be
    marketed from: the strategist takes its topics from those situations."""
    p = con.execute("SELECT requires_claim_ledger FROM properties WHERE id=?",
                    (property_id,)).fetchone()
    if p is None or p["requires_claim_ledger"]:
        return False
    for a in con.execute("SELECT situations FROM audiences WHERE "
                         "property_id=?", (property_id,)):
        if db.unj(a["situations"], []):
            return False
    return bool(sources.best_tier(con, property_id))


def sync(con) -> dict:
    """Apply the shelf, read what changed, queue what follows."""
    report = {"shelf": "", "properties": [], "books": [], "read": [],
              "held": [], "problems": [], "queued": []}
    try:
        shelf = read_shelf()
        report["shelf"] = str(shelf_path()) if shelf_path().exists() else "none"
    except ValueError as exc:
        # A shelf that cannot be read changes nothing. The manuscripts
        # already in the engine home are still kept up to date.
        shelf = {"properties": [], "books": []}
        report["shelf"] = "unreadable"
        report["problems"].append(str(exc))
        db.log_error(con, "library_sync", str(exc))
    was_ready = set(catalog.publishable(con))
    for p in shelf["properties"]:
        if isinstance(p, dict):
            _apply_property(con, p, report)
    for b in shelf["books"]:
        if isinstance(b, dict):
            _apply_book(con, b, report)
    changed = _read_manuscripts(con, report)
    for pid in sorted(changed):
        if sources.best_tier(con, pid) and jobs.enqueue(
                con, "build_voice", {"property": pid},
                roles.owner("build_voice"), "voice:%s:%s" % (pid, db.now())):
            report["queued"].append("build_voice:" + pid)
    for prop in con.execute("SELECT id FROM properties ORDER BY id").fetchall():
        pid = prop["id"]
        if needs_profile(con, pid) and jobs.enqueue(
                con, "profile_book", {"property": pid},
                roles.owner("profile_book"),
                "profile:%s:%s" % (pid, db.now()[:10])):
            report["queued"].append("profile_book:" + pid)
    if set(catalog.publishable(con)) - was_ready and find_topics(con):
        report["queued"].append("trend_scan")
    report["catalog_master"] = catalog.write_master(con)
    return report


def find_topics(con) -> bool:
    """A book that has just become ready gets its subjects now, so the next
    day's plan can include it, instead of at the next scheduled scan."""
    return bool(jobs.enqueue(con, "trend_scan", {}, roles.owner("trend_scan"),
                             "trend_scan:library:%s" % db.now()))


# --- adding a book ----------------------------------------------------------

def add(con, title: str, link: str, manuscript: str = "", property_id: str = "",
        subtitle: str = "", author: str = "", genre: str = "",
        promise: str = "", probe=None) -> dict:
    """Put a book on the shelf from its store link, then sync.

    The store must answer for the link before the book is called on sale:
    that answer, with its date, is the evidence the catalog records.
    """
    link = link.strip()
    if not link.startswith("https://"):
        return {"status": "refused", "why": "the store link must start with "
                "https://"}
    code = (probe or commerce.probe)(link)
    if code in commerce.BROKEN:
        return {"status": "refused", "why": "the store did not answer for "
                "that link (%s). A book is put on sale in the catalog only "
                "when its listing can be reached" % (code or "no reply")}
    shelf = read_shelf()
    bid = slug(title)
    pid = property_id or bid
    if not con.execute("SELECT 1 FROM properties WHERE id=?", (pid,)).fetchone() \
            and not any(p.get("id") == pid for p in shelf["properties"]):
        shelf["properties"].append({"id": pid, "name": title})
    book = next((b for b in shelf["books"] if b.get("id") == bid), None)
    if book is None:
        book = {"id": bid}
        shelf["books"].append(book)
    links = _links(book)
    if link not in [k["url"] for k in links]:
        links.append({"kind": "amazon" if "amazon." in link else "direct",
                      "url": link})
    book.update({
        "property": pid, "title": title, "subtitle": subtitle or book.get(
            "subtitle", ""), "author": author or book.get("author", ""),
        "genre": genre or book.get("genre", ""),
        "core_promise": promise or book.get("core_promise", ""),
        "status": sources.ON_SALE, "links": links,
        "status_evidence": "store listing answered HTTP %s on %s: %s" % (
            code, db.now()[:10], link)})
    if manuscript:
        book["manuscript"] = [str(Path(manuscript).expanduser())]
    write_shelf(shelf)
    return {"status": "added", "book": bid, "property": pid,
            "shelf": str(shelf_path()), "sync": sync(con)}


# --- a new book's marketing profile -----------------------------------------

def profile_book(con, property_id: str) -> dict:
    """Draft who a new book is for, from the book itself.

    Only for a property that has none: a profile the operator wrote, in the
    seed or on the shelf, is never replaced. The draft is marked as the
    engine's own and says how to correct it.
    """
    if not needs_profile(con, property_id):
        return {"property": property_id, "drafted": False,
                "why": "it already has reader situations, or no text"}
    prop = con.execute("SELECT * FROM properties WHERE id=?",
                       (property_id,)).fetchone()
    tier = sources.best_tier(con, property_id)
    rows = [r["text"] for r in con.execute(
        "SELECT text FROM passages WHERE property_id=? AND tier=? ORDER BY "
        "source_file, ordinal", (property_id, tier))]
    step = max(1, len(rows) // config.LIBRARY_PROFILE_SAMPLES)
    sample = "\n---\n".join(rows[::step][:config.LIBRARY_PROFILE_SAMPLES])
    titles = "; ".join(
        t["title"] + (": " + t["subtitle"] if t["subtitle"] else "")
        for t in con.execute("SELECT title, subtitle FROM titles WHERE "
                             "property_id=? AND status=? AND verified=1",
                             (property_id, sources.ON_SALE)))
    lo, hi = config.LIBRARY_PROFILE_SITUATIONS
    out, stub = llm.complete_json(
        roles.system("strategist"),
        "BOOK: %s\nPASSAGES FROM THE BOOK (the only facts you may use):\n%s\n\n"
        "Say who this book is for, from the passages alone. Return JSON with "
        "keys: reader (one sentence naming the primary reader), situations "
        "(%d to %d moments in that reader's life when this book would help, "
        "each under %d words, none naming a person, statistic or event that "
        "is not in the passages), objections (up to 3 reasons that reader "
        "might hesitate), pillars (3 to 5 recurring subjects of the book, "
        "each under 8 words), voice_direction (two sentences on how short "
        "videos about this book should sound)."
        % (titles or prop["name"], sample[:config.LIBRARY_PROFILE_CHARS],
           lo, hi, config.LIBRARY_SITUATION_MAX_WORDS),
        task="profile", temperature=0.4)
    if stub:
        # Sample output is never saved as a book's marketing.
        return {"property": property_id, "drafted": False,
                "why": "no model is configured"}
    limit = config.LIBRARY_SITUATION_MAX_WORDS
    situations = [" ".join(str(s).split()) for s in out.get("situations") or []
                  if isinstance(s, str) and 0 < len(s.split()) <= limit][:hi]
    reader = " ".join(str(out.get("reader") or "").split())
    if len(situations) < lo or not reader:
        raise llm.Retry("the strategist returned %d usable situations for %s; "
                        "at least %d are needed" % (len(situations),
                                                    property_id, lo))
    source = ("drafted by the engine from the %s on %s; correct it in %s"
              % (tier.replace("_", " "), db.now()[:10], config.LIBRARY_SHELF))
    con.execute(
        "INSERT INTO audiences (property_id, role, description, situations, "
        "objections, source) VALUES (?,?,?,?,?,?) ON CONFLICT(property_id, "
        "role) DO UPDATE SET description=excluded.description, "
        "situations=excluded.situations, objections=excluded.objections, "
        "source=excluded.source",
        (property_id, "primary", reader, db.j(situations),
         db.j([str(o) for o in (out.get("objections") or [])][:3]), source))
    pillars = [" ".join(str(x).split()) for x in out.get("pillars") or []
               if isinstance(x, str) and x.strip()][:5]
    if pillars and not db.unj(prop["pillars"], []):
        con.execute("UPDATE properties SET pillars=? WHERE id=?",
                    (db.j(pillars), property_id))
    direction = " ".join(str(out.get("voice_direction") or "").split())
    if direction and not prop["voice_direction"]:
        con.execute("UPDATE properties SET voice_direction=? WHERE id=?",
                    (direction, property_id))
    if property_id in catalog.publishable(con):
        find_topics(con)
    return {"property": property_id, "drafted": True,
            "situations": len(situations), "source": source}


# --- what the operator sees -------------------------------------------------

def status(con) -> list:
    """One row per book: is it on sale, is its text loaded, is it marketed."""
    ready = {r["property"]: r for r in catalog.readiness(con)}
    root = config.path("manuscripts")
    out = []
    for t in con.execute(
            "SELECT t.*, p.name AS property_name FROM titles t JOIN properties "
            "p ON p.id=t.property_id ORDER BY p.name, t.rowid").fetchall():
        own = "%s/%s/" % (t["property_id"], t["id"])
        loaded = con.execute(
            "SELECT COUNT(*) n FROM passages WHERE property_id=? AND "
            "tier='manuscript' AND source_file LIKE ?",
            (t["property_id"], own + "%")).fetchone()["n"]
        folder = root / t["property_id"] / t["id"]
        files = sources.manuscript_files(folder) if folder.is_dir() else []
        on_sale = t["status"] == sources.ON_SALE and bool(t["verified"])
        r = ready[t["property_id"]]
        if not on_sale:
            marketing = "not marketed: not on sale (%s)" % t["status"]
        elif r["ready"]:
            marketing = "marketed"
        else:
            marketing = "not marketed: " + "; ".join(r["missing"])
        out.append({
            "book": t["id"], "title": t["title"], "property": t["property_id"],
            "on_sale": on_sale, "status": t["status"],
            "manuscript_files": len(files), "passages_loaded": loaded,
            "text": "loaded" if loaded else (
                "held until the book is on sale" if files and not on_sale
                else "not loaded"),
            "marketing": marketing})
    return out


def render_status(rows: list) -> str:
    lines = ["BOOKS"]
    for r in rows:
        lines.append("  %s" % r["title"])
        lines.append("    on sale: %s    text: %s%s" % (
            "yes" if r["on_sale"] else "no (%s)" % r["status"], r["text"],
            " (%d passages)" % r["passages_loaded"]
            if r["passages_loaded"] else ""))
        lines.append("    " + r["marketing"])
    return "\n".join(lines)
