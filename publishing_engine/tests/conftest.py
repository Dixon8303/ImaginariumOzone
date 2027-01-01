"""Shared fixtures. Every test runs in its own engine home under tmp_path,
with no network, no real model and no real publishing integration."""

from __future__ import annotations

import os
import re
import shutil
import stat
import sys

import pytest

from publishing_engine import catalog, commerce, config, creative, db, llm

CLAIMS_CSV = (
    "property,claim,source,source_url,status\n"
    'black_genius_files,"Granville Woods was granted a patent for an induction '
    'telegraph system in 1887.","United States Patent 373,915",,verified\n'
    'black_genius_files,"Elijah McCoy patented an automatic lubricator for '
    'steam engines in 1872.","United States Patent 129,843",,verified\n'
    'black_genius_files,"A claim that is argued over.","Some book",,disputed\n'
    'black_genius_files,"A claim with no source.",,,verified\n'
)


@pytest.fixture
def home(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith(("EAT_", "METRICOOL_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("EAT_ENGINE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("EAT_LLM_PROVIDER", "stub")
    monkeypatch.setenv("EAT_ENGINE_MIN_FREE_GB", "0")
    # No test may reach the network through the daily link check.
    monkeypatch.setattr(commerce, "link_check",
                        lambda con: {"ok": 0, "broken": 0, "skipped": True})
    return tmp_path / "home"


@pytest.fixture
def con(home):
    c = db.open_db()
    catalog.load_seed(c)
    yield c
    c.close()


@pytest.fixture
def claims(con, tmp_path):
    from publishing_engine import sources
    f = tmp_path / "claims.csv"
    f.write_text(CLAIMS_CSV, encoding="utf-8")
    return sources.import_claims(con, f)


PLAIN = ("The paper sat in a drawer for years.", "Nobody came to ask for it.",
         "It was there the whole time.", "The clerk signed it and went home.",
         "Then the room went quiet.", "A child could have found it.",
         "It took one afternoon to read.", "The answer was short and plain.")


def _secs(text: str) -> int:
    return max(2, -(-len(text.split()) * 10 // 24))  # words at 2.4 a second


def good_script(user: str) -> dict:
    """A script a competent writer would return for the given brief: beats in
    order, each timed to its words, the whole inside the length asked for."""
    lo, hi = (int(x) for x in re.search(
        r"Length (\d+) to (\d+) seconds", user).groups())
    cta = re.search(r"taken from: ([^;.]+)", user).group(1).strip()
    claim = re.search(r"^claim (\d+): (.+?) \(source: ", user, flags=re.M)
    fact = claim.group(2) if claim else "Some days a feeling arrives early."
    lines = ["It was on the record.", fact, "Few were told.",
             "The paper is still there.", cta + "."]
    i = 0
    while sum(_secs(x) for x in lines) < (lo + hi) // 2:
        lines[2 + i % 2] += " " + PLAIN[i % len(PLAIN)]
        i += 1
    names = ("hook", "development", "escalation", "payoff", "conversion")
    screens = ("On the record", "What it says", "Who heard", "Still there", cta)
    script = {
        "concept": "One true thing, told plainly.",
        "viewer": "A reader who has met this before.",
        "hook": "It was on the record the whole time.",
        "first_frame": {"text": "On the record", "visual": "an open ledger"},
        "beats": [{"role": names[k], "seconds": _secs(lines[k]),
                   "narration": lines[k], "on_screen": screens[k],
                   "visual": "a desk"} for k in range(5)],
        "audio": "narration, no music", "cta": cta,
        "caption": "It was on the record the whole time, in plain sight.",
        "hashtags": ["history"], "quotes": [], "assertions": [],
    }
    if claim:
        script["assertions"] = [{"text": fact, "claim_id": int(claim.group(1))}]
    return script


@pytest.fixture
def model(monkeypatch):
    """A working model: plausible, non-sample answers for every role."""
    calls = []

    def fake(system, user, cfg=None, task="", temperature=0.7, max_tokens=1800):
        calls.append(task)
        if task == "relevance":
            return {f: 4 for f in config.RELEVANCE_FACTORS}, False
        if task == "hooks":
            return {"hooks": [
                {"type": "curiosity", "hook": "It was on the record the whole "
                 "time.", "first_frame_text": "On the record",
                 "first_frame_visual": "an open ledger"},
                {"type": "story", "hook": "A clerk filed it and went home.",
                 "first_frame_text": "A clerk filed it",
                 "first_frame_visual": "a paper tray"},
                {"type": "emotional", "hook": "Nobody said his name aloud.",
                 "first_frame_text": "Nobody said it",
                 "first_frame_visual": "an empty chair"}], "chosen": 0}, False
        if task == "script":
            return good_script(user), False
        if task == "inspect":
            out = {key: int(top * 0.85) for key, _label, top in config.RUBRIC}
            out.update(unsupported=[], notes="Clear and grounded.")
            return out, False
        if task == "voice":
            return {"personality": "plain", "rhythm": "short",
                    "recurring_themes": [], "characteristic_phrases": [],
                    "avoid": []}, False
        if task == "comment":
            return {"kind": "question"}, False
        raise AssertionError("unexpected task " + task)

    monkeypatch.setattr(llm, "complete_json", fake)
    return calls


@pytest.fixture
def voice(tmp_path, monkeypatch):
    """A stand-in voice tool: a tone as long as the words would take."""
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is not installed")
    script = tmp_path / "fake_voice.py"
    script.write_text(
        "import subprocess, sys\n"
        "words = len(open(sys.argv[1], encoding='utf-8').read().split())\n"
        "subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',\n"
        "    'sine=frequency=220:duration=%.2f' % max(1.0, words / 2.6),\n"
        "    '-ar', '44100', '-ac', '1', sys.argv[2]], check=True)\n",
        encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("EAT_VOICE_CMD", "%s %s {text_file} {out_file}"
                       % (sys.executable, script))


def make_content(con, property_id="feelings_messengers", script=None,
                 length="20-35", cta="discovery", state="scripted",
                 topic="A hard morning before school", tier="site_copy"):
    """Put one piece of content straight into the given state."""
    con.execute("INSERT OR IGNORE INTO opportunities (created_at, kind, "
                "property_id, topic, score) VALUES (?,?,?,?,?)",
                (db.now(), "evergreen", property_id, topic, 80))
    opp = con.execute("SELECT * FROM opportunities WHERE property_id=? AND "
                      "topic=?", (property_id, topic)).fetchone()
    cid = creative.new_content(con, opp, length, cta)
    if script is not None:
        script = dict(script)
        script.setdefault("source_passage_ids", [r["id"] for r in con.execute(
            "SELECT id FROM passages WHERE property_id=? LIMIT 2",
            (property_id,))])
        creative.set_state(con, cid, state, script=db.j(script),
                           source_tier=tier, hook_type="curiosity")
    return cid


def brief(length="20-35", cta="Follow for the next part", claim=None) -> str:
    lo, hi = length.split("-")
    text = ("Length %s to %s seconds; x\nOne call to action, taken from: %s; "
            "other.\n" % (lo, hi, cta))
    if claim:
        text += "claim %d: %s (source: x)\n" % claim
    return text
