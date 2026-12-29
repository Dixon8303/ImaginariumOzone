import json
from datetime import datetime, timedelta, timezone

from publishing_engine import commerce, config, creative, db, learn, measure

from .conftest import brief, good_script, make_content


def _post(con, i, hours_ago, state="scheduled", arm="", exp=None,
          hook="curiosity", property_id="feelings_messengers"):
    cid = make_content(con, property_id, good_script(brief()),
                       topic="topic %d" % i)
    caption = "Caption number %03d for the measurement test, long enough." % i
    creative.set_state(con, cid, "queued", hook_type=hook, arm=arm,
                       experiment_id=exp)
    when = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    con.execute("INSERT INTO posts (content_id, network, scheduled_for, state, "
                "caption) VALUES (?, 'tiktok', ?, ?, ?)",
                (cid, when.strftime("%Y-%m-%dT%H:%M:%S"), state, caption))
    pid = con.execute("SELECT MAX(id) i FROM posts").fetchone()["i"]
    return pid, caption, when


def _reading(caption, when, views, rate=0.3, shares=1):
    return {"created": when.strftime("%Y-%m-%dT%H:%M:%S"),
            "share_url": "https://www.tiktok.com/@x/video/%d" % abs(hash(caption)),
            "description": caption, "views": views, "full_watch_rate": rate,
            "shares": shares, "likes": 2, "comments": 0}


def _measured(con, n, views, start=0, **kw):
    for i in range(start, start + n):
        pid, cap, when = _post(con, i, 60 + i, **kw)
        v = views[i - start] if isinstance(views, list) else views
        measure.record_posts(con, [_reading(cap, when, v)])


def test_connector_table_marks_the_post_published_and_reads_it(con):
    pid, caption, when = _post(con, 1, 60)
    inbox = config.path("analytics/inbox")
    (inbox / "tiktok.json").write_text(json.dumps({
        "headers": [
            {"columns": ["TKPO02", "TKPO03", "TKPO05", "TKPO07", "TKPO10",
                         "TKPO13"], "rowCount": 1},
            {"columns": ["evdate", "TKEV07", "TKEV08", "TKEV09", "TKEV12"],
             "rowCount": 2}],
        "rows": [
            [when.strftime("%Y-%m-%d %H:%M:%S"), "https://tiktok.example/v/1",
             caption, 1200, 14, 0.41],
            ["20261227", 84, 0, 2, 5], ["20261228", 86, 2, 3, 900]],
    }), encoding="utf-8")
    out = measure.pull(con)
    assert out["matched"] == 1 and out["account_days"] == 2
    post = con.execute("SELECT * FROM posts WHERE id=?", (pid,)).fetchone()
    assert post["state"] == "published" and post["share_url"]
    snap = con.execute("SELECT * FROM metric_snapshots").fetchone()
    assert snap["age_hours"] == 48 and snap["views"] == 1200
    assert con.execute("SELECT followers FROM account_snapshots WHERE "
                       "day='2026-12-28'").fetchone()["followers"] == 86
    assert not list(inbox.glob("*.json"))  # filed, not left to be re-read


def test_a_video_the_engine_did_not_make_is_ignored(con):
    out = measure.record_posts(con, [_reading(
        "Somebody else's caption entirely", datetime.now(timezone.utc), 50)])
    assert out == {"matched": 0, "snapshots": 0, "seen": 1}


def test_the_48_hour_reading_is_taken_once(con):
    pid, cap, when = _post(con, 1, 60)
    measure.record_posts(con, [_reading(cap, when, 100)])
    measure.record_posts(con, [_reading(cap, when, 999)])
    rows = con.execute("SELECT views FROM metric_snapshots WHERE age_hours=48"
                       ).fetchall()
    assert [r["views"] for r in rows] == [100]


def test_flatline_needs_ten_measured_posts(con):
    _measured(con, 4, 500)
    out = learn.flatline(con)
    assert out["status"] == "insufficient_data" and out["needed"] == 10


def test_flatline_reports_a_decline_and_what_changed(con):
    _measured(con, 5, 1000, start=0, hook="curiosity")
    con.execute("UPDATE posts SET published_at='2026-12-01T00:00:00Z'")
    _measured(con, 5, 300, start=5, hook="commercial")
    out = learn.flatline(con)
    assert out["status"] == "decline"
    assert out["measured"][0]["metric"] == "views"
    assert "hook_type" in out["what_changed_between_the_two_groups"]
    assert any("platform" in s for s in out["suspected_not_measured"])


def test_steady_numbers_are_not_called_a_decline(con):
    _measured(con, 10, 800)
    assert learn.flatline(con)["status"] == "steady"


def test_an_experiment_is_inconclusive_below_the_minimum_sample(con):
    eid = learn.create_experiment(con, "hooks", "feelings_messengers", "h",
                                  "hook_type", ["curiosity", "story"], "views")
    _measured(con, 2, 100, start=0, arm="curiosity", exp=eid)
    _measured(con, 2, 900, start=2, arm="story", exp=eid)
    out = learn.evaluate(con, eid)
    assert out["verdict"] == "inconclusive" and out["confidence"] == "none"
    assert out["continuation_argument"] and out["change_argument"]


def test_an_experiment_with_enough_posts_names_the_leader(con):
    eid = learn.create_experiment(con, "hooks", "feelings_messengers", "h",
                                  "hook_type", ["curiosity", "story"], "views")
    n = config.MIN_POSTS_PER_ARM
    _measured(con, n, 100, start=0, arm="curiosity", exp=eid)
    _measured(con, n, 400, start=n, arm="story", exp=eid)
    out = learn.evaluate(con, eid)
    assert out["verdict"] == "arm_ahead:story" and out["confidence"] == "low"


def test_one_experiment_at_a_time_per_property(con):
    learn.create_experiment(con, "a", "feelings_messengers", "h", "hook_type",
                            ["curiosity", "story"])
    try:
        learn.create_experiment(con, "b", "feelings_messengers", "h",
                                "length_bucket", ["10-15", "20-35"])
    except ValueError as exc:
        assert "still running" in str(exc)
    else:
        raise AssertionError("a second live experiment was allowed")


def test_arms_are_assigned_in_balance(con):
    eid = learn.create_experiment(con, "a", "feelings_messengers", "h",
                                  "hook_type", ["curiosity", "story"])
    got = []
    for i in range(4):
        exp = learn.assign_arm(con, "feelings_messengers")
        got.append(exp[2])
        cid = make_content(con, topic="arm %d" % i)
        con.execute("UPDATE content SET experiment_id=?, arm=? WHERE id=?",
                    (eid, exp[2], cid))
    assert sorted(got) == ["curiosity", "curiosity", "story", "story"]


def test_a_sale_is_tracked_only_when_the_order_carries_a_known_code(
        con, tmp_path):
    cid = make_content(con, script=good_script(brief()))
    f = tmp_path / "payhip.csv"
    f.write_text(
        "date,product,quantity,total,utm_content\n"
        "2026-12-20,What History Buried,1,14.99,c%05d\n"
        "2026-12-21,What History Buried,2,29.98,\n"
        "2026-12-21,What History Buried,1,14.99,c99999\n"
        "2026-12-22,What History Buried,1,14.99,\n"
        "2026-12-22,What History Buried,1,14.99,\n" % cid, encoding="utf-8")
    out = commerce.import_sales(con, f, "payhip")
    # Two identical orders are two sales; a code no video carries proves nothing.
    assert out == {"added": 5, "tracked": 1, "skipped": 0}
    tracked = con.execute("SELECT * FROM sales WHERE attribution='tracked'"
                          ).fetchall()
    assert len(tracked) == 1 and tracked[0]["revenue_cents"] == 1499
    assert tracked[0]["content_id"] == cid
    assert tracked[0]["property_id"] == "black_genius_files"
    assert commerce.import_sales(con, f, "payhip")["added"] == 0  # no doubles
    row = [r for r in commerce.funnel(con, 3650)
           if r["property"] == "black_genius_files"][0]
    assert row["tracked_units"] == 1 and row["unattributed_units"] == 5


def test_a_network_outage_does_not_mark_every_link_dead(con, monkeypatch):
    import importlib
    import urllib.error
    import urllib.request
    real = importlib.import_module("publishing_engine.commerce")
    monkeypatch.undo()  # put the real link check back

    def down(*a, **k):
        raise urllib.error.URLError("no route")
    monkeypatch.setattr(urllib.request, "urlopen", down)
    out = real.link_check(con)
    assert out["recorded"] is False
    assert con.execute("SELECT COUNT(*) n FROM destinations WHERE last_status "
                       "IS NOT NULL").fetchone()["n"] == 0


def test_weekly_review_is_written_from_measured_posts(con):
    _measured(con, 3, [100, 200, 5000])
    path = learn.write_review(con, 30, "Weekly review")
    text = open(path, encoding="utf-8").read()
    assert "5,000" in text or "5000" in text
