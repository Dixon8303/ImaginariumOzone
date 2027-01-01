"""Command line for the publishing engine.

    python3 -m publishing_engine <command>

`tick` is the only command the scheduler runs. Everything else is for the
operator or for an agent that hands work in (a publishing receipt, a sales
export, a trend observation).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from . import (__version__, catalog, commerce, config, dashboard, db, doctor,
               exchange, firstrun, intelligence, jobs, learn, measure,
               library, narrator, orchestrator, publish, roles, sources)


def _print(obj) -> None:
    if isinstance(obj, str):
        print(obj)
    else:
        print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def cmd_init(a):
    con = db.open_db()
    seeded = catalog.load_seed(con)
    master = catalog.write_master(con)
    _print({"home": str(config.home()), "database": str(config.db_path()),
            "catalog": seeded, "catalog_master": master})
    print("\nNext: list the books and their manuscripts in %s and run "
          "`library sync`." % library.shelf_path())


def cmd_doctor(a):
    lines = doctor.run()
    if a.json:
        _print(lines)
    else:
        print(doctor.render_text(lines))
    return 1 if any(ln["status"] == "fail" for ln in lines) else 0


def cmd_first_run(a):
    out = firstrun.run(a.ticks, not a.no_open)
    if a.json:
        _print(out)
    else:
        print(firstrun.render_text(out))
    return 0 if out["status"] == "video" else 1


def _say_voice(d) -> str:
    if d["source"] == "voicestudio":
        return "VoiceStudio%s" % (
            ", voice %s" % d["voice"] if d["voice"] else ", no voice chosen")
    if d["source"] == "command":
        return "your voice command%s" % (
            " (voice: %s)" % d["voice"] if d["voice"] else "")
    if d["source"] == "say":
        return "the Mac's built-in voice (no voice command is set)"
    return "none"


def _print_voice_test(out, opened=True) -> None:
    if not out["ok"]:
        print("THE VOICE DID NOT SPEAK.\n  %s" % out["error"])
        return
    print("The voice spoke: %.1f seconds for %d words (%.2f words a second)."
          % (out["seconds"], out["words"], out["words_per_second"]))
    print("  Listen: %s" % out["file"])
    if out.get("pace_off"):
        print("  Its pace is more than %d%% from the %.1f words a second "
              "scripts are sized for, so videos may miss their length slot.%s"
              % (config.NARRATOR_PACE_TOLERANCE * 100,
                 config.WORDS_PER_SECOND,
                 "\n  To match it:  narrator tune"
                 if out.get("source") == "voicestudio" else
                 " Set your voice tool to speak nearer that pace."))
    if opened and sys.platform == "darwin":
        subprocess.run(["open", out["file"]], check=False)


def _print_tune(out, opened=True) -> int:
    if out["status"] == "not_tunable":
        print("The engine can only set the speed of a VoiceStudio voice. "
              "Set your voice tool to speak at about %.1f words a second."
              % out["target"])
        return 1
    print("Matching the voice to the %.1f words a second scripts are sized "
          "for:" % out["target"])
    for s in out["steps"]:
        print("  speed %.2f: %.2f words a second"
              % (s["speed"], s["words_per_second"]))
    if out["status"] == "silent":
        print("NOT SAVED. THE VOICE DID NOT SPEAK.\n  %s\nNothing was "
              "changed." % out["error"])
        return 1
    if out["status"] == "not_matched":
        print("NOT SAVED. No speed between %.1f and %.1f brought this voice "
              "within %d%% of that pace. Nothing was changed."
              % (config.VOICE_SPEED_RANGE + (
                  config.NARRATOR_TUNE_TOLERANCE * 100,)))
        return 1
    if out["saved"] and out["backup"]:
        print("Saved speed %.2f in %s" % (out["speed"],
                                          firstrun.settings_file()))
    elif out["saved"]:
        print("Speed %.2f holds for this run only: there is no settings "
              "file at %s. Run install.sh first."
              % (out["speed"], firstrun.settings_file()))
    else:
        print("The voice already speaks at that pace. Nothing was changed.")
    print("  Listen: %s\n  You should hear every word of the passage, at a "
          "natural pace." % out["file"])
    if opened and sys.platform == "darwin":
        subprocess.run(["open", out["file"]], check=False)
    return 0


def cmd_narrator(a):
    if a.action == "show":
        d = narrator.describe()
        print("Narration voice: %s" % _say_voice(d))
        if d["command"]:
            print("  Command: %s" % d["command"])
        return 0
    if a.action == "test":
        out = narrator.test()
        print("Narration voice: %s" % _say_voice(out))
        _print_voice_test(out, not a.no_open)
        return 0 if out["ok"] else 1
    if a.action == "tune":
        return _print_tune(narrator.tune(), not a.no_open)
    if a.action == "voices":
        from . import voicestudio
        try:
            rows = voicestudio.voices()
        except (jobs.Blocked, OSError, ValueError) as exc:
            print("VoiceStudio could not be asked: %s" % exc)
            return 1
        print("Voices in VoiceStudio:")
        for v in rows:
            print("  %-8s %s  (id %s)" % (
                "yours" if v["saved"] else "stock", v["name"], v["id"]))
        return 0
    if a.action == "use":
        if a.command != "voicestudio":
            print("Say which tool:  narrator use voicestudio")
            return 1
        out = narrator.use_voicestudio(a.voice or "")
        if out["status"] == "unreachable":
            print("NOT SAVED. %s\nNothing was changed." % out["error"])
            return 1
        if out["status"] in ("none", "choose", "unknown"):
            print({"none": "VoiceStudio has no saved voice yet. Save your "
                           "cloned voice in the app, then run this again.",
                   "choose": "VoiceStudio has more than one saved voice. "
                             "Run this again with the one to use:",
                   "unknown": "VoiceStudio has no saved voice by that name. "
                              "The ones it has:"}[out["status"]])
            for v in out["clones"]:
                print('    narrator use voicestudio --voice "%s"' % v["name"])
            print("Nothing was changed.")
            return 1
        print("VoiceStudio voice: %s" % out["picked"]["name"])
        if not out["saved"]:
            print("NOT SAVED. %s\nNothing was changed." % out["error"])
            return 1
        _print_voice_test(out, not a.no_open)
        if out["backup"]:
            print("Saved in %s" % firstrun.settings_file())
        else:
            print("Not saved: there is no settings file at %s, so this "
                  "holds for this run only. Run install.sh first."
                  % firstrun.settings_file())
        if out.get("tune"):
            _print_tune(out["tune"], not a.no_open)
        print("New videos are narrated in this voice. VoiceStudio must be "
              "installed; the engine opens it when it is closed.\nTo "
              "re-voice the videos already finished:  narrator redo")
        return 0
    if a.action == "set":
        if not a.command:
            print('Give the command in quotes, with {text_file} and '
                  '{out_file} in it:\n    narrator set "<your voice tool> '
                  '... {text_file} ... {out_file}"')
            return 1
        out = narrator.set_command(a.command, a.voice)
        if not out["saved"]:
            print("NOT SAVED. %s\nNothing was changed."
                  % out.get("error", ""))
            return 1
        _print_voice_test(out, not a.no_open)
        if out["backup"]:
            print("Saved in %s" % firstrun.settings_file())
        else:
            print("Not saved: there is no settings file at %s, so this "
                  "holds for this run only. Run install.sh first."
                  % firstrun.settings_file())
        print("New videos are narrated with it. To re-voice the ones already "
              "finished:  narrator redo")
        return 0
    con = db.open_db()
    out = narrator.redo(con)
    print("Queued for a new render in the current voice: %d video(s)%s"
          % (len(out["queued"]), " (%s)" % ", ".join(
              "content %d" % i for i in out["queued"]) if out["queued"] else ""))
    for row in out["left"]:
        print("  Left alone: content %d, %s" % (row["content"], row["why"]))
    if out["queued"]:
        print("They are rendered on the next tick, or now with:  first-run")
    return 0


def cmd_exchange(a):
    if a.action == "show":
        base = exchange.root()
        if base is None:
            print("No exchange folder is set. Finished videos are in %s.\n"
                  "To watch them from your phone: exchange connect"
                  % config.path("rendered_videos"))
            return 1
        print("Exchange folder: %s" % base)
        for d in exchange.DIRS:
            n = len([p for p in (base / d).glob("*") if p.is_file()]) \
                if (base / d).is_dir() else 0
            print("  %-10s %d file(s)" % (d, n))
        return 0
    found = exchange.choose(a.path or "")
    if found["status"] == "no_drive":
        print("Google Drive for desktop was not found on this Mac.\n"
              "  Install it from Google (it is free), sign in, and run this "
              "again.\n  Or name any synced folder yourself:\n"
              "    exchange connect \"/path/to/a/synced/folder\"\n"
              "Nothing was changed.")
        return 1
    if found["status"] == "choose":
        print("More than one Google account is on this Mac. Run this again "
              "with the one to use:")
        for r in found["roots"]:
            print('    exchange connect "%s"' % r)
        print("Nothing was changed.")
        return 1
    copy = firstrun.save_setting("EAT_ENGINE_EXCHANGE_DIR", found["folder"])
    exchange.ensure()
    shown = exchange.catch_up(db.open_db())
    print("Exchange folder: %s%s" % (
        found["folder"], " (it was already there)"
        if found.get("found_existing") else ""))
    if copy:
        print("Saved in %s (a copy from before the engine's first change "
              "to it is kept at %s)" % (firstrun.settings_file(), copy))
    else:
        print("Not saved: there is no settings file at %s, so this holds "
              "for this run only. Run install.sh first."
              % firstrun.settings_file())
    print("Finished videos copied to review/ there: %d. Each new one is "
          "added as it is made, so you can watch them from your phone."
          % shown)
    print("Once the engine is live, a video it hands over is copied to "
          "outbox/ there, and receipts, analytics and trends left there are "
          "read on each tick.\nPublish mode: %s. %s" % (
              config.publish_mode(),
              "Nothing is handed over until you set it to live."
              if config.publish_mode() != "live" else ""))
    return 0


def cmd_tick(a):
    report = orchestrator.tick(a.max_jobs, a.budget)
    if a.json:
        _print(report)
        return 0
    if report["status"] != "ok":
        print("%s: %s" % (report["status"], report.get("detail", "")))
        return 0
    for jb in report["jobs"]:
        print("%-8s %-18s %-18s %5.1fs  %s" % (
            jb["state"], jb["kind"], jb["role"], jb["seconds"],
            jb["detail"][:110]))
    print("%d job(s) in %.1fs%s" % (
        len(report["jobs"]), report["seconds"],
        ", stopped by " + report["stopped_by"] if report.get("stopped_by")
        else ""))
    return 0


def cmd_status(a):
    con = db.open_db()
    content = {r["state"]: r["n"] for r in con.execute(
        "SELECT state, COUNT(*) n FROM content GROUP BY state")}
    posts = {r["state"]: r["n"] for r in con.execute(
        "SELECT state, COUNT(*) n FROM posts GROUP BY state")}
    queue = {r["state"]: r["n"] for r in con.execute(
        "SELECT state, COUNT(*) n FROM jobs GROUP BY state")}
    stuck = [dict(r) for r in con.execute(
        "SELECT id, kind, state, attempts, last_error FROM jobs WHERE state IN "
        "('blocked','dead') ORDER BY id DESC LIMIT 15")]
    out = {
        "mode": config.publish_mode(), "publisher": publish.publisher(),
        "networks": publish.networks(),
        "monthly_allowance": {"used": publish.used_this_month(con),
                              "cap": publish.monthly_cap() or None,
                              "planned_today": publish.slots_today(con)},
        "kill_switch": config.kill_switch().exists(),
        "content": content, "posts": posts, "queue": queue,
        "blocked_or_dead": stuck,
        "flatline": {k: v for k, v in learn.flatline(con).items()
                     if k != "last_25"},
    }
    _print(out)


def cmd_catalog(a):
    con = db.open_db()
    if a.action == "show":
        _print(catalog.readiness(con))
    elif a.action == "master":
        print(catalog.write_master(con))
    elif a.action == "classify":
        catalog.reclassify(con, a.property, a.value)
        print("%s is now classified %s" % (a.property, a.value))
    elif a.action == "verify-title":
        cur = con.execute("UPDATE titles SET verified=1, status=? WHERE id=?",
                          (a.value or "published", a.property))
        print("updated %d title(s)" % cur.rowcount)


def cmd_library(a):
    con = db.open_db()
    if a.action == "show":
        rows = library.status(con)
        _print(rows) if a.json else print(library.render_status(rows))
        return 0
    if a.action == "add":
        if not a.title or not a.link:
            print("library add needs --title and --link (the store page of "
                  "the book)")
            return 2
        out = library.add(con, a.title, a.link, a.manuscript or "",
                          a.property or "", a.subtitle or "", a.author or "",
                          a.genre or "", a.promise or "")
        if a.json:
            _print(out)
            return 0 if out["status"] == "added" else 1
        if out["status"] != "added":
            print("NOT ADDED. " + out["why"] + ". Nothing was changed.")
            return 1
        print("Added to the shelf: %s (%s)" % (a.title, out["shelf"]))
        _print_sync(out["sync"])
        return 0
    out = library.sync(con)
    _print(out) if a.json else _print_sync(out)
    return 0


def _print_sync(out) -> None:
    if out["shelf"] == "none":
        print("No shelf file yet. Manuscripts already in the engine home "
              "were checked.")
    for b in out["books"]:
        print("Book %s: %s (%s)" % (b["change"], b["id"], b["status"]))
    for r in out["read"]:
        print("Read %s: %d passages for %s" % (r["file"], r["passages"],
                                               r["property"]))
    for h in out["held"]:
        print("Held until the book is on sale: %s (%s)" % (h["file"],
                                                           h["book"]))
    for q in out["queued"]:
        print("Queued: " + q)
    for prob in out["problems"]:
        print("PROBLEM: " + prob)
    if not (out["books"] or out["read"] or out["queued"] or out["problems"]):
        print("Nothing has changed since the last sync.")
    print("The catalog as it stands: " + out["catalog_master"])


def cmd_sources(a):
    con = db.open_db()
    _print(sources.ingest_manuscripts(con, a.property))


def cmd_voice(a):
    con = db.open_db()
    _print(sources.build_voice(con, a.property))


def cmd_claims(a):
    con = db.open_db()
    out = sources.import_claims(con, Path(a.csv))
    if out["added"] and catalog.publishable(con):
        # New sourced facts are new subjects: look for them now.
        library.find_topics(con)
    _print(out)


def cmd_trends(a):
    con = db.open_db()
    _print(intelligence.ingest_trends(con))


def cmd_experiment(a):
    con = db.open_db()
    if a.action == "new":
        eid = learn.create_experiment(
            con, a.name, a.property, a.hypothesis, a.variable,
            [x.strip() for x in a.arms.split(",") if x.strip()],
            a.metric, a.days)
        print("experiment %d started" % eid)
    elif a.action == "eval":
        _print(learn.evaluate(con, a.id))
    else:
        _print([dict(r) for r in con.execute(
            "SELECT id, name, property_id, variable, arms, metric, status, "
            "verdict FROM experiments ORDER BY id DESC")])


def cmd_publish(a):
    con = db.open_db()
    if a.action == "receipt":
        _print(publish.receipt(con, a.post, a.id or "", a.state, a.note or ""))
    elif a.action == "outbox":
        files = sorted(config.path("publishing_queue").glob("post_*.json"))
        for f in files:
            print(f)
        print("%d request(s) waiting" % len(files))
    elif a.action == "list":
        _print([dict(r) for r in con.execute(
            "SELECT id, content_id, network, scheduled_for, state, "
            "metricool_id, share_url, last_error FROM posts ORDER BY id DESC "
            "LIMIT 30")])


def cmd_measure(a):
    con = db.open_db()
    _print(measure.pull(con))


def cmd_sales(a):
    con = db.open_db()
    if a.csv:
        _print(commerce.import_sales(con, Path(a.csv), a.channel))
    else:
        _print(commerce.ingest_inbox(con))


def cmd_clicks(a):
    con = db.open_db()
    print("%d click row(s) imported" % commerce.import_clicks(con, Path(a.csv)))


def cmd_review(a):
    con = db.open_db()
    print(learn.write_review(con, a.days, a.title))


def cmd_dashboard(a):
    con = db.open_db()
    print(dashboard.build(con))


def cmd_roles(a):
    for r in roles.all_roles():
        print("%-18s %-38s %s" % (r["id"], r["name"], ", ".join(r["owns"])))


def cmd_requeue(a):
    con = db.open_db()
    print("%d blocked job(s) put back in the queue"
          % jobs.requeue_blocked(con, a.kind))


def cmd_run(a):
    """Queue one recurring job now, without waiting for its interval."""
    con = db.open_db()
    if a.kind not in orchestrator.HANDLERS:
        print("unknown job; choose from: " + ", ".join(sorted(
            orchestrator.HANDLERS)))
        return 1
    jid = jobs.enqueue(con, a.kind, {}, roles.owner(a.kind))
    print("queued job %s; it runs on the next tick" % jid)
    return 0


def cmd_stop(a):
    config.kill_switch().parent.mkdir(parents=True, exist_ok=True)
    config.kill_switch().write_text("stopped by the operator at %s\n" % db.now())
    print("engine stopped; delete %s or run `resume`" % config.kill_switch())


def cmd_resume(a):
    if config.kill_switch().exists():
        config.kill_switch().unlink()
    print("engine resumed")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="publishing_engine",
        description="E.A.T. Media publishing engine %s" % __version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_):
        sp = sub.add_parser(name, help=help_)
        sp.set_defaults(fn=fn)
        return sp

    add("init", cmd_init, "create the folders, the database and the catalog")
    sp = add("doctor", cmd_doctor, "check what works on this machine")
    sp.add_argument("--json", action="store_true")
    sp = add("first-run", cmd_first_run,
             "find the model, make a first video, say what happened")
    sp.add_argument("--ticks", type=int, help="rounds of work, at most")
    sp.add_argument("--no-open", action="store_true",
                    help="do not open the videos folder")
    sp.add_argument("--json", action="store_true")
    sp = add("narrator", cmd_narrator,
             "show, test or set the narration voice; re-voice finished videos")
    sp.add_argument("action", choices=["show", "test", "set", "use",
                                       "voices", "tune", "redo"])
    sp.add_argument("command", nargs="?")
    sp.add_argument("--voice", default=None,
                    help="what fills {voice} in the command")
    sp.add_argument("--no-open", action="store_true")
    sp = add("exchange", cmd_exchange,
             "connect or show the folder shared with the publishing agent")
    sp.add_argument("action", choices=["connect", "show"])
    sp.add_argument("path", nargs="?")
    sp = add("tick", cmd_tick, "run queued work once (the scheduler calls this)")
    sp.add_argument("--max-jobs", type=int)
    sp.add_argument("--budget", type=int, help="seconds")
    sp.add_argument("--json", action="store_true")
    add("status", cmd_status, "queue, content and post counts")
    sp = add("catalog", cmd_catalog, "show or change the catalog")
    sp.add_argument("action", choices=["show", "master", "classify",
                                       "verify-title"])
    sp.add_argument("property", nargs="?")
    sp.add_argument("value", nargs="?")
    sp = add("library", cmd_library, "the books: sync the shelf, show it, "
             "or add a book")
    sp.add_argument("action", choices=["sync", "show", "add"])
    sp.add_argument("--title")
    sp.add_argument("--link", help="the store page where the book is sold")
    sp.add_argument("--manuscript", help="the book's EPUB, Word, text or "
                    "PDF file")
    sp.add_argument("--property", help="an existing property to add it to")
    sp.add_argument("--subtitle")
    sp.add_argument("--author")
    sp.add_argument("--genre")
    sp.add_argument("--promise", help="the book's promise to its reader, in "
                    "one line")
    sp.add_argument("--json", action="store_true")
    sp = add("sources", cmd_sources, "read manuscripts into source passages")
    sp.add_argument("action", choices=["ingest"])
    sp.add_argument("property", nargs="?")
    sp = add("voice", cmd_voice, "build a property's voice profile")
    sp.add_argument("action", choices=["build"])
    sp.add_argument("property")
    sp = add("claims", cmd_claims, "import sourced claims from a CSV")
    sp.add_argument("action", choices=["import"])
    sp.add_argument("csv")
    sp = add("trends", cmd_trends, "read trend observations from the inbox")
    sp.add_argument("action", choices=["ingest"])
    sp = add("experiment", cmd_experiment, "start, list or evaluate experiments")
    sp.add_argument("action", choices=["new", "eval", "list"])
    sp.add_argument("--id", type=int)
    sp.add_argument("--name")
    sp.add_argument("--property")
    sp.add_argument("--hypothesis", default="")
    sp.add_argument("--variable")
    sp.add_argument("--arms", help="comma separated; the first is the control")
    sp.add_argument("--metric", default="full_watch_rate")
    sp.add_argument("--days", type=int, default=14)
    sp = add("publish", cmd_publish, "outbox, post list, and receipts")
    sp.add_argument("action", choices=["outbox", "list", "receipt"])
    sp.add_argument("--post", type=int)
    sp.add_argument("--id", help="the id the publishing tool returned")
    sp.add_argument("--state", default="scheduled",
                    choices=["scheduled", "draft", "failed"])
    sp.add_argument("--note")
    add("measure", cmd_measure, "read analytics from the inbox and the API")
    sp = add("sales", cmd_sales, "import a sales export, or the whole inbox")
    sp.add_argument("action", choices=["import"])
    sp.add_argument("csv", nargs="?")
    sp.add_argument("--channel", default="amazon")
    sp = add("clicks", cmd_clicks, "import link clicks by content code")
    sp.add_argument("action", choices=["import"])
    sp.add_argument("csv")
    sp = add("review", cmd_review, "write a performance review")
    sp.add_argument("--days", type=int, default=7)
    sp.add_argument("--title", default="Weekly review")
    add("dashboard", cmd_dashboard, "write reports/dashboard.html")
    add("roles", cmd_roles, "the eleven roles and the jobs each owns")
    sp = add("requeue-blocked", cmd_requeue, "retry blocked jobs")
    sp.add_argument("kind", nargs="?")
    sp = add("run", cmd_run, "queue one job now")
    sp.add_argument("kind")
    add("stop", cmd_stop, "kill switch: ticks do nothing until resumed")
    add("resume", cmd_resume, "remove the kill switch")
    return p


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    try:
        return a.fn(a) or 0
    except (ValueError, FileNotFoundError, jobs.Blocked) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
