"""The operational dashboard (§27): one self-contained HTML file.

Written to `reports/dashboard.html` in the engine home, on the operator's
own disk. It is never published and never committed: it holds sales and
account figures.

Form follows the data. Until the account has a body of measured posts the
honest form is counts and tables, not charts, so that is what this draws.
Status is always a word, never a color alone.
"""

from __future__ import annotations

from html import escape

from . import catalog, commerce, config, db, learn, publish, roles

CSS = """
:root{--bg:#f6f4ee;--panel:#fff;--ink:#1b1a17;--mute:#6b675e;--line:#dedacf;
--accent:#8a5a06}
@media (prefers-color-scheme:dark){:root{--bg:#12100c;--panel:#1a1712;
--ink:#efe9da;--mute:#a39c8b;--line:#332c22;--accent:#f2b44e}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}
main{max-width:1180px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:24px;margin:0 0 4px}h2{font-size:17px;margin:34px 0 10px;
padding-bottom:6px;border-bottom:1px solid var(--line)}
p.sub{color:var(--mute);margin:0 0 18px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));
gap:12px}.tile{background:var(--panel);border:1px solid var(--line);
border-radius:8px;padding:14px 16px}.tile b{display:block;font-size:26px;
font-variant-numeric:tabular-nums;line-height:1.15}
.tile span{color:var(--mute);font-size:13px}
.tile small{display:block;color:var(--mute);font-size:12px;margin-top:4px}
table{width:100%;border-collapse:collapse;background:var(--panel);
border:1px solid var(--line);border-radius:8px;overflow:hidden}
th,td{text-align:left;padding:8px 12px;border-bottom:1px solid var(--line);
vertical-align:top}th{font-size:12px;text-transform:uppercase;
letter-spacing:.04em;color:var(--mute);font-weight:600}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
tr:last-child td{border-bottom:0}.wrap{overflow-x:auto}
.tag{display:inline-block;border:1px solid var(--line);border-radius:999px;
padding:1px 9px;font-size:12px;color:var(--accent)}
.empty{color:var(--mute);background:var(--panel);border:1px dashed var(--line);
border-radius:8px;padding:14px 16px}
"""


def _n(v, pct=False):
    if v is None:
        return "-"
    if pct:
        return "%.0f%%" % (100 * v if v <= 1 else v)
    return "{:,.0f}".format(v) if float(v).is_integer() else "%.2f" % v


def _table(head: list, rows: list, numeric=()) -> str:
    if not rows:
        return '<p class="empty">Nothing recorded yet.</p>'
    th = "".join('<th%s>%s</th>' % (' class="n"' if i in numeric else "",
                                    escape(h)) for i, h in enumerate(head))
    body = ""
    for r in rows:
        body += "<tr>" + "".join(
            '<td%s>%s</td>' % (' class="n"' if i in numeric else "",
                               c if str(c).startswith("<span") else escape(str(c)))
            for i, c in enumerate(r)) + "</tr>"
    return '<div class="wrap"><table><thead><tr>%s</tr></thead><tbody>%s' \
           '</tbody></table></div>' % (th, body)


def _tile(value, label, note="") -> str:
    return '<div class="tile"><b>%s</b><span>%s</span>%s</div>' % (
        escape(str(value)), escape(label),
        "<small>%s</small>" % escape(note) if note else "")


def build(con) -> str:
    acct = con.execute(
        "SELECT * FROM account_snapshots WHERE network='tiktok' AND followers "
        "IS NOT NULL ORDER BY day DESC LIMIT 1").fetchone()
    week = con.execute(
        "SELECT COALESCE(SUM(new_followers),0) f, COALESCE(SUM(profile_views),0)"
        " p, COALESCE(SUM(video_views),0) v FROM (SELECT * FROM "
        "account_snapshots WHERE network='tiktok' ORDER BY day DESC LIMIT 7)"
    ).fetchone()
    base = learn.baseline(con)
    live = con.execute("SELECT COUNT(*) n FROM posts WHERE state='published'"
                       ).fetchone()["n"]
    parts = ['<!doctype html><html lang="en"><head><meta charset="utf-8">'
             '<meta name="viewport" content="width=device-width,initial-scale=1">'
             '<meta name="robots" content="noindex,nofollow">'
             '<title>E.A.T. Publishing Engine</title><style>%s</style></head>'
             '<body><main><h1>E.A.T. Publishing Engine</h1>'
             '<p class="sub">Generated %s UTC. Mode: %s. Publisher: %s to %s. '
             'Post figures are 48-hour readings.</p>' % (
                 CSS, escape(db.now().replace("T", " ").rstrip("Z")),
                 escape(config.publish_mode()), escape(publish.publisher()),
                 escape(", ".join(publish.networks())))]

    parts.append("<h2>Channel health</h2><div class='tiles'>")
    parts.append(_tile(_n(acct["followers"]) if acct else "-", "TikTok followers",
                       ("as of " + acct["day"]) if acct else "no reading yet"))
    parts.append(_tile(_n(week["f"]), "Followers gained, last 7 readings"))
    parts.append(_tile(_n(week["v"]), "Video views, last 7 readings"))
    parts.append(_tile(_n(week["p"]), "Profile visits, last 7 readings"))
    parts.append(_tile(live, "Posts confirmed live"))
    parts.append(_tile(_n(base["views"]), "Median views per post",
                       "last %d measured" % base["n"]))
    parts.append(_tile(_n(base["full_watch_rate"], True), "Median watched to end",
                       "last %d measured" % base["n"]))
    fl = learn.flatline(con)
    parts.append(_tile(fl["status"].replace("_", " "), "Flatline check",
                       "needs %d measured posts" % fl["needed"]
                       if fl["status"] == "insufficient_data" else ""))
    parts.append("</div>")

    parts.append("<h2>Book performance, last 30 days</h2>")
    parts.append(_table(
        ["Property", "Posts", "Views", "Clicks", "Tracked units",
         "Tracked revenue", "Unattributed units", "Unattributed revenue",
         "Tracked revenue per 1,000 views"],
        [[r["name"], r["posts"], _n(r["views_48h"]), _n(r["clicks"]),
          r["tracked_units"], "$%.2f" % r["tracked_revenue"],
          r["unattributed_units"], "$%.2f" % r["unattributed_revenue"],
          ("$%.2f" % r["tracked_revenue_per_1000_views"])
          if r["tracked_revenue_per_1000_views"] is not None else "-"]
         for r in commerce.funnel(con, 30)], numeric=range(1, 9)))

    parts.append("<h2>Creative intelligence</h2>")
    rows = learn.measured(con)[-config.BASELINE_WINDOW:]
    top = sorted([r for r in rows if r["views"] is not None],
                 key=lambda r: -r["views"])[:8]
    parts.append(_table(
        ["Post", "Property", "Series", "Hook type", "Length", "Views",
         "Watched to end", "Shares"],
        [[r["post_id"], r["property_id"], r["series"] or "-",
          r["hook_type"] or "-", r["length_bucket"], _n(r["views"]),
          _n(r["full_watch_rate"], True), _n(r["shares"])] for r in top],
        numeric=(5, 6, 7)))
    parts.append("<h2>What the engine has learned</h2>")
    parts.append(_table(
        ["Kind", "Property", "Finding", "Confidence"],
        [[x["kind"].replace("_", " "), x["property_id"] or "all",
          x["statement"], x["confidence"]] for x in con.execute(
            "SELECT * FROM learnings ORDER BY id DESC LIMIT 12")]))
    parts.append("<h2>Open opportunities</h2>")
    parts.append(_table(
        ["Score", "Kind", "Property", "Topic"],
        [[o["score"], o["kind"], o["property_id"], o["topic"]]
         for o in con.execute(
            "SELECT * FROM opportunities WHERE state='open' AND score>0 "
            "ORDER BY score DESC LIMIT 12")], numeric=(0,)))

    parts.append("<h2>Operations</h2><div class='tiles'>")
    states = {r["state"]: r["n"] for r in con.execute(
        "SELECT state, COUNT(*) n FROM content GROUP BY state")}
    for key, label in (("idea", "Ideas"), ("hooks_ready", "Awaiting script"),
                       ("scripted", "Awaiting inspection"),
                       ("approved", "Awaiting render"),
                       ("rendered", "Awaiting quality control"),
                       ("ready", "Ready to schedule"),
                       ("queued", "Handed to publisher"),
                       ("rejected", "Rejected by inspection")):
        parts.append(_tile(states.get(key, 0), label))
    cap = publish.monthly_cap()
    parts.append(_tile("%d / %s" % (publish.used_this_month(con), cap or "-"),
                       "Monthly posting allowance used"))
    parts.append("</div>")
    parts.append("<h2>Posts</h2>")
    parts.append(_table(
        ["Post", "Network", "Scheduled (local)", "State", "Note"],
        [[p["id"], p["network"], p["scheduled_for"].replace("T", " "),
          '<span class="tag">%s</span>' % escape(p["state"].replace("_", " ")),
          p["last_error"] or p["share_url"]] for p in con.execute(
            "SELECT * FROM posts ORDER BY scheduled_for DESC LIMIT 20")]))
    parts.append("<h2>Role activity, last 7 days</h2>")
    names = {r["id"]: r["name"] for r in roles.all_roles()}
    parts.append(_table(
        ["Role", "Jobs run", "Succeeded", "Seconds"],
        [[names.get(r["role"], r["role"] or "-"), r["n"], r["ok"],
          _n(r["s"])] for r in con.execute(
            "SELECT role, COUNT(*) n, SUM(ok) ok, SUM(seconds) s FROM runs "
            "WHERE started_at >= strftime('%Y-%m-%dT%H:%M:%SZ','now','-7 days') "
            "GROUP BY role "
            "ORDER BY n DESC")], numeric=(1, 2, 3)))
    parts.append("<h2>Blocked and failed work</h2>")
    parts.append(_table(
        ["Job", "State", "Count", "Reason"],
        [[r["kind"], '<span class="tag">%s</span>' % r["state"], r["n"],
          r["last_error"]] for r in con.execute(
            "SELECT kind, state, last_error, COUNT(*) n FROM jobs WHERE state "
            "IN ('blocked','dead') GROUP BY kind, state, last_error "
            "ORDER BY n DESC LIMIT 15")], numeric=(2,)))

    parts.append("<h2>Catalog readiness</h2>")
    parts.append(_table(
        ["Property", "Classification", "Ready", "Missing or noted"],
        [[r["name"], r["classification"],
          '<span class="tag">%s</span>' % ("ready" if r["ready"] else "not ready"),
          "; ".join(r["missing"] + r["notes"]) or "-"]
         for r in catalog.readiness(con)]))
    parts.append("</main></body></html>")
    html = "".join(parts)
    out = config.path("reports") / "dashboard.html"
    out.write_text(html, encoding="utf-8")
    return str(out)
