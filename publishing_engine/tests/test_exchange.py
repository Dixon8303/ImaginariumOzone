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


# --- connecting the folder, and the review copies ---------------------------

def _drive(tmp_path, monkeypatch, accounts=("one@example.com",)):
    monkeypatch.setattr(exchange.Path, "home", lambda: tmp_path)
    roots = []
    for a in accounts:
        r = tmp_path / "Library" / "CloudStorage" / ("GoogleDrive-" + a) / "My Drive"
        r.mkdir(parents=True)
        roots.append(r)
    return roots


def test_connect_finds_the_one_drive_on_the_mac(tmp_path, monkeypatch):
    root = _drive(tmp_path, monkeypatch)[0]
    found = exchange.choose()
    assert found == {"status": "ok", "found_existing": False,
                     "folder": str(root / config.EXCHANGE_FOLDER_NAME)}


def test_connect_without_a_drive_changes_nothing(home, tmp_path, monkeypatch,
                                                 capsys):
    from publishing_engine import __main__ as cli
    monkeypatch.setattr(exchange.Path, "home", lambda: tmp_path)
    assert cli.main(["exchange", "connect"]) == 1
    assert "Nothing was changed" in capsys.readouterr().out
    assert exchange.root() is None


def test_with_two_accounts_the_one_holding_the_folder_wins(tmp_path,
                                                           monkeypatch):
    a, b = _drive(tmp_path, monkeypatch, ("a@example.com", "b@example.com"))
    assert exchange.choose()["status"] == "choose"  # no way to tell: ask
    (b / config.EXCHANGE_FOLDER_NAME).mkdir()
    found = exchange.choose()
    assert found["status"] == "ok" and found["found_existing"]
    assert found["folder"] == str(b / config.EXCHANGE_FOLDER_NAME)


def test_connect_saves_a_path_with_a_space_so_the_shell_can_read_it(
        con, home, tmp_path, monkeypatch, capsys):
    import subprocess
    from publishing_engine import __main__ as cli, firstrun
    root = _drive(tmp_path, monkeypatch)[0]
    settings = firstrun.settings_file()
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text("EAT_ENGINE_EXCHANGE_DIR=\nEAT_ENGINE_PUBLISH_MODE=dry_run\n")
    cid = _ready(con, tmp_path)[0]
    assert cli.main(["exchange", "connect"]) == 0
    folder = root / config.EXCHANGE_FOLDER_NAME
    read = subprocess.run(
        ["bash", "-c", '. "$0"; printf %s "$EAT_ENGINE_EXCHANGE_DIR"',
         str(settings)], capture_output=True, text=True).stdout
    assert read == str(folder)  # "My Drive" has a space in it
    assert "EAT_ENGINE_PUBLISH_MODE=dry_run" in settings.read_text()
    assert (settings.parent / (settings.name + ".before-first-run")).exists()
    # What was already made is there to watch, and nothing is a request.
    assert (folder / "review" / ("content_%05d.mp4" % cid)).exists()
    assert not list((folder / "outbox").iterdir())
    assert "copied to review/ there: 1" in capsys.readouterr().out


def test_a_finished_video_gets_a_review_copy_in_a_rehearsal(
        con, tmp_path, shared, monkeypatch):
    monkeypatch.setenv("EAT_ENGINE_PUBLISH_MODE", "dry_run")
    cid = _ready(con, tmp_path)[0]
    assert exchange.push_review(con, cid)
    card = (shared / "review" / ("content_%05d.txt" % cid)).read_text()
    assert "Score: 85 of 100" in card and "WHAT IS SAID" in card
    assert "Nothing here is sent anywhere" in card
    assert str(tmp_path) not in card  # no path from this machine leaves it
    assert not list((shared / "outbox").iterdir())


def test_a_sample_video_says_so_on_its_card(con, tmp_path, shared):
    cid = _ready(con, tmp_path, stub=1)[0]
    exchange.push_review(con, cid)
    assert "SAMPLE" in (shared / "review" /
                        ("content_%05d.txt" % cid)).read_text()


def test_the_review_folder_keeps_only_the_newest(con, tmp_path, shared,
                                                 monkeypatch):
    monkeypatch.setattr(config, "REVIEW_KEEP", 2)
    ids = _ready(con, tmp_path, n=3)
    assert exchange.catch_up(con) == 2
    for cid in ids:
        exchange.push_review(con, cid)
    kept = sorted(p.name for p in (shared / "review").iterdir())
    assert kept == ["content_%05d%s" % (c, s) for c in ids[1:]
                    for s in (".mp4", ".txt")]
    assert all((tmp_path / n).exists() for n in
               [p.name for p in tmp_path.glob("v*.mp4")])  # originals stay


def test_quality_control_makes_the_review_copy_and_survives_a_missing_drive(
        con, tmp_path, shared, monkeypatch):
    from publishing_engine import render
    cid = _ready(con, tmp_path)[0]
    monkeypatch.setattr(render, "quality_control",
                        lambda con, c: {"content": c, "ready": True})
    out = orchestrator.h_quality_control(con, {"content": cid})
    assert out["review_copy"] is True

    def away(*a, **k):
        raise OSError("drive is not mounted")
    monkeypatch.setattr(exchange, "push_review", away)
    out = orchestrator.h_quality_control(con, {"content": cid})
    assert out["ready"] and "review_copy" not in out
    assert con.execute("SELECT COUNT(*) n FROM errors WHERE message LIKE "
                       "'%review copy%'").fetchone()["n"] == 1
