"""Metricool REST client.

The paths and the `X-Mc-Auth` header are the ones Metricool's own
open-source client uses (the `mcp-metricool` package, v1.1.9). Metricool
offers this API on its Advanced plan and above; on a plan without it the
server answers 401 or 403 and the engine reports that as a blocked
precondition, not as something to retry.

On a plan without the API the engine still works: it publishes through the
outbox (see publish.py) and reads analytics from files dropped in
`analytics/inbox/`.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from . import config
from .jobs import Blocked, Retry


def configured() -> bool:
    m = config.metricool()
    return bool(m["token"] and m["user_id"] and m["blog_id"])


def _call(method: str, path: str, params: dict = None, body=None):
    m = config.metricool()
    if not configured():
        raise Blocked("Metricool API is not configured (METRICOOL_USER_TOKEN, "
                      "METRICOOL_USER_ID, METRICOOL_BLOG_ID)")
    q = dict(params or {}, blogId=m["blog_id"], userId=m["user_id"])
    url = m["base_url"].rstrip("/") + path + "?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(
        url, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Mc-Auth": m["token"], "content-type": "application/json",
                 "accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        if exc.code in (401, 403):
            raise Blocked("Metricool refused the API call (%d). The API needs "
                          "the Advanced plan or above, and a valid token. %s"
                          % (exc.code, detail))
        if exc.code in (400, 404, 409, 422):
            raise Blocked("Metricool rejected the request (%d): %s"
                          % (exc.code, detail))
        raise Retry("Metricool %d: %s" % (exc.code, detail))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise Retry("Metricool unreachable: %s" % exc)


def schedule_post(info: dict) -> dict:
    """Returns {"id": ...} only when Metricool's reply carries one."""
    reply = _call("POST", "/v2/scheduler/posts", body=info)
    data = reply.get("data", reply) if isinstance(reply, dict) else {}
    post_id = data.get("id") if isinstance(data, dict) else None
    if post_id in (None, ""):
        raise Retry("Metricool accepted the call but returned no post id: %s"
                    % json.dumps(reply)[:300])
    return {"id": str(post_id), "raw": reply}


def tiktok_posts(date_from: str, date_to: str) -> list:
    """Videos on the connected TikTok account, YYYY-MM-DD to YYYY-MM-DD."""
    reply = _call("GET", "/v2/analytics/posts/tiktok", {
        "from": date_from + "T00:00:00", "to": date_to + "T23:59:59"})
    data = reply.get("data", reply) if isinstance(reply, dict) else reply
    return data if isinstance(data, list) else []


def best_times(provider: str, start: str, end: str) -> list:
    reply = _call("GET", "/v2/scheduler/besttimes/" + provider, {
        "start": start + "T00:00:00", "end": end + "T23:59:59",
        "timezone": config.timezone()})
    data = reply.get("data", reply) if isinstance(reply, dict) else reply
    return data if isinstance(data, list) else []
