"""The shared memory: one SQLite file every role reads and writes.

WAL mode, so the dashboard and the CLI can read while a tick writes. All
timestamps are UTC ISO-8601 text. JSON columns hold structured detail that
is read whole; anything the engine filters or sorts on has its own column.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

-- Catalog ------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS properties (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    classification TEXT NOT NULL DEFAULT 'development',
    requires_claim_ledger INTEGER NOT NULL DEFAULT 0,
    voice_direction TEXT NOT NULL DEFAULT '',
    palette TEXT NOT NULL DEFAULT '{}',
    pillars TEXT NOT NULL DEFAULT '[]',
    series TEXT NOT NULL DEFAULT '[]',
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS titles (
    id TEXT PRIMARY KEY,
    property_id TEXT NOT NULL REFERENCES properties(id),
    title TEXT NOT NULL,
    subtitle TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    genre TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unknown',
    status_evidence TEXT NOT NULL DEFAULT '',
    core_promise TEXT NOT NULL DEFAULT '',
    verified INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS destinations (
    id INTEGER PRIMARY KEY,
    property_id TEXT NOT NULL REFERENCES properties(id),
    title_id TEXT,
    kind TEXT NOT NULL,
    url TEXT NOT NULL,
    evidence TEXT NOT NULL DEFAULT '',
    last_status INTEGER,
    last_checked_at TEXT,
    UNIQUE (property_id, url)
);
CREATE TABLE IF NOT EXISTS audiences (
    id INTEGER PRIMARY KEY,
    property_id TEXT NOT NULL REFERENCES properties(id),
    role TEXT NOT NULL,
    description TEXT NOT NULL,
    situations TEXT NOT NULL DEFAULT '[]',
    objections TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT '',
    UNIQUE (property_id, role)
);

-- Source material ----------------------------------------------------------
CREATE TABLE IF NOT EXISTS passages (
    id INTEGER PRIMARY KEY,
    property_id TEXT NOT NULL REFERENCES properties(id),
    tier TEXT NOT NULL,              -- manuscript | site_copy
    source_file TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    text TEXT NOT NULL,
    UNIQUE (property_id, source_file, ordinal)
);
CREATE TABLE IF NOT EXISTS voice_profiles (
    property_id TEXT PRIMARY KEY REFERENCES properties(id),
    built_at TEXT NOT NULL,
    source_tier TEXT NOT NULL,
    words INTEGER NOT NULL,
    stats TEXT NOT NULL,
    profile TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS claims (
    id INTEGER PRIMARY KEY,
    property_id TEXT NOT NULL REFERENCES properties(id),
    claim TEXT NOT NULL,
    source TEXT NOT NULL,
    source_url TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'verified',   -- verified | disputed | unknown
    added_at TEXT NOT NULL,
    UNIQUE (property_id, claim)
);

-- Intelligence -------------------------------------------------------------
CREATE TABLE IF NOT EXISTS trends (
    id INTEGER PRIMARY KEY,
    observed_at TEXT NOT NULL,
    source TEXT NOT NULL,
    source_url TEXT NOT NULL DEFAULT '',
    topic TEXT NOT NULL,
    format TEXT NOT NULL DEFAULT '',
    audience TEXT NOT NULL DEFAULT '',
    tier INTEGER NOT NULL DEFAULT 3,
    momentum TEXT NOT NULL DEFAULT '',
    lifespan_days INTEGER,
    licensed_audio INTEGER NOT NULL DEFAULT 0,
    raw TEXT NOT NULL DEFAULT '{}',
    UNIQUE (source, topic, observed_at)
);
CREATE TABLE IF NOT EXISTS opportunities (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL,              -- trend | evergreen | comment | followup
    trend_id INTEGER REFERENCES trends(id),
    property_id TEXT NOT NULL REFERENCES properties(id),
    topic TEXT NOT NULL,
    series TEXT NOT NULL DEFAULT '',
    pillar TEXT NOT NULL DEFAULT '',
    score INTEGER NOT NULL DEFAULT 0,
    score_parts TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL DEFAULT 'open',  -- open | used | expired | rejected
    UNIQUE (property_id, topic)
);
CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY,
    observed_at TEXT NOT NULL,
    post_id INTEGER,
    property_id TEXT,
    text TEXT NOT NULL,              -- the comment only; never the commenter
    kind TEXT NOT NULL DEFAULT '',   -- question | objection | purchase | ...
    used INTEGER NOT NULL DEFAULT 0,
    UNIQUE (post_id, text)
);

-- Production ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS content (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    property_id TEXT NOT NULL REFERENCES properties(id),
    title_id TEXT,
    opportunity_id INTEGER REFERENCES opportunities(id),
    series TEXT NOT NULL DEFAULT '',
    pillar TEXT NOT NULL DEFAULT '',
    format TEXT NOT NULL DEFAULT '',
    length_bucket TEXT NOT NULL DEFAULT '20-35',
    hook_type TEXT NOT NULL DEFAULT '',
    cta_stage TEXT NOT NULL DEFAULT 'discovery',
    experiment_id INTEGER,
    arm TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'idea',
    block_reason TEXT NOT NULL DEFAULT '',
    hooks TEXT NOT NULL DEFAULT '[]',
    script TEXT NOT NULL DEFAULT '{}',
    score INTEGER,
    score_parts TEXT NOT NULL DEFAULT '{}',
    checks TEXT NOT NULL DEFAULT '[]',
    source_tier TEXT NOT NULL DEFAULT '',
    stub INTEGER NOT NULL DEFAULT 0,
    ai_generated INTEGER NOT NULL DEFAULT 1,
    video_path TEXT NOT NULL DEFAULT '',
    media_url TEXT NOT NULL DEFAULT '',
    tracked_url TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    content_id INTEGER NOT NULL REFERENCES content(id),
    network TEXT NOT NULL,
    scheduled_for TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'requested',
        -- requested | dry_run | draft | scheduled | published | failed
    metricool_id TEXT NOT NULL DEFAULT '',
    share_url TEXT NOT NULL DEFAULT '',
    published_at TEXT NOT NULL DEFAULT '',
    caption TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    raw TEXT NOT NULL DEFAULT '{}',
    UNIQUE (content_id, network)
);

-- Measurement --------------------------------------------------------------
CREATE TABLE IF NOT EXISTS metric_snapshots (
    id INTEGER PRIMARY KEY,
    post_id INTEGER NOT NULL REFERENCES posts(id),
    captured_at TEXT NOT NULL,
    age_hours INTEGER NOT NULL,
    views INTEGER, likes INTEGER, comments INTEGER, shares INTEGER,
    saves INTEGER, reach INTEGER,
    full_watch_rate REAL, avg_watch_sec REAL, duration_sec REAL,
    raw TEXT NOT NULL DEFAULT '{}',
    UNIQUE (post_id, age_hours)
);
CREATE TABLE IF NOT EXISTS account_snapshots (
    day TEXT NOT NULL,
    network TEXT NOT NULL,
    followers INTEGER, new_followers INTEGER,
    profile_views INTEGER, video_views INTEGER,
    source TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (day, network)
);
CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY,
    sale_date TEXT NOT NULL,
    title_id TEXT,
    property_id TEXT,
    channel TEXT NOT NULL,
    units INTEGER NOT NULL,
    revenue_cents INTEGER NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    utm_source TEXT NOT NULL DEFAULT '',
    utm_content TEXT NOT NULL DEFAULT '',
    coupon TEXT NOT NULL DEFAULT '',
    attribution TEXT NOT NULL DEFAULT 'unattributed',
        -- tracked | unattributed  (inferred lift is reported, never stored
        -- against a sale)
    content_id INTEGER,
    source_file TEXT NOT NULL DEFAULT '',
    row_hash TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS clicks (
    day TEXT NOT NULL,
    utm_content TEXT NOT NULL,
    property_id TEXT NOT NULL DEFAULT '',
    clicks INTEGER NOT NULL,
    source_file TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (day, utm_content)
);

-- Learning -----------------------------------------------------------------
CREATE TABLE IF NOT EXISTS experiments (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    name TEXT NOT NULL UNIQUE,
    property_id TEXT NOT NULL,
    hypothesis TEXT NOT NULL,
    variable TEXT NOT NULL,          -- a column of content: hook_type, format...
    arms TEXT NOT NULL,              -- JSON list; the first arm is the control
    audience TEXT NOT NULL DEFAULT '',
    metric TEXT NOT NULL DEFAULT 'full_watch_rate',
    days INTEGER NOT NULL DEFAULT 14,
    status TEXT NOT NULL DEFAULT 'running',
    result TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS learnings (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    property_id TEXT NOT NULL DEFAULT '',
    statement TEXT NOT NULL,
    evidence TEXT NOT NULL DEFAULT '{}',
    confidence TEXT NOT NULL DEFAULT 'low',
    UNIQUE (kind, property_id, statement)
);

-- Operations ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '{}',
    dedupe_key TEXT UNIQUE,
    state TEXT NOT NULL DEFAULT 'queued',  -- queued|leased|done|dead|blocked
    attempts INTEGER NOT NULL DEFAULT 0,
    run_after TEXT NOT NULL,
    lease_until TEXT,
    last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_ready ON jobs (state, run_after);
CREATE TABLE IF NOT EXISTS schedule (
    name TEXT PRIMARY KEY, last_run_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    seconds REAL NOT NULL DEFAULT 0,
    job_id INTEGER,
    kind TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    ok INTEGER NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS errors (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    place TEXT NOT NULL,
    message TEXT NOT NULL,
    job_id INTEGER
);
"""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def connect() -> sqlite3.Connection:
    p = config.db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=30000")
    return con


def init(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA)
    row = con.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
    if row is None:
        con.execute("INSERT INTO meta VALUES ('schema', ?)",
                    (str(config.SCHEMA_VERSION),))
    elif int(row["value"]) > config.SCHEMA_VERSION:
        raise RuntimeError(
            "database schema %s is newer than this engine (%s)"
            % (row["value"], config.SCHEMA_VERSION))


def ensure_home() -> None:
    for name in config.HOME_DIRS:
        config.path(name).mkdir(parents=True, exist_ok=True)


def open_db() -> sqlite3.Connection:
    ensure_home()
    con = connect()
    init(con)
    return con


@contextmanager
def tx(con: sqlite3.Connection):
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
    except BaseException:
        con.execute("ROLLBACK")
        raise
    else:
        con.execute("COMMIT")


def j(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def unj(text, default=None):
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def log_error(con, place: str, message: str, job_id=None) -> None:
    """§29.11: every operational failure is recorded."""
    con.execute("INSERT INTO errors (at, place, message, job_id) VALUES (?,?,?,?)",
                (now(), place, str(message)[:2000], job_id))


def get_meta(con, key: str, default: str = "") -> str:
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(con, key: str, value: str) -> None:
    con.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value))
