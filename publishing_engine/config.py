"""Every number and path the engine enforces, in one place.

Three kinds of constant live here:

DIRECTIVE    From the operator's master prompt (the section is cited). Change
             only when the operator changes the directive.
RESOLUTION   The engine's reading where the directive is silent. Listed in
             SPEC.md so the operator can overrule it.
ENV          Read from the environment at call time, so a test or a launchd
             job can point the engine somewhere else without editing code.

Never write one of these inline in another module. Secrets are read from the
environment only and are never written to the database, a log or a report.
"""

from __future__ import annotations

import os
from pathlib import Path

SCHEMA_VERSION = 1

# --- DIRECTIVE --------------------------------------------------------------

# §25: 100-point internal score and the minimum publishing threshold.
RUBRIC = (
    ("hook_first_frame", "Hook and first-frame strength", 20),
    ("audience_relevance", "Audience relevance", 15),
    ("story_retention", "Storytelling and retention potential", 15),
    ("originality", "Originality", 10),
    ("voice_authenticity", "Property voice authenticity", 10),
    ("visual_quality", "Visual quality", 10),
    ("shareability", "Shareability and discussion potential", 10),
    ("commercial_relevance", "Commercial relevance", 10),
)
PUBLISH_THRESHOLD = 75

# §7: "no more than five words of opening-screen text".
FIRST_FRAME_MAX_WORDS = 5

# §7: openings the directive bans. Matched case-insensitively at the start of
# the hook.
BANNED_OPENINGS = (
    "welcome back",
    "check out my book",
    "you need to read this",
    "here are five reasons",
)

# Phrases that mark copy as machine-written. A script that uses one is sent
# back (the operator's standing rule: apply anti-AI filters to all marketing).
AI_TELLS = (
    "delve", "tapestry", "in a world where", "game-changer", "game changer",
    "unlock the", "unleash", "embark on", "journey of", "testament to",
    "it's not just", "it is not just", "let that sink in", "here's the thing",
    "buckle up", "dive in", "dive deep", "navigate the", "ever-evolving",
    "more than just a book", "in today's fast-paced",
)

# Proof the engine may never invent (§3). Allowed only when the same words
# appear in the source text the writer was given.
INVENTED_PROOF = (
    "bestseller", "best-selling", "best selling", "award-winning",
    "award winning", "as seen on", "critically acclaimed", "five-star",
    "5-star", "readers are saying", "endorsed by", "#1",
)

# §8 and brand-voice.md: one call to action, a short caption, few hashtags.
MAX_HASHTAGS = 5
MAX_CAPTION_CHARS = 2200

# §15 stage 2: "at least three substantially different hook concepts".
MIN_HOOK_CONCEPTS = 3

# §8: the four length buckets, in seconds (low, high).
LENGTH_BUCKETS = {
    "10-15": (10, 15),
    "20-35": (20, 35),
    "45-60": (45, 60),
    "60-90": (60, 90),
}

# §8: every script must carry these elements.
SCRIPT_ELEMENTS = (
    "concept", "viewer", "hook", "first_frame", "beats", "audio", "cta",
)

# §17: call-to-action stages.
CTA_STAGES = ("discovery", "interest", "purchase")

# §9: opportunity relevance factors (each scored 0-5 by the analyst role).
RELEVANCE_FACTORS = (
    "audience_overlap", "book_relevance", "trend_momentum",
    "creative_originality", "production_feasibility", "conversion_potential",
)
TREND_TIERS = (1, 2, 3)  # immediate, developing, evergreen

# §16: "3-5 TikTok videos daily when the pipeline can maintain quality".
DAILY_TARGET_MAX = 5

# §20: the flatline comparison.
BASELINE_WINDOW = 25
FLATLINE_COMPARE = 5

# §22: "Every 48 hours: evaluate early performance".
MEASURE_AT_HOURS = (48, 168, 720)

# §26: operating classifications.
CLASSIFICATIONS = ("growth", "conversion", "development")

# --- RESOLUTION -------------------------------------------------------------

# Start at the low end of the directive's 3-5 range; the account had no
# recent posts when this was built, so the first job is a clean baseline.
DAILY_TARGET_DEFAULT = 3

# Narration pace used to check that a script fits its length bucket.
WORDS_PER_SECOND = 2.5
# RESOLUTION: a narrated beat lasts as long as its narration, so a script
# needs at least this share of the words its planned length could carry.
# Below it the video would render shorter than its length bucket.
MIN_NARRATION_FILL = 0.6
LENGTH_TOLERANCE_SEC = 3
# RESOLUTION (SPEC R20): the share of a script's words each beat gets, in the
# order hook, development, escalation, payoff, conversion. The writer is given
# a word count per beat, because "10 to 15 seconds" alone is not followed.
BEAT_WORD_SHARE = (0.16, 0.24, 0.22, 0.22, 0.16)
# RESOLUTION (SPEC R20): the shortest a beat can be on screen.
MIN_BEAT_SEC = 1.5
# RESOLUTION (SPEC R21): an inspector finding is weighed against the script
# only when at least this share of the words it quotes are in the script.
FINDING_QUOTE_MATCH = 0.7

# An experiment arm needs at least this many measured posts before the
# engine will call a result anything but "inconclusive" (§19: "Do not
# interpret low sample sizes as definitive evidence").
MIN_POSTS_PER_ARM = 5
# Median difference, as a share of the control median, below which two arms
# are reported as indistinguishable.
MIN_EFFECT_SHARE = 0.25
# A flatline is flagged only when the recent median falls by this share.
FLATLINE_DROP_SHARE = 0.40

# Local posting windows (HH:MM, account timezone) used until Metricool's
# best-time data has something to say about this account.
DEFAULT_POST_TIMES = ("07:40", "12:20", "17:50", "20:30", "22:10")

# Networks the engine may publish to without a person. YouTube is held back:
# the repository's hard rule keeps YouTube uploads behind a human gate, so
# YouTube posts are created as Metricool drafts.
AUTONOMOUS_NETWORKS = ("tiktok", "instagram", "threads", "pinterest")
GATED_NETWORKS = ("youtube",)

# Job queue.
JOB_MAX_ATTEMPTS = 4
JOB_BACKOFF_SEC = (120, 900, 3600)  # after attempt 1, 2, 3
JOB_LEASE_SEC = 1800
TICK_MAX_JOBS = 12
TICK_BUDGET_SEC = 1500  # well inside the fleet's 3000 s job timeout

# RESOLUTION (SPEC R19): the first run. When the configured model address does
# not answer, the engine asks these local ports, after any port named by a
# launch agent whose file name carries one of the marks. Ollama's port is
# never asked: the directive says it is not the default runtime.
FIRST_RUN_MAX_TICKS = 3
MODEL_AGENT_MARKS = ("mlx",)
MODEL_PORT_CANDIDATES = (8080, 8000, 8081, 8082, 1234, 9000, 10240)
MODEL_PORTS_NEVER = (11434,)
MODEL_PROBE_TIMEOUT_SEC = 3

# RESOLUTION (SPEC R22): the name of the exchange folder inside a synced
# drive, and where Google Drive for desktop keeps "My Drive" on a Mac.
# RESOLUTION (SPEC R23): the line a voice must say before it is saved, and
# how far from WORDS_PER_SECOND its pace may be before the test says so.
# The line is about the test itself, so it quotes no book.
NARRATOR_TEST_LINE = ("This is a test of the narration voice. If this "
                      "sounds right, the engine is ready to use it.")
NARRATOR_PACE_TOLERANCE = 0.2
# RESOLUTION (SPEC R25): matching a voice's pace to the scripts. The passage
# is longer than the test line so sentence breaks count, as they do in a
# script. A speed is saved only when the measured pace is inside the tune
# tolerance, within this many tries.
NARRATOR_PACE_PASSAGE = (
    "This passage measures how fast the narration voice speaks. It has "
    "several sentences, because a real script pauses between thoughts. "
    "Listen for every word. Nothing should be rushed, and nothing should be "
    "cut off at the end. When the pace sounds natural, the engine keeps this "
    "setting for every video.")
NARRATOR_TUNE_TOLERANCE = 0.08
NARRATOR_TUNE_ROUNDS = 4

# RESOLUTION (SPEC R24): VoiceStudio. The address is the app's documented
# default; the waits are how long a closed app and a cold model may take.
VOICESTUDIO_DEFAULT_URL = "http://127.0.0.1:3900"
VOICESTUDIO_DEFAULT_MODEL = "tts-1"
VOICESTUDIO_OUTPUT_FORMAT = "wav"
VOICESTUDIO_PROBE_TIMEOUT_SEC = 4
VOICESTUDIO_START_WAIT_SEC = 90
VOICE_TIMEOUT_SEC = 600
VOICE_SPEED_RANGE = (0.5, 2.0)

# RESOLUTION (SPEC R26): the library. The shelf is the operator's list of
# books in the engine home. A book added with no profile is classified as
# growth, so it is marketed once it is on sale and has text; its plates use
# the neutral palette until the shelf gives it one. A drafted reader profile
# must carry this many situations, each short enough to be a video topic.
LIBRARY_SHELF = "shelf.json"
LIBRARY_NEW_CLASSIFICATION = "growth"
LIBRARY_DEFAULT_PALETTE = {"bg": "#14161c", "panel": "#242833",
                           "text": "#f7f3ea", "accent": "#d9a441"}
LIBRARY_PROFILE_SITUATIONS = (4, 8)
LIBRARY_SITUATION_MAX_WORDS = 16
LIBRARY_PROFILE_SAMPLES = 6
LIBRARY_PROFILE_CHARS = 7000
PDF_TIMEOUT_SEC = 300

EXCHANGE_FOLDER_NAME = "EAT_ENGINE_EXCHANGE"
# RESOLUTION (SPEC R22): how many finished videos the review folder keeps.
# The originals stay in rendered_videos/; this only bounds the synced copy.
REVIEW_KEEP = 30
DRIVE_ROOT_PATTERNS = (
    "Library/CloudStorage/GoogleDrive-*/My Drive",
    "Google Drive/My Drive",
)

# Recurring work: name -> minimum minutes between runs.
CADENCE_MIN = {
    "trend_scan": 6 * 60,
    "plan_day": 24 * 60,
    "measure": 6 * 60,
    "sales_inbox": 24 * 60,
    "link_check": 24 * 60,
    # RESOLUTION (SPEC R26): the shelf and the manuscripts are looked at this
    # often. A sync that finds nothing changed does no work.
    "library_sync": 6 * 60,
    "review_48h": 48 * 60,
    "weekly_review": 7 * 24 * 60,
    "monthly_audit": 30 * 24 * 60,
}

# Share of new pieces at each call-to-action stage. Most viewers are meeting
# the publisher for the first time, so most pieces ask for attention, not
# money (§17: "Never assume every viewer should be sent directly to a
# purchase page").
CTA_MIX = (("discovery", 6), ("interest", 3), ("purchase", 1))

# A rejected script gets this many rewrites before the idea is dropped.
MAX_REWRITES = 1
# RESOLUTION (SPEC R27): before a draft goes to the gate the writer counts
# what can be counted (words in total, words on the opening screen, ids left
# in the copy) and is asked to put it right this many times. The gate still
# judges the result; this only stops a render slot being lost to arithmetic.
SCRIPT_REPAIRS = 2
# RESOLUTION (SPEC R27): a history script is built on at most this many
# sourced claims. A short video that tries to carry more runs long.
LEDGER_CLAIMS_PER_SCRIPT = 3
# Unscored opportunities rated per trend scan.
SCORE_BATCH = 12

# Render.
VIDEO_W, VIDEO_H, VIDEO_FPS = 1080, 1920, 30
# ComfyUI is shared with the BGF line. The engine does not add work when the
# queue already holds this many jobs.
COMFY_MAX_FOREIGN_QUEUE = 0
# Minimum free disk, in GB, before the engine renders anything.
MIN_FREE_DISK_GB = 15

# The directory tree from §23, created under the engine home.
HOME_DIRS = (
    "catalog", "manuscripts", "voice_profiles", "audience_research",
    "trend_intelligence", "trend_intelligence/inbox", "content_ideas",
    "scripts", "storyboards", "visual_assets", "audio", "video_projects",
    "rendered_videos", "publishing_queue", "published_archive", "analytics",
    "analytics/inbox", "sales_data", "sales_data/inbox", "experiments",
    "reports", "automation_logs", "agent_memory", "system_config", "run",
)
# Directories that hold bulky media and may live on another volume.
MEDIA_DIRS = ("visual_assets", "audio", "video_projects", "rendered_videos",
              "published_archive")

# --- ENV --------------------------------------------------------------------


def env(name: str, default: str = "") -> str:
    # A variable set to nothing (as in a settings file with blank lines to
    # fill in) means "use the default", not "use the empty string".
    return os.environ.get(name, "").strip() or default


def home() -> Path:
    """Database, config, logs and reports. Keep this on the internal disk."""
    return Path(env("EAT_ENGINE_HOME") or (Path.home() / "EAT_MEDIA_AUTONOMOUS"))


def media_home() -> Path:
    """Bulky media. May point at the external production volume."""
    return Path(env("EAT_ENGINE_MEDIA_HOME") or home())


def path(name: str) -> Path:
    base = media_home() if name.split("/")[0] in MEDIA_DIRS else home()
    return base / name


def db_path() -> Path:
    return home() / "agent_memory" / "engine.sqlite"


def kill_switch() -> Path:
    return home() / "run" / "engine.disabled"


def timezone() -> str:
    return env("EAT_ENGINE_TZ", "America/Los_Angeles")


def daily_target() -> int:
    raw = env("EAT_ENGINE_DAILY_TARGET")
    n = int(raw) if raw.isdigit() else DAILY_TARGET_DEFAULT
    return max(0, min(n, DAILY_TARGET_MAX))


def publish_mode() -> str:
    """live: hand finished videos to the publisher. dry_run: do everything
    but that.

    dry_run is the default so that a fresh install cannot post by accident.
    The operator changes it in the settings file once a rehearsal looks right.
    """
    mode = env("EAT_ENGINE_PUBLISH_MODE", "dry_run")
    return mode if mode in ("live", "dry_run") else "dry_run"


def llm() -> dict:
    return {
        "provider": env("EAT_LLM_PROVIDER", "openai_compatible"),
        "base_url": env("EAT_LLM_BASE_URL", "http://127.0.0.1:8080/v1"),
        "model": env("EAT_LLM_MODEL"),  # empty: ask the server which it serves
        "api_key": env("EAT_LLM_API_KEY"),
        "timeout": int(env("EAT_LLM_TIMEOUT", "600")),
    }


def inspector_llm() -> dict:
    """The grader. Point it at a different model when one is available."""
    base = llm()
    return {
        "provider": env("EAT_INSPECTOR_PROVIDER", base["provider"]),
        "base_url": env("EAT_INSPECTOR_BASE_URL", base["base_url"]),
        "model": env("EAT_INSPECTOR_MODEL", base["model"]),
        "api_key": env("EAT_INSPECTOR_API_KEY", base["api_key"]),
        "timeout": base["timeout"],
    }


def comfy_url() -> str:
    return env("EAT_COMFY_URL", "http://127.0.0.1:8188")


def voice_cmd() -> str:
    """Shell template that writes speech to a file.

    Placeholders: {text_file} {out_file} {voice}. Empty: fall back to the
    macOS `say` command when it exists, else render without narration (which
    fails quality control for any format that needs a voice).
    """
    return env("EAT_VOICE_CMD")


def voice_provider() -> str:
    """ENV: how narration is made. "voicestudio": the VoiceStudio app's local
    API. "command": the EAT_VOICE_CMD template. Unset: the template when one
    is set, else the Mac's built-in voice."""
    raw = env("EAT_VOICE_PROVIDER").lower()
    if raw in ("voicestudio", "command"):
        return raw
    return "command" if voice_cmd() else ""


def voice_speed() -> float:
    """ENV: a speaking-speed factor passed to VoiceStudio (1.0 is the voice's
    own pace). 0 when unset or unreadable: nothing is passed."""
    try:
        v = float(env("EAT_VOICE_SPEED") or 0)
    except ValueError:
        return 0.0
    return v if VOICE_SPEED_RANGE[0] <= v <= VOICE_SPEED_RANGE[1] else 0.0


def voicestudio_url() -> str:
    return env("EAT_VOICESTUDIO_URL", VOICESTUDIO_DEFAULT_URL)


def voicestudio_model() -> str:
    """ENV: the speech model named to VoiceStudio. The default is the name
    its API maps to whichever engine is active in the app."""
    return env("EAT_VOICESTUDIO_MODEL", VOICESTUDIO_DEFAULT_MODEL)


def voicestudio_app() -> str:
    return env("EAT_VOICESTUDIO_APP", "VoiceStudio")


def voicestudio_data_dir() -> str:
    return env("EAT_VOICESTUDIO_DATA_DIR") or str(
        Path.home() / "Library" / "Application Support" / "VoiceStudio")


def voicestudio_autostart() -> bool:
    return env("EAT_VOICESTUDIO_AUTOSTART", "1") not in ("0", "no", "off")


def voice_name() -> str:
    """ENV: what fills {voice} in the voice command, for a tool that takes
    the name or id of a voice. Empty when the command needs none."""
    return env("EAT_VOICE_NAME")


def media_upload_cmd() -> str:
    """Shell template that makes a rendered file reachable at a public URL
    and prints that URL as its last line. Placeholder: {file}."""
    return env("EAT_MEDIA_UPLOAD_CMD")


def metricool() -> dict:
    return {
        "base_url": env("METRICOOL_BASE_URL", "https://app.metricool.com/api"),
        "token": env("METRICOOL_USER_TOKEN"),
        "user_id": env("METRICOOL_USER_ID"),
        "blog_id": env("METRICOOL_BLOG_ID"),
    }


def fonts() -> list:
    custom = [p for p in env("EAT_ENGINE_FONTS").split(":") if p]
    return custom + [
        "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
