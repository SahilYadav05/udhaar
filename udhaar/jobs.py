"""A small, durable job queue on top of Postgres.

Flow:
  webhook  -> store_update_and_enqueue()   (one transaction: raw update + job)
  worker   -> run_one_job()                (claim with FOR UPDATE SKIP LOCKED)

Why Postgres and not Redis/Celery? We already have Postgres, and doing the
"save the update" and "enqueue the job" in one transaction means we can never
store an update but lose its job (or the other way round).

Delivery guarantee: at-least-once. A job's database writes happen inside a
savepoint in the same transaction that marks the job done, so they are applied
exactly once. Side effects outside the database (the Telegram reply) can, in a
rare crash, happen twice.
"""

import logging
import random
import traceback
from collections.abc import Callable
from typing import Any

from psycopg import Connection
from psycopg.types.json import Jsonb

log = logging.getLogger(__name__)

PROCESS_UPDATE = "process_update"


class PermanentError(Exception):
    """A failure that retrying cannot fix: the job goes straight to dead_letters."""


def store_update_and_enqueue(conn: Connection, update: dict[str, Any], max_attempts: int) -> bool:
    """Save a raw Telegram update and enqueue a job for it.

    Returns False if this update_id was already stored (a duplicate delivery),
    in which case nothing is enqueued.
    """
    update_id = update["update_id"]
    chat_id = _chat_id(update)
    with conn.transaction():
        inserted = conn.execute(
            """
            INSERT INTO updates (update_id, chat_id, payload)
            VALUES (%s, %s, %s)
            ON CONFLICT (update_id) DO NOTHING
            RETURNING update_id
            """,
            (update_id, chat_id, Jsonb(update)),
        ).fetchone()
        if inserted is None:
            return False
        conn.execute(
            "INSERT INTO jobs (kind, payload, max_attempts) VALUES (%s, %s, %s)",
            (PROCESS_UPDATE, Jsonb({"update_id": update_id}), max_attempts),
        )
    return True


def backoff_seconds(attempts: int, base: float = 2.0, cap: float = 300.0) -> float:
    """Exponential backoff with jitter: ~2s, 4s, 8s, ... capped at 5 minutes.

    Jitter (a random factor between 0.5 and 1.0) stops many failed jobs from
    retrying at the same instant after an outage.
    """
    delay = min(cap, base * (2 ** (attempts - 1)))
    return delay * random.uniform(0.5, 1.0)


Handler = Callable[[Connection, dict[str, Any]], None]


def run_one_job(conn: Connection, handlers: dict[str, Handler]) -> bool:
    """Claim and run one ready job. Returns False if there was nothing to do.

    The whole thing is one transaction. The row lock taken by FOR UPDATE is
    held while the job runs, so:
      * other workers skip this job (SKIP LOCKED) instead of waiting;
      * if this worker crashes, the transaction is rolled back, the lock is
        released and the job is simply picked up again later.
    """
    with conn.transaction():
        job = conn.execute(
            """
            SELECT id, kind, payload, attempts, max_attempts
            FROM jobs
            WHERE status = 'queued' AND run_at <= now()
            ORDER BY run_at
            LIMIT 1
            FOR UPDATE SKIP LOCKED
            """
        ).fetchone()
        if job is None:
            return False

        attempts = job["attempts"] + 1
        try:
            handler = handlers.get(job["kind"])
            if handler is None:
                raise PermanentError(f"no handler for job kind {job['kind']!r}")
            # Savepoint: if the handler fails, only its own writes are undone;
            # we still record the failed attempt below.
            with conn.transaction():
                handler(conn, job["payload"])
        except Exception as exc:  # noqa: BLE001 - any failure is recorded, never lost
            _record_failure(conn, job, attempts, exc)
        else:
            conn.execute(
                """
                UPDATE jobs SET status = 'done', attempts = %s, updated_at = now()
                WHERE id = %s
                """,
                (attempts, job["id"]),
            )
    return True


def _record_failure(conn: Connection, job: dict, attempts: int, exc: Exception) -> None:
    error = "".join(traceback.format_exception_only(exc)).strip()[:2000]
    permanent = isinstance(exc, PermanentError)
    if permanent or attempts >= job["max_attempts"]:
        log.error("job %s dead after %s attempts: %s", job["id"], attempts, error)
        conn.execute(
            """
            UPDATE jobs SET status = 'dead', attempts = %s, last_error = %s, updated_at = now()
            WHERE id = %s
            """,
            (attempts, error, job["id"]),
        )
        conn.execute(
            """
            INSERT INTO dead_letters (job_id, kind, payload, error, attempts)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (job["id"], job["kind"], Jsonb(job["payload"]), error, attempts),
        )
    else:
        delay = backoff_seconds(attempts)
        log.warning(
            "job %s failed (attempt %s), retry in %.1fs: %s", job["id"], attempts, delay, error
        )
        conn.execute(
            """
            UPDATE jobs
            SET attempts = %s, last_error = %s, updated_at = now(),
                run_at = now() + make_interval(secs => %s)
            WHERE id = %s
            """,
            (attempts, error, delay, job["id"]),
        )


def _chat_id(update: dict[str, Any]) -> int | None:
    for key in ("message", "edited_message", "channel_post"):
        if key in update:
            return update[key].get("chat", {}).get("id")
    return None
