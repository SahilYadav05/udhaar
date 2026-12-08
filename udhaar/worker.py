"""The worker loop: keep pulling jobs from Postgres and running them.

Run standalone with `python -m udhaar.worker`, or let the web app start it in a
background thread (RUN_WORKER_IN_PROCESS=true). Running several workers is safe:
FOR UPDATE SKIP LOCKED hands each job to exactly one of them.
"""

import logging
import threading

from psycopg_pool import ConnectionPool

from udhaar.jobs import Handler, run_one_job

log = logging.getLogger(__name__)


def run_worker(
    pool: ConnectionPool,
    handlers: dict[str, Handler],
    stop: threading.Event,
    idle_sleep: float = 1.0,
) -> None:
    log.info("worker started")
    while not stop.is_set():
        try:
            with pool.connection() as conn:
                did_work = run_one_job(conn, handlers)
        except Exception:  # DB hiccup: log, wait, keep going
            log.exception("worker loop error")
            did_work = False
        if not did_work:
            stop.wait(idle_sleep)  # nothing ready; poll again shortly
    log.info("worker stopped")


def main() -> None:
    from udhaar.app import build_services

    services = build_services()
    stop = threading.Event()
    try:
        run_worker(services.pool, services.job_handlers, stop)
    except KeyboardInterrupt:
        stop.set()


if __name__ == "__main__":
    main()
