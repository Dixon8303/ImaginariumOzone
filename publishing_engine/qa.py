"""Quality assurance: the gate between a script and the public.

There is no human approval step, so this file is the approval step. It works
in two layers:

1. Mechanical checks. Counted, measured, looked up. A script cannot argue
   its way past one, and the inspector cannot waive one.
2. The inspector. A different role from the writer (and a different model,
   when one is configured) scores the script on the eight-part rubric.

A script is approved only when every mechanical check passes and the score
reaches the threshold. Accuracy, licensing and brand checks are mechanical,
so a high creative score can never override them (§25).
"""

from __future__ import annotations

import re

from . import config, creative, db, llm, render, roles

ROLES_IN_ORDER = ("hook", "development", "escalation", "payoff", "conversion")
_WORDS = re.compile(r"[A-Za-z0-9][A-Za-z0-9'\u2019-]*")
_NUM = re.compile(r"\$?\d[\d,]*(?:\.\d+)?%?")
_NAME = re.compile(r"\b[A-Z][a-z]+(?:\s+(?:[A-Z]\.|[A-Z][a-z]+|of|the|de|van|du))*"
                   r"\s+[A-Z][a-z]+\b")
_SENTENCE_OPENERS = ("the", "a", "an", "and", "but", "then", "so", "when",
                     "by", "in", "on", "at", "after", "before", "that",
                     "this", "it", "he", "she", "they", "his", "her", "their",
                     "because", "yet", "still", "now", "for", "from", "with",
                     "while", "until", "once", "if", "not", "no", "only")
_EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")


def _magnitude(token: str) -> float:
    try:
        return float(token.strip("$%").replace(",", "").rstrip("."))
    except ValueError:
        return 0.0


def _norm(text: str) -> str:
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    return " ".join(text.lower().split())


def _all_text(script: dict) -> str:
    parts = [str(script.get("hook", "")), str(script.get("caption", "")),
             str(script.get("cta", ""))]
    ff = script.get("first_frame") or {}
    parts.append(str(ff.get("text", "")))
    for b in script.get("beats", []):
        parts += [str(b.get("narration", "")), str(b.get("on_screen", ""))]
    return " ".join(parts)


def mechanical(con, c) -> list:
    """Every check returns {name, ok, detail}. Order is the report order."""
    script = db.unj(c["script"], {})
    prop = con.execute("SELECT * FROM properties WHERE id=?",
                       (c["property_id"],)).fetchone()
    checks = []

    def add(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    # 1. Required elements (§8).
    missing = [k for k in config.SCRIPT_ELEMENTS if not script.get(k)]
    add("required elements", not missing, "missing: " + ", ".join(missing)
        if missing else "")
    beats = [b for b in script.get("beats", []) if isinstance(b, dict)]

    # 2. Story structure (§8).
    got = [str(b.get("role", "")).lower() for b in beats]
    order = [r for r in got if r in ROLES_IN_ORDER]
    in_order = order == sorted(order, key=ROLES_IN_ORDER.index)
    have_all = all(r in got for r in ROLES_IN_ORDER)
    add("story structure", have_all and in_order,
        "" if have_all and in_order else "beats are " + " > ".join(got))

    # 3. Length fits the bucket, and the words fit the seconds.
    lo, hi = config.LENGTH_BUCKETS.get(c["length_bucket"], (20, 35))
    try:
        seconds = sum(float(b.get("seconds", 0)) for b in beats)
    except (TypeError, ValueError):
        seconds = 0
    tol = config.LENGTH_TOLERANCE_SEC
    add("length in bucket", lo - tol <= seconds <= hi + tol,
        "%.0f s against %d-%d s" % (seconds, lo, hi))
    words = sum(len(_WORDS.findall(str(b.get("narration", "")))) for b in beats)
    room = seconds * config.WORDS_PER_SECOND * 1.15
    add("narration fits the time", words <= room,
        "%d words in %.0f s (room for %d)" % (words, seconds, room))
    if c["format"] in render.NARRATED_FORMATS:
        # Checked here, before a render is spent on it: the voice sets the
        # pace, so too few words make a video shorter than its bucket.
        floor = lo * config.WORDS_PER_SECOND * config.MIN_NARRATION_FILL
        add("narration fills the time", words >= floor,
            "%d words; a %d-%d s video needs at least %d"
            % (words, lo, hi, floor))

    # 4. First frame (§7).
    ff = (script.get("first_frame") or {})
    n = len(_WORDS.findall(str(ff.get("text", ""))))
    add("opening-screen text", 0 < n <= config.FIRST_FRAME_MAX_WORDS,
        "%d words (limit %d)" % (n, config.FIRST_FRAME_MAX_WORDS))
    add("opening visual specified", bool(str(ff.get("visual", "")).strip()))
    opening = _norm(str(script.get("hook", "")))
    banned = [b for b in config.BANNED_OPENINGS if opening.startswith(b)]
    add("opening is not a banned line", not banned, ", ".join(banned))

    # 5. Call to action: one, and from the stage's list.
    allowed = [_norm(x) for x in creative.CTAS.get(c["cta_stage"], [])]
    cta = _norm(str(script.get("cta", ""))).rstrip(".!")
    add("call to action from the stage list", cta in allowed,
        "'%s' is not a %s-stage call to action" % (script.get("cta", ""),
                                                   c["cta_stage"])
        if cta not in allowed else "")

    # 6. Caption and hashtags.
    tags = script.get("hashtags") or []
    add("hashtags", isinstance(tags, list) and len(tags) <= config.MAX_HASHTAGS,
        "%d (limit %d)" % (len(tags) if isinstance(tags, list) else -1,
                           config.MAX_HASHTAGS))
    cap = str(script.get("caption", ""))
    add("caption length", 0 < len(cap) <= config.MAX_CAPTION_CHARS)

    text = _all_text(script)
    low = _norm(text)

    # 7. Source text the writer was given.
    ids = script.get("source_passage_ids") or []
    given = ""
    if ids:
        q = ",".join("?" * len(ids))
        given = _norm(" ".join(r["text"] for r in con.execute(
            "SELECT text FROM passages WHERE id IN (%s)" % q, ids)))
    add("grounded in source text", bool(given),
        "" if given else "the script cites no source passages")

    # 8. Quotes are word for word from the manuscript, or absent.
    quotes = script.get("quotes") or []
    bad = []
    if c["source_tier"] != "manuscript" and quotes:
        bad = ["quotes present but no manuscript is loaded"]
    else:
        manuscript = _norm(" ".join(r["text"] for r in con.execute(
            "SELECT text FROM passages WHERE property_id=? AND "
            "tier='manuscript'", (c["property_id"],)))) if quotes else ""
        for qt in quotes:
            qtext = _norm(str(qt.get("text", "") if isinstance(qt, dict) else qt))
            if not qtext or qtext not in manuscript:
                bad.append(qtext[:60] or "(empty)")
    add("quotes are word for word", not bad, "; ".join(bad))

    # 9. Invented proof, prices, machine-written phrasing, emojis.
    proof = [w for w in config.INVENTED_PROOF if w in low and w not in given]
    add("no invented proof", not proof, ", ".join(proof))
    add("no price stated", "$" not in text, "")
    tells = [w for w in config.AI_TELLS if w in low]
    add("reads as human copy", not tells, ", ".join(tells))
    add("no emojis", not _EMOJI.search(text))
    add("does not credit AI as author",
        "written by ai" not in low and "ai-written" not in low)

    # 10. Statistics. Any property: a percentage or a number of ten or more
    # must be in the source text the writer was given. Small counts ("three
    # things") are ordinary speech and pass.
    if not prop["requires_claim_ledger"]:
        spoken = " ".join(str(b.get("narration", "")) + " "
                          + str(b.get("on_screen", "")) for b in beats)
        loose = sorted({m for m in _NUM.findall(spoken) if _norm(m) not in given
                        and (m.endswith("%") or _magnitude(m) >= 10)})
        add("no unsourced statistic", not loose,
            "not in the source text: " + ", ".join(loose) if loose else "")

    # 11. History: every figure and fact rests on a sourced claim.
    if prop["requires_claim_ledger"]:
        offered = set(script.get("offered_claim_ids") or [])
        cited, unknown = [], []
        for a in script.get("assertions") or []:
            cid = a.get("claim_id") if isinstance(a, dict) else None
            row = con.execute(
                "SELECT claim FROM claims WHERE id=? AND property_id=? AND "
                "status='verified'", (cid, c["property_id"])).fetchone() \
                if isinstance(cid, int) else None
            if row and cid in offered:
                cited.append(_norm(row["claim"]))
            else:
                unknown.append(str(a)[:60])
        add("assertions cite sourced claims", not unknown, "; ".join(unknown))
        add("rests on a sourced claim", bool(cited),
            "" if cited else "a history script must cite at least one "
            "verified claim from the ledger")
        backing = " ".join(cited) + " " + given
        narr = " ".join(str(b.get("narration", "")) + " "
                        + str(b.get("on_screen", "")) for b in beats)
        loose = sorted({m for m in _NUM.findall(narr)
                        if m.strip("$%,.") and _norm(m) not in backing})
        add("every figure is sourced", not loose,
            "unsourced: " + ", ".join(loose) if loose else "")
        # Names: a person or institution named in the narration must be
        # named in a cited claim or in the source text. The topic and the
        # book's own names are context, not assertions.
        opp = con.execute("SELECT topic FROM opportunities WHERE id=?",
                          (c["opportunity_id"],)).fetchone()
        known = backing + " " + _norm(" ".join(
            [prop["name"], c["series"] or "", opp["topic"] if opp else ""]
            + [r["title"] for r in con.execute(
                "SELECT title FROM titles WHERE property_id=?",
                (c["property_id"],))]))
        spoken = " ".join(str(b.get("narration", "")) for b in beats)
        strangers = []
        for m in _NAME.findall(spoken):
            words = _norm(m).split()
            # A sentence's first word is capitalised whatever it is.
            if " ".join(words) in known or (
                    len(words) > 2 and " ".join(words[1:]) in known):
                continue
            if len(words) == 2 and words[1] in known.split() \
                    and words[0] in _SENTENCE_OPENERS:
                continue
            strangers.append(m)
        strangers = sorted(set(strangers))
        add("every name is sourced", not strangers,
            "not in a cited claim: " + ", ".join(strangers) if strangers else "")

    # 12. A working purchase or landing destination exists for the property.
    dest = con.execute(
        "SELECT 1 FROM destinations WHERE property_id=? AND (last_status IS "
        "NULL OR last_status NOT IN (0, 404, 410))",
        (c["property_id"],)).fetchone()
    add("destination available", bool(dest))
    return checks


def inspect(con, content_id: int) -> dict:
    """Run both layers and move the script to approved or rejected."""
    c = con.execute("SELECT * FROM content WHERE id=?", (content_id,)).fetchone()
    checks = mechanical(con, c)
    failed = [k for k in checks if not k["ok"]]
    script = db.unj(c["script"], {})
    rubric = "\n".join("- %s (%s): 0-%d" % (key, label, top)
                       for key, label, top in config.RUBRIC)
    prop = con.execute("SELECT name, voice_direction FROM properties WHERE id=?",
                       (c["property_id"],)).fetchone()
    user = (
        "BOOK PROPERTY: %s\nVOICE IT MUST HAVE: %s\nSCRIPT:\n%s\n\n"
        "Score each part:\n%s\nAlso return `unsupported` (a list of any "
        "factual statements in the narration that the script gives no source "
        "for; empty if none) and `notes` (two sentences). JSON only."
        % (prop["name"], prop["voice_direction"], db.j({
            k: script.get(k) for k in ("concept", "viewer", "hook",
                                       "first_frame", "beats", "cta",
                                       "caption")}), rubric))
    out, stub = llm.complete_json(roles.system("supervisor"), user,
                                  cfg=config.inspector_llm(), task="inspect",
                                  temperature=0.1, max_tokens=700)
    parts, score = {}, 0
    for key, _label, top in config.RUBRIC:
        try:
            parts[key] = max(0, min(top, int(out.get(key, 0))))
        except (TypeError, ValueError):
            parts[key] = 0
        score += parts[key]
    unsupported = [str(x)[:120] for x in (out.get("unsupported") or [])
                   if str(x).strip()]
    if unsupported:
        checks.append({"name": "inspector found no unsupported statements",
                       "ok": False, "detail": "; ".join(unsupported)})
        failed.append(checks[-1])
    parts["notes"] = str(out.get("notes", ""))[:400]
    ok = not failed and score >= config.PUBLISH_THRESHOLD
    reason = ""
    if failed:
        reason = "failed checks: " + "; ".join(
            k["name"] + (" (" + k["detail"] + ")" if k["detail"] else "")
            for k in failed)
    elif not ok:
        reason = "score %d is below %d" % (score, config.PUBLISH_THRESHOLD)
    creative.set_state(con, content_id, "approved" if ok else "rejected",
                       reason, score=score, score_parts=db.j(parts),
                       checks=db.j(checks), stub=int(bool(stub) or c["stub"]))
    return {"content": content_id, "approved": ok, "score": score,
            "failed": [k["name"] for k in failed]}
