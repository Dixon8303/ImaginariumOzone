"""The one-command first run."""

import json
import plistlib
import shutil
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from publishing_engine import config, firstrun
from publishing_engine.__main__ import main


@pytest.fixture
def server():
    """A local address that lists one model, the OpenAI way."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            ok = self.path == "/v1/models"
            body = json.dumps({"data": [{"id": "local-model"}]} if ok else {})
            self.send_response(200 if ok else 404)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *a):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_address[1]
    httpd.shutdown()


@pytest.fixture
def agents(tmp_path, monkeypatch):
    folder = tmp_path / "LaunchAgents"
    folder.mkdir()
    monkeypatch.setattr(firstrun, "launch_agents_dir", lambda: folder)
    monkeypatch.setattr(config, "MODEL_PORT_CANDIDATES", ())

    def add(name, args):
        with open(folder / name, "wb") as fh:
            plistlib.dump({"Label": name, "ProgramArguments": args}, fh)
    return add


def _settings(home, url):
    path = home / "system_config" / "engine.env"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("EAT_ENGINE_TZ=America/Los_Angeles\n"
                    "EAT_LLM_BASE_URL=%s\nEAT_LLM_API_KEY=\n" % url)
    return path


def test_ports_come_from_the_model_launch_agents_and_never_ollama(agents):
    agents("ai.eat.mlx-server.plist", ["python", "-m", "server", "--port", "9123"])
    agents("ai.eat.mlx-second.plist", ["server", "--port=9124"])
    agents("sh.brew.ollama.plist", ["ollama", "serve", "--port", "9999"])
    agents("ai.eat.mlx-old.plist", ["server", "--port", "11434"])
    assert firstrun.candidate_ports() == [9124, 9123]


def test_a_wrong_address_is_found_and_the_settings_file_corrected(
        home, server, agents, monkeypatch):
    monkeypatch.setenv("EAT_LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("EAT_LLM_BASE_URL", "http://127.0.0.1:9/v1")
    path = _settings(home, "http://127.0.0.1:9/v1")
    agents("ai.eat.mlx-server.plist", ["server", "--port", str(server)])

    got = firstrun.ensure_model()

    good = "http://127.0.0.1:%d/v1" % server
    assert got["ok"] and got["address"] == good and got["model"] == "local-model"
    assert config.llm()["base_url"] == good
    assert path.read_text().splitlines() == [
        "EAT_ENGINE_TZ=America/Los_Angeles",
        "EAT_LLM_BASE_URL=" + good, "EAT_LLM_API_KEY="]
    copy = path.with_name("engine.env.before-first-run")
    assert "127.0.0.1:9/v1" in copy.read_text()


def test_a_working_address_is_left_alone(home, server, agents, monkeypatch):
    good = "http://127.0.0.1:%d/v1" % server
    monkeypatch.setenv("EAT_LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("EAT_LLM_BASE_URL", good)
    path = _settings(home, good)
    before = path.read_text()
    got = firstrun.ensure_model()
    assert got["ok"] and "changed_from" not in got
    assert path.read_text() == before
    assert not path.with_name("engine.env.before-first-run").exists()


def test_no_model_stops_before_any_work(home, agents, monkeypatch, capsys):
    monkeypatch.setenv("EAT_LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("EAT_LLM_BASE_URL", "http://127.0.0.1:9/v1")
    assert main(["first-run", "--no-open"]) == 1
    said = capsys.readouterr().out
    assert "cannot reach your language model" in said
    assert "Nothing was written, rendered or sent." in said
    assert not (home / "agent_memory" / "engine.sqlite").exists()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not installed")
def test_first_run_makes_a_video_and_sends_nothing(con, model, voice, capsys):
    pytest.importorskip("PIL")
    assert main(["first-run", "--no-open"]) == 0
    said = capsys.readouterr().out
    assert "VIDEOS MADE" in said and "The Feelings Messengers" in said
    assert "Publish mode: dry_run. Nothing was sent anywhere." in said
    assert not list(config.path("publishing_queue").glob("post_*.json"))
    row = con.execute("SELECT video_path FROM content WHERE video_path != ''"
                      ).fetchone()
    assert row and row["video_path"] in said


def test_the_kill_switch_is_respected(con, capsys):
    config.kill_switch().parent.mkdir(parents=True, exist_ok=True)
    config.kill_switch().write_text("stop")
    assert main(["first-run", "--no-open"]) == 1
    assert "disabled" in capsys.readouterr().out


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not installed")
def test_a_second_try_plans_fresh_work_after_every_script_was_stopped(
        con, model, voice, monkeypatch, capsys):
    pytest.importorskip("PIL")
    from publishing_engine import llm
    working = llm.complete_json

    def strict(system, user, cfg=None, task="", **kw):
        out, stub = working(system, user, cfg=cfg, task=task, **kw)
        if task == "inspect":
            out = dict(out, unsupported=["An invented credential."])
        return out, stub
    monkeypatch.setattr(llm, "complete_json", strict)
    assert main(["first-run", "--no-open"]) == 1
    first = capsys.readouterr().out
    assert "NO VIDEO YET" in first and "Stopped:" in first
    stopped = con.execute("SELECT COUNT(*) n FROM content").fetchone()["n"]
    assert stopped and not con.execute(
        "SELECT 1 FROM content WHERE state != 'rejected'").fetchone()

    monkeypatch.setattr(llm, "complete_json", working)
    assert main(["first-run", "--no-open"]) == 0
    second = capsys.readouterr().out
    assert "VIDEOS MADE" in second
    assert "Stopped:" not in second          # the first run's are not repeated
    assert con.execute("SELECT COUNT(*) n FROM content").fetchone()["n"] > stopped
