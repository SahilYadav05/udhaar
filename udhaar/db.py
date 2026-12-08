"""Postgres access: one connection pool, plus schema setup.

We use plain SQL through psycopg 3 instead of an ORM so every query is visible.
Rows come back as dicts (dict_row) for readability.
"""

from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def make_pool(database_url: str, max_size: int = 5) -> ConnectionPool:
    pool = ConnectionPool(
        database_url,
        min_size=1,
        max_size=max_size,
        # autocommit: transactions are opened explicitly with conn.transaction(),
        # so it is always visible in the code where one starts and ends.
        kwargs={"row_factory": dict_row, "autocommit": True},
        open=True,
    )
    pool.wait(timeout=30)
    return pool


def init_schema(pool: ConnectionPool) -> None:
    with pool.connection() as conn:
        conn.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
