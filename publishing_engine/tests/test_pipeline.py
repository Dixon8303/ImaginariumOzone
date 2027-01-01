"""The whole loop, end to end, on a real render."""

import json
import shutil

import pytest

from publishing_engine import (config, dashboard, db, doctor, orchestrator,
                               render)

pytest.importorskip("PIL")
pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"),
                                reason="ffmpeg is not installed")


def _run(max_ticks=6):
    kinds = []
    for _ in range(max_ticks):
        report = orchestrator.tick(max_jobs=80)
        assert report["status"] == "ok"
        kinds += [(j["kind"], j["state"]) for j in report["jobs"]]
        if not report["jobs"]:
            break
    return kinds


def test_one_tick_takes_an_idea_to_a_rendered_video_and_a_request(
        con, claims, model, voice, monkeypatch):
    monkeypatch.setenv("EAT_ENGINE_PUBLISH_MODE", "live")
    monkeypatch.setenv("EAT_ENGINE_DAILY_TARGET", "2")
    # No monthly allowance here: with one, the day's count depends on how
    # much of the month is left, and this test must pass on any date.
    monkeypatch.setenv("EAT_ENGINE_MONTHLY_POST_CAP", "0")
    kinds = _run()
    done = [k for k, state in kinds if state == "done"]
    for stage in ("trend_scan", "score_opportunity", "plan_day",
                  "develop_hooks", "write_script", "inspect_script",
                  "render_video", "quality_control", "publish"):
        assert stage in done, stage
    assert not [k for k in kinds if k[1] not in ("done",)], kinds

    rows = con.execute("SELECT * FROM content ORDER BY id").fetchall()
    assert len(rows) == 2
    assert {r["property_id"] for r in rows} == {"feelings_messengers",
                                                "black_genius_files"}
    for r in rows:
        assert r["state"] == "queued" and not r["stub"]
        assert r["score"] >= config.PUBLISH_THRESHOLD
        info = render.probe(r["video_path"])
        assert (info["video"]["w"], info["video"]["h"]) == (1080, 1920)
        assert info["audio"] and info["duration"] > 8
    history = [r for r in rows if r["property_id"] == "black_genius_files"][0]
    script = db.unj(history["script"])
    assert script["assertions"] and "patent" in script["beats"][1]["narration"]

    posts = con.execute("SELECT * FROM posts").fetchall()
    assert [p["state"] for p in posts] == ["requested", "requested"]
    files = sorted(config.path("publishing_queue").glob("post_*.json"))
    assert len(files) == 2
    req = json.loads(files[0].read_text())
    assert req["network"] == "tiktok" and "utm_content=c" in req["tracked_url"]

    # Every run is on the record, by role.
    roles_seen = {r["role"] for r in con.execute("SELECT role FROM runs")}
    assert {"strategist", "trend_analyst", "creative_director", "scriptwriter",
            "supervisor", "producer", "distribution", "analyst",
            "commerce"} <= roles_seen
    log = list(config.path("automation_logs").glob("*.jsonl"))
    assert log and log[0].read_text().strip()

    # A second tick starts nothing new: the day's plan is already in flight.
    before = con.execute("SELECT COUNT(*) n FROM content").fetchone()["n"]
    orchestrator.tick(max_jobs=80)
    assert con.execute("SELECT COUNT(*) n FROM content").fetchone()["n"] == before

    # The dashboard and the audit read the same database without error.
    html = open(dashboard.build(con), encoding="utf-8").read()
    assert "Channel health" in html and "noindex" in html
    assert all(ln["status"] in ("ok", "warn", "fail") for ln in doctor.run())


def test_sample_model_output_is_rendered_but_never_requested(
        con, voice, monkeypatch):
    monkeypatch.setenv("EAT_ENGINE_PUBLISH_MODE", "live")
    monkeypatch.setenv("EAT_ENGINE_DAILY_TARGET", "2")
    kinds = _run()
    assert ("publish", "blocked") in kinds
    assert not list(config.path("publishing_queue").glob("*.json"))
    assert con.execute("SELECT COUNT(*) n FROM posts").fetchone()["n"] == 0


def test_a_narrated_video_with_no_voice_fails_quality_control(
        con, model, monkeypatch):
    if shutil.which("say"):
        pytest.skip("this machine has a system voice")
    monkeypatch.setenv("EAT_ENGINE_DAILY_TARGET", "1")
    kinds = _run()
    assert ("quality_control", "done") in kinds
    row = con.execute("SELECT * FROM content").fetchone()
    assert row["state"] == "render_failed"
    assert "narration" in row["block_reason"]
    assert ("publish", "done") not in kinds


def test_the_kill_switch_stops_every_tick(con):
    config.kill_switch().parent.mkdir(parents=True, exist_ok=True)
    config.kill_switch().write_text("stop")
    assert orchestrator.tick()["status"] == "disabled"
    assert con.execute("SELECT COUNT(*) n FROM jobs").fetchone()["n"] == 0


def test_a_model_outage_retries_and_never_invents(con, monkeypatch):
    monkeypatch.setenv("EAT_LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("EAT_LLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("EAT_LLM_MODEL", "local")
    monkeypatch.setenv("EAT_LLM_TIMEOUT", "2")
    report = orchestrator.tick(max_jobs=30)
    scored = [j for j in report["jobs"] if j["kind"] == "score_opportunity"]
    assert scored and all(j["state"] == "queued" for j in scored)
    assert con.execute("SELECT COUNT(*) n FROM content").fetchone()["n"] == 0
    assert con.execute("SELECT COUNT(*) n FROM opportunities WHERE score>0"
                       ).fetchone()["n"] == 0
    assert con.execute("SELECT COUNT(*) n FROM errors").fetchone()["n"] > 0


def test_a_second_tick_cannot_run_alongside_the_first(con):
    lock = config.path("run") / "tick.lock"
    lock.write_text("x")
    assert orchestrator.tick()["status"] == "busy"
