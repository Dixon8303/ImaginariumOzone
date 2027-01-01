"""The Autonomous Operations Supervisor: one tick of the whole operation.

A tick does three things and then stops:
  1. puts back any job a crashed tick left half-done
  2. queues the recurring work that has come due
  3. runs ready jobs until the job count or the time budget is spent

Each handler does one small step and queues the next, so a failure or a
timeout loses one step, never a run. A scheduler (launchd, OpenClaw cron)
calls `tick` every few minutes; nothing here loops or sleeps.
"""

from __future__ import annotations

import json
import os
import time
import traceback
from datetime import datetime, timedelta, timezone

from . import (catalog, commerce, config, creative, db, exchange,
               intelligence, jobs, learn, library, measure, publish, qa,
               render, roles, sources)

CONTENT_KINDS = ("develop_hooks", "write_script", "inspect_script",
                 "render_video", "quality_control", "publish")


# --- handlers ---------------------------------------------------------------

def h_trend_scan(con, p):
    out = {"trends": intelligence.ingest_trends(con),
           "expired": intelligence.expire_trends(con)}
    ready = catalog.publishable(con)
    out["evergreen_added"] = intelligence.seed_evergreen(con, ready)
    out["trend_matches"] = intelligence.match_trends(con, ready)
    rows = con.execute(
        "SELECT id FROM opportunities WHERE state='open' AND score=0 "
        "ORDER BY CASE kind WHEN 'trend' THEN 0 WHEN 'comment' THEN 1 ELSE 2 "
        "END, id LIMIT ?", (config.SCORE_BATCH,)).fetchall()
    for r in rows:
        jobs.enqueue(con, "score_opportunity", {"opportunity": r["id"]},
                     roles.owner("score_opportunity"), "score:%d" % r["id"])
    out["queued_for_scoring"] = len(rows)
    return out


def h_score_opportunity(con, p):
    return intelligence.score_opportunity(con, p["opportunity"])


def _weights(con, ready: list) -> dict:
    """§26: allocation follows readiness and results, not mere existence."""
    saved = db.unj(db.get_meta(con, "allocation"), {}) or {}
    out = {}
    for pid in ready:
        cls = con.execute("SELECT classification FROM properties WHERE id=?",
                          (pid,)).fetchone()["classification"]
        out[pid] = float(saved.get(pid, 3 if cls == "conversion" else 2))
    return out


def h_plan_day(con, p):
    """The strategist decides how many pieces to start today, and for whom."""
    # Blocked work is tried again once a day: a precondition that has been
    # fixed since (a month turning, a tool coming back) releases it.
    released = jobs.requeue_blocked(con)
    ready = catalog.publishable(con)
    slots = publish.slots_today(con)
    in_flight = con.execute(
        "SELECT COUNT(*) n FROM content WHERE state IN ('idea','hooks_ready',"
        "'scripted','approved','rendered','ready')").fetchone()["n"]
    want = max(0, slots - in_flight)
    started, skipped = [], []
    if not ready or not want:
        return {"ready_properties": ready, "slots_today": slots,
                "blocked_jobs_released": released,
                "in_flight": in_flight, "started": []}
    weights = _weights(con, ready)
    made = {pid: con.execute(
        "SELECT COUNT(*) n FROM content WHERE property_id=? AND created_at>=?",
        (pid, (datetime.now(timezone.utc) - timedelta(days=30)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"))).fetchone()["n"] for pid in ready}
    buckets = list(config.LENGTH_BUCKETS)
    mix = [stage for stage, n in config.CTA_MIX for _ in range(n)]
    for _ in range(want):
        # The property furthest behind its share goes next.
        pid = min(ready, key=lambda x: (made[x] / weights[x], x))
        opps = intelligence.next_opportunities(con, pid, 1)
        if not opps:
            skipped.append(pid)
            made[pid] += 1  # do not pick it again this round
            continue
        seq = con.execute("SELECT COUNT(*) n FROM content").fetchone()["n"]
        length, cta, fmt = buckets[seq % 2], mix[seq % len(mix)], "narrated_story"
        exp = learn.assign_arm(con, pid)
        exp_id, arm = (exp[0], exp[2]) if exp else (None, "")
        if exp and exp[1] == "length_bucket" and arm in config.LENGTH_BUCKETS:
            length = arm
        if exp and exp[1] == "cta_stage" and arm in config.CTA_STAGES:
            cta = arm
        if exp and exp[1] == "format":
            fmt = arm
        cid = creative.new_content(con, opps[0], length, cta, exp_id, arm, fmt)
        jobs.enqueue(con, "develop_hooks", {"content": cid},
                     roles.owner("develop_hooks"), "hooks:%d" % cid)
        made[pid] += 1
        started.append({"content": cid, "property": pid,
                        "topic": opps[0]["topic"], "length": length, "cta": cta})
    out = {"ready_properties": ready, "slots_today": slots,
           "blocked_jobs_released": released,
           "in_flight": in_flight, "started": started,
           "no_open_opportunity": sorted(set(skipped))}
    # Ideas that are still being scored cannot be planned yet. Plan again
    # behind the scoring jobs instead of losing the day.
    attempt = int(p.get("attempt", 0))
    unscored = con.execute("SELECT COUNT(*) n FROM opportunities WHERE "
                           "state='open' AND score=0").fetchone()["n"]
    if len(started) < want and unscored and attempt < 2:
        day = datetime.now(timezone.utc).strftime("%Y%m%d")
        jobs.enqueue(con, "plan_day", {"attempt": attempt + 1},
                     roles.owner("plan_day"),
                     "plan_day:%s:again%d" % (day, attempt + 1))
        out["planned_again"] = True
    return out


def h_develop_hooks(con, p):
    out = creative.develop_hooks(con, p["content"])
    jobs.enqueue(con, "write_script", {"content": p["content"]},
                 roles.owner("write_script"), "script:%d:0" % p["content"])
    return out


def h_write_script(con, p):
    out = creative.write_script(con, p["content"])
    n = p.get("rewrite", 0)
    jobs.enqueue(con, "inspect_script", {"content": p["content"], "rewrite": n},
                 roles.owner("inspect_script"),
                 "inspect:%d:%d" % (p["content"], n))
    return out


def h_inspect_script(con, p):
    out = qa.inspect(con, p["content"])
    n = p.get("rewrite", 0)
    if out["approved"]:
        jobs.enqueue(con, "render_video", {"content": p["content"]},
                     roles.owner("render_video"), "render:%d" % p["content"])
    elif n < config.MAX_REWRITES:
        # One more pass by the writer, then the idea is dropped (not forced).
        jobs.enqueue(con, "write_script",
                     {"content": p["content"], "rewrite": n + 1},
                     roles.owner("write_script"),
                     "script:%d:%d" % (p["content"], n + 1))
        out["rewrite_queued"] = True
    return out


def _take(p) -> str:
    """A second render of a finished video (narrator.redo) carries a take,
    so its later steps are new jobs and not repeats of the first render's."""
    return ":%s" % p["take"] if p.get("take") else ""


def _again(p) -> dict:
    out = {"content": p["content"]}
    if p.get("take"):
        out["take"] = p["take"]
    return out


def h_render_video(con, p):
    out = render.render(con, p["content"])
    jobs.enqueue(con, "quality_control", _again(p),
                 roles.owner("quality_control"), "qc:%d" % p["content"]
                 + _take(p))
    return out


def h_quality_control(con, p):
    out = render.quality_control(con, p["content"])
    if out["ready"]:
        try:
            out["review_copy"] = exchange.push_review(con, p["content"])
        except OSError as exc:
            # A synced folder that is away must not hold up the line.
            db.log_error(con, "exchange", "review copy of content %s not "
                         "made: %s" % (p["content"], exc))
        jobs.enqueue(con, "publish", _again(p),
                     roles.owner("publish"), "publish:%d" % p["content"]
                     + _take(p))
    return out


def h_publish(con, p):
    return publish.publish(con, p["content"])


def h_measure(con, p):
    return measure.pull(con)


def h_sales_inbox(con, p):
    return commerce.ingest_inbox(con)


def h_link_check(con, p):
    return commerce.link_check(con)


def h_review_48h(con, p):
    out = learn.review_48h(con)
    for e in con.execute("SELECT id FROM experiments WHERE status='running'"
                         ).fetchall():
        learn.evaluate(con, e["id"])
    return out


def h_weekly_review(con, p):
    return {"report": learn.write_review(con, 7, "Weekly review")}


def h_monthly_audit(con, p):
    return {"report": learn.write_review(con, 30, "Monthly audit"),
            "catalog": catalog.write_master(con)}


def h_build_voice(con, p):
    return sources.build_voice(con, p["property"])


def h_library_sync(con, p):
    return library.sync(con)


def h_profile_book(con, p):
    return library.profile_book(con, p["property"])


def h_classify_comments(con, p):
    return {"classified": intelligence.classify_comments(con)}


HANDLERS = {
    "trend_scan": h_trend_scan, "score_opportunity": h_score_opportunity,
    "plan_day": h_plan_day, "develop_hooks": h_develop_hooks,
    "write_script": h_write_script, "inspect_script": h_inspect_script,
    "render_video": h_render_video, "quality_control": h_quality_control,
    "publish": h_publish, "measure": h_measure, "sales_inbox": h_sales_inbox,
    "link_check": h_link_check, "review_48h": h_review_48h,
    "weekly_review": h_weekly_review, "monthly_audit": h_monthly_audit,
    "build_voice": h_build_voice, "classify_comments": h_classify_comments,
    "library_sync": h_library_sync, "profile_book": h_profile_book,
}


# --- the tick ---------------------------------------------------------------

def schedule_due(con) -> list:
    """Queue each recurring job whose interval has passed."""
    queued = []
    now = datetime.now(timezone.utc)
    for name, minutes in config.CADENCE_MIN.items():
        row = con.execute("SELECT last_run_at FROM schedule WHERE name=?",
                          (name,)).fetchone()
        if row and now - db.parse(row["last_run_at"]) < timedelta(minutes=minutes):
            continue
        stamp = now.strftime("%Y%m%dT%H%M")
        if jobs.enqueue(con, name, {}, roles.owner(name),
                        "%s:%s" % (name, stamp)):
            queued.append(name)
        con.execute("INSERT INTO schedule (name, last_run_at) VALUES (?,?) "
                    "ON CONFLICT(name) DO UPDATE SET last_run_at=excluded."
                    "last_run_at", (name, db.now()))
    return queued


def run_job(con, job) -> dict:
    """Run one leased job and record exactly what happened."""
    payload = db.unj(job["payload"], {}) or {}
    started, t0 = db.now(), time.time()
    ok, state, detail = False, "", ""
    try:
        handler = HANDLERS.get(job["kind"])
        if handler is None:
            raise jobs.Blocked("no handler for job kind '%s'" % job["kind"])
        result = handler(con, payload)
        jobs.finish(con, job["id"])
        ok, state, detail = True, "done", db.j(result)[:1500]
    except jobs.Blocked as exc:
        jobs.block(con, job["id"], str(exc))
        state, detail = "blocked", str(exc)
        if payload.get("content") and job["kind"] in CONTENT_KINDS:
            con.execute("UPDATE content SET block_reason=?, updated_at=? "
                        "WHERE id=?", (str(exc)[:500], db.now(),
                                       payload["content"]))
    except Exception as exc:  # Retry and anything unexpected
        detail = "%s: %s" % (type(exc).__name__, exc)
        if not isinstance(exc, jobs.Retry):
            detail += " | " + traceback.format_exc(limit=3).replace("\n", " / ")
        state = jobs.fail(con, job, detail)
        if state == "dead" and payload.get("content") \
                and job["kind"] in CONTENT_KINDS:
            # Out of attempts. The piece is closed with its reason on the
            # record, so it stops holding a place in the day's plan.
            creative.set_state(con, payload["content"], "failed",
                               "%s gave up after %d attempts: %s" % (
                                   job["kind"], job["attempts"], detail[:300]))
    con.execute(
        "INSERT INTO runs (started_at, seconds, job_id, kind, role, ok, detail) "
        "VALUES (?,?,?,?,?,?,?)",
        (started, round(time.time() - t0, 2), job["id"], job["kind"],
         job["role"], int(ok), detail[:2000]))
    return {"job": job["id"], "kind": job["kind"], "role": job["role"],
            "state": state, "seconds": round(time.time() - t0, 2),
            "detail": detail[:300]}


def _lock():
    """One tick at a time. A stale lock (a tick that died) is taken over."""
    path = config.home() / "run" / "tick.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and time.time() - path.stat().st_mtime < config.JOB_LEASE_SEC:
        return None
    path.write_text(str(os.getpid()), encoding="utf-8")
    return path


def tick(max_jobs: int = None, budget_sec: int = None) -> dict:
    if config.kill_switch().exists():
        return {"status": "disabled",
                "detail": "kill switch present: %s" % config.kill_switch()}
    db.ensure_home()
    lock = _lock()
    if lock is None:
        return {"status": "busy", "detail": "another tick is running"}
    con = db.open_db()
    t0 = time.time()
    report = {"status": "ok", "started_at": db.now(), "jobs": []}
    try:
        report["reclaimed"] = jobs.reclaim(con)
        try:
            taken = exchange.pull(con)
            if any(taken.values()):
                report["exchange"] = taken
        except OSError as exc:  # a synced folder that is offline is not fatal
            db.log_error(con, "exchange", "exchange folder unreadable: %s" % exc)
        report["scheduled"] = schedule_due(con)
        limit = max_jobs if max_jobs is not None else config.TICK_MAX_JOBS
        budget = budget_sec if budget_sec is not None else config.TICK_BUDGET_SEC
        while len(report["jobs"]) < limit and time.time() - t0 < budget:
            job = jobs.lease(con)
            if job is None:
                break
            report["jobs"].append(run_job(con, job))
            lock.touch()
        if len(report["jobs"]) >= limit or time.time() - t0 >= budget:
            report["stopped_by"] = "job cap" if len(report["jobs"]) >= limit \
                else "time budget"
    finally:
        report["seconds"] = round(time.time() - t0, 1)
        log = config.path("automation_logs") / (
            datetime.now(timezone.utc).strftime("%Y-%m-%d") + ".jsonl")
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(report, ensure_ascii=False) + "\n")
        con.close()
        try:
            lock.unlink()
        except OSError:
            pass
    return report
