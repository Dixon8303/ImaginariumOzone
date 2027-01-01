"""The narration voice: what it is, whether it works, and re-voicing videos
that were finished in another voice.

The engine does not clone or host a voice. It calls the operator's own voice
tool through one shell template (EAT_VOICE_CMD) with three placeholders:

    {text_file}   a UTF-8 text file holding the words to say
    {out_file}    where the audio must be written
    {voice}       the voice to use (EAT_VOICE_NAME), for tools that take one

A voice is saved only after it has spoken a test line into a file that
decodes. A cloned voice is still a synthetic voice: every video narrated by
one keeps the platform's AI-content flag (SPEC R14).
"""

from __future__ import annotations

import os
import shutil
import time

from . import config, creative, db, jobs, render, roles

REQUIRED = ("{text_file}", "{out_file}")
SETTINGS = ("EAT_VOICE_CMD", "EAT_VOICE_NAME", "EAT_VOICE_PROVIDER")
# Finished, and not yet handed to anyone: safe to render again.
REDOABLE = ("ready", "queued")


def describe() -> dict:
    template = config.voice_cmd()
    if config.voice_provider() == "voicestudio":
        source = "voicestudio"
    elif template:
        source = "command"
    elif shutil.which("say"):
        source = "say"
    else:
        source = "none"
    return {"source": source, "command": template,
            "voice": config.voice_name()}


def check_template(template: str) -> str:
    """'' when the template can be used, else what is wrong with it."""
    missing = [p for p in REQUIRED if p not in template]
    if missing:
        return ("the command must contain %s so the engine can pass the "
                "words in and get the audio back" % " and ".join(missing))
    try:
        template.format(text_file="t", out_file="o", voice="v")
    except (KeyError, IndexError, ValueError) as exc:
        return ("the command has a brace the engine cannot fill (%s); write "
                "a literal brace as {{ or }}" % exc)
    return ""


def test() -> dict:
    """Say the test line with the configured voice and measure the result."""
    out = dict(describe())
    words = len(config.NARRATOR_TEST_LINE.split())
    out.update({"ok": False, "file": "", "seconds": 0.0, "words": words,
                "words_per_second": 0.0, "error": ""})
    if out["source"] == "none":
        out["error"] = "no voice command is set and this machine has no " \
                       "built-in voice"
        return out
    folder = config.path("audio")
    folder.mkdir(parents=True, exist_ok=True)
    wav = folder / "narrator_test.wav"
    if wav.exists():
        wav.unlink()
    try:
        spoke = render.speak(config.NARRATOR_TEST_LINE, wav)
    except (jobs.Retry, jobs.Blocked) as exc:
        out["error"] = str(exc)
        return out
    except Exception as exc:  # a broken template, a timeout, a missing tool
        out["error"] = "%s: %s" % (type(exc).__name__, exc)
        return out
    seconds = render.probe(wav).get("duration", 0) if spoke else 0
    if not seconds:
        out["error"] = "the voice tool ran but left no audio the engine " \
                       "can read at %s" % wav
        return out
    rate = words / seconds
    out.update({"ok": True, "file": str(wav), "seconds": round(seconds, 1),
                "words_per_second": round(rate, 2)})
    # Scripts are sized for WORDS_PER_SECOND. A voice far from that pace
    # makes videos land outside their length slot.
    off = abs(rate - config.WORDS_PER_SECOND) / config.WORDS_PER_SECOND
    out["pace_off"] = off > config.NARRATOR_PACE_TOLERANCE
    return out


def set_command(template: str, voice: str = None) -> dict:
    """Try a voice command, and save it only if it speaks. On failure the
    settings file and this run's settings are left as they were."""
    from . import firstrun  # late: firstrun imports the orchestrator
    problem = check_template(template)
    if problem:
        return {"ok": False, "saved": False, "error": problem}
    before = {k: os.environ.get(k) for k in SETTINGS}
    os.environ["EAT_VOICE_CMD"] = template
    os.environ["EAT_VOICE_PROVIDER"] = "command"
    if voice is not None:
        os.environ["EAT_VOICE_NAME"] = voice
    out = test()
    if not out["ok"]:
        for k, v in before.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        out["saved"] = False
        return out
    out["backup"] = firstrun.save_setting("EAT_VOICE_CMD", template)
    firstrun.save_setting("EAT_VOICE_PROVIDER", "command")
    if voice is not None:
        firstrun.save_setting("EAT_VOICE_NAME", voice)
    out["saved"] = True
    return out


def use_voicestudio(wanted: str = "") -> dict:
    """Point the engine at a cloned voice in VoiceStudio: find the app, pick
    the voice, say the test line, and save only if it spoke."""
    from . import firstrun, voicestudio  # late: firstrun imports the orchestrator
    try:
        url = voicestudio.ready()
        picked = voicestudio.choose(wanted, url)
    except (jobs.Blocked, OSError, ValueError) as exc:
        return {"ok": False, "saved": False, "status": "unreachable",
                "error": str(exc), "clones": []}
    if picked["status"] != "ok":
        return {"ok": False, "saved": False, "status": picked["status"],
                "error": "", "clones": picked["clones"], "url": url}
    voice = picked["voice"]
    before = {k: os.environ.get(k) for k in SETTINGS}
    os.environ["EAT_VOICE_PROVIDER"] = "voicestudio"
    os.environ["EAT_VOICE_NAME"] = voice["id"]
    out = test()
    out.update({"status": "ok" if out["ok"] else "silent",
                "picked": voice, "clones": picked["clones"], "url": url})
    if not out["ok"]:
        for k, v in before.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        out["saved"] = False
        return out
    out["backup"] = firstrun.save_setting("EAT_VOICE_PROVIDER", "voicestudio")
    firstrun.save_setting("EAT_VOICE_NAME", voice["id"])
    out["saved"] = True
    return out


def redo(con) -> dict:
    """Queue a fresh render, in the current voice, of every finished video
    that has not been handed over. A video with a request out, a receipt or
    a live post is left alone: it may already be scheduled."""
    take = "v%d" % int(time.time())
    redone, left = [], []
    rows = con.execute(
        "SELECT id, state, format FROM content WHERE state IN (%s) "
        "ORDER BY id" % ",".join("?" * len(REDOABLE)), REDOABLE).fetchall()
    for c in rows:
        if c["format"] not in creative.NARRATED_FORMATS:
            continue
        out = con.execute(
            "SELECT COUNT(*) n FROM posts WHERE content_id=? AND state != "
            "'dry_run'", (c["id"],)).fetchone()["n"]
        if out:
            left.append({"content": c["id"],
                         "why": "already handed over for publishing"})
            continue
        creative.set_state(con, c["id"], "approved")
        jobs.enqueue(con, "render_video", {"content": c["id"], "take": take},
                     roles.owner("render_video"),
                     "render:%d:%s" % (c["id"], take))
        redone.append(c["id"])
    return {"queued": redone, "left": left, "take": take}
