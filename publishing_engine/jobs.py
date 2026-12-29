"""The production queue.

Roles hand work to each other through this table, never by calling each
other. A job is leased, run, and either finished, put back with a delay, or
marked dead after its last attempt. A crashed tick loses nothing: its lease
expires and the next tick picks the job up again.

`Blocked` is not a failure. It means a precondition the engine cannot fix by
retrying (no manuscript loaded, no sourced claim, no public media host). The
job stops, the reason is recorded on the content row, and the doctor lists it.
"""

from __future__ import annotations

from datetime import timedelta

from . import config, db


class Blocked(Exception):
    """A precondition is missing; retrying will not help."""


class Retry(Exception):
    """A transient fault (model server busy, network down). Try again later."""


def _after(seconds: int) -> str:
    return (db.parse(db.now()) + timedelta(seconds=seconds)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def enqueue(con, kind: str, payload=None, role: str = "", dedupe: str = None,
            delay_sec: int = 0):
    """Add a job. Returns its id, or None when the dedupe key already exists."""
    t = db.now()
    try:
        cur = con.execute(
            "INSERT INTO jobs (kind, role, payload, dedupe_key, run_after, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (kind, role, db.j(payload or {}), dedupe, _after(delay_sec), t, t))
        return cur.lastrowid
    except Exception as exc:  # sqlite3.IntegrityError on the dedupe key
        if "UNIQUE" in str(exc):
            return None
        raise


def reclaim(con) -> int:
    """Put back jobs whose lease ran out (the worker died mid-job)."""
    cur = con.execute(
        "UPDATE jobs SET state='queued', lease_until=NULL, updated_at=? "
        "WHERE state='leased' AND lease_until < ?", (db.now(), db.now()))
    return cur.rowcount


def lease(con):
    """Take the oldest ready job, or None."""
    with db.tx(con):
        row = con.execute(
            "SELECT * FROM jobs WHERE state='queued' AND run_after <= ? "
            "ORDER BY run_after, id LIMIT 1", (db.now(),)).fetchone()
        if row is None:
            return None
        con.execute(
            "UPDATE jobs SET state='leased', attempts=attempts+1, "
            "lease_until=?, updated_at=? WHERE id=?",
            (_after(config.JOB_LEASE_SEC), db.now(), row["id"]))
    return con.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()


def finish(con, job_id: int) -> None:
    con.execute("UPDATE jobs SET state='done', lease_until=NULL, last_error='', "
                "updated_at=? WHERE id=?", (db.now(), job_id))


def block(con, job_id: int, reason: str) -> None:
    con.execute("UPDATE jobs SET state='blocked', lease_until=NULL, "
                "last_error=?, updated_at=? WHERE id=?",
                (reason[:2000], db.now(), job_id))


def fail(con, job, error: str) -> str:
    """Record a failure. Returns the job's new state: queued or dead."""
    attempts = job["attempts"]
    db.log_error(con, "job:" + job["kind"], error, job["id"])
    if attempts >= config.JOB_MAX_ATTEMPTS:
        con.execute("UPDATE jobs SET state='dead', lease_until=NULL, "
                    "last_error=?, updated_at=? WHERE id=?",
                    (error[:2000], db.now(), job["id"]))
        return "dead"
    delay = config.JOB_BACKOFF_SEC[min(attempts, len(config.JOB_BACKOFF_SEC)) - 1]
    con.execute("UPDATE jobs SET state='queued', lease_until=NULL, "
                "last_error=?, run_after=?, updated_at=? WHERE id=?",
                (error[:2000], _after(delay), db.now(), job["id"]))
    return "queued"


def requeue_blocked(con, kind: str = None) -> int:
    """After the operator fixes a precondition, release the blocked jobs."""
    sql = ("UPDATE jobs SET state='queued', attempts=0, last_error='', "
           "run_after=?, updated_at=? WHERE state='blocked'")
    args = [db.now(), db.now()]
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    return con.execute(sql, args).rowcount


def counts(con) -> dict:
    out = {}
    for row in con.execute(
            "SELECT kind, state, COUNT(*) n FROM jobs GROUP BY kind, state"):
        out.setdefault(row["kind"], {})[row["state"]] = row["n"]
    return out
