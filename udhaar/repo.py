"""Every SQL query the bot runs, in one place. Each function takes a connection,
so the caller decides the transaction (the job runner wraps a whole update)."""

from typing import Any

from psycopg import Connection
from psycopg.types.json import Jsonb

from udhaar.extractor import Attempt
from udhaar.memory import Person

# --- groups and members ----------------------------------------------------------


def upsert_group(conn: Connection, chat_id: int, title: str | None) -> int:
    conn.execute(
        """
        INSERT INTO groups (id, title) VALUES (%s, %s)
        ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title
        """,
        (chat_id, title),
    )
    return chat_id


def upsert_sender(conn: Connection, group_id: int, user: dict[str, Any]) -> int:
    """Make sure the Telegram user who sent a message is a member; return their id."""
    row = conn.execute(
        "SELECT id FROM members WHERE group_id = %s AND telegram_user_id = %s",
        (group_id, user["id"]),
    ).fetchone()
    if row:
        return row["id"]

    name = user.get("first_name") or user.get("username") or f"user{user['id']}"
    # Someone may have added an expense for "Aman" before Aman ever wrote in the
    # group. When Aman shows up, claim that placeholder instead of duplicating.
    placeholder = conn.execute(
        """
        SELECT id FROM members
        WHERE group_id = %s AND lower(display_name) = lower(%s) AND telegram_user_id IS NULL
        """,
        (group_id, name),
    ).fetchone()
    if placeholder:
        conn.execute(
            "UPDATE members SET telegram_user_id = %s WHERE id = %s",
            (user["id"], placeholder["id"]),
        )
        member_id = placeholder["id"]
    else:
        if user.get("last_name") and _name_taken(conn, group_id, name):
            name = f"{name} {user['last_name']}"
        member_id = _insert_member(conn, group_id, name, user["id"])

    if user.get("username"):
        add_alias(conn, group_id, "@" + user["username"], member_id)
    return member_id


def add_placeholder_member(conn: Connection, group_id: int, name: str) -> int:
    """A person mentioned in an expense who has not written in the group yet."""
    return _insert_member(conn, group_id, name, None)


def _name_taken(conn: Connection, group_id: int, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM members WHERE group_id = %s AND lower(display_name) = lower(%s)",
            (group_id, name),
        ).fetchone()
        is not None
    )


def _insert_member(conn: Connection, group_id: int, name: str, tg_id: int | None) -> int:
    base, n = name, 2
    while _name_taken(conn, group_id, name):  # two different "Rahul"s -> "Rahul 2"
        name, n = f"{base} {n}", n + 1
    return conn.execute(
        """
        INSERT INTO members (group_id, telegram_user_id, display_name)
        VALUES (%s, %s, %s) RETURNING id
        """,
        (group_id, tg_id, name),
    ).fetchone()["id"]


def list_people(conn: Connection, group_id: int) -> list[Person]:
    rows = conn.execute(
        """
        SELECT m.id, m.display_name,
               coalesce(array_agg(a.alias ORDER BY a.alias)
                        FILTER (WHERE a.alias IS NOT NULL), '{}') AS aliases
        FROM members m LEFT JOIN aliases a ON a.member_id = m.id
        WHERE m.group_id = %s
        GROUP BY m.id ORDER BY m.id
        """,
        (group_id,),
    ).fetchall()
    return [Person(r["id"], r["display_name"], list(r["aliases"])) for r in rows]


def add_alias(conn: Connection, group_id: int, alias: str, member_id: int) -> None:
    conn.execute(
        """
        INSERT INTO aliases (group_id, alias, member_id) VALUES (%s, lower(%s), %s)
        ON CONFLICT (group_id, alias) DO UPDATE SET member_id = EXCLUDED.member_id
        """,
        (group_id, alias.strip(), member_id),
    )


# --- expenses ------------------------------------------------------------------------


def insert_expense(
    conn: Connection,
    *,
    group_id: int,
    payer_id: int,
    amount_paise: int,
    splits: dict[int, int],
    description: str | None,
    kind: str = "expense",
    split_type: str = "equal",
    created_by: int | None = None,
    update_id: int | None = None,
) -> int:
    assert sum(splits.values()) == amount_paise, "splits must add up to the amount"
    expense_id = conn.execute(
        """
        INSERT INTO expenses (group_id, payer_id, amount_paise, description, kind,
                              split_type, created_by, source_update_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id
        """,
        (group_id, payer_id, amount_paise, description, kind, split_type, created_by, update_id),
    ).fetchone()["id"]
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO expense_splits (expense_id, member_id, share_paise) VALUES (%s, %s, %s)",
            [(expense_id, member, share) for member, share in splits.items()],
        )
    return expense_id


def undo_last(conn: Connection, group_id: int, member_id: int) -> dict | None:
    """Soft-delete the most recent entry this member added. Returns it, or None."""
    return conn.execute(
        """
        UPDATE expenses SET deleted_at = now()
        WHERE id = (
            SELECT id FROM expenses
            WHERE group_id = %s AND created_by = %s AND deleted_at IS NULL
            ORDER BY created_at DESC, id DESC LIMIT 1
        )
        RETURNING id, amount_paise, description, kind
        """,
        (group_id, member_id),
    ).fetchone()


def balance_entries(conn: Connection, group_id: int) -> list[tuple[int, int, dict[int, int]]]:
    """(payer, amount, {member: share}) for every live expense, for money.net_balances."""
    rows = conn.execute(
        """
        SELECT e.id, e.payer_id, e.amount_paise, s.member_id, s.share_paise
        FROM expenses e JOIN expense_splits s ON s.expense_id = e.id
        WHERE e.group_id = %s AND e.deleted_at IS NULL
        ORDER BY e.id
        """,
        (group_id,),
    ).fetchall()
    entries: dict[int, tuple[int, int, dict[int, int]]] = {}
    for r in rows:
        entry = entries.setdefault(r["id"], (r["payer_id"], r["amount_paise"], {}))
        entry[2][r["member_id"]] = r["share_paise"]
    return list(entries.values())


# --- logs ----------------------------------------------------------------------------


def audit(
    conn: Connection, group_id: int, actor_id: int | None, action: str, **details: Any
) -> None:
    conn.execute(
        "INSERT INTO audit_log (group_id, actor_id, action, details) VALUES (%s, %s, %s, %s)",
        (group_id, actor_id, action, Jsonb(details)),
    )


def log_llm_attempts(
    conn: Connection, group_id: int | None, update_id: int | None, attempts: list[Attempt]
) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO llm_calls (group_id, update_id, model, purpose, input_tokens,
                                   output_tokens, latency_ms, ok, error)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (group_id, update_id, a.model, a.purpose, a.input_tokens, a.output_tokens,
                 a.latency_ms, a.ok, a.error)
                for a in attempts
            ],
        )  # fmt: skip


def llm_stats(conn: Connection, group_id: int) -> list[dict]:
    return conn.execute(
        """
        SELECT model, count(*) AS calls, count(*) FILTER (WHERE ok) AS ok_calls,
               coalesce(sum(input_tokens), 0) AS input_tokens,
               coalesce(sum(output_tokens), 0) AS output_tokens,
               round(avg(latency_ms)) AS avg_latency_ms
        FROM llm_calls WHERE group_id = %s
        GROUP BY model ORDER BY calls DESC
        """,
        (group_id,),
    ).fetchall()


def load_update(conn: Connection, update_id: int) -> dict | None:
    row = conn.execute("SELECT payload FROM updates WHERE update_id = %s", (update_id,)).fetchone()
    return row["payload"] if row else None
