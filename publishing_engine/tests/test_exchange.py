import json

import pytest

from publishing_engine import config, exchange, intelligence, orchestrator

from .test_publish import _ready
from publishing_engine import publish


@pytest.fixture
def shared(tmp_path, monkeypatch):
    monkeypatch.setenv("EAT_ENGINE_EXCHANGE_DIR", str(tmp_path / "drive"))
    monkeypatch.setenv("EAT_ENGINE_PUBLISH_MODE", "live")
    return tmp_path / "drive"


def test_a_request_and_its_video_reach_the_outbox_and_leave_on_receipt(
        con, tmp_path, shared):
    cid = _ready(con, tmp_path)[0]
    publish.publish(con, cid)
    names = sorted(p.name for p in (shared / "outbox").iterdir())
    assert names == ["post_00001_tiktok.json", "post_00001_tiktok.mp4"]
    req = json.loads((shared / "outbox" / names[0]).read_text())
    assert req["video_file"] == "post_00001_tiktok.mp4"
    assert "video_path" not in req  # no path from this machine leaves it

    (shared / "receipts" / "r1.json").write_text(json.dumps(
        {"post": 1, "id": "mc-777", "state": "scheduled"}))
    assert exchange.pull(con)["receipts"] == 1
    post = con.execute("SELECT * FROM posts").fetchone()
    assert post["state"] == "scheduled" and post["metricool_id"] == "mc-777"
    assert not list((shared / "outbox").iterdir())
    assert (shared / "receipts" / "recorded" / "r1.json").exists()


def test_a_receipt_without_the_tools_id_is_refused(con, tmp_path, shared):
    publish.publish(con, _ready(con, tmp_path)[0])
    (shared / "receipts" / "r1.json").write_text(json.dumps(
        {"post": 1, "state": "scheduled"}))
    out = exchange.pull(con)
    assert out["receipts"] == 0 and out["refused"] == 1
    assert con.execute("SELECT state FROM posts").fetchone()["state"] == "requested"
    assert (shared / "receipts" / "rejected" / "r1.json").exists()


def test_a_half_written_file_is_left_for_the_next_pass(con, shared):
    exchange.ensure()
    (shared / "receipts" / "r1.json").write_text('{"post": 1, "id": "mc')
    assert exchange.pull(con) == {"receipts": 0, "refused": 0, "analytics": 0,
                                  "trends": 0}
    assert (shared / "receipts" / "r1.json").exists()


def test_a_dry_run_never_reaches_the_shared_folder(con, tmp_path, shared,
                                                   monkeypatch):
    monkeypatch.setenv("EAT_ENGINE_PUBLISH_MODE", "dry_run")
    publish.publish(con, _ready(con, tmp_path)[0])
    assert not (shared / "outbox").exists() or not list(
        (shared / "outbox").iterdir())


def test_a_tick_takes_in_trends_left_in_the_shared_folder(con, shared):
    exchange.ensure()
    (shared / "trends" / "t.json").write_text(json.dumps([
        {"topic": "Emotional regulation for toddlers", "tier": 2,
         "source": "TikTok Creative Center", "observed_at": "2026-12-28"}]))
    report = orchestrator.tick(max_jobs=1)
    assert report["exchange"]["trends"] == 1
    assert con.execute("SELECT COUNT(*) n FROM trends").fetchone()["n"] == 1
