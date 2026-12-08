"""Shared fixtures.

Database tests run only when TEST_DATABASE_URL is set (CI provides a Postgres
service). They work in a private `udhaar_test` schema that is dropped and
recreated per session, so they never touch your real tables.
"""

import os

import psycopg
import pytest
from psycopg.rows import dict_row

from udhaar.db import SCHEMA_PATH

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
TEST_SCHEMA = "udhaar_test"

TABLES = [
    "llm_calls",
    "audit_log",
    "dead_letters",
    "jobs",
    "expense_splits",
    "expenses",
    "aliases",
    "members",
    "groups",
    "updates",
]


@pytest.fixture(scope="session")
def _test_schema():
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL not set")
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
        conn.execute(f"DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE")
        conn.execute(f"CREATE SCHEMA {TEST_SCHEMA}")
        conn.execute(f"SET search_path TO {TEST_SCHEMA}")
        conn.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
    yield
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
        conn.execute(f"DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE")


@pytest.fixture
def conn(_test_schema):
    """A fresh autocommit connection on empty tables (like a pool connection)."""
    with psycopg.connect(
        TEST_DATABASE_URL,
        autocommit=True,
        row_factory=dict_row,
        options=f"-c search_path={TEST_SCHEMA}",
    ) as c:
        c.execute(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE")
        yield c
