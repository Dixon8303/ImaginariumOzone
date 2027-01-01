"""VoiceStudio: the operator's voice-cloning app, spoken to over its own
local API.

VoiceStudio runs on the Mac and serves an OpenAI-shaped speech API on the
loopback address (its documented default is port 3900; newer versions also
write the address they are really using to backend.json in the app's data
folder). Two routes are used, and nothing else:

    GET  /v1/audio/voices    the voices; the operator's are type "profile"
    POST /v1/audio/speech    one line of speech, returned as WAV

Rules this module keeps:

- Only a VoiceStudio on this machine. A script is unpublished writing, and a
  remote backend would need a key; neither leaves the Mac from here.
- Only a voice the operator saved in the app (a voice profile). The engine's
  stock voices and the OpenAI alias names are never chosen for them, and
  every line first confirms the saved voice is still there: some versions of
  the app answer an unknown voice in a stock one instead of refusing.
- No silent fallback. When VoiceStudio cannot be reached the render waits and
  says why; it never quietly narrates in the Mac's built-in voice.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import config
from .jobs import Blocked, Retry

LOOPBACK = ("127.0.0.1", "localhost", "::1")
VOICES = "/v1/audio/voices"
SPEECH = "/v1/audio/speech"


def _loopback(url: str) -> bool:
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        return False
    return host in LOOPBACK


def _published_url() -> str:
    """The address the app says it is using, from backend.json. '' when the
    file is missing, unreadable or names anything but this machine."""
    f = Path(config.voicestudio_data_dir()) / "backend.json"
    try:
        data = json.loads(f.read_text("utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    for key in ("url", "base_url", "backend_url", "address"):
        v = data.get(key)
        if isinstance(v, str) and v.startswith("http") and _loopback(v):
            return v.rstrip("/")
    port = data.get("port")
    if isinstance(port, int) and 0 < port < 65536:
        return "http://127.0.0.1:%d" % port
    return ""


def candidates() -> list:
    out = []
    for url in (config.voicestudio_url(), _published_url()):
        url = (url or "").rstrip("/")
        if url and url not in out:
            out.append(url)
    return out


def _get_voices(url: str, timeout: float):
    req = urllib.request.Request(url + VOICES,
                                 headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        data = json.loads(res.read().decode("utf-8", "replace"))
    rows = data.get("voices") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("no voice list in the answer")
    return [v for v in rows if isinstance(v, dict) and v.get("voice_id")]


def find(timeout: float = None) -> str:
    """The base URL of a VoiceStudio that answers, or ''."""
    timeout = timeout or config.VOICESTUDIO_PROBE_TIMEOUT_SEC
    for url in candidates():
        if not _loopback(url):
            continue
        try:
            _get_voices(url, timeout)
            return url
        except (OSError, ValueError):
            continue
    return ""


def start() -> bool:
    """Open the app in the background, as the Dock would, and wait for its
    backend. macOS only; does nothing when autostart is off."""
    if not config.voicestudio_autostart() or sys.platform != "darwin":
        return False
    if not shutil.which("open"):
        return False
    subprocess.run(["open", "-g", "-a", config.voicestudio_app()],
                   capture_output=True, check=False)
    deadline = time.time() + config.VOICESTUDIO_START_WAIT_SEC
    while time.time() < deadline:
        if find():
            return True
        time.sleep(3)
    return False


def ready() -> str:
    """A base URL that answers, starting the app if it is closed."""
    bad = [u for u in candidates() if not _loopback(u)]
    if bad:
        raise Blocked("VoiceStudio is set to %s. Only a VoiceStudio on this "
                      "Mac is used; clear EAT_VOICESTUDIO_URL." % bad[0])
    url = find()
    if url or (start() and find()):
        return url or find()
    raise Blocked("VoiceStudio is not answering on this Mac. Open the "
                  "VoiceStudio app and leave it running; the engine asked "
                  "at: %s" % ", ".join(candidates()))


def voices(url: str = "") -> list:
    """Every voice the app lists: [{"id", "name", "saved"}]."""
    rows = _get_voices(url or ready(), config.VOICESTUDIO_PROBE_TIMEOUT_SEC * 3)
    return [{"id": str(v["voice_id"]),
             "name": str(v.get("name") or v["voice_id"]),
             "saved": v.get("type") == "profile"} for v in rows]


def choose(wanted: str = "", url: str = "") -> dict:
    """Which saved voice to use. {"status": "ok", "voice": {...}} when it is
    unambiguous; otherwise "none", "choose" or "unknown" with the choices."""
    clones = [v for v in voices(url) if v["saved"]]
    if wanted:
        low = wanted.strip().lower()
        hit = [v for v in clones if v["id"].lower() == low] or \
              [v for v in clones if v["name"].strip().lower() == low]
        if len(hit) == 1:
            return {"status": "ok", "voice": hit[0], "clones": clones}
        return {"status": "unknown", "clones": clones}
    if not clones:
        return {"status": "none", "clones": []}
    if len(clones) == 1:
        return {"status": "ok", "voice": clones[0], "clones": clones}
    return {"status": "choose", "clones": clones}


def speak(text: str, out_wav: Path, voice: str = "") -> bool:
    """One line of speech in the chosen saved voice, written as a WAV."""
    voice = voice or config.voice_name()
    if not voice:
        raise Blocked("no VoiceStudio voice is chosen; run: narrator use "
                      "voicestudio")
    url = ready()
    try:
        known = [v["id"] for v in voices(url) if v["saved"]]
    except (OSError, ValueError) as exc:
        raise Retry("VoiceStudio stopped answering: %s" % exc)
    if voice not in known:
        raise Blocked("VoiceStudio has no saved voice %r any more. Choose one "
                      "again: narrator use voicestudio" % voice)
    body = {"model": config.voicestudio_model(), "input": text,
            "voice": voice,
            "response_format": config.VOICESTUDIO_OUTPUT_FORMAT}
    speed = config.voice_speed()
    if speed:
        body["speed"] = speed
    req = urllib.request.Request(
        url + SPEECH, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(
                req, timeout=config.VOICE_TIMEOUT_SEC) as res:
            audio = res.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        if exc.code in (429, 500, 502, 503, 504):
            raise Retry("VoiceStudio could not speak the line yet (HTTP %d): "
                        "%s" % (exc.code, detail))
        raise Blocked("VoiceStudio refused the line (HTTP %d): %s"
                      % (exc.code, detail))
    except OSError as exc:
        raise Retry("VoiceStudio stopped answering while speaking: %s" % exc)
    if len(audio) < 1000 or audio[:4] != b"RIFF":
        raise Retry("VoiceStudio answered with no usable audio (%d bytes)"
                    % len(audio))
    tmp = out_wav.with_suffix(out_wav.suffix + ".part")
    tmp.write_bytes(audio)
    tmp.replace(out_wav)
    return True
