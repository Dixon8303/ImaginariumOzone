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

from . import config, creative, db, llm, render, roles, sources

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
_DOLLARS = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?")
_EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")


def _magnitude(token: str) -> float:
    try:
        return float(token.strip("$%").replace(",", "").rstrip("."))
    except ValueError:
        return 0.0


_norm = sources.plain


def _cited_claims(con, c, script: dict) -> tuple:
    """The verified claims a script's assertions rest on, and the assertions
    that rest on none: an id that is not a verified claim of this property,
    or one the writer was never offered."""
    offered = set(script.get("offered_claim_ids") or [])
    cited, unknown = [], []
    for a in script.get("assertions") or []:
        cid = a.get("claim_id") if isinstance(a, dict) else None
        row = con.execute(
            "SELECT claim FROM claims WHERE id=? AND property_id=? AND "
            "status='verified'", (cid, c["property_id"])).fetchone() \
            if isinstance(cid, int) and not isinstance(cid, bool) else None
        if row and cid in offered:
            cited.append(_norm(row["claim"]))
        else:
            unknown.append(str(a)[:60])
    return cited, unknown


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
    words = sum(len(_WORDS.findall(str(b.get("narration", "")))) for b in beats)
    length_note = "%.0f s against %d-%d s" % (seconds, lo, hi)
    if c["format"] in render.NARRATED_FORMATS \
            and c["length_bucket"] in config.LENGTH_BUCKETS:
        # Said in words too, because words are what a writer can count.
        few, many = creative.word_range(c["length_bucket"])
        length_note += ": %d words of narration, %d to %d allowed" % (
            words, few, many)
    add("length in bucket", lo - tol <= seconds <= hi + tol, length_note)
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
        bad = [q[:60] for q in sources.misquotes(
            quotes, sources.manuscript_plain(con, c["property_id"])
            if quotes else "")]
    add("quotes are word for word", not bad, "; ".join(bad))

    # 9. Invented proof, prices, machine-written phrasing, emojis.
    proof = [w for w in config.INVENTED_PROOF if w in low and w not in given]
    add("no invented proof", not proof, ", ".join(proof))
    if prop["requires_claim_ledger"]:
        # History: a dollar amount is a fact of record when a claim the
        # script cites gives that amount, and a price in every other case.
        record = " ".join(_cited_claims(con, c, script)[0])
        loose_money = sorted({m for m in _DOLLARS.findall(text)
                              if _norm(m).replace(" ", "") not in record})
        add("no price stated", not loose_money and
            text.count("$") == len(_DOLLARS.findall(text)),
            "not in a cited claim: " + ", ".join(loose_money)
            if loose_money else "")
    else:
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
        cited, unknown = _cited_claims(con, c, script)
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


def _stems(text: str) -> list:
    """Content words, lower case, plural s dropped, common words left out."""
    out = []
    for w in _WORDS.findall(str(text).lower()):
        w = w.strip("'\u2019-").replace("\u2019", "'")
        if w.endswith("'s"):
            w = w[:-2]
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        if len(w) > 1 and w not in sources._STOP:
            out.append(w)
    return out


def weigh_findings(findings, script_text: str, source_text: str,
                   strict: bool) -> tuple:
    """Split the inspector's `unsupported` list into findings that stand and
    findings set aside.

    One kind is set aside, and only for a property that is not history: the
    finding quotes a line that is in the script, and every content word of
    that line is in the source text the writer was given. Such a line
    restates the source; it is not an invention. Everything else stands,
    including any finding the inspector did not put in the asked-for form.
    """
    script_words = set(_stems(script_text))
    source_words = set(_stems(source_text))
    stand, aside = [], []
    for f in findings or []:
        if isinstance(f, dict):
            quote = str(f.get("quote", "")).strip()
            why = str(f.get("why", "")).strip()
        else:
            quote, why = str(f).strip(), ""
        if not quote and not why:
            continue
        label = (quote + (" (" + why + ")" if why else ""))[:160]
        words = _stems(quote)
        in_script = bool(words) and (
            sum(w in script_words for w in words) / len(words)
            >= config.FINDING_QUOTE_MATCH)
        from_source = bool(words) and all(w in source_words for w in words)
        if not strict and in_script and from_source:
            aside.append(label)
        else:
            stand.append(label)
    return stand, aside


def _source_text(con, c, script: dict, prop) -> tuple:
    """What the writer was given, for the inspector to read and for
    `weigh_findings` to compare against."""
    shown, words = [], [prop["name"]]
    title = con.execute("SELECT title, subtitle FROM titles WHERE id=?",
                        (c["title_id"],)).fetchone()
    if title:
        words += [title["title"] or "", title["subtitle"] or ""]
    for pid in script.get("source_passage_ids") or []:
        row = con.execute("SELECT text FROM passages WHERE id=?",
                          (pid,)).fetchone()
        if row:
            shown.append("[%s] %s" % (pid, row["text"][:700]))
            words.append(row["text"])
    for kid in script.get("offered_claim_ids") or []:
        row = con.execute("SELECT claim, source FROM claims WHERE id=? AND "
                          "status='verified'", (kid,)).fetchone()
        if row:
            shown.append("[claim %s] %s (source: %s)" % (
                kid, row["claim"], row["source"]))
            words.append(row["claim"])
    words += creative.CTAS.get(c["cta_stage"], [])
    return ("\n".join(shown) or "none on file",
            title["title"] if title else prop["name"], " ".join(words))


def inspect(con, content_id: int) -> dict:
    """Run both layers and move the script to approved or rejected."""
    c = con.execute("SELECT * FROM content WHERE id=?", (content_id,)).fetchone()
    checks = mechanical(con, c)
    failed = [k for k in checks if not k["ok"]]
    script = db.unj(c["script"], {})
    rubric = "\n".join("- %s (%s): 0-%d" % (key, label, top)
                       for key, label, top in config.RUBRIC)
    prop = con.execute("SELECT name, voice_direction, requires_claim_ledger "
                       "FROM properties WHERE id=?",
                       (c["property_id"],)).fetchone()
    shown, book, source_words = _source_text(con, c, script, prop)
    user = (
        "BOOK PROPERTY: %s\nBOOK: %s\nVOICE IT MUST HAVE: %s\n\n"
        "SOURCE TEXT (what the writer was given; the script may restate any "
        "of it):\n%s\n\nSCRIPT:\n%s\n\n"
        "Score each part:\n%s\n"
        "Also return `unsupported`: a list of {\"quote\": the exact words "
        "from the script, \"why\": one sentence}. List a line only if it "
        "states as fact something the SOURCE TEXT does not say: a number, a "
        "date, a named person or organisation, an event, what the book "
        "contains, who wrote it or what they have done, an award, a review, "
        "or a result a reader will get. Do not list an opinion, a question, "
        "an invitation, a description of a feeling, the call to action, the "
        "book's title, or any line that restates the SOURCE TEXT. An empty "
        "list if there are none. And `notes` (two sentences). JSON only."
        % (prop["name"], book, prop["voice_direction"], shown, db.j({
            k: script.get(k) for k in ("concept", "viewer", "hook",
                                       "first_frame", "beats", "cta",
                                       "caption")}), rubric))
    out, stub = llm.complete_json(roles.system("supervisor"), user,
                                  cfg=config.inspector_llm(), task="inspect",
                                  temperature=0.1, max_tokens=900)
    parts, score = {}, 0
    for key, _label, top in config.RUBRIC:
        try:
            parts[key] = max(0, min(top, int(out.get(key, 0))))
        except (TypeError, ValueError):
            parts[key] = 0
        score += parts[key]
    found = out.get("unsupported") or []
    if not isinstance(found, list):
        found = [found]
    spoken = " ".join(
        " ".join(str(b.get(k, "")) for k in ("narration", "on_screen"))
        for b in script.get("beats") or [] if isinstance(b, dict))
    spoken += " " + " ".join(str(script.get(k, "")) for k in (
        "hook", "caption", "cta")) + " " + str(
            (script.get("first_frame") or {}).get("text", ""))
    unsupported, aside = weigh_findings(
        found, spoken, source_words, bool(prop["requires_claim_ledger"]))
    if unsupported:
        checks.append({"name": "inspector found no unsupported statements",
                       "ok": False, "detail": "; ".join(unsupported)})
        failed.append(checks[-1])
    if aside:
        # Kept on the record: a finding is never dropped without a trace.
        checks.append({"name": "inspector findings set aside",
                       "ok": True, "detail": "restates the source text: "
                       + "; ".join(aside)})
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
