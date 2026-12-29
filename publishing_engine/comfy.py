"""Optional ComfyUI adapter for generated plates.

Off unless EAT_COMFY_ENABLED=1. ComfyUI is shared with the BGF production
line, so this adapter is a polite guest: it adds nothing while the queue
holds anyone else's work, sends one image at a time, and gives up quietly
(the renderer then falls back to stock images or a typographic plate).

A workflow is the operator's own exported API-format JSON, saved as
`system_config/comfy_workflows/<property>.json`, with the text
`{{PROMPT}}` where the positive prompt goes and `{{SEED}}` where the seed
goes. The engine ships no workflow of its own: it uses the models and
settings the operator has already verified.

Not yet exercised against the production Mac. `doctor` reports whether the
server answers and whether a workflow file exists for each property.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import config, db

CLIENT_ID = "eat-publishing-engine"


def enabled() -> bool:
    return config.env("EAT_COMFY_ENABLED") == "1"


def _get(path: str, timeout: int = 10):
    with urllib.request.urlopen(config.comfy_url() + path, timeout=timeout) as r:
        return r.read()


def alive() -> bool:
    try:
        _get("/system_stats", 5)
        return True
    except (urllib.error.URLError, OSError):
        return False


def queue_depth() -> int:
    data = json.loads(_get("/queue"))
    return len(data.get("queue_running", [])) + len(data.get("queue_pending", []))


def workflow_path(property_id: str) -> Path:
    return config.path("system_config") / "comfy_workflows" / (property_id + ".json")


def generate(con, property_id: str, prompt: str, seed: int, out: Path,
             wait_sec: int = 600):
    """One image, or None. Never raises: generated plates are a preference."""
    wf_file = workflow_path(property_id)
    if not prompt.strip() or not wf_file.exists():
        return None
    try:
        if queue_depth() > config.COMFY_MAX_FOREIGN_QUEUE:
            return None
        text = wf_file.read_text(encoding="utf-8")
        text = text.replace("{{PROMPT}}", json.dumps(prompt)[1:-1])
        text = text.replace('"{{SEED}}"', str(seed)).replace("{{SEED}}", str(seed))
        body = json.dumps({"prompt": json.loads(text),
                           "client_id": CLIENT_ID}).encode()
        req = urllib.request.Request(config.comfy_url() + "/prompt", data=body,
                                     headers={"content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            prompt_id = json.loads(r.read())["prompt_id"]
        deadline = time.time() + wait_sec
        while time.time() < deadline:
            hist = json.loads(_get("/history/" + prompt_id))
            entry = hist.get(prompt_id)
            if entry:
                for node in entry.get("outputs", {}).values():
                    for img in node.get("images", []):
                        q = urllib.parse.urlencode({
                            "filename": img["filename"],
                            "subfolder": img.get("subfolder", ""),
                            "type": img.get("type", "output")})
                        out.write_bytes(_get("/view?" + q, 60))
                        return out
                return None
            time.sleep(4)
    except Exception as exc:  # any failure here is recorded and survived
        db.log_error(con, "comfy.generate", "%s: %s" % (property_id, exc))
    return None
