"""The library: the shelf, the manuscripts, and the rules that hold whatever
the shelf says."""

import json
import zipfile
from pathlib import Path

import pytest

from publishing_engine import (catalog, config, db, jobs, library, llm,
                               orchestrator, sources)
from publishing_engine.__main__ import main

PKG = Path(__file__).resolve().parents[1]

CHAPTER = ("<html><head><title>x</title><style>p{color:red}</style></head>"
           "<body><h1>%s</h1><p>%s</p><p>%s</p><script>var a=1;</script>"
           "</body></html>")


def make_epub(path: Path, chapters: list) -> Path:
    """A small EPUB: a contents page, then the chapters, listed in the
    package out of file order so reading order has to come from the spine."""
    items, refs = [], []
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml",
                   '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:'
                   'container"><rootfiles><rootfile full-path="OEBPS/book.opf"'
                   '/></rootfiles></container>')
        z.writestr("OEBPS/nav.xhtml", "<html><body><nav><ol><li>Contents "
                   "page entry</li></ol></nav></body></html>")
        items.append('<item id="nav" href="nav.xhtml" properties="nav"/>')
        refs.append('<itemref idref="nav"/>')
        for i, (head, one, two) in enumerate(chapters):
            name = "text/ch%d.xhtml" % (len(chapters) - i)
            z.writestr("OEBPS/" + name, CHAPTER % (head, one, two))
            items.append('<item id="c%d" href="%s"/>' % (i, name))
            refs.append('<itemref idref="c%d"/>' % i)
        z.writestr("OEBPS/book.opf",
                   '<package xmlns="http://www.idpf.org/2007/opf"><manifest>'
                   + "".join(items) + "</manifest><spine>" + "".join(refs)
                   + "</spine></package>")
    return path


BOOK = [("Chapter One", "The lantern was lit before anyone woke.",
         "Mara carried it down the stairs &amp; out to the yard."),
        ("Chapter Two", "By noon the well had gone quiet.",
         "Nobody asked where the lantern went.")]

PROPERTY = {
    "id": "lantern_book", "name": "The Lantern Book",
    "voice_direction": "Plain and unhurried.",
    "pillars": ["Small rituals"], "series": ["Lantern notes"],
    "audiences": [{"role": "primary", "description": "Readers who rise early",
                   "situations": ["A morning that starts before light",
                                  "A house that has gone quiet"],
                   "objections": ["Is it fiction?"]}],
    "site_copy": ["A short book about a lantern and a well."],
}


def book(tmp_path, **over) -> dict:
    src = make_epub(tmp_path / "The Lantern Book.epub", BOOK)
    b = {"id": "lantern_book", "property": "lantern_book",
         "title": "The Lantern Book", "author": "A. Writer",
         "status": "published",
         "status_evidence": "store page checked 2027-01-01",
         "links": [{"kind": "amazon", "url": "https://store.example/lantern"}],
         "manuscript": [str(src)]}
    b.update(over)
    return b


def shelve(properties, books):
    library.write_shelf({"properties": properties, "books": books})


def ready(con, pid):
    return {r["property"]: r for r in catalog.readiness(con)}[pid]


# --- reading files ----------------------------------------------------------

def test_an_epub_is_read_in_reading_order_without_its_contents_page(tmp_path):
    text = sources.read_text(make_epub(tmp_path / "b.epub", BOOK))
    assert text.index("Chapter One") < text.index("Chapter Two")
    assert "Mara carried it down the stairs & out to the yard." in text
    assert "Contents page entry" not in text
    assert "var a" not in text and "color:red" not in text


def test_a_web_page_is_read_as_paragraphs(tmp_path):
    f = tmp_path / "book.html"
    f.write_text(CHAPTER % BOOK[0], encoding="utf-8")
    assert sources.read_text(f).split("\n\n") == [
        "Chapter One", "The lantern was lit before anyone woke.",
        "Mara carried it down the stairs & out to the yard."]


def test_a_pdf_without_the_tool_says_what_to_give_instead(tmp_path, monkeypatch):
    monkeypatch.setattr(sources.shutil, "which", lambda name: None)
    f = tmp_path / "book.pdf"
    f.write_bytes(b"%PDF-1.4")
    with pytest.raises(RuntimeError, match="EPUB or Word file"):
        sources.read_text(f)


# --- the shelf --------------------------------------------------------------

def test_a_book_on_the_shelf_is_loaded_and_marketed(con, tmp_path):
    shelve([PROPERTY], [book(tmp_path)])
    out = library.sync(con)
    assert out["problems"] == []
    assert out["books"] == [{"id": "lantern_book", "status": "published",
                             "change": "added"}]
    assert out["read"][0]["passages"] >= 1
    r = ready(con, "lantern_book")
    assert r["ready"] and r["source_tiers"] == ["manuscript", "site_copy"]
    assert "lantern_book" in catalog.publishable(con)
    # The engine works from its own copy of the file.
    copy = (config.path("manuscripts") / "lantern_book" / "lantern_book"
            / "The Lantern Book.epub")
    assert copy.is_file()
    assert "build_voice:lantern_book" in out["queued"]
    found = sources.find_passages(con, "lantern_book", "the lantern")
    assert found and found[0]["tier"] == "manuscript"


def test_a_book_that_becomes_ready_gets_its_topics_at_once(con, tmp_path):
    """Without this a new book waits for the next scheduled scan before the
    day's plan can include it."""
    shelve([PROPERTY], [book(tmp_path)])
    out = library.sync(con)
    assert "trend_scan" in out["queued"]
    job = jobs.lease(con)
    while job and job["kind"] != "trend_scan":
        jobs.finish(con, job["id"])
        job = jobs.lease(con)
    assert orchestrator.run_job(con, job)["state"] == "done"
    topics = [r["topic"] for r in con.execute(
        "SELECT topic FROM opportunities WHERE property_id='lantern_book'")]
    assert "A morning that starts before light" in topics
    # Nothing became ready the second time, so nothing is scanned again.
    assert "trend_scan" not in library.sync(con)["queued"]


def test_a_book_is_never_put_on_sale_without_evidence_and_a_link(con, tmp_path):
    shelve([PROPERTY], [book(tmp_path, status_evidence="")])
    out = library.sync(con)
    assert "without evidence" in out["problems"][0]
    assert con.execute("SELECT 1 FROM titles WHERE id='lantern_book'"
                       ).fetchone() is None
    shelve([PROPERTY], [book(tmp_path, links=[
        {"kind": "lead", "url": "https://store.example/newsletter"}])])
    assert "without evidence" in library.sync(con)["problems"][0]
    assert not ready(con, "lantern_book")["ready"]


def test_the_text_of_a_book_not_on_sale_is_kept_but_not_read(con, tmp_path):
    waiting = book(tmp_path, status="in_preparation", status_evidence="")
    shelve([PROPERTY], [waiting])
    out = library.sync(con)
    assert out["held"] == [{"book": "lantern_book",
                            "file": "The Lantern Book.epub"}]
    assert con.execute("SELECT COUNT(*) n FROM passages WHERE tier="
                       "'manuscript'").fetchone()["n"] == 0
    row = library.status(con)
    mine = [r for r in row if r["book"] == "lantern_book"][0]
    assert mine["text"] == "held until the book is on sale"
    assert mine["marketing"].startswith("not marketed: not on sale")
    # The day it goes on sale, the same sync reads it.
    shelve([PROPERTY], [book(tmp_path)])
    out = library.sync(con)
    assert out["held"] == [] and out["read"][0]["passages"] >= 1
    # And if it is withdrawn, its text leaves the writers' reach again.
    shelve([PROPERTY], [waiting])
    library.sync(con)
    assert con.execute("SELECT COUNT(*) n FROM passages WHERE tier="
                       "'manuscript'").fetchone()["n"] == 0


def test_an_unchanged_manuscript_keeps_its_passages(con, tmp_path):
    shelve([PROPERTY], [book(tmp_path)])
    library.sync(con)
    before = [r["id"] for r in con.execute(
        "SELECT id FROM passages WHERE tier='manuscript' ORDER BY id")]
    out = library.sync(con)
    assert out["read"] == [] and out["books"] == [] and out["queued"] == []
    assert before == [r["id"] for r in con.execute(
        "SELECT id FROM passages WHERE tier='manuscript' ORDER BY id")]


def test_a_new_edition_replaces_the_old_text(con, tmp_path):
    shelve([PROPERTY], [book(tmp_path)])
    library.sync(con)
    second = make_epub(tmp_path / "Second Edition.epub", [
        ("Chapter One", "The lantern was never lit at all.", "A new ending.")])
    shelve([PROPERTY], [book(tmp_path, manuscript=[str(second)])])
    out = library.sync(con)
    assert [r["file"] for r in out["read"]] == ["Second Edition.epub"]
    text = " ".join(r["text"] for r in con.execute(
        "SELECT text FROM passages WHERE tier='manuscript'"))
    assert "never lit at all" in text and "before anyone woke" not in text
    aside = (config.path("manuscripts") / "_replaced" / "lantern_book"
             / "lantern_book" / "The Lantern Book.epub")
    assert aside.is_file()


def test_a_missing_original_is_reported_and_the_loaded_copy_stays(con, tmp_path):
    shelve([PROPERTY], [book(tmp_path)])
    library.sync(con)
    (tmp_path / "The Lantern Book.epub").unlink()
    out = library.sync(con)
    assert "the copy already loaded stays in use" in out["problems"][0]
    assert ready(con, "lantern_book")["ready"]
    assert con.execute("SELECT COUNT(*) n FROM passages WHERE tier="
                       "'manuscript'").fetchone()["n"] >= 1


def test_an_unreadable_shelf_changes_nothing(con, tmp_path):
    shelve([PROPERTY], [book(tmp_path)])
    library.sync(con)
    library.shelf_path().write_text("{not json", encoding="utf-8")
    out = library.sync(con)
    assert out["shelf"] == "unreadable" and "not valid JSON" in out["problems"][0]
    assert ready(con, "lantern_book")["ready"]


def test_the_shelf_corrects_a_seeded_title(con, tmp_path):
    """A title the seed could not confirm is confirmed on the shelf, under a
    property of its own."""
    assert not ready(con, "backlist_unverified")["ready"]
    prop = dict(PROPERTY, id="architecture_of_ideas", name="Architecture")
    shelve([prop], [book(tmp_path, id="architecture_of_ideas",
                         property="architecture_of_ideas")])
    assert library.sync(con)["problems"] == []
    row = con.execute("SELECT * FROM titles WHERE id='architecture_of_ideas'"
                      ).fetchone()
    assert (row["property_id"], row["status"], row["verified"]) == (
        "architecture_of_ideas", "published", 1)
    assert ready(con, "architecture_of_ideas")["ready"]


def test_a_shelf_entry_keeps_what_it_does_not_mention(con, tmp_path):
    """Naming only a seeded book's manuscript loads the text and leaves its
    status, evidence, subtitle and store links exactly as they were."""
    before = dict(con.execute("SELECT * FROM titles WHERE id='fm_book1'"
                              ).fetchone())
    src = make_epub(tmp_path / "story.epub", BOOK)
    shelve([], [{"id": "fm_book1", "manuscript": [str(src)]}])
    out = library.sync(con)
    assert out["problems"] == [] and out["books"] == []
    assert out["read"][0]["file"] == "story.epub"
    assert dict(con.execute("SELECT * FROM titles WHERE id='fm_book1'"
                            ).fetchone()) == before
    assert "manuscript" in ready(con, "feelings_messengers")["source_tiers"]


def test_a_changed_status_does_not_inherit_the_old_evidence(con):
    shelve([], [{"id": "whb_vol2", "status": "published"}])
    out = library.sync(con)
    assert "without evidence" in out["problems"][0]
    row = con.execute("SELECT status, verified FROM titles WHERE "
                      "id='whb_vol2'").fetchone()
    assert (row["status"], row["verified"]) == ("in_preparation", 0)


def test_loading_the_book_does_not_replace_the_claim_ledger(con, tmp_path):
    src = make_epub(tmp_path / "history.epub", BOOK)
    shelve([{"id": "black_genius_files", "requires_claim_ledger": False}],
           [{"id": "whb_vol1", "property": "black_genius_files",
             "title": "What History Buried", "status": "published",
             "status_evidence": "store page checked 2027-01-01",
             "links": ["https://store.example/whb"],
             "manuscript": [str(src)]}])
    out = library.sync(con)
    assert out["problems"] == [] and out["read"]
    r = ready(con, "black_genius_files")
    assert not r["ready"] and "claim ledger empty" in r["missing"][0]
    assert con.execute("SELECT requires_claim_ledger FROM properties WHERE "
                       "id='black_genius_files'").fetchone()[0] == 1
    assert "profile_book:black_genius_files" not in out["queued"]


def test_the_example_shelf_is_a_working_shelf(con, tmp_path):
    data = json.loads((PKG / "templates" / "shelf.json").read_text("utf-8"))
    for b in data["books"]:
        b["manuscript"] = [str(make_epub(tmp_path / "example.epub", BOOK))]
    shelve(data["properties"], data["books"])
    out = library.sync(con)
    assert out["problems"] == [] and ready(con, "example_book")["ready"]


# --- adding a book ----------------------------------------------------------

def test_a_book_is_not_added_when_the_store_does_not_answer(con, tmp_path):
    src = make_epub(tmp_path / "b.epub", BOOK)
    for code in (404, 0):
        out = library.add(con, "The Lantern Book",
                          "https://store.example/lantern", str(src),
                          probe=lambda url, code=code: code)
        assert out["status"] == "refused"
    assert not library.shelf_path().exists()
    assert con.execute("SELECT 1 FROM titles WHERE id='the_lantern_book'"
                       ).fetchone() is None


def test_adding_a_book_records_the_store_answer_as_evidence(con, tmp_path):
    src = make_epub(tmp_path / "b.epub", BOOK)
    out = library.add(con, "The Lantern Book", "https://store.example/lantern",
                      str(src), author="A. Writer", probe=lambda url: 200)
    assert out["status"] == "added" and out["book"] == "the_lantern_book"
    row = con.execute("SELECT * FROM titles WHERE id='the_lantern_book'"
                      ).fetchone()
    assert row["verified"] == 1 and row["status"] == "published"
    assert "HTTP 200" in row["status_evidence"]
    assert db.now()[:10] in row["status_evidence"]
    assert out["sync"]["read"][0]["passages"] >= 1
    # It has text and no reader profile yet, so one is asked for.
    assert "profile_book:the_lantern_book" in out["sync"]["queued"]
    r = ready(con, "the_lantern_book")
    assert not r["ready"] and "no reader situations" in r["missing"][-1]
    # Adding it again changes the entry, and keeps the shelf as it was.
    library.add(con, "The Lantern Book", "https://store.example/lantern",
                str(src), probe=lambda url: 200)
    shelf = library.read_shelf()
    assert len(shelf["books"]) == 1 and len(shelf["books"][0]["links"]) == 1
    assert library.shelf_path().with_name("shelf.json.previous").is_file()


# --- a drafted profile ------------------------------------------------------

PROFILE = {
    "reader": "People who keep early hours",
    "situations": ["A morning that starts before light",
                   "A house gone quiet after a loss",
                   "A chore nobody else will do",
                   "A walk to the well alone",
                   "This one is far too long to be a topic because it simply "
                   "keeps going on and on past any sensible length"],
    "objections": ["Is it fiction?"], "pillars": ["Small rituals", "Quiet"],
    "voice_direction": "Plain. Unhurried.",
}


def _bare(con, tmp_path):
    src = make_epub(tmp_path / "b.epub", BOOK)
    library.add(con, "The Lantern Book", "https://store.example/lantern",
                str(src), probe=lambda url: 200)


def test_sample_output_is_never_saved_as_a_books_marketing(con, tmp_path):
    _bare(con, tmp_path)
    out = library.profile_book(con, "the_lantern_book")
    assert out == {"property": "the_lantern_book", "drafted": False,
                   "why": "no model is configured"}
    assert con.execute("SELECT COUNT(*) n FROM audiences WHERE property_id="
                       "'the_lantern_book'").fetchone()["n"] == 0
    assert "the_lantern_book" not in catalog.publishable(con)


def test_a_new_book_gets_a_profile_drafted_from_its_own_text(
        con, tmp_path, monkeypatch):
    _bare(con, tmp_path)
    seen = {}

    def fake(system, user, cfg=None, task="", **kw):
        seen["user"] = user
        return dict(PROFILE), False
    monkeypatch.setattr(llm, "complete_json", fake)
    out = library.profile_book(con, "the_lantern_book")
    assert out["drafted"] and out["situations"] == 4  # the long one is cut
    assert "The lantern was lit" in seen["user"]
    a = con.execute("SELECT * FROM audiences WHERE property_id="
                    "'the_lantern_book'").fetchone()
    assert a["source"].startswith("drafted by the engine from the manuscript")
    assert "the_lantern_book" in catalog.publishable(con)
    assert con.execute("SELECT COUNT(*) n FROM jobs WHERE kind='trend_scan' "
                       "AND state='queued'").fetchone()["n"] == 1
    # Once it has a profile, it is not drafted again.
    assert not library.profile_book(con, "the_lantern_book")["drafted"]


def test_a_thin_draft_is_sent_back(con, tmp_path, monkeypatch):
    _bare(con, tmp_path)
    monkeypatch.setattr(llm, "complete_json", lambda *a, **k: (
        dict(PROFILE, situations=PROFILE["situations"][:2]), False))
    with pytest.raises(llm.Retry):
        library.profile_book(con, "the_lantern_book")


def test_a_profile_the_operator_wrote_is_never_replaced(con, tmp_path,
                                                        monkeypatch):
    shelve([PROPERTY], [book(tmp_path)])
    library.sync(con)
    monkeypatch.setattr(llm, "complete_json",
                        lambda *a, **k: (dict(PROFILE), False))
    assert not library.profile_book(con, "lantern_book")["drafted"]
    a = con.execute("SELECT description FROM audiences WHERE property_id="
                    "'lantern_book'").fetchone()
    assert a["description"] == "Readers who rise early"


# --- in the tick and on the command line ------------------------------------

def test_the_tick_keeps_the_library_in_step(con, tmp_path):
    shelve([PROPERTY], [book(tmp_path)])
    assert "library_sync" in orchestrator.schedule_due(con)
    job = jobs.lease(con)
    while job and job["kind"] != "library_sync":
        jobs.finish(con, job["id"])
        job = jobs.lease(con)
    result = orchestrator.run_job(con, job)
    assert result["state"] == "done", result
    assert ready(con, "lantern_book")["ready"]


def test_the_commands_say_what_happened(home, tmp_path, capsys):
    assert main(["init"]) == 0
    shelve([PROPERTY], [book(tmp_path, status="in_preparation",
                             status_evidence="")])
    assert main(["library", "sync"]) == 0
    out = capsys.readouterr().out
    assert "Held until the book is on sale: The Lantern Book.epub" in out
    assert main(["library", "sync"]) == 0
    assert main(["library", "show"]) == 0
    out = capsys.readouterr().out
    assert "The Lantern Book" in out
    assert "text: held until the book is on sale" in out
    assert main(["library", "add", "--title", "No Link"]) == 2
