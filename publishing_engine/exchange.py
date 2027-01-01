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
    <exchange>/review/     engine writes: every finished video and a card
                           saying what it is, in any publish mode, so it can
                           be watched from a phone. Nothing reads this folder
                           back, and nothing in it is a request to publish.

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

DIRS = ("outbox", "receipts", "analytics", "trends", "review")
REVIEWABLE = ("ready", "queued", "published")


def root():
    raw = config.env("EAT_ENGINE_EXCHANGE_DIR")
    return Path(raw).expanduser() if raw else None


def drive_roots() -> list:
    """Every "My Drive" that Google Drive for desktop keeps on this Mac."""
    found = []
    for pattern in config.DRIVE_ROOT_PATTERNS:
        found += sorted(p for p in Path.home().glob(pattern) if p.is_dir())
    return found


def choose(path: str = "") -> dict:
    """Where the exchange folder should live. Nothing is created or saved
    here; the answer says what was found and, when it is unambiguous, which
    folder to use.

    With several Google accounts on the Mac, the one that already holds the
    exchange folder wins: that is the account the publishing agent created
    it in.
    """
    name = config.EXCHANGE_FOLDER_NAME
    if path:
        return {"status": "ok", "folder": str(Path(path).expanduser())}
    roots = drive_roots()
    if not roots:
        return {"status": "no_drive", "roots": []}
    holding = [r for r in roots if (r / name).is_dir()]
    if len(holding) == 1:
        return {"status": "ok", "folder": str(holding[0] / name),
                "found_existing": True}
    if len(roots) == 1 and not holding:
        return {"status": "ok", "folder": str(roots[0] / name),
                "found_existing": False}
    return {"status": "choose", "roots": [str(r / name) for r in roots]}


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


def _card(con, c) -> str:
    """What a finished video is, in plain text a phone can open."""
    from . import publish  # late: publish imports this module
    script = db.unj(c["script"], {})
    prop = con.execute("SELECT name FROM properties WHERE id=?",
                       (c["property_id"],)).fetchone()
    said = [" ".join(str(b.get("narration", "")).split())
            for b in script.get("beats", []) if isinstance(b, dict)]
    lines = [
        "%s, video %d" % (prop["name"] if prop else c["property_id"], c["id"]),
        "Score: %s of 100 (%d to pass)" % (c["score"], config.PUBLISH_THRESHOLD),
        "Length slot: %s seconds" % c["length_bucket"],
    ]
    if c["stub"]:
        lines.append("SAMPLE: written by the test model. It cannot be "
                     "published.")
    lines += ["", "WHAT IS SAID", ""] + [s for s in said if s]
    lines += ["", "CAPTION", "", publish.caption_for(
        con, c, publish.networks()[0])]
    lines += ["", "This folder is for watching. Nothing here is sent "
              "anywhere, and deleting a file here changes nothing."]
    return "\n".join(lines) + "\n"


def push_review(con, content_id: int) -> bool:
    """Copy one finished video and its card to the review folder, then keep
    only the newest config.REVIEW_KEEP. True when a copy was made."""
    base = ensure()
    if base is None:
        return False
    c = con.execute("SELECT * FROM content WHERE id=?",
                    (content_id,)).fetchone()
    if c is None or not c["video_path"]:
        return False
    video = Path(c["video_path"])
    if not video.is_file():
        return False
    out = base / "review"
    stem = "content_%05d" % content_id
    target = out / (stem + video.suffix)
    tmp = out / (stem + video.suffix + ".part")
    shutil.copyfile(video, tmp)
    tmp.replace(target)  # the video appears whole or not at all
    (out / (stem + ".txt")).write_text(_card(con, c), encoding="utf-8")
    videos = sorted(p for p in out.glob("content_*")
                    if p.suffix not in (".txt", ".part"))
    for old in videos[:-config.REVIEW_KEEP]:
        for f in (old, old.with_suffix(".txt")):
            try:
                f.unlink()
            except OSError:
                pass
    return True


def catch_up(con) -> int:
    """Put the newest finished videos in the review folder: what the engine
    made before the folder was connected."""
    if ensure() is None:
        return 0
    rows = con.execute(
        "SELECT id FROM content WHERE state IN (%s) AND video_path != '' "
        "ORDER BY id DESC LIMIT ?" % ",".join("?" * len(REVIEWABLE)),
        REVIEWABLE + (config.REVIEW_KEEP,)).fetchall()
    return sum(1 for r in reversed(rows) if push_review(con, r["id"]))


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
