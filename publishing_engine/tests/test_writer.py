"""What the scriptwriter is told, and what is done with its answer."""

import re

import pytest

from publishing_engine import config, creative, db, llm, sources

from .conftest import good_script, make_content


def _writer(monkeypatch, seconds_each=6, narration=None):
    seen = []

    def fake(system, user, cfg=None, task="", **kw):
        seen.append(user)
        if task == "hooks":
            return {"hooks": [
                {"type": t, "hook": "A line.", "first_frame_text": "A line",
                 "first_frame_visual": "a desk"}
                for t in ("curiosity", "story", "emotional")], "chosen": 0}, False
        script = good_script(user)
        for beat in script["beats"]:
            beat["seconds"] = seconds_each
            if narration:
                beat["narration"] = narration
        return script, False
    monkeypatch.setattr(llm, "complete_json", fake)
    return seen


def _ready(con, length):
    cid = make_content(con, length=length)
    creative.develop_hooks(con, cid)
    return cid


def test_the_writer_gets_a_word_count_for_every_beat(con, monkeypatch):
    seen = _writer(monkeypatch)
    creative.write_script(con, _ready(con, "10-15"))
    brief = seen[-1]
    few, many = creative.word_range("10-15")
    assert "between %d and %d words" % (few, many) in brief
    line = re.search(r"Words of narration per beat, about: (.+)\.", brief).group(1)
    counts = [int(n) for n in re.findall(r"\d+", line)]
    assert len(counts) == 5 and few <= sum(counts) <= many
    assert [r for r in creative.BEAT_ROLES if r in line] == list(creative.BEAT_ROLES)


def test_every_length_has_a_budget_inside_its_range():
    for bucket in config.LENGTH_BUCKETS:
        few, many = creative.word_range(bucket)
        assert few < sum(creative.beat_budget(bucket)) <= many, bucket


def test_a_beat_is_as_long_as_its_words_not_as_long_as_the_writer_says(
        con, monkeypatch):
    _writer(monkeypatch, seconds_each=6, narration="Five plain words right here.")
    cid = _ready(con, "10-15")
    creative.write_script(con, cid)
    beats = db.unj(con.execute("SELECT script FROM content WHERE id=?",
                               (cid,)).fetchone()["script"])["beats"]
    assert [b["seconds"] for b in beats] == [2.0] * 5
    assert [b["seconds_as_written"] for b in beats] == [6] * 5


def test_a_rewrite_is_told_why_the_last_draft_was_rejected(con, monkeypatch):
    seen = _writer(monkeypatch)
    cid = _ready(con, "20-35")
    creative.write_script(con, cid)
    assert "REJECTED" not in seen[-1]
    creative.set_state(con, cid, "rejected",
                       "failed checks: length in bucket (48 s against 20-35 s)")
    creative.write_script(con, cid)
    assert "YOUR LAST DRAFT WAS REJECTED" in seen[-1]
    assert "48 s against 20-35 s" in seen[-1]


# --- the writer counts its own draft (SPEC R27) ----------------------------

def _drafts(monkeypatch, first, later=None):
    """A writer whose first draft is `first(script)` and whose revisions are
    `later(script)`, or a sound script when `later` is not given."""
    seen = []

    def fake(system, user, cfg=None, task="", **kw):
        if task == "hooks":
            return {"hooks": [
                {"type": t, "hook": "A line.", "first_frame_text": "A line",
                 "first_frame_visual": "a desk"}
                for t in ("curiosity", "story", "emotional")], "chosen": 0}, False
        if user.startswith("These five lines"):
            return {}, False  # this writer cannot shorten: the full pass runs
        seen.append(user)
        script = good_script(user)
        change = first if len(seen) == 1 else later
        if change:
            change(script)
        return script, False
    monkeypatch.setattr(llm, "complete_json", fake)
    return seen


def _long(script):
    for beat in script["beats"][1:4]:
        beat["narration"] += " It was there the whole time." * 12


def _script(con, cid):
    return db.unj(con.execute("SELECT script FROM content WHERE id=?",
                              (cid,)).fetchone()["script"], {})


def test_a_draft_that_runs_long_is_sent_back_with_the_count(con, monkeypatch):
    seen = _drafts(monkeypatch, _long)
    cid = _ready(con, "20-35")
    creative.write_script(con, cid)
    few, many = creative.word_range("20-35")
    assert len(seen) == 2
    told = seen[1].split("COUNTED AGAINST THE RULES")[1]
    assert "The most allowed is %d" % many in told and "YOUR DRAFT" in seen[1]
    script = _script(con, cid)
    assert script["repairs"] == 1
    assert few <= creative.narration_words(script) <= many


def test_a_draft_that_stays_long_goes_to_the_gate_as_it_is(con, monkeypatch):
    """The writer's own count settles nothing: after the tries allowed, the
    draft is handed on and the gate refuses it."""
    seen = _drafts(monkeypatch, _long, _long)
    cid = _ready(con, "20-35")
    creative.write_script(con, cid)
    assert len(seen) == 1 + config.SCRIPT_REPAIRS
    script = _script(con, cid)
    assert script["repairs"] == config.SCRIPT_REPAIRS
    assert creative.narration_words(script) > creative.word_range("20-35")[1]


def test_a_sound_draft_is_not_sent_back(con, monkeypatch):
    seen = _drafts(monkeypatch, None)
    cid = _ready(con, "20-35")
    creative.write_script(con, cid)
    assert len(seen) == 1 and _script(con, cid)["repairs"] == 0


def test_the_brief_keeps_passage_and_claim_numbers_apart(con, monkeypatch):
    seen = _drafts(monkeypatch, None)
    creative.write_script(con, _ready(con, "20-35"))
    assert re.search(r"^passage \d+: ", seen[0], flags=re.M)
    assert not re.search(r"^\[\d+\] ", seen[0], flags=re.M)
    assert "No number in brackets" in seen[0]


def test_ids_copied_into_the_copy_are_taken_out():
    script = {
        "hook": "[34] He took the ship.",
        "caption": "He took the ship. [claim 34]",
        "beats": [{"role": "hook", "narration": "[34] He took the ship. [27] "
                   "Congress paid late.", "on_screen": "[34] The ship"},
                  {"role": "payoff", "narration": "In 1862 he sailed [12]."}],
        "assertions": [{"text": "He took the ship.", "claim_id": "34"},
                       {"text": "Congress paid late.", "claim_id": "[27]"},
                       {"text": "Both.", "claim_id": "27 and 34"},
                       {"text": "Kept.", "claim_id": 9}],
    }
    creative.tidy(script)
    assert script["hook"] == "He took the ship."
    assert script["caption"] == "He took the ship."
    assert script["beats"][0]["narration"] == ("He took the ship. Congress "
                                               "paid late.")
    assert script["beats"][0]["on_screen"] == "The ship"
    # A year is not an id: only a number in brackets is taken out.
    assert script["beats"][1]["narration"] == "In 1862 he sailed."
    assert [a["claim_id"] for a in script["assertions"]] == [
        34, 27, "27 and 34", 9]


def test_the_count_names_each_thing_that_is_wrong():
    script = good_script("Length 20 to 35 seconds; x\nOne call to action, "
                         "taken from: Follow for the next part; other.\n")
    assert creative.shortfalls(script, "20-35") == []
    script["first_frame"]["text"] = "One two three four five six"
    script["beats"][3]["narnarration"] = script["beats"][3].pop("narration")
    wrong = " ".join(creative.shortfalls(script, "20-35"))
    assert "opening-screen text has 6 words" in wrong
    assert "no narration: payoff" in wrong


def test_the_writer_checks_its_own_quotes_against_the_book():
    book = sources.plain("Mira sat on the stair and counted her breaths. "
                         "The feeling had come to tell her something.")
    script = good_script("Length 20 to 35 seconds; x\nOne call to action, "
                         "taken from: Follow for the next part; other.\n")
    script["quotes"] = [{"text": "Mira sat on the stair."},
                        {"text": "The feeling came to teach her."}]
    wrong = creative.shortfalls(script, "20-35", book)
    assert len(wrong) == 1 and "the feeling came to teach her" in wrong[0]
    # With sales copy only, any quote at all is one too many.
    assert "must be empty" in creative.shortfalls(script, "20-35", "")[0]
    # A caller that is not checking quotes says nothing about them.
    assert creative.shortfalls(script, "20-35") == []


def test_a_long_draft_is_told_its_count_beat_by_beat():
    script = good_script("Length 10 to 15 seconds; x\nOne call to action, "
                         "taken from: Follow for the next part; other.\n")
    _long(script)
    told = creative.shortfalls(script, "10-15")[0]
    assert all("%s " % role in told for role in creative.BEAT_ROLES)
    assert "aim for" in told


def test_a_history_opening_is_written_from_the_sourced_claims(
        con, claims, monkeypatch):
    seen = []

    def fake(system, user, cfg=None, task="", **kw):
        seen.append(user)
        return {"hooks": [
            {"type": t, "hook": "A line.", "first_frame_text": "A line",
             "first_frame_visual": "a desk"}
            for t in ("curiosity", "story", "emotional")], "chosen": 0}, False
    monkeypatch.setattr(llm, "complete_json", fake)
    creative.develop_hooks(con, make_content(
        con, "black_genius_files", topic="Granville Woods and the induction "
        "telegraph"))
    assert "SOURCED CLAIMS (an opening line may state only what these say" \
        in seen[0]
    assert "Granville Woods was granted a patent" in seen[0]
    # A book that is not history gets no such section.
    creative.develop_hooks(con, make_content(con))
    assert "SOURCED CLAIMS" not in seen[1]


def test_a_draft_that_is_only_too_long_has_its_lines_shortened(con, monkeypatch):
    asked = []

    def fake(system, user, cfg=None, task="", **kw):
        if task == "hooks":
            return {"hooks": [
                {"type": t, "hook": "A line.", "first_frame_text": "A line",
                 "first_frame_visual": "a desk"}
                for t in ("curiosity", "story", "emotional")], "chosen": 0}, False
        asked.append(user)
        if user.startswith("These five lines"):
            caps = [int(n) for n in re.findall(r"at most (\d+) words\)", user)]
            assert sum(caps) <= creative.word_range("10-15")[1]
            return {"hook": "It was on the record.",
                    "development": "Some days a feeling arrives early.",
                    "escalation": "Few were told it had come.",
                    "payoff": "The paper is still there.",
                    "conversion": "Follow for the next part."}, False
        script = good_script(user)
        _long(script)
        return script, False
    monkeypatch.setattr(llm, "complete_json", fake)
    cid = _ready(con, "10-15")
    creative.write_script(con, cid)
    script = _script(con, cid)
    few, many = creative.word_range("10-15")
    assert len(asked) == 2 and script["repairs"] == 1
    assert few <= creative.narration_words(script) <= many
    # Nothing but the spoken lines was touched.
    assert [b["on_screen"] for b in script["beats"]][0] == "On the record"


@pytest.mark.parametrize("answer", [
    {"hook": "One.", "development": "Two.", "escalation": "", "payoff": "Four.",
     "conversion": "Five."},
    {role: "word " * 40 for role in creative.BEAT_ROLES},
    "not a script",
])
def test_shorter_lines_that_do_not_fit_are_not_taken(monkeypatch, answer):
    script = good_script("Length 10 to 15 seconds; x\nOne call to action, "
                         "taken from: Follow for the next part; other.\n")
    _long(script)
    before = [b["narration"] for b in script["beats"]]
    monkeypatch.setattr(llm, "complete_json", lambda *a, **k: (answer, False))
    assert creative.shorten(script, "10-15") is False
    assert [b["narration"] for b in script["beats"]] == before
