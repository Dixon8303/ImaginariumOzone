from publishing_engine import config, db, jobs


def test_dedupe_key_admits_one_job(con):
    assert jobs.enqueue(con, "measure", {}, "analyst", "k1") is not None
    assert jobs.enqueue(con, "measure", {}, "analyst", "k1") is None


def test_oldest_ready_job_is_leased_first_and_delayed_jobs_wait(con):
    a = jobs.enqueue(con, "a")
    jobs.enqueue(con, "later", delay_sec=3600)
    b = jobs.enqueue(con, "b")
    assert jobs.lease(con)["id"] == a
    assert jobs.lease(con)["id"] == b
    assert jobs.lease(con) is None


def test_failure_backs_off_then_dead_letters(con):
    jobs.enqueue(con, "x")
    states = []
    for _ in range(config.JOB_MAX_ATTEMPTS):
        con.execute("UPDATE jobs SET run_after=?", (db.now(),))
        job = jobs.lease(con)
        states.append(jobs.fail(con, job, "boom"))
    assert states[:-1] == ["queued"] * (config.JOB_MAX_ATTEMPTS - 1)
    assert states[-1] == "dead"
    assert con.execute("SELECT COUNT(*) n FROM errors").fetchone()["n"] \
        == config.JOB_MAX_ATTEMPTS


def test_blocked_job_waits_until_released(con):
    jid = jobs.enqueue(con, "x")
    job = jobs.lease(con)
    jobs.block(con, job["id"], "voice tool missing")
    assert jobs.lease(con) is None
    assert jobs.requeue_blocked(con) == 1
    assert jobs.lease(con)["id"] == jid


def test_an_abandoned_lease_is_reclaimed(con):
    jid = jobs.enqueue(con, "x")
    jobs.lease(con)
    con.execute("UPDATE jobs SET lease_until='2000-01-01T00:00:00Z'")
    assert jobs.reclaim(con) == 1
    assert jobs.lease(con)["id"] == jid
