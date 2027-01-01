"""Source material: manuscripts, the voice profile built from them, and the
claim ledger.

"The manuscripts are the ultimate authority on what each book says." The
engine therefore reads the book before it writes about it. Manuscripts live
in the engine home (`manuscripts/<property>/`), never in the repository.

Two tiers of source:
  manuscript   the book itself (.txt, .md, .docx, .epub, .html, .pdf)
  site_copy    the public sales-page copy recorded in the catalog seed

A script built on site_copy may describe the book but may not quote it.

A manuscript kept in `manuscripts/<property>/<title id>/` belongs to that one
book, and is read only while the book is on sale: the text of a book that
cannot be bought yet is held back from the writers (SPEC R26).
"""

from __future__ import annotations

import csv
import html.parser
import posixpath
import re
import shutil
import statistics
import subprocess
import zipfile
from collections import Counter
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree

from . import config, db, llm, roles
from .jobs import Blocked

PASSAGE_WORDS = 180
_WORD = re.compile(r"[A-Za-z][A-Za-z'\u2019-]*")
_SENT = re.compile(r"(?<=[.!?])[\"'\u201d\u2019)]*\s+(?=[A-Z\"'\u201c\u2018(])")
_STOP = set("""a about above after again against all am an and any are as at be
because been before being below between both but by can could did do does
doing down during each few for from further had has have having he her here
hers him his how i if in into is it its just me more most my no nor not now of
off on once only or other our out over own same she should so some such than
that the their them then there these they this those through to too under
until up very was we were what when where which while who whom why will with
would you your one two also may might must shall us said like""".split())


MANUSCRIPT_TYPES = (".txt", ".md", ".docx", ".epub", ".html", ".htm", ".pdf")
ON_SALE = "published"

_BLOCKS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote",
           "section", "article", "tr", "br", "hr", "figcaption", "dt", "dd",
           "pre", "title"}
_SKIPPED = {"script", "style", "head", "nav", "svg", "math"}


class _Prose(html.parser.HTMLParser):
    """The readable text of a page, one paragraph per block element."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.buf, self.skip = [], [], 0

    def _flush(self):
        text = " ".join("".join(self.buf).split())
        if text:
            self.parts.append(text)
        self.buf = []

    def handle_starttag(self, tag, attrs):
        if tag in _SKIPPED:
            self.skip += 1
        elif tag in _BLOCKS:
            self._flush()

    def handle_endtag(self, tag):
        if tag in _SKIPPED:
            self.skip = max(0, self.skip - 1)
        elif tag in _BLOCKS:
            self._flush()

    def handle_data(self, data):
        if not self.skip:
            self.buf.append(data)


def html_text(markup: str) -> str:
    parser = _Prose()
    parser.feed(markup)
    parser.close()
    parser._flush()
    return "\n\n".join(parser.parts)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def epub_text(p: Path) -> str:
    """An EPUB's chapters in reading order. The table of contents page is
    left out: it repeats every heading and says nothing."""
    with zipfile.ZipFile(p) as z:
        box = ElementTree.fromstring(z.read("META-INF/container.xml"))
        opf = next(e.get("full-path") for e in box.iter()
                   if _local(e.tag) == "rootfile")
        pkg = ElementTree.fromstring(z.read(opf))
        base = posixpath.dirname(opf)
        items = {}
        for e in pkg.iter():
            if _local(e.tag) == "item":
                items[e.get("id")] = (e.get("href", ""),
                                      e.get("properties") or "")
        chapters = []
        for e in pkg.iter():
            if _local(e.tag) != "itemref" or e.get("idref") not in items:
                continue
            href, props = items[e.get("idref")]
            if "nav" in props.split():
                continue
            name = posixpath.normpath(posixpath.join(base, unquote(href)))
            try:
                raw = z.read(name)
            except KeyError:
                continue
            text = html_text(raw.decode("utf-8", errors="replace"))
            if text:
                chapters.append(text)
    return "\n\n".join(chapters)


def pdf_text(p: Path) -> str:
    """A PDF through `pdftotext`, when this machine has it. The engine does
    not carry a PDF reader of its own."""
    tool = shutil.which("pdftotext")
    if not tool:
        raise RuntimeError(
            "cannot read a PDF here: the pdftotext tool is not installed. "
            "Give the EPUB or Word file of the book instead")
    done = subprocess.run([tool, "-enc", "UTF-8", "-nopgbrk", str(p), "-"],
                          capture_output=True, timeout=config.PDF_TIMEOUT_SEC)
    if done.returncode:
        raise RuntimeError("pdftotext could not read %s: %s" % (
            p.name, done.stderr.decode("utf-8", "replace").strip()[:200]))
    text = done.stdout.decode("utf-8", errors="replace")
    # Lines inside a paragraph are joined; a blank line still ends one.
    paras = [" ".join(block.split()) for block in re.split(r"\n\s*\n", text)]
    return "\n\n".join(x for x in paras if x)


def read_text(p: Path) -> str:
    """Plain text from a manuscript file. Standard library only, except a PDF,
    which needs the machine's own `pdftotext`."""
    kind = p.suffix.lower()
    if kind == ".epub":
        return epub_text(p)
    if kind in (".html", ".htm"):
        return html_text(p.read_text(encoding="utf-8", errors="replace"))
    if kind == ".pdf":
        return pdf_text(p)
    if kind == ".docx":
        with zipfile.ZipFile(p) as z:
            root = ElementTree.fromstring(z.read("word/document.xml"))
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        paras = []
        for para in root.iter(ns + "p"):
            text = "".join(t.text or "" for t in para.iter(ns + "t"))
            if text.strip():
                paras.append(text)
        return "\n\n".join(paras)
    return p.read_text(encoding="utf-8", errors="replace")


def split_passages(text: str, size: int = PASSAGE_WORDS) -> list:
    """Paragraph-respecting chunks of roughly `size` words."""
    out, buf, n = [], [], 0
    for para in re.split(r"\n\s*\n", text):
        para = " ".join(para.split())
        if not para:
            continue
        words = len(para.split())
        if buf and n + words > size:
            out.append("\n".join(buf))
            buf, n = [], 0
        buf.append(para)
        n += words
    if buf:
        out.append("\n".join(buf))
    return out


def manuscript_files(folder: Path) -> list:
    return sorted(p for p in folder.rglob("*") if p.is_file()
                  and p.suffix.lower() in MANUSCRIPT_TYPES
                  and not p.name.startswith("."))


def held_title(con, property_id: str, rel: str) -> str:
    """The title a manuscript file is held for, or "".

    `rel` is the file's path under manuscripts/. A file in a folder named
    after one of the property's titles belongs to that book, and a book that
    is not on sale gives the writers nothing to quote or describe."""
    parts = Path(rel).parts
    if len(parts) < 3:
        return ""
    row = con.execute("SELECT id, status, verified FROM titles WHERE id=? AND "
                      "property_id=?", (parts[1], property_id)).fetchone()
    if row and not (row["status"] == ON_SALE and row["verified"]):
        return row["id"]
    return ""


def drop_file(con, property_id: str, rel: str) -> int:
    return con.execute("DELETE FROM passages WHERE property_id=? AND "
                       "source_file=?", (property_id, rel)).rowcount


def ingest_file(con, property_id: str, path: Path, rel: str) -> int:
    """Replace one file's passages with its current text."""
    text = read_text(path)
    chunks = split_passages(text)
    if not chunks:
        raise RuntimeError("no readable text in %s" % path.name)
    with db.tx(con):
        drop_file(con, property_id, rel)
        for i, chunk in enumerate(chunks):
            con.execute(
                "INSERT INTO passages (property_id, tier, source_file, "
                "ordinal, text) VALUES (?,?,?,?,?)",
                (property_id, "manuscript", rel, i, chunk))
    return len(chunks)


def ingest_manuscripts(con, property_id: str = None) -> dict:
    """Load every manuscript file under manuscripts/<property>/ into passages."""
    root = config.path("manuscripts")
    report = {}
    props = [r["id"] for r in con.execute("SELECT id FROM properties")]
    for pid in props:
        if property_id and pid != property_id:
            continue
        folder = root / pid
        folder.mkdir(parents=True, exist_ok=True)
        files = manuscript_files(folder)
        added, held = 0, []
        for f in files:
            rel = str(f.relative_to(root))
            waiting = held_title(con, pid, rel)
            if waiting:
                drop_file(con, pid, rel)
                held.append(waiting)
                continue
            try:
                added += ingest_file(con, pid, f, rel)
            except Exception as exc:
                db.log_error(con, "ingest_manuscripts", "%s: %s" % (f.name, exc))
        report[pid] = {"files": len(files), "passages": added}
        if held:
            report[pid]["held_until_on_sale"] = sorted(set(held))
    return report


def best_tier(con, property_id: str) -> str:
    row = con.execute(
        "SELECT tier FROM passages WHERE property_id=? ORDER BY "
        "CASE tier WHEN 'manuscript' THEN 0 ELSE 1 END LIMIT 1",
        (property_id,)).fetchone()
    return row["tier"] if row else ""


def find_passages(con, property_id: str, topic: str, limit: int = 4) -> list:
    """Passages that share the most distinctive words with the topic.

    Keyword overlap, not embeddings: transparent, fast, and good enough to
    put the right pages in front of the writer. Falls back to an even spread
    through the book when nothing overlaps.
    """
    tier = best_tier(con, property_id)
    if not tier:
        return []
    rows = con.execute(
        "SELECT id, text, source_file FROM passages WHERE property_id=? AND "
        "tier=? ORDER BY source_file, ordinal", (property_id, tier)).fetchall()
    want = {w.lower() for w in _WORD.findall(topic)} - _STOP
    scored = []
    for r in rows:
        have = Counter(w.lower() for w in _WORD.findall(r["text"]))
        score = sum(have[w] for w in want)
        if score:
            scored.append((score, r["id"], r))
    if scored:
        scored.sort(key=lambda s: (-s[0], s[1]))
        picked = [s[2] for s in scored[:limit]]
    else:
        step = max(1, len(rows) // limit)
        picked = rows[::step][:limit]
    return [{"id": r["id"], "text": r["text"], "file": r["source_file"],
             "tier": tier} for r in picked]


# --- voice ------------------------------------------------------------------

def stylometrics(texts: list, others: list = ()) -> dict:
    """Measured facts about how a book is written."""
    text = "\n".join(texts)
    words = [w.lower() for w in _WORD.findall(text)]
    sents = [s for s in _SENT.split(" ".join(text.split())) if s.strip()]
    lens = [len(_WORD.findall(s)) for s in sents] or [0]
    n = max(1, len(words))
    counts = Counter(w for w in words if w not in _STOP and len(w) > 2)
    other_counts = Counter(
        w.lower() for t in others for w in _WORD.findall(t))
    other_n = max(1, sum(other_counts.values()))
    distinct = []
    for w, c in counts.most_common(400):
        if c < 3:
            break
        ratio = (c / n) / ((other_counts.get(w, 0) + 1) / other_n)
        distinct.append((ratio, c, w))
    distinct.sort(reverse=True)
    pron = Counter(w for w in words if w in (
        "i", "we", "you", "he", "she", "they", "my", "our", "your"))
    return {
        "words": len(words),
        "sentences": len(sents),
        "sentence_words_median": statistics.median(lens),
        "sentence_words_mean": round(statistics.fmean(lens), 1),
        "short_sentence_share": round(sum(1 for x in lens if x <= 8) / len(lens), 3),
        "long_sentence_share": round(sum(1 for x in lens if x >= 30) / len(lens), 3),
        "question_share": round(text.count("?") / max(1, len(sents)), 3),
        "exclamation_share": round(text.count("!") / max(1, len(sents)), 3),
        "dialogue_marks_per_1000": round(
            1000 * (text.count('"') + text.count("\u201c")) / n, 1),
        "first_person_share": round((pron["i"] + pron["we"] + pron["my"]
                                     + pron["our"]) / n, 4),
        "second_person_share": round((pron["you"] + pron["your"]) / n, 4),
        "vocabulary_richness": round(len(set(words)) / n, 3),
        "top_words": [w for w, _ in counts.most_common(25)],
        "distinctive_words": [w for _, _, w in distinct[:25]],
    }


def build_voice(con, property_id: str) -> dict:
    """Voice DNA for one property: measured statistics plus a description
    written by the Literary Voice Specialist from sample passages."""
    tier = best_tier(con, property_id)
    if not tier:
        raise Blocked("no source text for %s: put the manuscript in "
                      "manuscripts/%s/ and run `sources ingest`"
                      % (property_id, property_id))
    mine = [r["text"] for r in con.execute(
        "SELECT text FROM passages WHERE property_id=? AND tier=? "
        "ORDER BY source_file, ordinal", (property_id, tier))]
    others = [r["text"] for r in con.execute(
        "SELECT text FROM passages WHERE property_id<>? LIMIT 400",
        (property_id,))]
    stats = stylometrics(mine, others)
    prop = con.execute("SELECT * FROM properties WHERE id=?",
                       (property_id,)).fetchone()
    step = max(1, len(mine) // 5)
    sample = "\n---\n".join(mine[::step][:5])[:6000]
    profile, stub = llm.complete_json(
        roles.system("voice_specialist"),
        "BOOK PROPERTY: %s\nDIRECTION FROM THE PUBLISHER: %s\n"
        "MEASURED: %s\nPASSAGES:\n%s\n\nReturn JSON with keys personality, "
        "rhythm, humor, emotional_intensity, point_of_view, "
        "intellectual_register, recurring_themes (list), "
        "characteristic_phrases (list, only phrases present in the passages), "
        "avoid (list of phrasings that would sound wrong in this voice)."
        % (prop["name"], prop["voice_direction"], db.j(stats), sample),
        task="voice", temperature=0.3)
    profile["stub"] = bool(stub)
    con.execute(
        "INSERT INTO voice_profiles (property_id, built_at, source_tier, words, "
        "stats, profile) VALUES (?,?,?,?,?,?) ON CONFLICT(property_id) DO "
        "UPDATE SET built_at=excluded.built_at, source_tier=excluded.source_tier, "
        "words=excluded.words, stats=excluded.stats, profile=excluded.profile",
        (property_id, db.now(), tier, stats["words"], db.j(stats), db.j(profile)))
    out = config.path("voice_profiles") / (property_id + ".json")
    out.write_text(db.j({"property": property_id, "source_tier": tier,
                         "stats": stats, "profile": profile}), encoding="utf-8")
    return {"property": property_id, "tier": tier, "words": stats["words"]}


def voice_brief(con, property_id: str) -> str:
    """The short voice pack a writer receives. Small on purpose: the local
    model's context is limited, so it gets a summary, not the manuscript."""
    prop = con.execute("SELECT * FROM properties WHERE id=?",
                       (property_id,)).fetchone()
    row = con.execute("SELECT * FROM voice_profiles WHERE property_id=?",
                      (property_id,)).fetchone()
    lines = ["Publisher's direction: " + prop["voice_direction"]]
    if row:
        s, p = db.unj(row["stats"], {}), db.unj(row["profile"], {})
        lines.append("Median sentence: %s words; short sentences %s%%; "
                     "questions %s%% of sentences." % (
                         s.get("sentence_words_median"),
                         round(100 * s.get("short_sentence_share", 0)),
                         round(100 * s.get("question_share", 0))))
        lines.append("Distinctive words: " + ", ".join(
            s.get("distinctive_words", [])[:15]))
        for key in ("personality", "rhythm", "humor", "point_of_view"):
            if p.get(key):
                lines.append("%s: %s" % (key.replace("_", " ").title(), p[key]))
        if p.get("avoid"):
            lines.append("Would sound wrong: " + "; ".join(map(str, p["avoid"][:8])))
    return "\n".join(lines)


# --- claim ledger -----------------------------------------------------------

def import_claims(con, csv_path: Path) -> dict:
    """Load sourced claims. Columns: property, claim, source, source_url,
    status. A row with no source is refused: an unsourced claim is exactly
    what the ledger exists to keep out."""
    added = refused = 0
    with open(csv_path, newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            row = {(k or "").strip().lower(): (v or "").strip()
                   for k, v in row.items()}
            if not row.get("claim") or not row.get("source") \
                    or not row.get("property"):
                refused += 1
                continue
            status = row.get("status") or "verified"
            if status not in ("verified", "disputed", "unknown"):
                refused += 1
                continue
            try:
                cur = con.execute(
                    "INSERT OR IGNORE INTO claims (property_id, claim, source, "
                    "source_url, status, added_at) VALUES (?,?,?,?,?,?)",
                    (row["property"], row["claim"], row["source"],
                     row.get("source_url", ""), status, db.now()))
                added += cur.rowcount
            except Exception:
                refused += 1
    return {"added": added, "refused": refused}


QUOTE_ENDS = " .,;:!?\"'\u2026\u2014\u2013-"


def plain(text: str) -> str:
    """Text as it is compared: straight quotes, one case, single spaces."""
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    return " ".join(text.lower().split())


def manuscript_plain(con, property_id: str) -> str:
    return plain(" ".join(r["text"] for r in con.execute(
        "SELECT text FROM passages WHERE property_id=? AND tier='manuscript'",
        (property_id,))))


def misquotes(quotes, book: str) -> list:
    """The quotes that are not the book's words, in order, with none skipped.
    The mark a quote ends on is the writer's: a line may stop where the
    book's sentence runs on."""
    bad = []
    for qt in quotes or []:
        text = plain(str(qt.get("text", "") if isinstance(qt, dict) else qt))
        text = text.strip(QUOTE_ENDS)
        if not text or text not in book:
            bad.append(text or "(empty)")
    return bad


def find_claims(con, property_id: str, topic: str, limit: int = 8) -> list:
    rows = con.execute(
        "SELECT id, claim, source FROM claims WHERE property_id=? AND "
        "status='verified'", (property_id,)).fetchall()
    want = {w.lower() for w in _WORD.findall(topic)} - _STOP
    scored = []
    for r in rows:
        have = {w.lower() for w in _WORD.findall(r["claim"])}
        scored.append((len(want & have), r))
    scored.sort(key=lambda s: -s[0])
    return [{"id": r["id"], "claim": r["claim"], "source": r["source"]}
            for score, r in scored[:limit] if score > 0]
