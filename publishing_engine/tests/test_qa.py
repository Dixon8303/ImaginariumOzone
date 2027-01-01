"""The approval gate. Each test changes one thing in a script that passes."""

import copy

import pytest

from publishing_engine import config, creative, db, llm, qa, sources

from .conftest import brief, good_script, make_content


def _failed(con, cid):
    c = con.execute("SELECT * FROM content WHERE id=?", (cid,)).fetchone()
    return [k["name"] for k in qa.mechanical(con, c) if not k["ok"]]


def _fm(con, **changes):
    s = good_script(brief())
    for path, value in changes.items():
        if path.startswith("beat1_"):
            s["beats"][1][path[6:]] = value
        else:
            s[path] = value
    return make_content(con, script=s)


def test_a_sound_script_passes_every_check(con):
    assert _failed(con, _fm(con)) == []


@pytest.mark.parametrize("change, check", [
    ({"hook": "Welcome back to the channel."}, "opening is not a banned line"),
    ({"first_frame": {"text": "One two three four five six", "visual": "x"}},
     "opening-screen text"),
    ({"first_frame": {"text": "On the record", "visual": ""}},
     "opening visual specified"),
    ({"cta": "Buy my book right now"}, "call to action from the stage list"),
    ({"beat1_narration": "Let us delve into the tapestry."},
     "reads as human copy"),
    ({"beat1_narration": "The paperback is $12 today."}, "no price stated"),
    ({"caption": "A bestseller about feelings."}, "no invented proof"),
    ({"hashtags": ["a", "b", "c", "d", "e", "f"]}, "hashtags"),
    ({"caption": ""}, "caption length"),
    ({"quotes": [{"text": "A line from the book."}]}, "quotes are word for word"),
    ({"source_passage_ids": [999999]}, "grounded in source text"),
    ({"caption": "Feelings arrive \U0001F600"}, "no emojis"),
    ({"audio": ""}, "required elements"),
    ({"beat1_narration": "Studies show 70% of children feel this."},
     "no unsourced statistic"),
    ({"beat1_narration": "It helped 5000 families last year."},
     "no unsourced statistic"),
])
def test_one_defect_fails_its_check(con, change, check):
    assert check in _failed(con, _fm(con, **change))


@pytest.mark.parametrize("length", list(config.LENGTH_BUCKETS))
def test_a_sound_script_passes_at_every_length(con, claims, length):
    claim = con.execute("SELECT id, claim FROM claims WHERE claim LIKE "
                        "'Elijah%'").fetchone()
    plain = make_content(con, script=good_script(brief(length)), length=length)
    assert _failed(con, plain) == []
    s = good_script(brief(length, claim=(claim["id"], claim["claim"])))
    s["offered_claim_ids"] = [claim["id"]]
    history = make_content(con, "black_genius_files", s, length=length,
                           topic="Elijah McCoy and the lubricator")
    assert _failed(con, history) == []


def test_beats_out_of_order_fail(con):
    s = good_script(brief())
    s["beats"][1], s["beats"][3] = s["beats"][3], s["beats"][1]
    assert "story structure" in _failed(con, make_content(con, script=s))


def test_length_outside_the_bucket_fails(con):
    s = good_script(brief("45-60"))
    assert "length in bucket" in _failed(con, make_content(con, script=s))


def test_more_words_than_the_seconds_allow_fails(con):
    s = good_script(brief())
    s["beats"][1]["narration"] = "word " * 200
    assert "narration fits the time" in _failed(con, make_content(con, script=s))


def test_too_few_words_for_the_length_fails_before_any_render(con):
    s = good_script(brief())
    for b in s["beats"][1:4]:
        b["narration"] = "Short."
    assert "narration fills the time" in _failed(con, make_content(con, script=s))


def test_a_quote_must_be_word_for_word_from_the_manuscript(con, home):
    d = config.path("manuscripts") / "feelings_messengers"
    d.mkdir(parents=True, exist_ok=True)
    (d / "book.txt").write_text(
        "Mira sat on the stair and counted her breaths. "
        "The feeling had come to tell her something.\n\n" * 3, encoding="utf-8")
    assert sources.ingest_manuscripts(con)["feelings_messengers"]["passages"] > 0
    ids = [r["id"] for r in con.execute(
        "SELECT id FROM passages WHERE tier='manuscript'")]
    s = good_script(brief())
    s["source_passage_ids"] = ids
    s["quotes"] = [{"text": "The feeling had come to tell her something."}]
    cid = make_content(con, script=s, tier="manuscript")
    assert _failed(con, cid) == []
    s["quotes"] = [{"text": "The feeling came to teach her a lesson."}]
    cid = make_content(con, script=s, tier="manuscript", topic="second")
    assert "quotes are word for word" in _failed(con, cid)
    # A quote may stop where the book's sentence runs on: the words are the
    # book's, in order, and only the closing mark is the writer's.
    s["quotes"] = [{"text": "Mira sat on the stair."},
                   {"text": "\u201cThe feeling had come to tell her\u2014\u201d"}]
    cid = make_content(con, script=s, tier="manuscript", topic="third")
    assert _failed(con, cid) == []
    # Words skipped in the middle are still a misquote.
    s["quotes"] = [{"text": "Mira sat and counted her breaths."}]
    cid = make_content(con, script=s, tier="manuscript", topic="fourth")
    assert "quotes are word for word" in _failed(con, cid)


# --- history ---------------------------------------------------------------

def _bgf(con, mutate=None, topic="Granville Woods and the induction telegraph"):
    claim = con.execute("SELECT id, claim FROM claims WHERE claim LIKE "
                        "'Granville%'").fetchone()
    s = good_script(brief(claim=(claim["id"], claim["claim"])))
    s["offered_claim_ids"] = [claim["id"]]
    if mutate:
        mutate(s)
    return make_content(con, "black_genius_files", s, topic=topic)


def test_a_history_script_resting_on_a_sourced_claim_passes(con, claims):
    assert _failed(con, _bgf(con)) == []


def _money(con, narration, amount="$5,000"):
    """A history script whose cited claim gives a dollar amount."""
    con.execute(
        "INSERT INTO claims (added_at, property_id, claim, source, "
        "source_url, status) VALUES (?, 'black_genius_files', ?, "
        "'Act of Congress', '', 'verified')",
        (db.now(), "Congress awarded Robert Smalls %s in 1900." % amount))
    claim = con.execute("SELECT id, claim FROM claims WHERE claim LIKE "
                        "'Congress awarded%'").fetchone()
    s = good_script(brief(claim=(claim["id"], claim["claim"])))
    s["offered_claim_ids"] = [claim["id"]]
    s["beats"][2]["narration"] = narration
    return make_content(con, "black_genius_files", s,
                        topic="Robert Smalls and the Planter " + narration[:20])


def test_a_dollar_amount_from_a_cited_claim_is_history_not_a_price(con, claims):
    assert _failed(con, _money(con, "Congress awarded him $5,000.")) == []


@pytest.mark.parametrize("line", [
    "Congress awarded him $9,000.", "The book is $12 today.",
    "It cost him $ a great deal."])
def test_any_other_dollar_amount_in_history_is_still_refused(con, claims, line):
    assert "no price stated" in _failed(con, _money(con, line))


def test_the_length_check_says_it_in_words_a_writer_can_count(con):
    s = good_script(brief())
    for b in s["beats"]:
        b["seconds"] = 20
    c = con.execute("SELECT * FROM content WHERE id=?",
                    (make_content(con, script=s),)).fetchone()
    note = [k["detail"] for k in qa.mechanical(con, c)
            if k["name"] == "length in bucket"][0]
    few, many = creative.word_range("20-35")
    assert "words of narration, %d to %d allowed" % (few, many) in note


def test_history_with_no_cited_claim_is_refused(con, claims):
    def strip(s):
        s["assertions"] = []
        s["beats"][1]["narration"] = "He changed how trains could talk."
    assert "rests on a sourced claim" in _failed(con, _bgf(con, strip))


def test_a_figure_not_in_a_cited_claim_is_refused(con, claims):
    def add(s):
        s["beats"][2]["narration"] = "He went on to hold 60 patents."
    assert "every figure is sourced" in _failed(con, _bgf(con, add))


def test_a_name_not_in_a_cited_claim_is_refused(con, claims):
    def add(s):
        s["beats"][2]["narration"] = "Later Thomas Edison tried to take it."
    assert "every name is sourced" in _failed(con, _bgf(con, add))


def test_a_claim_the_writer_was_not_offered_cannot_be_cited(con, claims):
    other = con.execute("SELECT id FROM claims WHERE claim LIKE 'Elijah%'"
                        ).fetchone()["id"]

    def swap(s):
        s["assertions"] = [{"text": "x", "claim_id": other}]
    assert "assertions cite sourced claims" in _failed(con, _bgf(con, swap))


def test_a_disputed_claim_cannot_carry_an_assertion(con, claims):
    disputed = con.execute("SELECT id FROM claims WHERE status='disputed'"
                           ).fetchone()["id"]

    def swap(s):
        s["assertions"] = [{"text": "x", "claim_id": disputed}]
        s["offered_claim_ids"] = [disputed]
    assert "assertions cite sourced claims" in _failed(con, _bgf(con, swap))


# --- the inspector ---------------------------------------------------------

def _inspector(monkeypatch, share=0.85, unsupported=(), stub=False):
    def fake(system, user, cfg=None, task="", **kw):
        out = {k: int(top * share) for k, _l, top in config.RUBRIC}
        out["unsupported"] = list(unsupported)
        return out, stub
    monkeypatch.setattr(llm, "complete_json", fake)


def _state(con, cid):
    return con.execute("SELECT * FROM content WHERE id=?", (cid,)).fetchone()


def test_approval_needs_clean_checks_and_the_threshold(con, monkeypatch):
    _inspector(monkeypatch, 0.85)
    cid = _fm(con)
    out = qa.inspect(con, cid)
    assert out["approved"] and out["score"] >= config.PUBLISH_THRESHOLD
    assert _state(con, cid)["state"] == "approved"


def test_a_score_under_the_threshold_is_rejected(con, monkeypatch):
    _inspector(monkeypatch, 0.6)
    cid = _fm(con)
    assert not qa.inspect(con, cid)["approved"]
    assert "below" in _state(con, cid)["block_reason"]


def test_a_high_score_cannot_override_a_failed_check(con, monkeypatch):
    _inspector(monkeypatch, 1.0)
    cid = _fm(con, caption="An award-winning story.")
    out = qa.inspect(con, cid)
    assert out["score"] == 100 and not out["approved"]
    assert _state(con, cid)["state"] == "rejected"


def test_an_unsupported_statement_found_by_the_inspector_rejects(con, monkeypatch):
    _inspector(monkeypatch, 0.9, unsupported=["Most children cry daily."])
    assert not qa.inspect(con, _fm(con))["approved"]


def test_sample_grading_marks_the_piece_as_sample(con, monkeypatch):
    _inspector(monkeypatch, 0.9, stub=True)
    cid = _fm(con)
    qa.inspect(con, cid)
    assert _state(con, cid)["stub"] == 1


def test_rubric_adds_to_one_hundred():
    assert sum(top for _k, _l, top in config.RUBRIC) == 100


# --- what the inspector is shown, and how its findings are weighed --------

TAGLINE = "Big feelings deserve more than 'calm down.'"


def _spy(monkeypatch, unsupported=()):
    seen = {}

    def fake(system, user, cfg=None, task="", **kw):
        seen["user"] = user
        out = {k: int(top * 0.9) for k, _l, top in config.RUBRIC}
        out["unsupported"] = list(unsupported)
        return out, False
    monkeypatch.setattr(llm, "complete_json", fake)
    return seen


def test_the_inspector_reads_the_source_text_the_writer_had(con, monkeypatch):
    seen = _spy(monkeypatch)
    qa.inspect(con, _fm(con))
    assert "SOURCE TEXT" in seen["user"]
    row = con.execute("SELECT text FROM passages WHERE property_id="
                      "'feelings_messengers' LIMIT 1").fetchone()
    assert row["text"][:60] in seen["user"]
    assert "The Feelings Messengers" in seen["user"]


def test_a_line_that_restates_the_sales_copy_is_not_an_invention(
        con, monkeypatch):
    assert con.execute("SELECT 1 FROM passages WHERE text LIKE ?",
                       ("%" + TAGLINE + "%",)).fetchone()
    cid = _fm(con, beat1_narration=TAGLINE + " Some days a feeling arrives "
              "early, and it helps to name it out loud together.")
    ids = [r["id"] for r in con.execute(
        "SELECT id FROM passages WHERE text LIKE ?", ("%" + TAGLINE + "%",))]
    s = db.unj(_state(con, cid)["script"])
    s["source_passage_ids"] = ids
    creative.set_state(con, cid, "scripted", script=db.j(s))
    _spy(monkeypatch, [{"quote": TAGLINE, "why": "A prescriptive claim."}])
    out = qa.inspect(con, cid)
    assert out["approved"], out
    checks = {k["name"]: k for k in db.unj(_state(con, cid)["checks"])}
    assert TAGLINE in checks["inspector findings set aside"]["detail"]


@pytest.mark.parametrize("finding", [
    {"quote": "It was written by a child psychologist.", "why": "No source."},
    {"quote": "Few were told.", "why": "Not in the source text."},
    "The script claims the author is a licensed therapist.",
    {"quote": "", "why": "It implies the book cures tantrums."},
])
def test_other_findings_still_reject(con, monkeypatch, finding):
    _spy(monkeypatch, [finding])
    cid = _fm(con)
    assert not qa.inspect(con, cid)["approved"]
    assert "unsupported" in _state(con, cid)["block_reason"]


def test_history_gets_no_such_allowance(con, claims, monkeypatch):
    claim = con.execute("SELECT id, claim FROM claims WHERE status='verified' "
                        "AND claim LIKE '%Woods%'").fetchone()
    script = good_script(brief(claim=(claim["id"], claim["claim"])))
    script["offered_claim_ids"] = [claim["id"]]
    cid = make_content(con, "black_genius_files", script, topic="Woods")
    _spy(monkeypatch)
    assert qa.inspect(con, cid)["approved"]
    creative.set_state(con, cid, "scripted")
    _spy(monkeypatch, [{"quote": claim["claim"], "why": "Check this."}])
    assert not qa.inspect(con, cid)["approved"]


def test_weighing_is_exact_about_new_words():
    source = "Big feelings deserve more than 'calm down.' A picture book."
    script = "Big feelings deserve more than calm down. Doctors agree."
    stand, aside = qa.weigh_findings(
        [{"quote": "Big feelings deserve more than calm down."},
         {"quote": "Doctors agree."}], script, source, strict=False)
    assert aside == ["Big feelings deserve more than calm down."]
    assert stand == ["Doctors agree."]
    stand, aside = qa.weigh_findings(
        [{"quote": "Big feelings deserve more than calm down."}],
        script, source, strict=True)
    assert stand and not aside
