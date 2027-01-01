"""The environment audit: what works on this machine right now.

Run it on the production Mac before the first tick and whenever something
looks wrong. Each line is ok, warn (the engine runs, with less) or fail (a
stage cannot run). It reads; it changes nothing. It never prints a secret:
for a key it says only whether one is set.
"""

from __future__ import annotations

import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path

from . import (catalog, comfy, config, db, exchange, llm, metricool, publish,
               render)


def _line(status, name, detail="", fix=""):
    return {"status": status, "check": name, "detail": detail, "fix": fix}


def run() -> list:
    out = []
    v = sys.version_info
    out.append(_line("ok" if v >= (3, 9) else "fail", "Python",
                     "%d.%d.%d" % v[:3], "needs 3.9 or newer"))
    try:
        con = db.open_db()
        out.append(_line("ok", "Engine home", str(config.home())))
    except Exception as exc:
        return out + [_line("fail", "Engine home", str(exc),
                            "set EAT_ENGINE_HOME to a writable folder")]
    if config.media_home() != config.home():
        ok = config.media_home().exists()
        out.append(_line("ok" if ok else "fail", "Media volume",
                         str(config.media_home()),
                         "" if ok else "the volume is not mounted"))

    out.append(_line("ok" if render.have_ffmpeg() else "fail", "ffmpeg",
                     shutil.which("ffmpeg") or "not on the PATH",
                     "a launchd job needs /opt/homebrew/bin on its PATH"))
    try:
        import PIL
        out.append(_line("ok", "Pillow", PIL.__version__))
    except ImportError:
        out.append(_line("fail", "Pillow", "not installed in this Python",
                         "run the engine with the EAT_MLX venv's python"))
    font = next((p for p in config.fonts() if Path(p).exists()), "")
    out.append(_line("ok" if font else "fail", "Caption font", font or "none",
                     "set EAT_ENGINE_FONTS"))
    free = render.free_disk_gb(config.media_home())
    out.append(_line("ok" if free >= config.MIN_FREE_DISK_GB else "warn",
                     "Free disk", "%.0f GB" % free,
                     "renders pause under %d GB" % config.MIN_FREE_DISK_GB))

    # Model server.
    cfg = config.llm()
    if cfg["provider"] == "stub":
        out.append(_line("warn", "Language model", "stub provider",
                         "sample output only; nothing it writes is published"))
    else:
        try:
            out.append(_line("ok", "Language model", "%s serving %s" % (
                cfg["base_url"], llm.served_model(cfg))))
        except Exception as exc:
            out.append(_line("fail", "Language model", "%s: %s" % (
                cfg["base_url"], exc), "set EAT_LLM_BASE_URL to the MLX "
                "server's OpenAI-compatible address"))
    insp = config.inspector_llm()
    same = (insp["base_url"], insp["model"]) == (cfg["base_url"], cfg["model"])
    out.append(_line("warn" if same else "ok", "Inspector model",
                     "same model as the writer" if same else insp["base_url"],
                     "a second model makes the grading independent; set "
                     "EAT_INSPECTOR_BASE_URL / EAT_INSPECTOR_MODEL" if same else ""))

    # Voice and images.
    if config.voice_provider() == "voicestudio":
        from . import voicestudio
        up = voicestudio.find()
        out.append(_line(
            "ok" if up and config.voice_name() else "warn",
            "Narration voice", "VoiceStudio, voice %s%s" % (
                config.voice_name() or "not chosen",
                "" if up else " (the app is not answering)"),
            "" if up and config.voice_name() else "open VoiceStudio, or run "
            "\"narrator use voicestudio\" to choose a voice"))
    voice = "EAT_VOICE_CMD" if config.voice_cmd() else (
        "macOS say" if shutil.which("say") else "")
    if config.voice_provider() != "voicestudio":
        out.append(_line(
            "ok" if config.voice_cmd() else ("warn" if voice else "fail"),
                     "Narration voice", voice or "none",
                     "set your own voice with \"narrator set\"; without a "
                     "voice, narrated videos fail quality control"))
    if comfy.enabled():
        alive = comfy.alive()
        detail = config.comfy_url()
        if alive:
            detail += ", queue %d" % comfy.queue_depth()
        out.append(_line("ok" if alive else "warn", "ComfyUI", detail,
                         "" if alive else "not answering; plates fall back to "
                         "stock images or typography"))
    else:
        out.append(_line("warn", "ComfyUI", "adapter off",
                         "set EAT_COMFY_ENABLED=1 and save a workflow per "
                         "property to use generated plates"))

    # Publishing.
    mode, pub = config.publish_mode(), publish.publisher()
    out.append(_line("ok" if mode == "live" else "warn", "Publish mode", mode,
                     "dry_run writes requests and sends nothing; set "
                     "EAT_ENGINE_PUBLISH_MODE=live to publish"))
    out.append(_line("ok", "Publisher", "%s to %s" % (
        pub, ", ".join(publish.networks()) or "no network")))
    cap = publish.monthly_cap()
    out.append(_line("ok", "Monthly allowance", "%d used of %s; %d piece(s) "
                     "planned per day" % (publish.used_this_month(con),
                                          cap or "no cap",
                                          publish.slots_today(con))))
    if pub == "metricool_api":
        out.append(_line("ok" if metricool.configured() else "fail",
                         "Metricool API", "token set" if metricool.configured()
                         else "token, user id or brand id missing",
                         "needs a Metricool plan that includes the API"))
        out.append(_line("ok" if config.media_upload_cmd() else "fail",
                         "Public media host", "EAT_MEDIA_UPLOAD_CMD set"
                         if config.media_upload_cmd() else "not set",
                         "Metricool fetches the video from a public URL"))
    else:
        ex = exchange.root()
        out.append(_line(
            "ok" if ex and ex.exists() else "warn", "Exchange folder",
            str(ex) if ex else "not set",
            "" if ex and ex.exists() else "run \"exchange connect\" to use "
            "a folder in Google Drive: finished videos are then copied "
            "there to watch, and an agent with the publishing connection "
            "can pick up requests and leave receipts"))
        waiting = len(list(config.path("publishing_queue").glob("post_*.json")))
        out.append(_line("warn" if waiting else "ok", "Outbox",
                         "%d request(s) waiting for a receipt" % waiting,
                         "whoever holds the publishing connection schedules "
                         "each one and runs `publish receipt`"))

    # Catalog.
    if not con.execute("SELECT 1 FROM properties").fetchone():
        out.append(_line("fail", "Catalog", "empty", "run `init`"))
    for r in catalog.readiness(con):
        status = "ok" if r["ready"] and not r["notes"] else "warn"
        detail = ("ready, with limits" if r["notes"] else "ready") \
            if r["ready"] else "; ".join(r["missing"])
        out.append(_line(status, "Property: " + r["name"], detail,
                         " | ".join(r["notes"])))

    # Operations.
    if config.kill_switch().exists():
        out.append(_line("warn", "Kill switch", "present: ticks do nothing",
                         "delete %s to resume" % config.kill_switch()))
    counts = {}
    for row in con.execute("SELECT state, COUNT(*) n FROM jobs GROUP BY state"):
        counts[row["state"]] = row["n"]
    bad = counts.get("dead", 0) + counts.get("blocked", 0)
    out.append(_line("warn" if bad else "ok", "Queue", ", ".join(
        "%s %d" % kv for kv in sorted(counts.items())) or "empty",
        "see `status` for the reasons" if bad else ""))
    last = con.execute("SELECT MAX(started_at) t FROM runs").fetchone()["t"]
    out.append(_line("ok" if last else "warn", "Last job run", last or "never",
                     "" if last else "no tick has run yet"))
    con.close()
    return out


def render_text(lines: list) -> str:
    mark = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL"}
    rows = []
    for ln in lines:
        rows.append("%s  %-34s %s" % (mark[ln["status"]], ln["check"],
                                      ln["detail"]))
        if ln["fix"] and ln["status"] != "ok":
            rows.append("      %s" % ln["fix"])
    fails = sum(1 for ln in lines if ln["status"] == "fail")
    warns = sum(1 for ln in lines if ln["status"] == "warn")
    rows.append("")
    rows.append("%d failed, %d warnings, %d ok" % (
        fails, warns, len(lines) - fails - warns))
    return "\n".join(rows)
