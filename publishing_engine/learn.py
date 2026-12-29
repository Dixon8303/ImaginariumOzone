"""The self-improvement engine: baselines, experiments, flatline detection
and the periodic reviews.

House rules, enforced in code:
  - compare videos at the same age (the 48-hour reading)
  - use medians, so one viral outlier cannot name a winner
  - below the minimum sample, the verdict is "inconclusive", in those words
  - what was measured and what is only suspected are reported separately
"""

from __future__ import annotations

import statistics
from datetime import datetime, timedelta, timezone

from . import config, db

METRICS = ("views", "full_watch_rate", "shares", "saves", "comments",
           "avg_watch_sec")
VARIABLES = ("hook_type", "format", "length_bucket", "cta_stage", "series",
             "pillar")


def measured(con, property_id: str = None, days: int = None) -> list:
    """Published TikTok posts with a 48-hour reading, oldest first."""
    sql = (
        "SELECT p.id post_id, p.published_at, p.share_url, c.id content_id, "
        "c.property_id, c.series, c.pillar, c.format, c.length_bucket, "
        "c.hook_type, c.cta_stage, c.experiment_id, c.arm, c.score, c.script, "
        "m.views, m.full_watch_rate, m.shares, m.saves, m.comments, "
        "m.avg_watch_sec, m.likes, m.reach "
        "FROM posts p JOIN content c ON c.id=p.content_id "
        "JOIN metric_snapshots m ON m.post_id=p.id AND m.age_hours=48 "
        "WHERE p.state='published' AND p.network='tiktok'")
    args = []
    if property_id:
        sql += " AND c.property_id=?"
        args.append(property_id)
    if days:
        since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        sql += " AND p.published_at>=?"
        args.append(since)
    return con.execute(sql + " ORDER BY p.published_at, p.id", args).fetchall()


def _median(rows, metric):
    vals = [r[metric] for r in rows if r[metric] is not None]
    return statistics.median(vals) if vals else None


def baseline(con, property_id: str = None) -> dict:
    rows = measured(con, property_id)[-config.BASELINE_WINDOW:]
    return {"n": len(rows), **{m: _median(rows, m) for m in METRICS}}


# --- flatline (§20) ---------------------------------------------------------

def flatline(con) -> dict:
    rows = measured(con)[-config.BASELINE_WINDOW:]
    k = config.FLATLINE_COMPARE
    if len(rows) < 2 * k:
        return {"status": "insufficient_data", "measured_posts": len(rows),
                "needed": 2 * k}
    before, after = rows[-2 * k:-k], rows[-k:]
    findings = []
    for m in ("views", "full_watch_rate", "shares"):
        a, b = _median(before, m), _median(after, m)
        if a and b is not None and (a - b) / a >= config.FLATLINE_DROP_SHARE:
            findings.append({"metric": m, "before_median": a, "after_median": b,
                             "drop_share": round((a - b) / a, 2)})
    if not findings:
        return {"status": "steady", "measured_posts": len(rows)}

    def mix(group, col):
        out = {}
        for r in group:
            out[r[col] or "-"] = out.get(r[col] or "-", 0) + 1
        return out
    changed = {}
    for col in VARIABLES:
        a, b = mix(before, col), mix(after, col)
        if a != b:
            changed[col] = {"before": a, "after": b}
    return {
        "status": "decline", "measured_posts": len(rows),
        "measured": findings,
        "what_changed_between_the_two_groups": changed,
        "suspected_not_measured": [
            "A change in what was made (see the differences above) is the "
            "first thing to test.",
            "A platform-side change cannot be shown from this data and is "
            "not the default explanation.",
        ],
        "next_step": "Run one experiment on the variable that changed most; "
                     "do not drop the topic on five videos.",
        "last_25": [{"post": r["post_id"], "published": r["published_at"],
                     "series": r["series"], "hook_type": r["hook_type"],
                     "views": r["views"],
                     "full_watch_rate": r["full_watch_rate"]} for r in rows],
    }


# --- experiments (§19, §21) -------------------------------------------------

def create_experiment(con, name: str, property_id: str, hypothesis: str,
                      variable: str, arms: list, metric: str = "full_watch_rate",
                      days: int = 14, audience: str = "") -> int:
    if variable not in VARIABLES:
        raise ValueError("variable must be one of: " + ", ".join(VARIABLES))
    if metric not in METRICS:
        raise ValueError("metric must be one of: " + ", ".join(METRICS))
    if len(arms) < 2:
        raise ValueError("an experiment needs a control and at least one arm")
    running = con.execute(
        "SELECT name FROM experiments WHERE property_id=? AND status='running'",
        (property_id,)).fetchone()
    if running:
        # One variable at a time (§19); two live tests on one audience would
        # contaminate each other.
        raise ValueError("experiment '%s' is still running on %s"
                         % (running["name"], property_id))
    cur = con.execute(
        "INSERT INTO experiments (created_at, name, property_id, hypothesis, "
        "variable, arms, audience, metric, days) VALUES (?,?,?,?,?,?,?,?,?)",
        (db.now(), name, property_id, hypothesis, variable, db.j(arms),
         audience, metric, days))
    return cur.lastrowid


def assign_arm(con, property_id: str):
    """(experiment_id, variable, arm) for the next piece, balancing the arms."""
    exp = con.execute("SELECT * FROM experiments WHERE property_id=? AND "
                      "status='running' ORDER BY id LIMIT 1",
                      (property_id,)).fetchone()
    if not exp:
        return None
    arms = db.unj(exp["arms"], [])
    counts = {a: 0 for a in arms}
    for r in con.execute("SELECT arm, COUNT(*) n FROM content WHERE "
                         "experiment_id=? GROUP BY arm", (exp["id"],)):
        if r["arm"] in counts:
            counts[r["arm"]] = r["n"]
    arm = min(arms, key=lambda a: (counts[a], arms.index(a)))
    return exp["id"], exp["variable"], arm


def evaluate(con, experiment_id: int) -> dict:
    exp = con.execute("SELECT * FROM experiments WHERE id=?",
                      (experiment_id,)).fetchone()
    arms = db.unj(exp["arms"], [])
    rows = [r for r in measured(con, exp["property_id"])
            if r["experiment_id"] == experiment_id]
    per = {}
    for a in arms:
        vals = [r[exp["metric"]] for r in rows
                if r["arm"] == a and r[exp["metric"]] is not None]
        per[a] = {"n": len(vals),
                  "median": statistics.median(vals) if vals else None}
    control = arms[0]
    short = [a for a in arms if per[a]["n"] < config.MIN_POSTS_PER_ARM]
    if short:
        verdict = "inconclusive"
        why = "arms below %d measured posts: %s" % (
            config.MIN_POSTS_PER_ARM, ", ".join(
                "%s (%d)" % (a, per[a]["n"]) for a in short))
        confidence = "none"
    else:
        base = per[control]["median"] or 0
        best = max(arms[1:], key=lambda a: per[a]["median"] or 0)
        diff = ((per[best]["median"] or 0) - base) / base if base else 0
        if diff >= config.MIN_EFFECT_SHARE:
            verdict, why = "arm_ahead:" + best, (
                "%s median %.3g against control %.3g (+%d%%)" % (
                    best, per[best]["median"], base, round(100 * diff)))
        elif diff <= -config.MIN_EFFECT_SHARE:
            verdict, why = "control_ahead", (
                "control median %.3g against best arm %.3g" % (
                    base, per[best]["median"] or 0))
        else:
            verdict, why = "no_difference", (
                "medians within %d%% of each other"
                % round(100 * config.MIN_EFFECT_SHARE))
        n_min = min(per[a]["n"] for a in arms)
        confidence = "moderate" if n_min >= 2 * config.MIN_POSTS_PER_ARM else "low"
    started = db.parse(exp["created_at"])
    over = datetime.now(timezone.utc) - started >= timedelta(days=exp["days"])
    result = {
        "metric": exp["metric"], "arms": per, "verdict": verdict, "why": why,
        "confidence": confidence,
        "continuation_argument": _argue(per, arms, verdict, True),
        "change_argument": _argue(per, arms, verdict, False),
        "next_action": ("keep running: " + why) if verdict == "inconclusive"
        and not over else {
            "inconclusive": "close as inconclusive; rerun with fewer arms so "
                            "each reaches the minimum sample",
            "no_difference": "drop this variable; test a different one",
            "control_ahead": "keep the control; record the arm as an "
                             "underperforming format",
        }.get(verdict, "adopt the leading arm as the new control and test "
                       "it against a fresh alternative"),
    }
    status = "complete" if over else "running"
    con.execute("UPDATE experiments SET result=?, status=? WHERE id=?",
                (db.j(result), status, experiment_id))
    if status == "complete" and verdict.startswith("arm_ahead"):
        add_learning(con, "winning_" + exp["variable"], exp["property_id"],
                     "%s = %s" % (exp["variable"], verdict.split(":")[1]),
                     {"experiment": exp["name"], **per}, confidence)
    elif status == "complete" and verdict == "control_ahead":
        add_learning(con, "failed_experiment", exp["property_id"],
                     "%s: no arm beat the control (%s)" % (exp["name"], control),
                     {"experiment": exp["name"], **per}, confidence)
    return result


def _argue(per, arms, verdict, keep: bool) -> str:
    """§21: both readings of the same numbers, stated plainly."""
    total = sum(per[a]["n"] for a in arms)
    if keep:
        if verdict.startswith("arm_ahead"):
            return ("An arm is ahead on the median across %d measured posts; "
                    "more posts would confirm it." % total)
        return ("The audience and subject are still the right ones; %d posts "
                "is too few to abandon them." % total)
    if verdict == "inconclusive":
        return ("After %d posts no arm has separated; the variable may not "
                "matter, or the arms are too alike." % total)
    return ("The observed gap rests on small groups and one or two posts "
            "could reverse it; treat it as a lead, not a rule.")


def add_learning(con, kind: str, property_id: str, statement: str,
                 evidence: dict, confidence: str = "low") -> None:
    con.execute(
        "INSERT OR IGNORE INTO learnings (created_at, kind, property_id, "
        "statement, evidence, confidence) VALUES (?,?,?,?,?,?)",
        (db.now(), kind, property_id, statement, db.j(evidence), confidence))


# --- reviews (§22) ----------------------------------------------------------

def review_48h(con) -> dict:
    """Flag unusual results and turn strong ones into follow-ups (§11)."""
    base = baseline(con)
    flagged = {"strong": [], "weak": [], "followups": 0}
    if base["n"] < config.FLATLINE_COMPARE or not base["views"]:
        return {"status": "building_baseline", "measured_posts": base["n"],
                "needed": config.FLATLINE_COMPARE}
    for r in measured(con, days=4):
        if r["views"] is None:
            continue
        ratio = r["views"] / base["views"]
        if ratio >= 2:
            flagged["strong"].append(r["post_id"])
            opp = con.execute(
                "SELECT topic FROM opportunities WHERE id=(SELECT "
                "opportunity_id FROM content WHERE id=?)",
                (r["content_id"],)).fetchone()
            hook = (db.unj(r["script"], {}) or {}).get("hook", "")
            add_learning(con, "winning_hook", r["property_id"], str(hook)[:200],
                         {"post": r["post_id"], "views": r["views"],
                          "baseline_views": base["views"]}, "low")
            if opp:
                cur = con.execute(
                    "INSERT OR IGNORE INTO opportunities (created_at, kind, "
                    "property_id, topic, series, pillar, score) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (db.now(), "followup", r["property_id"],
                     "Follow-up, the question the last video left open: "
                     + opp["topic"], r["series"], r["pillar"], 70))
                flagged["followups"] += cur.rowcount
        elif ratio <= 0.5:
            flagged["weak"].append(r["post_id"])
    return {"status": "reviewed", "baseline": base, **flagged}


def _fmt(v, pct=False):
    if v is None:
        return "-"
    return ("%.0f%%" % (100 * v if v <= 1 else v)) if pct else ("%.4g" % v)


def write_review(con, days: int = 7, title: str = "Weekly review") -> str:
    """The evidence-based report. Returns the file path."""
    from . import catalog, commerce
    rows = measured(con, days=days)
    lines = ["# %s" % title, "", "Generated %s. Window: last %d days. Every "
             "figure is a 48-hour reading from the platform's analytics."
             % (db.now(), days), ""]
    lines += ["## What was published", ""]
    total = con.execute(
        "SELECT COUNT(*) n FROM posts WHERE state='published'").fetchone()["n"]
    lines.append("- Posts confirmed live, all time: %d" % total)
    lines.append("- Posts with a 48-hour reading in this window: %d" % len(rows))
    waiting = con.execute("SELECT state, COUNT(*) n FROM posts GROUP BY state")
    lines.append("- Post states: " + (", ".join(
        "%s %d" % (r["state"], r["n"]) for r in waiting) or "none"))
    lines.append("")
    if rows:
        lines += ["| Post | Property | Series | Hook | Length | Views | "
                  "Watched to end | Shares | Saves |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for r in rows:
            lines.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
                r["post_id"], r["property_id"], r["series"] or "-",
                r["hook_type"] or "-", r["length_bucket"], _fmt(r["views"]),
                _fmt(r["full_watch_rate"], True), _fmt(r["shares"]),
                _fmt(r["saves"])))
        lines.append("")
        for col, label in (("property_id", "property"), ("series", "series"),
                           ("hook_type", "hook type"),
                           ("length_bucket", "length")):
            groups = {}
            for r in rows:
                groups.setdefault(r[col] or "-", []).append(r)
            lines += ["### Median by %s" % label, "",
                      "| %s | Posts | Views | Watched to end |" % label.title(),
                      "|---|---|---|---|"]
            for key, grp in sorted(groups.items()):
                note = "" if len(grp) >= config.MIN_POSTS_PER_ARM else \
                    " (too few to compare)"
                lines.append("| %s | %d%s | %s | %s |" % (
                    key, len(grp), note, _fmt(_median(grp, "views")),
                    _fmt(_median(grp, "full_watch_rate"), True)))
            lines.append("")
    else:
        lines += ["No post has a 48-hour reading in this window, so there is "
                  "nothing to compare yet.", ""]

    lines += ["## Channel health", ""]
    fl = flatline(con)
    lines.append("- Flatline check: **%s**" % fl["status"].replace("_", " "))
    if fl["status"] == "decline":
        for f in fl["measured"]:
            lines.append("  - measured: %s median fell from %s to %s"
                         % (f["metric"], _fmt(f["before_median"]),
                            _fmt(f["after_median"])))
        for s in fl["suspected_not_measured"]:
            lines.append("  - suspected, not measured: " + s)
    acct = con.execute("SELECT * FROM account_snapshots WHERE network='tiktok' "
                       "AND followers IS NOT NULL ORDER BY day DESC LIMIT 1"
                       ).fetchone()
    if acct:
        lines.append("- TikTok followers on %s: %d" % (acct["day"],
                                                       acct["followers"]))
    lines.append("")

    lines += ["## Experiments", ""]
    exps = con.execute("SELECT * FROM experiments ORDER BY id DESC LIMIT 5"
                       ).fetchall()
    if not exps:
        lines.append("None running. Start one with `experiment new`.")
    for e in exps:
        res = evaluate(con, e["id"]) if e["status"] == "running" \
            else db.unj(e["result"], {})
        lines += ["### %s (%s)" % (e["name"], e["status"]),
                  "- Hypothesis: " + e["hypothesis"],
                  "- Variable: %s; metric: %s" % (e["variable"], e["metric"]),
                  "- Verdict: **%s** (%s). Confidence: %s" % (
                      res.get("verdict"), res.get("why"), res.get("confidence")),
                  "- Case for continuing: " + str(res.get("continuation_argument")),
                  "- Case for changing: " + str(res.get("change_argument")),
                  "- Next: " + str(res.get("next_action")), ""]
    lines.append("")

    lines += ["## Sales", ""] + commerce.funnel_lines(con, days) + [""]
    lines += ["## Catalog readiness", ""]
    for r in catalog.readiness(con):
        lines.append("- **%s** (%s): %s" % (
            r["name"], r["classification"],
            "ready" if r["ready"] else "; ".join(r["missing"])))
        for n in r["notes"]:
            lines.append("  - " + n)
    lines += ["", "## Failures recorded", ""]
    errs = con.execute("SELECT place, COUNT(*) n, MAX(at) last FROM errors "
                       "GROUP BY place ORDER BY n DESC LIMIT 12").fetchall()
    lines += ["- %s: %d (last %s)" % (e["place"], e["n"], e["last"])
              for e in errs] or ["None."]
    blocked = con.execute("SELECT kind, last_error, COUNT(*) n FROM jobs WHERE "
                          "state='blocked' GROUP BY kind, last_error").fetchall()
    if blocked:
        lines += ["", "## Blocked, waiting on a precondition", ""]
        lines += ["- %s x%d: %s" % (b["kind"], b["n"], b["last_error"])
                  for b in blocked]
    text = "\n".join(lines) + "\n"
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out = config.path("reports") / ("%s_%s.md" % (
        title.lower().replace(" ", "_"), stamp))
    out.write_text(text, encoding="utf-8")
    return str(out)
