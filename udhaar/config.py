"""Settings, read once from the environment (and a local .env file in development)."""

import os
from dataclasses import dataclass
from functools import lru_cache

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str
    light_model: str
    strong_model: str
    escalate_below_confidence: float
    telegram_bot_token: str
    telegram_webhook_secret: str
    database_url: str
    run_worker_in_process: bool
    job_max_attempts: int


def _bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


@lru_cache
def get_settings() -> Settings:
    load_dotenv()
    env = os.environ.get
    return Settings(
        gemini_api_key=env("GEMINI_API_KEY", ""),
        light_model=env("GEMINI_LIGHT_MODEL", "gemini-3.5-flash-lite"),
        strong_model=env("GEMINI_STRONG_MODEL", "gemini-3.5-flash"),
        escalate_below_confidence=float(env("ESCALATE_BELOW_CONFIDENCE", "0.7")),
        telegram_bot_token=env("TELEGRAM_BOT_TOKEN", ""),
        telegram_webhook_secret=env("TELEGRAM_WEBHOOK_SECRET", ""),
        database_url=env("DATABASE_URL", ""),
        run_worker_in_process=_bool(env("RUN_WORKER_IN_PROCESS", "true")),
        job_max_attempts=int(env("JOB_MAX_ATTEMPTS", "5")),
    )
