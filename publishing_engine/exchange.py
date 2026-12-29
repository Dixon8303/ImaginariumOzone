"""The exchange folder: how work crosses between this machine and whoever
holds the publishing connection.

The engine runs on the Mac. The Metricool connection that works on a free
plan lives in an agent's connector, not on the Mac. A synced folder (Google
Drive for desktop, for one) joins them without opening a port or paying for
an API:

    <exchange>/outbox/     engine writes: post_00012_tiktok.json + its .mp4
    <exchange>/receipts/   operator writes: what the publishing tool confirmed
    <exchange>/analytics/  operator writes: platform numbers
    <exchange>/trends/     operator writes: trend observations

Set EAT_ENGINE_EXCHANGE_DIR to turn it on. Unset, nothing here runs and the
local outbox in publishing_queue/ is the only hand-off.

A file that does not parse is left where it is and read again on the next
pass: a sync client may still be writing it. A file that parses but makes no
sense is moved to rejected/ with the reason logged.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from . import config, db

DIRS = ("outbox", "receipts", "analytics", "trends")


def root():
    raw = config.env("EAT_ENGINE_EXCHANGE_DIR")
    return Path(raw).expanduser() if raw else None


def ensure():
    base = root()
    if base is None:
        return None
    for d in DIRS:
        (base / d).mkdir(parents=True, exist_ok=True)
    return base


def push_request(request: dict, name: str) -> bool:
    """Copy a publishing request and its video to the outbox."""
    base = ensure()
    if base is None:
        return False
    out = base / "outbox"
    video = Path(request.get("video_path") or "")
    shared = dict(request)
    if video.exists():
        target = out / (Path(name).stem + video.suffix)
        shutil.copyfile(video, target)
        shared["video_file"] = target.name
    shared.pop("video_path", None)  # a path on this Mac means nothing elsewhere
    tmp = out / (name + ".part")
    tmp.write_text(db.j(shared), encoding="utf-8")
    tmp.rename(out / name)  # the request appears whole or not at all
    return True


def clear(post_id: int) -> None:
    base = root()
    if base is None:
        return
    for f in (base / "outbox").glob("post_%05d_*" % post_id):
        try:
            f.unlink()
        except OSError:
            pass


def _reject(con, f: Path, why: str) -> None:
    db.log_error(con, "exchange", "%s refused: %s" % (f.name, why))
    bad = f.parent / "rejected"
    bad.mkdir(exist_ok=True)
    f.rename(bad / f.name)


def pull(con) -> dict:
    """Take in everything the operator has left since the last pass."""
    out = {"receipts": 0, "refused": 0, "analytics": 0, "trends": 0}
    base = ensure()
    if base is None:
        return out
    from . import publish  # late: publish imports this module
    for f in sorted((base / "receipts").glob("*.json")):
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue  # possibly still syncing
        try:
            if not isinstance(r, dict) or not isinstance(r.get("post"), int):
                raise ValueError("a receipt needs the post number")
            publish.receipt(con, r["post"], str(r.get("id", "")),
                            str(r.get("state", "scheduled")),
                            str(r.get("note", "")))
        except ValueError as exc:
            out["refused"] += 1
            _reject(con, f, str(exc))
            continue
        out["receipts"] += 1
        done = base / "receipts" / "recorded"
        done.mkdir(exist_ok=True)
        f.rename(done / f.name)
    for src, inbox, key in (("analytics", "analytics/inbox", "analytics"),
                            ("trends", "trend_intelligence/inbox", "trends")):
        for f in sorted((base / src).glob("*.json")):
            try:
                json.loads(f.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                continue
            shutil.move(str(f), str(config.path(inbox) / f.name))
            out[key] += 1
    return out
