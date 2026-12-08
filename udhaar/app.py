"""FastAPI app: the Telegram webhook.

Run with:  uvicorn udhaar.app:create_app --factory

The webhook does as little as possible: check the secret, store the raw update
(idempotently) together with a job, return 200. All slow work (LLM calls,
replies) happens in the worker, so Telegram never times out and retries.
"""

import hmac
import logging
import threading
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from psycopg_pool import ConnectionPool

from udhaar import jobs, repo
from udhaar.bot import Bot
from udhaar.config import get_settings
from udhaar.extractor import Extractor
from udhaar.llm import GeminiLLM
from udhaar.telegram import TelegramClient

log = logging.getLogger(__name__)


@dataclass
class Services:
    """Everything the app needs, built once at startup (and faked in tests)."""

    webhook_secret: str
    store_update: Callable[[dict[str, Any]], bool]  # returns False on duplicate
    pool: ConnectionPool | None = None
    job_handlers: dict[str, jobs.Handler] = field(default_factory=dict)
    run_worker: bool = False


def build_services() -> Services:
    """Wire up the real services from settings."""
    from udhaar.db import init_schema, make_pool

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # httpx logs every request URL at INFO, and Telegram URLs contain the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    if not settings.database_url:
        raise RuntimeError("DATABASE_URL is not set")
    if not settings.telegram_webhook_secret:
        raise RuntimeError("TELEGRAM_WEBHOOK_SECRET is not set")

    pool = make_pool(settings.database_url)
    init_schema(pool)

    def store_update(update: dict[str, Any]) -> bool:
        with pool.connection() as conn:
            return jobs.store_update_and_enqueue(conn, update, settings.job_max_attempts)

    return Services(
        webhook_secret=settings.telegram_webhook_secret,
        store_update=store_update,
        pool=pool,
        job_handlers=job_handlers(make_bot(settings)),
        run_worker=settings.run_worker_in_process,
    )


def make_bot(settings) -> Bot:
    if not settings.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")
    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not set")
    extractor = Extractor(
        GeminiLLM(settings.gemini_api_key),
        light_model=settings.light_model,
        strong_model=settings.strong_model,
        min_confidence=settings.escalate_below_confidence,
    )
    return Bot(TelegramClient(settings.telegram_bot_token), extractor)


def job_handlers(bot: Bot) -> dict[str, jobs.Handler]:
    def process_update(conn, payload):
        update = repo.load_update(conn, payload["update_id"])
        if update is None:
            raise jobs.PermanentError(f"update {payload['update_id']} not found")
        bot.handle(conn, update)

    return {jobs.PROCESS_UPDATE: process_update}


def create_app(services: Services | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.services = services or build_services()
        svc: Services = app.state.services
        stop = threading.Event()
        worker_thread = None
        if svc.run_worker and svc.pool is not None:
            from udhaar.worker import run_worker

            worker_thread = threading.Thread(
                target=run_worker, args=(svc.pool, svc.job_handlers, stop), daemon=True
            )
            worker_thread.start()
        yield
        stop.set()
        if worker_thread:
            worker_thread.join(timeout=10)
        if svc.pool is not None:
            svc.pool.close()

    app = FastAPI(title="Udhaar", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    # A plain `def` (not async) so FastAPI runs it in a thread pool and the
    # blocking DB call does not stall the event loop.
    @app.post("/telegram/webhook")
    def telegram_webhook(
        request: Request,
        update: dict[str, Any],
        x_telegram_bot_api_secret_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        svc: Services = request.app.state.services
        # compare_digest takes the same time whether or not the strings match,
        # so the secret cannot be guessed byte-by-byte from response timing.
        if not x_telegram_bot_api_secret_token or not hmac.compare_digest(
            x_telegram_bot_api_secret_token, svc.webhook_secret
        ):
            raise HTTPException(status_code=401, detail="bad secret token")
        if not isinstance(update.get("update_id"), int):
            # Malformed: 200 anyway, so Telegram does not keep retrying it.
            return {"ok": True, "ignored": "no update_id"}

        is_new = svc.store_update(update)
        return {"ok": True, "duplicate": not is_new}

    return app
