"""The narration voice: tested before it is saved, and finished videos
re-voiced only while they are still the engine's to change."""

import shutil
import subprocess
import sys

import pytest

from publishing_engine import (__main__ as cli, config, creative, firstrun,
                               narrator, orchestrator, render)

from .test_pipeline import _run

pytest.importorskip("PIL")
pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"),
                                reason="ffmpeg is not installed")


def _settings(text="EAT_VOICE_CMD=\nEAT_ENGINE_PUBLISH_MODE=dry_run\n"):
    f = firstrun.settings_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    return f


def _tool(tmp_path, pitch=220, name="my voice.py"):
    """A stand-in for the operator's voice tool, in a folder with a space."""
    script = tmp_path / name
    script.write_text(
        "import subprocess, sys\n"
        "words = len(open(sys.argv[1], encoding='utf-8').read().split())\n"
        "subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',\n"
        "    'sine=frequency=%d:duration=%%.2f' %% max(1.0, words / 2.5),\n"
        "    '-ar', '44100', '-ac', '1', sys.argv[2]], check=True)\n" % pitch,
        encoding="utf-8")
    return '%s "%s" "{text_file}" "{out_file}"' % (sys.executable, script)


def test_the_test_says_which_voice_and_how_fast_it_speaks(home, voice):
    out = narrator.test()
    assert out["ok"] and out["source"] == "command"
    assert out["seconds"] > 1 and render.probe(out["file"])["audio"]
    assert abs(out["words_per_second"] - 2.6) < 0.3 and not out["pace_off"]


def test_a_slow_voice_is_reported(home, tmp_path, monkeypatch):
    slow = tmp_path / "slow.py"
    slow.write_text(
        "import subprocess, sys\n"
        "subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',\n"
        "    'sine=frequency=200:duration=20', sys.argv[2]], check=True)\n")
    monkeypatch.setenv("EAT_VOICE_CMD", '%s "%s" "{text_file}" "{out_file}"'
                       % (sys.executable, slow))
    out = narrator.test()
    assert out["ok"] and out["pace_off"]


def test_a_command_is_saved_only_after_it_speaks(home, tmp_path, capsys):
    settings = _settings()
    command = _tool(tmp_path)
    assert cli.main(["narrator", "set", command, "--voice", "d voice",
                     "--no-open"]) == 0
    said = capsys.readouterr().out
    assert "The voice spoke" in said and "Saved in" in said
    # The settings file is loaded by the shell: it must read back exactly,
    # quotes, braces and the space in the path included.
    read = subprocess.run(
        ["bash", "-c", '. "$0"; printf "%s|%s" "$EAT_VOICE_CMD" '
         '"$EAT_VOICE_NAME"', str(settings)],
        capture_output=True, text=True).stdout
    assert read == command + "|d voice"
    assert "EAT_ENGINE_PUBLISH_MODE=dry_run" in settings.read_text()


@pytest.mark.parametrize("command,why", [
    ("/no/such/tool {text_file} {out_file}", "NOT SAVED"),
    ("echo hello", "must contain {text_file} and {out_file}"),
    ("tool {text_file} {out_file} {speaker}", "brace the engine cannot fill"),
])
def test_a_command_that_does_not_speak_changes_nothing(home, monkeypatch,
                                                       capsys, command, why):
    monkeypatch.setenv("EAT_VOICE_CMD", "")
    settings = _settings()
    before = settings.read_text()
    assert cli.main(["narrator", "set", command, "--no-open"]) == 1
    said = capsys.readouterr().out
    assert why in said and "Nothing was changed" in said
    assert settings.read_text() == before
    assert config.voice_cmd() == ""


def test_the_voice_name_reaches_the_tool(home, tmp_path, monkeypatch):
    seen = tmp_path / "seen.txt"
    tool = tmp_path / "named.py"
    tool.write_text(
        "import subprocess, sys\n"
        "open(%r, 'w').write(sys.argv[3])\n"
        "subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',\n"
        "    'sine=frequency=200:duration=4', sys.argv[2]], check=True)\n"
        % str(seen))
    monkeypatch.setenv("EAT_VOICE_CMD", '%s "%s" "{text_file}" "{out_file}" '
                       '"{voice}"' % (sys.executable, tool))
    monkeypatch.setenv("EAT_VOICE_NAME", "d antione")
    assert narrator.test()["ok"] and seen.read_text() == "d antione"


def test_redo_renders_finished_videos_again_in_the_new_voice(
        con, claims, model, voice, tmp_path, monkeypatch):
    monkeypatch.setenv("EAT_ENGINE_DAILY_TARGET", "1")
    _run()
    c = con.execute("SELECT * FROM content").fetchone()
    assert c["state"] == "queued"
    assert con.execute("SELECT state FROM posts").fetchone()["state"] == "dry_run"
    first = render.probe(c["video_path"])["duration"]

    # A new voice that speaks faster: the second render must use it.
    fast = tmp_path / "fast.py"
    fast.write_text(
        "import subprocess, sys\n"
        "subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',\n"
        "    'sine=frequency=440:duration=1.0', '-ar', '44100', '-ac', '1',\n"
        "    sys.argv[2]], check=True)\n")
    monkeypatch.setenv("EAT_VOICE_CMD", '%s "%s" "{text_file}" "{out_file}"'
                       % (sys.executable, fast))
    out = narrator.redo(con)
    assert out["queued"] == [c["id"]] and not out["left"]
    kinds = _run()
    assert [k for k, s in kinds if s == "done"][:2] == ["render_video",
                                                        "quality_control"]
    again = con.execute("SELECT * FROM content").fetchone()
    assert render.probe(again["video_path"])["duration"] < first
    assert again["ai_generated"] == 1  # a cloned voice is still synthetic
    assert con.execute("SELECT COUNT(*) n FROM posts").fetchone()["n"] == 1


def test_redo_leaves_a_video_that_was_handed_over(con, claims, model, voice,
                                                  monkeypatch):
    monkeypatch.setenv("EAT_ENGINE_PUBLISH_MODE", "live")
    monkeypatch.setenv("EAT_ENGINE_DAILY_TARGET", "1")
    _run()
    c = con.execute("SELECT * FROM content").fetchone()
    assert con.execute("SELECT state FROM posts").fetchone()["state"] == "requested"
    out = narrator.redo(con)
    assert not out["queued"] and out["left"][0]["content"] == c["id"]
    assert con.execute("SELECT state FROM content").fetchone()["state"] == "queued"
    assert cli.main(["narrator", "redo"]) == 0


def test_a_video_stopped_at_the_render_checks_can_be_redone(
        con, claims, model, voice, monkeypatch):
    monkeypatch.setenv("EAT_ENGINE_DAILY_TARGET", "1")
    _run()
    c = con.execute("SELECT * FROM content").fetchone()
    # As after a re-render in a voice at the wrong pace: the length check
    # failed, and the video is no longer "ready".
    creative.set_state(con, c["id"], "render_failed", "duration in bucket")
    out = narrator.redo(con)
    assert out["queued"] == [c["id"]] and not out["left"]
    _run()
    assert con.execute("SELECT state FROM content").fetchone()["state"] == \
        "queued"
    assert con.execute("SELECT COUNT(*) n FROM posts").fetchone()["n"] == 1
