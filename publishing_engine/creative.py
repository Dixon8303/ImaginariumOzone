"""Creative development: hooks, then the script.

The writer receives a short pack, not the book: the voice brief, the few
passages that bear on the topic, the sourced claims it may use, and what has
already worked. Small packs are deliberate. The local model has a limited
context and repeats itself when it is given too much.
"""

from __future__ import annotations

import re

from . import config, db, llm, roles, sources
from .jobs import Blocked

CTAS = {
    "discovery": ["Follow for the next part", "Join the conversation",
                  "Share your experience", "Watch the next episode"],
    "interest": ["Discover the book behind this story",
                 "Find the full story in the book", "Explore the series",
                 "See what happens next"],
    "purchase": ["Get your copy", "Read the complete book",
                 "Shop the collection"],
}


def new_content(con, opportunity, length_bucket: str = "20-35",
                cta_stage: str = "discovery", experiment_id=None,
                arm: str = "", fmt: str = "narrated_story") -> int:
    # The first published title in catalog order is the property's lead book.
    title = con.execute(
        "SELECT id FROM titles WHERE property_id=? AND status='published' AND "
        "verified=1 ORDER BY rowid LIMIT 1", (opportunity["property_id"],)).fetchone()
    t = db.now()
    cur = con.execute(
        "INSERT INTO content (created_at, updated_at, property_id, title_id, "
        "opportunity_id, series, pillar, format, length_bucket, cta_stage, "
        "experiment_id, arm) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (t, t, opportunity["property_id"], title["id"] if title else None,
         opportunity["id"], opportunity["series"], opportunity["pillar"], fmt,
         length_bucket, cta_stage, experiment_id, arm))
    con.execute("UPDATE opportunities SET state='used' WHERE id=?",
                (opportunity["id"],))
    return cur.lastrowid


def set_state(con, content_id: int, state: str, reason: str = "", **cols):
    sets, args = ["state=?", "block_reason=?", "updated_at=?"], [state, reason,
                                                                 db.now()]
    for k, v in cols.items():
        sets.append(k + "=?")
        args.append(v)
    args.append(content_id)
    con.execute("UPDATE content SET %s WHERE id=?" % ", ".join(sets), args)


def _pack(con, c) -> dict:
    """Everything a writer may know about this piece."""
    pid = c["property_id"]
    opp = con.execute("SELECT * FROM opportunities WHERE id=?",
                      (c["opportunity_id"],)).fetchone()
    prop = con.execute("SELECT * FROM properties WHERE id=?", (pid,)).fetchone()
    title = con.execute("SELECT * FROM titles WHERE id=?",
                        (c["title_id"],)).fetchone()
    aud = con.execute("SELECT description FROM audiences WHERE property_id=? "
                      "AND role='primary'", (pid,)).fetchone()
    passages = sources.find_passages(con, pid, opp["topic"])
    if not passages:
        raise Blocked("no source text for %s: load the manuscript or add "
                      "sales-page copy to the catalog" % pid)
    claims = sources.find_claims(con, pid, opp["topic"]) \
        if prop["requires_claim_ledger"] else []
    wins = [r["statement"] for r in con.execute(
        "SELECT statement FROM learnings WHERE kind='winning_hook' AND "
        "property_id IN (?, '') ORDER BY id DESC LIMIT 5", (pid,))]
    return {"opp": opp, "prop": prop, "title": title, "passages": passages,
            "claims": claims, "wins": wins,
            "viewer": aud["description"] if aud else "",
            "voice": sources.voice_brief(con, pid)}


def develop_hooks(con, content_id: int) -> dict:
    c = con.execute("SELECT * FROM content WHERE id=?", (content_id,)).fetchone()
    pack = _pack(con, c)
    record = ""
    if pack["prop"]["requires_claim_ledger"]:
        # A history opening is a statement of record like any other line:
        # the director sees the sourced claims the writer will have to cite.
        record = ("SOURCED CLAIMS (an opening line may state only what these "
                  "say; no fact, figure or name from anywhere else):\n%s\n\n"
                  % ("\n".join("- " + k["claim"] for k in pack["claims"])
                     or "none on this topic"))
    user = (
        "TOPIC: %s\nBOOK: %s%s\nVIEWER: %s\nSERIES: %s\nVOICE:\n%s\n\n"
        "SOURCE TEXT (the only facts you may use):\n%s\n\n%s%s"
        "Propose %d opening concepts that differ in kind. Use these kinds, one "
        "each: curiosity, emotional, intellectual, story, commercial (pick the "
        "%d that suit the topic). Return JSON: {\"hooks\": [{\"type\", "
        "\"hook\" (first spoken line), \"first_frame_text\" (%d words or "
        "fewer), \"first_frame_visual\" (exactly what is on screen in frame "
        "one)}], \"chosen\": index of the strongest, \"why\": one sentence}."
        % (pack["opp"]["topic"], pack["title"]["title"] if pack["title"] else
           pack["prop"]["name"],
           (": " + pack["title"]["subtitle"]) if pack["title"]
           and pack["title"]["subtitle"] else "",
           pack["viewer"], c["series"] or "none", pack["voice"],
           "\n".join("- " + p["text"][:500] for p in pack["passages"][:3]),
           record,
           ("OPENINGS THAT HAVE WORKED BEFORE:\n" + "\n".join(
               "- " + w for w in pack["wins"]) + "\n\n") if pack["wins"] else "",
           config.MIN_HOOK_CONCEPTS, config.MIN_HOOK_CONCEPTS,
           config.FIRST_FRAME_MAX_WORDS))
    out, stub = llm.complete_json(roles.system("creative_director"), user,
                                  task="hooks", temperature=0.9)
    hooks = [h for h in out.get("hooks", []) if isinstance(h, dict)
             and h.get("hook")]
    kinds = {str(h.get("type", "")).lower() for h in hooks}
    if len(hooks) < config.MIN_HOOK_CONCEPTS or len(kinds) < config.MIN_HOOK_CONCEPTS:
        raise llm.Retry("creative director returned %d hooks of %d kinds; "
                        "%d different kinds are required"
                        % (len(hooks), len(kinds), config.MIN_HOOK_CONCEPTS))
    chosen = out.get("chosen", 0)
    chosen = chosen if isinstance(chosen, int) and 0 <= chosen < len(hooks) else 0
    # An experiment arm on hook_type overrides the director's preference.
    if c["arm"] and c["experiment_id"]:
        exp = con.execute("SELECT variable FROM experiments WHERE id=?",
                          (c["experiment_id"],)).fetchone()
        if exp and exp["variable"] == "hook_type":
            for i, h in enumerate(hooks):
                if str(h.get("type", "")).lower() == c["arm"]:
                    chosen = i
    for i, h in enumerate(hooks):
        h["chosen"] = (i == chosen)
    set_state(con, content_id, "hooks_ready", hooks=db.j(hooks),
              hook_type=str(hooks[chosen].get("type", "")).lower(),
              stub=int(bool(stub)))
    return {"content": content_id, "hooks": len(hooks),
            "hook_type": hooks[chosen].get("type")}


NARRATED_FORMATS = ("narrated_story",)
BEAT_ROLES = ("hook", "development", "escalation", "payoff", "conversion")
_SPOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9'\u2019-]*")


def word_range(length_bucket: str) -> tuple:
    """The fewest and the most words of narration a length can carry."""
    lo, hi = config.LENGTH_BUCKETS[length_bucket]
    return (int(lo * config.WORDS_PER_SECOND * config.MIN_NARRATION_FILL) + 4,
            int(hi * config.WORDS_PER_SECOND))


def beat_budget(length_bucket: str) -> list:
    """About how many words each beat gets, so the whole lands mid-range."""
    few, many = word_range(length_bucket)
    total = (few + many) // 2
    return [max(3, round(total * share)) for share in config.BEAT_WORD_SHARE]


def time_beats(script: dict) -> None:
    """A narrated beat lasts as long as its words take to say. The writer's
    own figure is kept for the record and not trusted: the voice sets the
    pace at render, so the checks must measure what will be rendered."""
    for beat in script.get("beats") or []:
        if not isinstance(beat, dict):
            continue
        words = len(_SPOKEN.findall(str(beat.get("narration", ""))))
        if "seconds" in beat:
            beat["seconds_as_written"] = beat["seconds"]
        beat["seconds"] = round(max(config.MIN_BEAT_SEC,
                                    words / config.WORDS_PER_SECOND), 1)


_ID_MARK = re.compile(r"\s*\[\s*(?:claim|passage)?\s*#?\d+\s*\]\s*", re.I)
_ID_DIGITS = re.compile(r"\d+")
_COPY_KEYS = ("narration", "on_screen")


def _unmark(text: str) -> str:
    text = _ID_MARK.sub(" ", text).strip()
    return re.sub(r"\s+([.,;:!?])", r"\1", text)


def narration_words(script: dict) -> int:
    return sum(len(_SPOKEN.findall(str(b.get("narration", ""))))
               for b in script.get("beats") or [] if isinstance(b, dict))


def tidy(script: dict) -> None:
    """Put a draft's bookkeeping in one form. The brief numbers its passages
    and claims, and a model copies those numbers in several shapes: "34" for
    34, and "[34]" left in front of a sentence, where the voice would read
    it aloud. Nothing a viewer is told is changed here: an id that names no
    sourced claim is still refused by the gate."""
    for a in script.get("assertions") or []:
        if isinstance(a, dict) and isinstance(a.get("claim_id"), str):
            found = _ID_DIGITS.findall(a["claim_id"])
            if len(found) == 1:
                a["claim_id"] = int(found[0])
    for beat in script.get("beats") or []:
        if not isinstance(beat, dict):
            continue
        for key in _COPY_KEYS:
            if isinstance(beat.get(key), str):
                beat[key] = _unmark(beat[key])
    for key in ("hook", "caption"):
        if isinstance(script.get(key), str):
            script[key] = _unmark(script[key])


def shortfalls(script: dict, length_bucket: str, book=None) -> list:
    """What a count can find wrong with a draft, in words a writer can act
    on. The gate makes the same counts; this is the writer checking its own
    arithmetic first, not a verdict on the script."""
    few, many = word_range(length_bucket)
    words = narration_words(script)
    out = []
    if words > many:
        now = {str(b.get("role", "")): len(_SPOKEN.findall(
            str(b.get("narration", "")))) for b in script.get("beats") or []
            if isinstance(b, dict)}
        out.append("The narration has %d words. The most allowed is %d. Cut "
                   "%d words or more by saying fewer things, and keep every "
                   "beat. Words now and words to aim for: %s."
                   % (words, many, words - many, ", ".join(
                       "%s %d (aim for %d)" % (role, now.get(role, 0), n)
                       for role, n in zip(BEAT_ROLES,
                                          beat_budget(length_bucket)))))
    elif words < few:
        out.append("The narration has %d words. The fewest allowed is %d."
                   % (words, few))
    first = script.get("first_frame") or {}
    shown = len(_SPOKEN.findall(str(first.get("text", "")))) \
        if isinstance(first, dict) else 0
    if shown > config.FIRST_FRAME_MAX_WORDS:
        out.append("The opening-screen text has %d words. The most allowed "
                   "is %d." % (shown, config.FIRST_FRAME_MAX_WORDS))
    # `book` is the manuscript as compared, "" when only sales copy is
    # loaded, and None when the caller is not checking quotes.
    quotes = script.get("quotes") or []
    if book == "" and quotes:
        out.append("No manuscript is loaded, so `quotes` must be empty.")
    elif book:
        for line in sources.misquotes(quotes, book)[:6]:
            out.append("`quotes` lists \"%s\", which is not in the passages "
                       "word for word. Copy the passage's own words exactly, "
                       "or take the line out of `quotes`: your own sentences "
                       "are not quotes." % line[:120])
    roles_got = [str(b.get("role", "")) for b in script.get("beats") or []
                 if isinstance(b, dict) and str(b.get("narration", "")).strip()]
    missing = [r for r in BEAT_ROLES if r not in roles_got]
    if missing:
        out.append("These beats have no narration: %s. Every beat needs a "
                   "`role` and a `narration`." % ", ".join(missing))
    return out


def beat_caps(length_bucket: str) -> list:
    """The most words each beat may have for the whole to fit its length."""
    many = word_range(length_bucket)[1]
    caps = [max(3, int(many * share)) for share in config.BEAT_WORD_SHARE]
    caps[1] += many - sum(caps) if sum(caps) < many else 0
    return caps


def shorten(script: dict, length_bucket: str) -> bool:
    """Ask for the five spoken lines again, each inside its share of the
    words. A narrower job than writing the script, for a draft whose only
    fault is its length. The shorter lines are taken only if every beat
    still speaks and the whole now fits; otherwise the draft is left as it
    was for the gate to judge."""
    beats = [b for b in script.get("beats") or [] if isinstance(b, dict)]
    lines = {str(b.get("role", "")): str(b.get("narration", "")) for b in beats}
    caps = dict(zip(BEAT_ROLES, beat_caps(length_bucket)))
    if any(not lines.get(role) for role in BEAT_ROLES):
        return False
    user = ("These five lines are the narration of one short video. Together "
            "they are too long to say in the time. Write each again in at "
            "most the number of words given, keeping what it says and the "
            "order. Say less: drop a detail, never add one. Add no fact, "
            "name or figure. A line may keep the book's exact words only by "
            "stopping early, never by skipping words in the middle.\n\n%s\n\n"
            "Return JSON with exactly these keys: %s."
            % ("\n".join("%s (at most %d words): %s"
                         % (role, caps[role], lines[role])
                         for role in BEAT_ROLES), ", ".join(BEAT_ROLES)))
    out, stub = llm.complete_json(roles.system("scriptwriter"), user,
                                  task="script", temperature=0.3,
                                  max_tokens=600)
    if stub or not isinstance(out, dict):
        return False
    new = {role: _unmark(str(out.get(role) or "")) for role in BEAT_ROLES}
    total = sum(len(_SPOKEN.findall(v)) for v in new.values())
    few, many = word_range(length_bucket)
    if any(not v for v in new.values()) or not few <= total <= many:
        return False
    for b in beats:
        if b.get("role") in new:
            b["narration"] = new[b["role"]]
    return True


def write_script(con, content_id: int) -> dict:
    c = con.execute("SELECT * FROM content WHERE id=?", (content_id,)).fetchone()
    pack = _pack(con, c)
    hooks = db.unj(c["hooks"], [])
    hook = next((h for h in hooks if h.get("chosen")), hooks[0] if hooks else None)
    if not hook:
        raise Blocked("no hook chosen for content %s" % content_id)
    lo, hi = config.LENGTH_BUCKETS[c["length_bucket"]]
    tier = pack["passages"][0]["tier"]
    ledger = bool(pack["prop"]["requires_claim_ledger"])
    few, many = word_range(c["length_bucket"])
    budget = beat_budget(c["length_bucket"])
    rules = [
        "Length %d to %d seconds; between %d and %d words of narration in "
        "total. Count them. More than %d words is rejected."
        % (lo, hi, few, many, many),
        "Beats in this order, with these role names: hook, development, "
        "escalation, payoff, conversion.",
        "Words of narration per beat, about: %s." % ", ".join(
            "%s %d" % (role, n) for role, n in zip(BEAT_ROLES, budget)),
        "One call to action, taken from: %s." % "; ".join(CTAS[c["cta_stage"]]),
        "Opening-screen text: %d words or fewer." % config.FIRST_FRAME_MAX_WORDS,
        "State no price.",
        "At most %d hashtags, without the # sign." % config.MAX_HASHTAGS,
    ]
    if tier == "manuscript":
        rules.append("`quotes`: lines taken word for word from the passages, "
                     "each as {\"text\", \"passage_id\"}. Copy every word in "
                     "order and skip none; to shorten a sentence, stop where "
                     "the passage has a comma, a dash or a full stop. Anything "
                     "not word for word is your own copy and stays out of "
                     "`quotes`. If you copied nothing, `quotes` is empty.")
    else:
        rules.append("You have sales-page copy, not the manuscript. Do not "
                     "quote the book or describe scenes from it; `quotes` "
                     "must be empty.")
    if ledger:
        rules.append(
            "This property is history. `assertions`: every statement of "
            "record in the narration, each as {\"text\", \"claim_id\"} where "
            "claim_id is the number of a SOURCED CLAIM above. A passage "
            "number is not a claim. A figure, date or historical fact with "
            "no sourced claim may not appear anywhere in the script.")
        rules.append(
            "Build the script on at most %d of the sourced claims. Tell one "
            "thing well; leave the others out."
            % config.LEDGER_CLAIMS_PER_SCRIPT)
        rules.append(
            "A dollar amount may appear only as a sourced claim gives it.")
    rules.append(
        "Passage and claim numbers belong in `quotes` and `assertions` only. "
        "No number in brackets, and no reference to a passage or a claim, in "
        "the narration, on screen or in the caption.")
    # A rewrite is told what was wrong with the draft it replaces.
    again = ""
    if c["state"] == "rejected" and c["block_reason"]:
        again = ("\n\nYOUR LAST DRAFT WAS REJECTED. Reason: %s\nWrite a new "
                 "draft that fixes exactly this and keeps every rule above."
                 % c["block_reason"][:600])
    user = (
        "TOPIC: %s\nBOOK: %s\nVIEWER: %s\nCHOSEN OPENING: %s\nOPENING SCREEN: "
        "\"%s\" over %s\nVOICE:\n%s\n\nPASSAGES:\n%s\n\n%sRULES:\n%s\n\n"
        "Return JSON with keys concept, viewer, hook, first_frame {text, "
        "visual}, beats [{role, seconds, narration, on_screen, visual}], "
        "audio, cta, caption, hashtags, quotes, assertions."
        % (pack["opp"]["topic"],
           pack["title"]["title"] if pack["title"] else pack["prop"]["name"],
           pack["viewer"], hook.get("hook"), hook.get("first_frame_text", ""),
           hook.get("first_frame_visual", ""), pack["voice"],
           "\n".join("passage %d: %s" % (p["id"], p["text"][:700])
                     for p in pack["passages"]),
           ("SOURCED CLAIMS:\n" + ("\n".join(
               "claim %d: %s (source: %s)" % (k["id"], k["claim"], k["source"])
               for k in pack["claims"]) or "none on this topic") + "\n\n")
           if ledger else "",
           "\n".join("- " + r for r in rules))) + again
    script, stub = llm.complete_json(roles.system("scriptwriter"), user,
                                     task="script", temperature=0.7,
                                     max_tokens=2200)
    if not isinstance(script, dict) or not script.get("beats"):
        raise llm.Retry("scriptwriter returned no beats")
    tidy(script)
    book = sources.manuscript_plain(con, c["property_id"]) \
        if tier == "manuscript" else ""
    repairs = 0
    while not stub and repairs < config.SCRIPT_REPAIRS:
        wrong = shortfalls(script, c["length_bucket"], book)
        if not wrong:
            break
        repairs += 1
        if len(wrong) == 1 and narration_words(script) > many:
            # Only the length is wrong: the narrow job does it best.
            if shorten(script, c["length_bucket"]):
                continue
        fixed, _ = llm.complete_json(
            roles.system("scriptwriter"),
            user + "\n\nYOUR DRAFT:\n" + db.j(script) + "\n\nCOUNTED "
            "AGAINST THE RULES, THIS DRAFT FAILS:\n" + "\n".join(
                "- " + w for w in wrong) + "\nReturn the whole script again "
            "as JSON with the same keys, with exactly this put right and "
            "every other rule kept. Add no new fact.",
            task="script", temperature=0.4, max_tokens=2200)
        if isinstance(fixed, dict) and fixed.get("beats"):
            tidy(fixed)
            script = fixed
    script["repairs"] = repairs
    if c["format"] in NARRATED_FORMATS:
        time_beats(script)
    script["source_passage_ids"] = [p["id"] for p in pack["passages"]]
    script["offered_claim_ids"] = [k["id"] for k in pack["claims"]]
    set_state(con, content_id, "scripted", script=db.j(script),
              source_tier=tier, stub=int(bool(stub) or c["stub"]))
    out = config.path("scripts") / ("content_%05d.json" % content_id)
    out.write_text(db.j(script), encoding="utf-8")
    return {"content": content_id, "beats": len(script["beats"]), "tier": tier}
