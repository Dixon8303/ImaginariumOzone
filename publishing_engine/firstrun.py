"""The first run, as one command.

    engine first-run

It does what the operator would otherwise do by hand after installing: make
sure the engine can reach the local model server (looking for it when the
configured address does not answer), run rounds of work until a video exists
or nothing is left to do, and say in plain words what happened.

It publishes nothing. The publish mode is whatever the settings file says,
and a fresh install says `dry_run`.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

from . import config, db, jobs, llm, orchestrator, roles

FINISHED = ("ready", "queued", "published")
STOPPED = ("rejected", "failed", "render_failed")
IN_FLIGHT = ("idea", "hooks_ready", "scripted", "approved", "rendered")


def launch_agents_dir() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def _ports_in_launch_agents() -> list:
    """Ports named by this Mac's own model-server launch agents."""
    found = []
    folder = launch_agents_dir()
    if not folder.is_dir():
        return found
    for plist in sorted(folder.glob("*.plist")):
        if not any(mark in plist.name.lower()
                   for mark in config.MODEL_AGENT_MARKS):
            continue
        try:
            with open(plist, "rb") as fh:
                args = plistlib.load(fh).get("ProgramArguments") or []
        except Exception:
            continue
        args = [str(a) for a in args]
        for i, arg in enumerate(args):
            value = ""
            if arg == "--port" and i + 1 < len(args):
                value = args[i + 1]
            elif arg.startswith("--port="):
                value = arg.split("=", 1)[1]
            if value.isdigit():
                found.append(int(value))
    return found


def candidate_ports() -> list:
    ports = []
    for port in _ports_in_launch_agents() + list(config.MODEL_PORT_CANDIDATES):
        if port not in ports and port not in config.MODEL_PORTS_NEVER:
            ports.append(port)
    return ports


def _answers(base_url: str) -> bool:
    """True when the address lists at least one model the OpenAI way."""
    try:
        data = llm._http_json(base_url.rstrip("/") + "/models",
                              timeout=config.MODEL_PROBE_TIMEOUT_SEC)
    except Exception:
        return False
    return isinstance(data, dict) and bool(data.get("data"))


def find_model_server() -> str:
    """The first local address that answers, or an empty string."""
    for port in candidate_ports():
        url = "http://127.0.0.1:%d/v1" % port
        if _answers(url):
            return url
    return ""


def settings_file() -> Path:
    return config.home() / "system_config" / "engine.env"


def save_setting(name: str, value: str) -> str:
    """Set one line of the settings file, keeping a copy of the file as it
    was. Returns the path of that copy, or '' when there is no settings file
    (the value then holds for this run only)."""
    os.environ[name] = value
    path = settings_file()
    if not path.is_file():
        return ""
    backup = path.with_name(path.name + ".before-first-run")
    if not backup.exists():
        shutil.copy2(path, backup)
    lines = path.read_text("utf-8").splitlines()
    # The file is read by the shell, so a value with a space needs quotes.
    shown = '"%s"' % value if any(ch.isspace() for ch in value) else value
    new = "%s=%s" % (name, shown)
    for i, line in enumerate(lines):
        if line.startswith(name + "="):
            lines[i] = new
            break
    else:
        lines.append(new)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(backup)


def ensure_model() -> dict:
    cfg = config.llm()
    if cfg["provider"] == "stub":
        return {"ok": True, "sample": True, "address": "",
                "note": "sample model: videos are rehearsal samples and "
                        "can never be published"}
    try:
        return {"ok": True, "address": cfg["base_url"],
                "model": llm.served_model(cfg)}
    except Exception as exc:
        first_error = str(exc)
    found = find_model_server()
    if not found:
        return {"ok": False, "address": cfg["base_url"], "error": first_error,
                "tried": candidate_ports()}
    backup = save_setting("EAT_LLM_BASE_URL", found)
    return {"ok": True, "address": found, "changed_from": cfg["base_url"],
            "settings_copy": backup,
            "model": llm.served_model(config.llm())}


def plan_again(con) -> bool:
    """Start a fresh set of videos when an earlier run left none: every
    script was stopped, nothing is in progress and nothing is queued. The
    day's plan runs once a day, so without this a second try on the same
    day would find nothing to do."""
    def count(sql, args=()):
        return con.execute(sql, args).fetchone()["n"]
    marks = ",".join("?" * len(IN_FLIGHT + FINISHED))
    if not count("SELECT COUNT(*) n FROM content"):
        return False
    if count("SELECT COUNT(*) n FROM content WHERE state IN (%s)" % marks,
             IN_FLIGHT + FINISHED):
        return False
    if count("SELECT COUNT(*) n FROM jobs WHERE state IN ('queued','leased')"):
        return False
    jobs.enqueue(con, "plan_day", {}, roles.owner("plan_day"),
                 "plan_day:first-run:%s" % db.now())
    return True


def _summary(con, before=()) -> dict:
    rows = con.execute(
        "SELECT c.id, c.state, c.score, c.video_path, c.block_reason, c.stub,"
        " p.name AS property FROM content c JOIN properties p"
        " ON p.id = c.property_id ORDER BY c.id").fetchall()
    videos = [dict(r) for r in rows
              if r["state"] in FINISHED and r["video_path"]]
    # Only what this run stopped: an earlier run already reported its own.
    stopped = [dict(r) for r in rows if r["state"] in STOPPED
               and r["id"] not in before]
    in_progress = [dict(r) for r in rows
                   if r["state"] not in FINISHED + STOPPED]
    stuck = [dict(r) for r in con.execute(
        "SELECT kind, state, last_error FROM jobs WHERE state IN "
        "('blocked','dead') ORDER BY id DESC LIMIT 8")]
    waiting = con.execute(
        "SELECT COUNT(*) n FROM jobs WHERE state IN ('queued','leased')"
    ).fetchone()["n"]
    return {"videos": videos, "stopped": stopped, "in_progress": in_progress,
            "stuck_jobs": stuck, "jobs_waiting": waiting}


def run(max_ticks: int = None, open_folder: bool = True) -> dict:
    db.ensure_home()
    out = {"model": ensure_model(), "ticks": [], "mode": config.publish_mode()}
    if not out["model"]["ok"]:
        out["status"] = "no_model"
        return out
    con = db.open_db()
    try:
        before = {r["id"] for r in con.execute(
            "SELECT id FROM content WHERE state IN (%s)"
            % ",".join("?" * len(STOPPED)), STOPPED)}
        out["planned_again"] = plan_again(con)
    finally:
        con.close()
    limit = max_ticks if max_ticks is not None else config.FIRST_RUN_MAX_TICKS
    for _ in range(limit):
        report = orchestrator.tick()
        out["ticks"].append({"status": report["status"],
                             "jobs": len(report.get("jobs", [])),
                             "seconds": report.get("seconds", 0),
                             "detail": report.get("detail", "")})
        if report["status"] != "ok":
            break
        con = db.open_db()
        try:
            made = _summary(con)["videos"]
        finally:
            con.close()
        if made or not report.get("stopped_by"):
            break
    con = db.open_db()
    try:
        out.update(_summary(con, before))
    finally:
        con.close()
    last = out["ticks"][-1] if out["ticks"] else {"status": "ok"}
    if last["status"] != "ok":
        out["status"] = last["status"]
    else:
        out["status"] = "video" if out["videos"] else "no_video"
    out["folder"] = str(config.path("rendered_videos"))
    if (open_folder and out["videos"] and sys.platform == "darwin"
            and shutil.which("open")):
        subprocess.run(["open", out["folder"]], check=False)
    return out


def render_text(out: dict) -> str:
    lines = []
    model = out["model"]
    if not model["ok"]:
        lines += [
            "STOPPED: the engine cannot reach your language model.",
            "  Tried %s, then local ports %s." % (
                model["address"], ", ".join(str(p) for p in model["tried"])),
            "  Fix: start the MLX model server, then run this command again.",
            "  If it runs on another port, set EAT_LLM_BASE_URL in",
            "  %s" % settings_file(),
            "Nothing was written, rendered or sent.",
        ]
        return "\n".join(lines)
    if model.get("sample"):
        lines.append("Model: " + model["note"])
    elif model.get("changed_from"):
        lines.append("Model: found at %s (the settings file said %s; "
                     "it now says the working address%s)." % (
                         model["address"], model["changed_from"],
                         ", and the old file is kept at "
                         + model["settings_copy"]
                         if model.get("settings_copy") else ""))
    else:
        lines.append("Model: %s serving %s" % (model["address"],
                                               model.get("model", "")))
    for i, t in enumerate(out["ticks"], 1):
        if t["status"] == "ok":
            lines.append("Round %d: %d job(s) in %.0f s" % (
                i, t["jobs"], t["seconds"]))
        else:
            lines.append("Round %d: %s. %s" % (i, t["status"], t["detail"]))
    lines.append("")
    if out.get("videos"):
        lines.append("VIDEOS MADE: %d" % len(out["videos"]))
        for v in out["videos"]:
            lines.append("  %s  (score %s%s)\n    %s" % (
                v["property"], v["score"],
                ", SAMPLE" if v["stub"] else "", v["video_path"]))
    else:
        lines.append("NO VIDEO YET.")
    for s in out.get("stopped", []):
        lines.append("  Stopped: %s, %s: %s" % (
            s["property"], s["state"], s["block_reason"][:200]))
    for j in out.get("stuck_jobs", []):
        lines.append("  Waiting on you: %s: %s" % (
            j["kind"], (j["last_error"] or "")[:200]))
    if out.get("in_progress") or out.get("jobs_waiting"):
        lines.append("  Still in progress: %d video(s), %d job(s) queued. "
                     "Run this command again to continue." % (
                         len(out.get("in_progress", [])),
                         out.get("jobs_waiting", 0)))
    lines.append("")
    lines.append("Publish mode: %s. %s" % (
        out["mode"], "Nothing was sent anywhere." if out["mode"] != "live"
        else "Finished videos are waiting in the outbox for a receipt."))
    return "\n".join(lines)
