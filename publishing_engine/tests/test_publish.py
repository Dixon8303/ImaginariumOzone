import json

import pytest

from publishing_engine import config, creative, db, jobs, publish

from .conftest import brief, good_script, make_content


def _ready(con, tmp_path, n=1, cta="discovery", stub=0, score=85):
    ids = []
    for i in range(n):
        video = tmp_path / ("v%d_%d.mp4" % (i, len(list(tmp_path.glob("*.mp4")))))
        video.write_bytes(b"0" * 1000)
        cta_line = creative.CTAS[cta][0]
        cid = make_content(con, script=good_script(brief(cta=cta_line)),
                           cta=cta, topic="topic %s %d" % (video.name, i))
        creative.set_state(con, cid, "ready", video_path=str(video),
                           score=score, stub=stub, ai_generated=1)
        ids.append(cid)
    return ids


def _files(pattern="*"):
    return sorted(p.name for p in config.path("publishing_queue").glob(pattern))


def test_default_mode_sends_nothing_and_says_so(con, tmp_path):
    cid = _ready(con, tmp_path)[0]
    out = publish.publish(con, cid)
    assert out["posts"][0]["state"] == "dry_run"
    assert _files() == ["DRYRUN_post_00001_tiktok.json"]
    assert publish.used_this_month(con) == 0  # a rehearsal uses no allowance


def test_live_outbox_writes_a_request_and_waits_for_a_receipt(
        con, tmp_path, monkeypatch):
    monkeypatch.setenv("EAT_ENGINE_PUBLISH_MODE", "live")
    cid = _ready(con, tmp_path, cta="purchase")[0]
    publish.publish(con, cid)
    req = json.loads((config.path("publishing_queue")
                      / "post_00001_tiktok.json").read_text())
    assert req["tracked_url"].endswith("utm_content=c%05d" % cid)
    assert "utm_source=tiktok" in req["tracked_url"]
    info = req["metricool_info"]
    assert info["tiktokData"]["isAigc"] is True
    assert info["tiktokData"]["commercialContentOwnBrand"] is True
    post = con.execute("SELECT * FROM posts").fetchone()
    assert post["state"] == "requested"  # not scheduled, not published

    with pytest.raises(ValueError):  # a confirmation needs the tool's id
        publish.receipt(con, post["id"], "", "scheduled")
    publish.receipt(con, post["id"], "mc-123", "scheduled")
    assert con.execute("SELECT state FROM posts").fetchone()["state"] == "scheduled"
    assert _files() == []
    assert (config.path("published_archive") / "post_00001_tiktok.json").exists()
    with pytest.raises(ValueError):  # a receipt is taken once
        publish.receipt(con, post["id"], "mc-999", "scheduled")


def test_sample_output_is_never_published(con, tmp_path, monkeypatch):
    monkeypatch.setenv("EAT_ENGINE_PUBLISH_MODE", "live")
    cid = _ready(con, tmp_path, stub=1)[0]
    with pytest.raises(jobs.Blocked, match="sample output"):
        publish.publish(con, cid)
    assert _files() == []


def test_below_threshold_or_missing_file_is_refused(con, tmp_path):
    low = _ready(con, tmp_path, score=config.PUBLISH_THRESHOLD - 1)[0]
    with pytest.raises(jobs.Blocked, match="threshold"):
        publish.publish(con, low)
    gone = _ready(con, tmp_path)[0]
    con.execute("UPDATE content SET video_path='/nowhere/x.mp4' WHERE id=?",
                (gone,))
    with pytest.raises(jobs.Blocked, match="missing"):
        publish.publish(con, gone)


def test_the_monthly_allowance_holds(con, tmp_path, monkeypatch):
    monkeypatch.setenv("EAT_ENGINE_PUBLISH_MODE", "live")
    monkeypatch.setenv("EAT_ENGINE_MONTHLY_POST_CAP", "2")
    a, b, c = _ready(con, tmp_path, 3)
    publish.publish(con, a)
    publish.publish(con, b)
    with pytest.raises(jobs.Blocked, match="allowance"):
        publish.publish(con, c)
    assert con.execute("SELECT state FROM content WHERE id=?", (c,)
                       ).fetchone()["state"] == "ready"  # kept, not discarded
    assert publish.slots_today(con) == 0


def test_no_cap_means_the_daily_target(con, monkeypatch):
    monkeypatch.setenv("EAT_ENGINE_MONTHLY_POST_CAP", "0")
    monkeypatch.setenv("EAT_ENGINE_DAILY_TARGET", "5")
    assert publish.slots_today(con) == 5


def test_daily_target_cannot_exceed_the_directive_maximum(monkeypatch, home):
    monkeypatch.setenv("EAT_ENGINE_DAILY_TARGET", "40")
    assert config.daily_target() == config.DAILY_TARGET_MAX


def test_youtube_is_only_ever_a_private_draft(con, tmp_path, monkeypatch):
    monkeypatch.setenv("EAT_ENGINE_PUBLISH_MODE", "live")
    monkeypatch.setenv("EAT_ENGINE_NETWORKS", "tiktok,youtube")
    cid = _ready(con, tmp_path)[0]
    publish.publish(con, cid)
    req = json.loads((config.path("publishing_queue")
                      / "post_00002_youtube.json").read_text())
    assert req["gated_draft"] is True
    assert req["metricool_info"]["draft"] is True
    assert req["metricool_info"]["youtubeData"]["privacy"] == "private"


def test_two_posts_never_share_a_slot(con, tmp_path, monkeypatch):
    monkeypatch.setenv("EAT_ENGINE_PUBLISH_MODE", "live")
    a, b = _ready(con, tmp_path, 2)
    publish.publish(con, a)
    publish.publish(con, b)
    slots = [r["scheduled_for"] for r in con.execute("SELECT * FROM posts")]
    assert len(set(slots)) == 2


def test_api_publisher_without_a_public_file_is_blocked(
        con, tmp_path, monkeypatch):
    monkeypatch.setenv("EAT_ENGINE_PUBLISH_MODE", "live")
    monkeypatch.setenv("EAT_ENGINE_PUBLISHER", "metricool_api")
    cid = _ready(con, tmp_path)[0]
    with pytest.raises(jobs.Blocked, match="public URL"):
        publish.publish(con, cid)
    assert con.execute("SELECT COUNT(*) n FROM posts").fetchone()["n"] == 0


def test_a_scheduled_post_never_seen_on_the_platform_is_flagged(con, tmp_path):
    cid = _ready(con, tmp_path)[0]
    con.execute("INSERT INTO posts (content_id, network, scheduled_for, state) "
                "VALUES (?, 'tiktok', '2026-01-01T10:00:00', 'scheduled')", (cid,))
    assert publish.mark_unconfirmed(con) == 1
    assert con.execute("SELECT state FROM posts").fetchone()["state"] == "unconfirmed"
