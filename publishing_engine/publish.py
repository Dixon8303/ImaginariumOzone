"""Distribution: from a finished video to a scheduled post, honestly recorded.

Four states matter and the engine never blurs them:

  requested   a request file is in `publishing_queue/`; nothing has been sent
  scheduled   the publishing tool confirmed it holds the post (an id exists)
  published   the platform's own analytics show the video
  unconfirmed the scheduled time passed and the video has not appeared

Two publishers:

  outbox          (default) writes the complete request to a file. Whatever
                  holds the publishing connection executes it and files a
                  receipt: an agent with the Metricool connector, a free
                  scheduler, or a person in TikTok Studio. Costs nothing and
                  depends on no paid API.
  metricool_api   calls Metricool directly. Needs a plan that includes the
                  API.

A monthly cap keeps the engine inside a free plan's allowance, and spends
that allowance on the highest-scoring videos first.
"""

from __future__ import annotations

import calendar
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config, creative, db, exchange, metricool
from .jobs import Blocked, Retry

COUNTED_STATES = ("requested", "draft", "scheduled", "published", "unconfirmed")
SAYABLE = {  # how a tracked base is spoken or typed by a viewer
    "https://eatmediatv.com/book": "eatmediatv.com/book",
    "https://eatmediatv.com/thefeelingsmessengers/":
        "eatmediatv.com/thefeelingsmessengers",
}


def publisher() -> str:
    name = config.env("EAT_ENGINE_PUBLISHER", "outbox")
    return name if name in ("outbox", "metricool_api") else "outbox"


def networks() -> list:
    raw = config.env("EAT_ENGINE_NETWORKS", "tiktok")
    allowed = config.AUTONOMOUS_NETWORKS + config.GATED_NETWORKS
    return [n for n in (x.strip() for x in raw.split(",")) if n in allowed]


def monthly_cap() -> int:
    """Posts per calendar month. 20 is Metricool's free allowance; 0 = none."""
    raw = config.env("EAT_ENGINE_MONTHLY_POST_CAP", "20")
    return int(raw) if raw.isdigit() else 20


def _now_local() -> datetime:
    return datetime.now(ZoneInfo(config.timezone()))


def used_this_month(con) -> int:
    start = _now_local().replace(day=1, hour=0, minute=0, second=0,
                                 microsecond=0)
    q = ",".join("?" * len(COUNTED_STATES))
    return con.execute(
        "SELECT COUNT(*) n FROM posts WHERE state IN (%s) AND scheduled_for >= ?"
        % q, COUNTED_STATES + (start.strftime("%Y-%m-%dT%H:%M:%S"),)
    ).fetchone()["n"]


def slots_today(con) -> int:
    """How many videos to make today: the daily target, held inside what is
    left of the month's allowance, spread evenly over the days remaining."""
    nets = max(1, len(networks()))
    target = config.daily_target()
    cap = monthly_cap()
    if not cap:
        return target
    now = _now_local()
    days_left = calendar.monthrange(now.year, now.month)[1] - now.day + 1
    videos_left = max(0, cap - used_this_month(con)) // nets
    per_day = -(-videos_left // days_left)  # ceiling
    return min(target, per_day)


def tracked_url(con, c, network: str) -> str:
    """§18: one tracking code per video, so a click can be tied to it."""
    prop = con.execute("SELECT palette FROM properties WHERE id=?",
                       (c["property_id"],)).fetchone()
    base = db.unj(prop["palette"], {}).get("tracked_base", "")
    if not base:
        return ""
    campaign = (c["series"] or "evergreen").lower()
    campaign = "".join(ch if ch.isalnum() else "_" for ch in campaign).strip("_")
    q = urllib.parse.urlencode({
        "utm_source": network, "utm_medium": "social",
        "utm_campaign": "%s_%s" % (c["property_id"], campaign),
        "utm_content": "c%05d" % c["id"]})
    return base + ("&" if "?" in base else "?") + q


def caption_for(con, c, network: str) -> str:
    script = db.unj(c["script"], {})
    lines = [str(script.get("caption", "")).strip()]
    prop = con.execute("SELECT palette FROM properties WHERE id=?",
                       (c["property_id"],)).fetchone()
    base = db.unj(prop["palette"], {}).get("tracked_base", "")
    if c["cta_stage"] in ("interest", "purchase") and base:
        # TikTok captions are not clickable, so the caption carries the
        # address a viewer can type; the tracked link goes where links work.
        lines.append(SAYABLE.get(base, base.replace("https://", "")))
    tags = [str(t).lstrip("#").replace(" ", "") for t in
            (script.get("hashtags") or [])][:config.MAX_HASHTAGS]
    if tags:
        lines.append(" ".join("#" + t for t in tags if t))
    return "\n\n".join(x for x in lines if x)[:config.MAX_CAPTION_CHARS]


def next_slot(con) -> datetime:
    """The next free posting time, at least 40 minutes from now."""
    tz = ZoneInfo(config.timezone())
    earliest = _now_local() + timedelta(minutes=40)
    taken = {r["scheduled_for"] for r in con.execute(
        "SELECT scheduled_for FROM posts WHERE state IN "
        "('requested','draft','scheduled','dry_run')")}
    day = earliest.date()
    for _ in range(60):
        for hhmm in config.DEFAULT_POST_TIMES:
            h, m = (int(x) for x in hhmm.split(":"))
            slot = datetime(day.year, day.month, day.day, h, m, tzinfo=tz)
            if slot >= earliest and \
                    slot.strftime("%Y-%m-%dT%H:%M:%S") not in taken:
                return slot
        day += timedelta(days=1)
    raise Retry("no free posting slot in the next 60 days")


def payload(con, c, network: str, slot: datetime, media_url: str) -> dict:
    """The `info` object Metricool's scheduler takes, for one network."""
    script = db.unj(c["script"], {})
    gated = network in config.GATED_NETWORKS
    own_brand = c["cta_stage"] in ("interest", "purchase")
    info = {
        "autoPublish": True, "draft": gated, "descendants": [],
        "firstCommentText": "", "hasNotReadNotes": False, "shortener": False,
        "media": [media_url] if media_url else [], "mediaAltText": [],
        "providers": [{"network": network}],
        "publicationDate": {"dateTime": slot.strftime("%Y-%m-%dT%H:%M:%S"),
                            "timezone": config.timezone()},
        "text": caption_for(con, c, network),
    }
    title = str(script.get("hook", ""))[:90]
    if network == "tiktok":
        info["tiktokData"] = {
            "title": title, "privacyOption": "PUBLIC_TO_EVERYONE",
            "disableComment": False, "disableDuet": False,
            "disableStitch": False, "autoAddMusic": False,
            "commercialContentThirdParty": False,
            "commercialContentOwnBrand": own_brand,
            "isAigc": bool(c["ai_generated"])}
    elif network == "instagram":
        info["instagramData"] = {"type": "REEL", "showReelOnFeed": True,
                                 "isAiGenerated": bool(c["ai_generated"])}
    elif network == "threads":
        info["threadsData"] = {"isAiGenerated": bool(c["ai_generated"])}
    elif network == "pinterest":
        info["pinterestData"] = {"pinTitle": title,
                                 "pinLink": tracked_url(con, c, network),
                                 "isAiGenerated": bool(c["ai_generated"])}
    elif network == "youtube":
        info["youtubeData"] = {"title": title, "type": "short",
                               "privacy": "private", "madeForKids": False,
                               "isAiGeneratedContent": bool(c["ai_generated"])}
    return info


def _public_media_url(c) -> str:
    """Run the operator's upload command and check the URL really serves."""
    template = config.media_upload_cmd()
    if not template:
        return ""
    res = subprocess.run(template.format(file=c["video_path"]), shell=True,
                         capture_output=True, text=True, timeout=1800)
    lines = [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()]
    if res.returncode or not lines or not lines[-1].startswith("https://"):
        raise Retry("media upload command failed: %s"
                    % ((res.stderr or res.stdout or "")[-300:]))
    url = lines[-1]
    try:
        req = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(req, timeout=30) as r:
            if r.status >= 400:
                raise Retry("uploaded media answers %d" % r.status)
    except (urllib.error.URLError, OSError) as exc:
        raise Retry("uploaded media is not reachable: %s" % exc)
    return url


def publish(con, content_id: int) -> dict:
    c = con.execute("SELECT * FROM content WHERE id=?", (content_id,)).fetchone()
    if c["state"] != "ready":
        raise Blocked("content %s is %s, not ready" % (content_id, c["state"]))
    if c["stub"]:
        raise Blocked("content %s is sample output from the stub model and "
                      "is never published" % content_id)
    if (c["score"] or 0) < config.PUBLISH_THRESHOLD:
        raise Blocked("score %s is below the publishing threshold" % c["score"])
    if not c["video_path"] or not Path(c["video_path"]).exists():
        raise Blocked("rendered file is missing for content %s" % content_id)
    nets = networks()
    if not nets:
        raise Blocked("no publishing network is configured")
    cap = monthly_cap()
    if cap and used_this_month(con) + len(nets) > cap:
        raise Blocked("monthly publishing allowance reached (%d of %d). The "
                      "video stays ready and goes out when the month turns "
                      "or the cap is raised." % (used_this_month(con), cap))

    mode, pub = config.publish_mode(), publisher()
    slot = next_slot(con)
    media_url = c["media_url"]
    if mode == "live" and not media_url:
        media_url = _public_media_url(c)
        if media_url:
            con.execute("UPDATE content SET media_url=? WHERE id=?",
                        (media_url, content_id))
    if mode == "live" and pub == "metricool_api" and not media_url:
        raise Blocked("Metricool needs the video at a public URL; set "
                      "EAT_MEDIA_UPLOAD_CMD, or use the outbox publisher")

    results = []
    for net in nets:
        info = payload(con, c, net, slot, media_url)
        request = {
            "post": None, "content_id": content_id, "network": net,
            "property": c["property_id"], "score": c["score"],
            "video_path": c["video_path"], "media_url": media_url,
            "scheduled_for": info["publicationDate"],
            "tracked_url": tracked_url(con, c, net),
            "gated_draft": net in config.GATED_NETWORKS,
            "metricool_info": info,
        }
        state, metricool_id, raw = "requested", "", {}
        if mode != "live":
            state = "dry_run"
        elif pub == "metricool_api":
            reply = metricool.schedule_post(info)
            metricool_id, raw = reply["id"], reply["raw"]
            state = "draft" if net in config.GATED_NETWORKS else "scheduled"
        cur = con.execute(
            "INSERT INTO posts (content_id, network, scheduled_for, state, "
            "metricool_id, caption, raw) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(content_id, network) DO UPDATE SET "
            "scheduled_for=excluded.scheduled_for, state=excluded.state, "
            "metricool_id=excluded.metricool_id, caption=excluded.caption, "
            "raw=excluded.raw, last_error=''",
            (content_id, net, slot.strftime("%Y-%m-%dT%H:%M:%S"), state,
             metricool_id, info["text"], db.j(raw)))
        post_id = cur.lastrowid or con.execute(
            "SELECT id FROM posts WHERE content_id=? AND network=?",
            (content_id, net)).fetchone()["id"]
        request["post"] = post_id
        if state in ("requested", "dry_run"):
            name = "%spost_%05d_%s.json" % (
                "DRYRUN_" if state == "dry_run" else "", post_id, net)
            (config.path("publishing_queue") / name).write_text(
                db.j(request), encoding="utf-8")
            if state == "requested":
                exchange.push_request(request, name)
        results.append({"post": post_id, "network": net, "state": state})
    creative.set_state(con, content_id, "queued",
                       tracked_url=tracked_url(con, c, nets[0]))
    return {"content": content_id, "posts": results,
            "slot": slot.isoformat()}


def receipt(con, post_id: int, confirmed_id: str, state: str = "scheduled",
            note: str = "") -> dict:
    """Record what the publishing tool confirmed for an outbox request."""
    if state not in ("scheduled", "draft", "failed"):
        raise ValueError("state must be scheduled, draft or failed")
    if state != "failed" and not confirmed_id.strip():
        raise ValueError("a confirmed post needs the id the tool returned")
    row = con.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
    if row is None:
        raise ValueError("no such post: %s" % post_id)
    if row["state"] != "requested":
        raise ValueError("post %s is %s; only a requested post takes a receipt"
                         % (post_id, row["state"]))
    con.execute("UPDATE posts SET state=?, metricool_id=?, last_error=? "
                "WHERE id=?", (state, confirmed_id.strip(), note[:500], post_id))
    q = config.path("publishing_queue")
    for f in q.glob("post_%05d_*.json" % post_id):
        f.rename(config.path("published_archive") / f.name)
    exchange.clear(post_id)
    return {"post": post_id, "state": state}


def mark_unconfirmed(con, grace_hours: int = 24) -> int:
    """A scheduled post that has not appeared in the platform's analytics a
    day after its time is flagged, never assumed to be live."""
    cutoff = (_now_local() - timedelta(hours=grace_hours)).strftime(
        "%Y-%m-%dT%H:%M:%S")
    rows = con.execute("SELECT id FROM posts WHERE state='scheduled' AND "
                       "scheduled_for < ?", (cutoff,)).fetchall()
    for r in rows:
        con.execute("UPDATE posts SET state='unconfirmed', last_error=? "
                    "WHERE id=?", ("not seen in platform analytics %dh after "
                                   "its scheduled time" % grace_hours, r["id"]))
        db.log_error(con, "confirm_publish",
                     "post %s scheduled but not seen on the platform" % r["id"])
    return len(rows)
