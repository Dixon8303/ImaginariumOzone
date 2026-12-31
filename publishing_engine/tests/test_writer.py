"""What the scriptwriter is told, and what is done with its answer."""

import re

from publishing_engine import config, creative, db, llm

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
