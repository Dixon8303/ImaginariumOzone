"""Model access for every role.

One client for any OpenAI-compatible endpoint, which is how the local MLX
server is reached. A failed call raises `jobs.Retry`; no caller ever invents
a result when the model is down.

The `stub` provider exists for tests and for a first dry run with no model.
Everything it returns is marked `"stub": true`, the mark is stored on the
content row, and the publisher refuses to send stub content anywhere.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from . import config
from .jobs import Retry

_model_cache = {}


def _http_json(url: str, body=None, headers=None, timeout: int = 60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={
        "content-type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def served_model(cfg: dict) -> str:
    """The configured model, or the first one the server reports."""
    if cfg["model"]:
        return cfg["model"]
    base = cfg["base_url"].rstrip("/")
    if base not in _model_cache:
        data = _http_json(base + "/models", timeout=15)
        items = data.get("data") or []
        if not items:
            raise Retry("model server lists no models")
        _model_cache[base] = items[0].get("id", "")
    return _model_cache[base]


def extract_json(text: str):
    """Pull the first JSON object or array out of a model reply."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    fenced = re.search(r"```(?:json)?\s*(.+?)```", text, flags=re.S)
    if fenced:
        text = fenced.group(1)
    start = min([i for i in (text.find("{"), text.find("[")) if i >= 0],
                default=-1)
    if start < 0:
        raise ValueError("no JSON in model reply")
    decoder = json.JSONDecoder()
    value, _ = decoder.raw_decode(text[start:])
    return value


def complete(system: str, user: str, cfg: dict = None, temperature: float = 0.7,
             max_tokens: int = 1800) -> str:
    cfg = cfg or config.llm()
    if cfg["provider"] == "stub":
        raise RuntimeError("the stub provider answers through complete_json only")
    headers = {}
    if cfg["api_key"]:
        headers["authorization"] = "Bearer " + cfg["api_key"]
    try:
        data = _http_json(cfg["base_url"].rstrip("/") + "/chat/completions", {
            "model": served_model(cfg),
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }, headers, cfg["timeout"])
        return data["choices"][0]["message"]["content"]
    except (urllib.error.URLError, OSError, KeyError, IndexError, ValueError) as exc:
        raise Retry("model call failed: %s" % exc)


def complete_json(system: str, user: str, cfg: dict = None, task: str = "",
                  temperature: float = 0.7, max_tokens: int = 1800):
    """Ask for JSON. One repair attempt, then Retry. Returns (value, is_stub)."""
    cfg = cfg or config.llm()
    if cfg["provider"] == "stub":
        return _stub(task, user), True
    reply = complete(system, user, cfg, temperature, max_tokens)
    try:
        return extract_json(reply), False
    except ValueError:
        reply = complete(
            system,
            user + "\n\nYour last reply was not valid JSON. Reply with the "
                   "JSON only, no commentary.", cfg, 0.2, max_tokens)
        try:
            return extract_json(reply), False
        except ValueError as exc:
            raise Retry("model did not return JSON: %s" % exc)


# --- stub -------------------------------------------------------------------

def _stub(task: str, user: str):
    """Deterministic sample output. Never publishable."""
    topic = "sample topic"
    m = re.search(r"TOPIC:\s*(.+)", user)
    if m:
        topic = m.group(1).strip()
    if task == "relevance":
        return {"stub": True, "audience_overlap": 4, "book_relevance": 4,
                "trend_momentum": 3, "creative_originality": 3,
                "production_feasibility": 4, "conversion_potential": 3,
                "why": "SAMPLE relevance rating for: " + topic}
    if task == "hooks":
        return {"stub": True, "hooks": [
            {"type": "curiosity", "hook": "SAMPLE: nobody told you this about "
             + topic, "first_frame_text": "Nobody told you",
             "first_frame_visual": "SAMPLE close shot of a closed book"},
            {"type": "story", "hook": "SAMPLE: it started on an ordinary day",
             "first_frame_text": "An ordinary day",
             "first_frame_visual": "SAMPLE empty chair by a window"},
            {"type": "intellectual", "hook": "SAMPLE: the usual answer is wrong",
             "first_frame_text": "The usual answer",
             "first_frame_visual": "SAMPLE crossed-out sentence on paper"},
        ], "chosen": 0, "why": "SAMPLE choice"}
    if task == "script" and re.search(r"Length \d+ to (\d+) seconds", user) \
            and int(re.search(r"Length \d+ to (\d+) seconds", user).group(1)) <= 15:
        lines = (("hook", "SAMPLE nobody told you this.", "Nobody told you"),
                 ("development", "SAMPLE here is the plain situation.",
                  "The situation"),
                 ("escalation", "SAMPLE then one detail changes it.",
                  "One detail"),
                 ("payoff", "SAMPLE this is the promised payoff.", "The payoff"),
                 ("conversion", "SAMPLE follow for the next part.",
                  "Follow for part two"))
        return {"stub": True, "concept": "SAMPLE concept about " + topic,
                "viewer": "SAMPLE viewer", "hook": "SAMPLE: nobody told you",
                "first_frame": {"text": "Nobody told you",
                                "visual": "SAMPLE close shot of a closed book"},
                "beats": [{"role": r, "seconds": 2, "narration": n,
                           "on_screen": o, "visual": "SAMPLE plate"}
                          for r, n, o in lines],
                "audio": "narration, no music", "cta": "Follow for the next part",
                "caption": "SAMPLE caption about " + topic,
                "hashtags": ["sample"], "quotes": [], "assertions": []}
    if task == "script":
        return {"stub": True, "concept": "SAMPLE concept about " + topic,
                "viewer": "SAMPLE viewer", "hook": "SAMPLE: nobody told you "
                "this about " + topic,
                "first_frame": {"text": "Nobody told you",
                                "visual": "SAMPLE close shot of a closed book"},
                "beats": [
                    {"role": "hook", "seconds": 4, "narration":
                     "SAMPLE nobody told you this about " + topic + ".",
                     "on_screen": "Nobody told you", "visual": "SAMPLE book"},
                    {"role": "development", "seconds": 8, "narration":
                     "SAMPLE here is the situation in two plain sentences. "
                     "It builds on what the viewer already knows.",
                     "on_screen": "The situation", "visual": "SAMPLE page"},
                    {"role": "escalation", "seconds": 7, "narration":
                     "SAMPLE and then one detail changes how it reads.",
                     "on_screen": "One detail", "visual": "SAMPLE detail"},
                    {"role": "payoff", "seconds": 6, "narration":
                     "SAMPLE this is the payoff the hook promised.",
                     "on_screen": "The payoff", "visual": "SAMPLE reveal"},
                    {"role": "conversion", "seconds": 4, "narration":
                     "SAMPLE follow for the next part.",
                     "on_screen": "Follow for part two",
                     "visual": "SAMPLE cover"},
                ],
                "audio": "narration, no music", "cta": "Follow for the next part",
                "caption": "SAMPLE caption about " + topic,
                "hashtags": ["sample"], "quotes": [], "assertions": []}
    if task == "inspect":
        return {"stub": True, "hook_first_frame": 16, "audience_relevance": 12,
                "story_retention": 12, "originality": 7,
                "voice_authenticity": 8, "visual_quality": 8,
                "shareability": 7, "commercial_relevance": 8,
                "notes": "SAMPLE inspection"}
    if task == "voice":
        return {"stub": True, "personality": "SAMPLE voice summary",
                "humor": "SAMPLE", "point_of_view": "SAMPLE",
                "avoid": ["SAMPLE phrase"]}
    if task == "comment":
        return {"stub": True, "kind": "question"}
    return {"stub": True}
