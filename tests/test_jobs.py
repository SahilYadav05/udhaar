"""Job queue: idempotent enqueue, retries with backoff, dead letters."""

import threading

import psycopg
import pytest
from psycopg.rows import dict_row

from udhaar import jobs


def test_backoff_grows_and_is_capped():
    for attempt in range(1, 12):
        full = min(300.0, 2.0 * 2 ** (attempt - 1))
        delay = jobs.backoff_seconds(attempt)
        assert full * 0.5 <= delay <= full


# --- database tests ---------------------------------------------------------


def update(update_id, text="hi"):
    return {"update_id": update_id, "message": {"chat": {"id": -100}, "text": text}}


def count(conn, sql):
    return conn.execute(sql).fetchone()["n"]


def test_duplicate_update_enqueues_once(conn):
    assert jobs.store_update_and_enqueue(conn, update(1), max_attempts=3) is True
    assert jobs.store_update_and_enqueue(conn, update(1), max_attempts=3) is False
    assert count(conn, "SELECT count(*) AS n FROM updates") == 1
    assert count(conn, "SELECT count(*) AS n FROM jobs") == 1


def test_successful_job_is_marked_done(conn):
    jobs.store_update_and_enqueue(conn, update(1), max_attempts=3)
    seen = []
    handlers = {jobs.PROCESS_UPDATE: lambda c, payload: seen.append(payload["update_id"])}

    assert jobs.run_one_job(conn, handlers) is True
    assert jobs.run_one_job(conn, handlers) is False  # queue now empty
    assert seen == [1]
    row = conn.execute("SELECT status, attempts FROM jobs").fetchone()
    assert row == {"status": "done", "attempts": 1}


def test_failure_is_retried_later_and_handler_writes_are_rolled_back(conn):
    jobs.store_update_and_enqueue(conn, update(1), max_attempts=3)

    def flaky(c, payload):
        c.execute("INSERT INTO groups (id, title) VALUES (1, 'half-written')")
        raise RuntimeError("Gemini timed out")

    jobs.run_one_job(conn, {jobs.PROCESS_UPDATE: flaky})

    row = conn.execute(
        "SELECT status, attempts, last_error, run_at > now() AS delayed FROM jobs"
    ).fetchone()
    assert row["status"] == "queued"
    assert row["attempts"] == 1
    assert "Gemini timed out" in row["last_error"]
    assert row["delayed"] is True  # backoff pushed run_at into the future
    # the savepoint undid the handler's partial write
    assert count(conn, "SELECT count(*) AS n FROM groups") == 0
    # not ready yet, so the worker finds nothing to do
    assert jobs.run_one_job(conn, {jobs.PROCESS_UPDATE: flaky}) is False


def test_job_goes_to_dead_letters_after_max_attempts(conn):
    jobs.store_update_and_enqueue(conn, update(1), max_attempts=2)

    def always_fails(c, payload):
        raise RuntimeError("boom")

    for _ in range(2):
        conn.execute("UPDATE jobs SET run_at = now()")  # skip the backoff wait
        assert jobs.run_one_job(conn, {jobs.PROCESS_UPDATE: always_fails})

    assert conn.execute("SELECT status FROM jobs").fetchone()["status"] == "dead"
    dead = conn.execute("SELECT attempts, error, payload FROM dead_letters").fetchone()
    assert dead["attempts"] == 2
    assert "boom" in dead["error"]
    assert dead["payload"] == {"update_id": 1}


def test_permanent_error_skips_retries(conn):
    jobs.store_update_and_enqueue(conn, update(1), max_attempts=5)

    def bad_input(c, payload):
        raise jobs.PermanentError("cannot ever work")

    jobs.run_one_job(conn, {jobs.PROCESS_UPDATE: bad_input})
    assert conn.execute("SELECT status, attempts FROM jobs").fetchone() == {
        "status": "dead",
        "attempts": 1,
    }


def test_locked_job_is_skipped_by_other_workers(conn):
    """While one worker holds a job, a second worker must not get it."""
    from tests.conftest import TEST_DATABASE_URL, TEST_SCHEMA

    jobs.store_update_and_enqueue(conn, update(1), max_attempts=3)
    jobs.store_update_and_enqueue(conn, update(2), max_attempts=3)

    inside_first = threading.Event()
    release_first = threading.Event()
    got = []

    def slow(c, payload):
        got.append(payload["update_id"])
        inside_first.set()
        release_first.wait(5)

    def fast(c, payload):
        got.append(payload["update_id"])

    def worker_one():
        with psycopg.connect(
            TEST_DATABASE_URL,
            autocommit=True,
            row_factory=dict_row,
            options=f"-c search_path={TEST_SCHEMA}",
        ) as c1:
            jobs.run_one_job(c1, {jobs.PROCESS_UPDATE: slow})

    t = threading.Thread(target=worker_one)
    t.start()
    assert inside_first.wait(5)
    # worker two runs while worker one still holds its lock
    jobs.run_one_job(conn, {jobs.PROCESS_UPDATE: fast})
    release_first.set()
    t.join(5)

    assert sorted(got) == [1, 2]  # each job ran exactly once
    assert count(conn, "SELECT count(*) AS n FROM jobs WHERE status = 'done'") == 2


@pytest.mark.parametrize("missing_kind", ["unknown_kind"])
def test_unknown_job_kind_is_dead(conn, missing_kind):
    from psycopg.types.json import Jsonb

    conn.execute("INSERT INTO jobs (kind, payload) VALUES (%s, %s)", (missing_kind, Jsonb({})))
    jobs.run_one_job(conn, {})
    assert conn.execute("SELECT status FROM jobs").fetchone()["status"] == "dead"
