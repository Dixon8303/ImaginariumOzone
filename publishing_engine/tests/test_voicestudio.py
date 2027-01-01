"""VoiceStudio, against a stand-in for its local API: only this machine,
only a cloned voice, and never another voice in its place."""

import io
import json
import math
import shutil
import socket
import struct
import subprocess
import sys
import threading
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from publishing_engine import (__main__ as cli, config, doctor, firstrun,
                               narrator, render, voicestudio)
from publishing_engine.jobs import Blocked, Retry

CLONE = {"voice_id": "vp_7c1", "name": "D Antione", "type": "profile"}
STOCK = {"voice_id": "alloy", "name": "Alloy", "type": "openai_alias"}


def _wav(words: int, pace: float = 2.5) -> bytes:
    rate, seconds = 44100, max(1.0, words / pace)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(
            struct.pack("<h", int(8000 * math.sin(i * 0.05)))
            for i in range(int(rate * seconds))))
    return buf.getvalue()


class _Studio(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, kind):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.seen.append(("GET", self.path, None))
        if self.path == "/v1/audio/voices":
            return self._send(200, json.dumps(
                {"voices": self.server.voices}).encode(), "application/json")
        self._send(404, b"{}", "application/json")

    def do_POST(self):
        body = json.loads(self.rfile.read(
            int(self.headers.get("Content-Length") or 0)) or b"{}")
        self.server.seen.append(("POST", self.path, body))
        if self.path != "/v1/audio/speech" or body.get(
                "response_format") != "wav":
            return self._send(400, b'{"error": "bad request"}',
                              "application/json")
        if self.server.refuse:
            return self._send(self.server.refuse, json.dumps({"error": {
                "message": "no such model"}}).encode(), "application/json")
        # Like some versions of the app: an unknown voice is spoken anyway,
        # in a stock voice. The engine must not rely on a refusal here.
        # Speed is the engine's own: here it bends a little, as a real one
        # may, so one step from a ratio does not land exactly.
        pace = self.server.base_wps * float(body.get("speed", 1.0)) ** \
            self.server.bend
        self._send(200, _wav(len(body.get("input", "").split()), pace),
                   "audio/wav")


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def studio(home, tmp_path, monkeypatch):
    server = HTTPServer(("127.0.0.1", 0), _Studio)
    server.voices, server.seen, server.refuse = [STOCK, CLONE], [], 0
    server.base_wps, server.bend = 2.5, 1.0
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("EAT_VOICESTUDIO_URL",
                       "http://127.0.0.1:%d" % server.server_port)
    monkeypatch.setenv("EAT_VOICESTUDIO_AUTOSTART", "0")
    monkeypatch.setenv("EAT_VOICESTUDIO_DATA_DIR", str(tmp_path / "vsdata"))
    monkeypatch.setenv("EAT_VOICE_CMD", "")
    monkeypatch.setenv("EAT_VOICE_PROVIDER", "")
    monkeypatch.setenv("EAT_VOICE_NAME", "")
    yield server
    server.shutdown()


def _settings():
    f = firstrun.settings_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("EAT_VOICE_CMD=\nEAT_ENGINE_PUBLISH_MODE=dry_run\n")
    return f


def _posts(server):
    return [(p, b) for m, p, b in server.seen if m == "POST"]


needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffprobe"),
                                  reason="ffmpeg is not installed")


@needs_ffmpeg
def test_the_one_cloned_voice_is_found_tested_and_saved(studio, capsys):
    settings = _settings()
    assert cli.main(["narrator", "use", "voicestudio", "--no-open"]) == 0
    said = capsys.readouterr().out
    assert "VoiceStudio voice: D Antione" in said and "The voice spoke" in said
    path, body = _posts(studio)[0]
    assert path == "/v1/audio/speech"
    assert body == {"model": "tts-1", "input": config.NARRATOR_TEST_LINE,
                    "voice": "vp_7c1", "response_format": "wav"}
    read = subprocess.run(
        ["bash", "-c", '. "$0"; printf "%s|%s" "$EAT_VOICE_PROVIDER" '
         '"$EAT_VOICE_NAME"', str(settings)],
        capture_output=True, text=True).stdout
    assert read == "voicestudio|vp_7c1"
    assert "EAT_ENGINE_PUBLISH_MODE=dry_run" in settings.read_text()
    assert narrator.describe()["source"] == "voicestudio"


def test_the_stock_voice_is_never_chosen_for_the_operator(studio, capsys):
    studio.voices = [STOCK]
    settings = _settings()
    before = settings.read_text()
    assert cli.main(["narrator", "use", "voicestudio", "--no-open"]) == 1
    said = capsys.readouterr().out
    assert "no saved voice yet" in said and "Nothing was changed" in said
    assert settings.read_text() == before and not _posts(studio)
    assert config.voice_provider() == ""


@needs_ffmpeg
def test_with_two_clones_the_operator_names_one(studio, capsys):
    other = {"voice_id": "vp_9aa", "name": "Narrator B", "type": "profile"}
    studio.voices = [STOCK, CLONE, other]
    settings = _settings()
    before = settings.read_text()
    assert cli.main(["narrator", "use", "voicestudio", "--no-open"]) == 1
    said = capsys.readouterr().out
    assert '--voice "D Antione"' in said and '--voice "Narrator B"' in said
    assert settings.read_text() == before and not _posts(studio)
    assert cli.main(["narrator", "use", "voicestudio", "--voice",
                     "narrator b", "--no-open"]) == 0
    assert config.voice_name() == "vp_9aa"
    assert cli.main(["narrator", "use", "voicestudio", "--voice", "Nobody",
                     "--no-open"]) == 1
    assert "no saved voice by that name" in capsys.readouterr().out
    assert config.voice_name() == "vp_9aa"


def test_only_a_voice_marked_as_a_saved_profile_counts(studio):
    studio.voices = [{"voice_id": "default", "name": "Default"},
                     {"voice_id": "nova", "name": "Nova",
                      "type": "openai_alias"},
                     {"voice_id": "vp_1", "name": "Mine", "type": "profile"}]
    assert [v["id"] for v in voicestudio.voices() if v["saved"]] == ["vp_1"]


def test_a_closed_app_blocks_the_render_and_no_other_voice_steps_in(
        home, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("EAT_VOICESTUDIO_URL",
                       "http://127.0.0.1:%d" % _free_port())
    monkeypatch.setenv("EAT_VOICESTUDIO_AUTOSTART", "0")
    monkeypatch.setenv("EAT_VOICESTUDIO_DATA_DIR", str(tmp_path / "none"))
    monkeypatch.setenv("EAT_VOICE_PROVIDER", "voicestudio")
    monkeypatch.setenv("EAT_VOICE_NAME", "vp_7c1")
    # A working command is set too: it must not be used in VoiceStudio's place.
    marker = tmp_path / "used"
    monkeypatch.setenv("EAT_VOICE_CMD", "touch %s # {text_file} {out_file}"
                       % marker)
    with pytest.raises(Blocked, match="VoiceStudio is not answering"):
        render.speak("One line.", tmp_path / "a.wav")
    assert not marker.exists() and not (tmp_path / "a.wav").exists()
    assert cli.main(["narrator", "test", "--no-open"]) == 1
    assert "THE VOICE DID NOT SPEAK" in capsys.readouterr().out
    line = [ln for ln in doctor.render_text(doctor.run()).splitlines()
            if "Narration voice" in ln][0]
    assert line.startswith("WARN") and "not answering" in line


def test_the_address_the_app_publishes_is_used_when_the_default_is_silent(
        studio, tmp_path, monkeypatch):
    real = config.voicestudio_url()
    data = tmp_path / "vsdata"
    data.mkdir()
    monkeypatch.setenv("EAT_VOICESTUDIO_URL",
                       "http://127.0.0.1:%d" % _free_port())
    assert voicestudio.find() == ""
    (data / "backend.json").write_text(json.dumps(
        {"port": int(real.rsplit(":", 1)[1])}))
    assert voicestudio.find() == real
    (data / "backend.json").write_text(json.dumps({"url": real + "/"}))
    assert voicestudio.find() == real
    # A published address that is not this machine is ignored.
    (data / "backend.json").write_text(json.dumps(
        {"url": "http://203.0.113.9:3900"}))
    assert voicestudio.find() == ""


def test_a_voicestudio_on_another_machine_is_refused_unasked(
        home, tmp_path, monkeypatch):
    monkeypatch.setenv("EAT_VOICESTUDIO_URL", "http://203.0.113.9:3900")
    monkeypatch.setenv("EAT_VOICESTUDIO_DATA_DIR", str(tmp_path / "none"))
    monkeypatch.setenv("EAT_VOICESTUDIO_AUTOSTART", "0")
    monkeypatch.setenv("EAT_VOICE_PROVIDER", "voicestudio")
    monkeypatch.setenv("EAT_VOICE_NAME", "vp_7c1")
    calls = []
    monkeypatch.setattr(voicestudio.urllib.request, "urlopen",
                        lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(
                            OSError("no network in tests")))
    with pytest.raises(Blocked, match="Only a VoiceStudio on this Mac"):
        render.speak("One line.", tmp_path / "a.wav")
    assert not calls  # the script never left the machine


def test_speed_is_passed_only_when_set_and_sane(studio, tmp_path, monkeypatch):
    monkeypatch.setenv("EAT_VOICE_PROVIDER", "voicestudio")
    monkeypatch.setenv("EAT_VOICE_NAME", "vp_7c1")
    render.speak("One plain line.", tmp_path / "a.wav")
    monkeypatch.setenv("EAT_VOICE_SPEED", "1.1")
    render.speak("One plain line.", tmp_path / "b.wav")
    monkeypatch.setenv("EAT_VOICE_SPEED", "9")
    render.speak("One plain line.", tmp_path / "c.wav")
    bodies = [b for _, b in _posts(studio)]
    assert "speed" not in bodies[0]
    assert bodies[1]["speed"] == 1.1
    assert "speed" not in bodies[2]
    assert (tmp_path / "a.wav").read_bytes()[:4] == b"RIFF"


def test_a_voice_deleted_in_the_app_is_never_replaced_by_a_stock_one(
        studio, tmp_path, monkeypatch):
    monkeypatch.setenv("EAT_VOICE_PROVIDER", "voicestudio")
    monkeypatch.setenv("EAT_VOICE_NAME", "vp_gone")
    with pytest.raises(Blocked, match="narrator use voicestudio"):
        render.speak("One line.", tmp_path / "a.wav")
    # The stand-in would have spoken it in a stock voice; it was never asked.
    assert not _posts(studio) and not (tmp_path / "a.wav").exists()
    monkeypatch.setenv("EAT_VOICE_NAME", "alloy")
    with pytest.raises(Blocked):
        render.speak("One line.", tmp_path / "b.wav")
    assert not _posts(studio)


def test_a_refusal_is_reported_in_the_apps_own_words(
        studio, tmp_path, monkeypatch):
    monkeypatch.setenv("EAT_VOICE_PROVIDER", "voicestudio")
    monkeypatch.setenv("EAT_VOICE_NAME", "vp_7c1")
    studio.refuse = 400
    with pytest.raises(Blocked, match="no such model"):
        render.speak("One line.", tmp_path / "a.wav")
    studio.refuse = 503
    with pytest.raises(Retry, match="could not speak the line yet"):
        render.speak("One line.", tmp_path / "a.wav")
    monkeypatch.setenv("EAT_VOICESTUDIO_MODEL", "omnivoice")
    studio.refuse = 0
    render.speak("One line.", tmp_path / "a.wav")
    assert _posts(studio)[-1][1]["model"] == "omnivoice"


@needs_ffmpeg
def test_setting_a_command_afterwards_takes_over_from_voicestudio(
        studio, tmp_path, capsys):
    _settings()
    assert cli.main(["narrator", "use", "voicestudio", "--no-open"]) == 0
    tool = tmp_path / "tool.py"
    tool.write_text(
        "import subprocess, sys\n"
        "subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',\n"
        "    'sine=frequency=200:duration=7', sys.argv[2]], check=True)\n")
    assert cli.main(["narrator", "set", '%s "%s" "{text_file}" "{out_file}"'
                     % (sys.executable, tool), "--no-open"]) == 0
    assert config.voice_provider() == "command"
    assert narrator.describe()["source"] == "command"


def test_the_voices_command_lists_what_the_app_has(studio, capsys):
    assert cli.main(["narrator", "voices"]) == 0
    said = capsys.readouterr().out
    assert "yours    D Antione" in said and "stock    Alloy" in said


def _speeds(server):
    return [b.get("speed") for _, b in _posts(server)
            if b["input"] == config.NARRATOR_PACE_PASSAGE]


@needs_ffmpeg
def test_a_fast_voice_is_slowed_until_its_measured_pace_matches(
        studio, capsys, monkeypatch):
    settings = _settings()
    studio.base_wps, studio.bend = 4.45, 0.8
    monkeypatch.setenv("EAT_VOICE_PROVIDER", "voicestudio")
    monkeypatch.setenv("EAT_VOICE_NAME", "vp_7c1")
    assert cli.main(["narrator", "tune", "--no-open"]) == 0
    said = capsys.readouterr().out
    speeds = _speeds(studio)
    assert speeds[0] == 1.0 and len(speeds) >= 2 and speeds[-1] < 0.6
    assert "speed 1.00: 4.4" in said and "Saved speed %.2f" % speeds[-1] in said
    read = subprocess.run(
        ["bash", "-c", '. "$0"; printf "%s" "$EAT_VOICE_SPEED"',
         str(settings)], capture_output=True, text=True).stdout
    assert read == "%.2f" % speeds[-1]
    # The saved speed is what a render now asks for, and the pace is right.
    out = narrator.test()
    assert not out["pace_off"]
    assert _posts(studio)[-1][1]["speed"] == speeds[-1]


@needs_ffmpeg
def test_a_voice_already_at_pace_is_left_alone(studio, capsys, monkeypatch):
    settings = _settings()
    before = settings.read_text()
    monkeypatch.setenv("EAT_VOICE_PROVIDER", "voicestudio")
    monkeypatch.setenv("EAT_VOICE_NAME", "vp_7c1")
    assert cli.main(["narrator", "tune", "--no-open"]) == 0
    assert "already speaks at that pace" in capsys.readouterr().out
    assert settings.read_text() == before and len(_speeds(studio)) == 1


@needs_ffmpeg
def test_a_voice_no_speed_can_fix_changes_nothing(studio, capsys, monkeypatch):
    settings = _settings()
    before = settings.read_text()
    studio.base_wps = 9.0   # the slowest allowed speed still leaves it fast
    monkeypatch.setenv("EAT_VOICE_PROVIDER", "voicestudio")
    monkeypatch.setenv("EAT_VOICE_NAME", "vp_7c1")
    monkeypatch.setenv("EAT_VOICE_SPEED", "")
    assert cli.main(["narrator", "tune", "--no-open"]) == 1
    said = capsys.readouterr().out
    assert "NOT SAVED" in said and "Nothing was changed" in said
    assert settings.read_text() == before
    assert config.voice_speed() == 0.0
    assert len(_speeds(studio)) <= config.NARRATOR_TUNE_ROUNDS


@needs_ffmpeg
def test_choosing_a_fast_voice_tunes_it_in_the_same_step(studio, capsys):
    settings = _settings()
    studio.base_wps = 4.45
    assert cli.main(["narrator", "use", "voicestudio", "--no-open"]) == 0
    said = capsys.readouterr().out
    assert "Matching the voice" in said and "Saved speed 0.56" in said
    assert "EAT_VOICE_SPEED=0.56" in settings.read_text()


def test_a_command_voice_is_not_tuned(home, monkeypatch, capsys):
    monkeypatch.setenv("EAT_VOICE_PROVIDER", "")
    monkeypatch.setenv("EAT_VOICE_CMD", "true {text_file} {out_file}")
    assert cli.main(["narrator", "tune", "--no-open"]) == 1
    assert "only set the speed of a VoiceStudio voice" in \
        capsys.readouterr().out
