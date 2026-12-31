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
    user = (
        "TOPIC: %s\nBOOK: %s%s\nVIEWER: %s\nSERIES: %s\nVOICE:\n%s\n\n"
        "SOURCE TEXT (the only facts you may use):\n%s\n\n%s"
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
                     "each as {\"text\", \"passage_id\"}. Anything not word "
                     "for word is your own copy and stays out of `quotes`.")
    else:
        rules.append("You have sales-page copy, not the manuscript. Do not "
                     "quote the book or describe scenes from it; `quotes` "
                     "must be empty.")
    if ledger:
        rules.append(
            "This property is history. `assertions`: every statement of "
            "record in the narration, each as {\"text\", \"claim_id\"} using "
            "a SOURCED CLAIM id below. A figure, date or historical fact "
            "with no sourced claim may not appear anywhere in the script.")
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
           "\n".join("[%d] %s" % (p["id"], p["text"][:700])
                     for p in pack["passages"]),
           ("SOURCED CLAIMS:\n" + ("\n".join(
               "[%d] %s (source: %s)" % (k["id"], k["claim"], k["source"])
               for k in pack["claims"]) or "none on this topic") + "\n\n")
           if ledger else "",
           "\n".join("- " + r for r in rules))) + again
    script, stub = llm.complete_json(roles.system("scriptwriter"), user,
                                     task="script", temperature=0.7,
                                     max_tokens=2200)
    if not isinstance(script, dict) or not script.get("beats"):
        raise llm.Retry("scriptwriter returned no beats")
    if c["format"] in NARRATED_FORMATS:
        time_beats(script)
    script["source_passage_ids"] = [p["id"] for p in pack["passages"]]
    script["offered_claim_ids"] = [k["id"] for k in pack["claims"]]
    set_state(con, content_id, "scripted", script=db.j(script),
              source_tier=tier, stub=int(bool(stub) or c["stub"]))
    out = config.path("scripts") / ("content_%05d.json" % content_id)
    out.write_text(db.j(script), encoding="utf-8")
    return {"content": content_id, "beats": len(script["beats"]), "tier": tier}
