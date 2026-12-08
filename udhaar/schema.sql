-- Udhaar schema. Idempotent: safe to run on every startup.
-- Money is stored as integer paise (1 rupee = 100 paise) to avoid float rounding errors.

-- Raw inbound Telegram updates. update_id is the idempotency key:
-- Telegram retries deliveries, and a duplicate insert simply does nothing.
CREATE TABLE IF NOT EXISTS updates (
    update_id   BIGINT PRIMARY KEY,
    chat_id     BIGINT,
    payload     JSONB NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- A Telegram group chat (or a private chat, treated as a group of one).
CREATE TABLE IF NOT EXISTS groups (
    id         BIGINT PRIMARY KEY,          -- Telegram chat id
    title      TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- People in a group. telegram_user_id is NULL for people mentioned in an
-- expense who have not (yet) written in the group themselves.
CREATE TABLE IF NOT EXISTS members (
    id               BIGSERIAL PRIMARY KEY,
    group_id         BIGINT NOT NULL REFERENCES groups(id),
    telegram_user_id BIGINT,
    display_name     TEXT NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (group_id, telegram_user_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS members_group_name_idx
    ON members (group_id, lower(display_name));

-- Group memory: nicknames per group ("RK", "rahul bhai" -> Rahul). Stored lower-case.
CREATE TABLE IF NOT EXISTS aliases (
    group_id  BIGINT NOT NULL REFERENCES groups(id),
    alias     TEXT NOT NULL,
    member_id BIGINT NOT NULL REFERENCES members(id),
    PRIMARY KEY (group_id, alias)
);

-- One row per expense. A settle-up ("Rahul paid me back 200") is stored as
-- kind='settlement' with Rahul as payer and me as the only split; that way the
-- same balance arithmetic handles both. Undo is a soft delete (deleted_at).
CREATE TABLE IF NOT EXISTS expenses (
    id               BIGSERIAL PRIMARY KEY,
    group_id         BIGINT NOT NULL REFERENCES groups(id),
    payer_id         BIGINT NOT NULL REFERENCES members(id),
    amount_paise     BIGINT NOT NULL CHECK (amount_paise > 0),
    currency         TEXT NOT NULL DEFAULT 'INR',
    description      TEXT,
    kind             TEXT NOT NULL DEFAULT 'expense' CHECK (kind IN ('expense', 'settlement')),
    split_type       TEXT NOT NULL DEFAULT 'equal',
    created_by       BIGINT REFERENCES members(id),
    source_update_id BIGINT REFERENCES updates(update_id),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at       TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS expenses_group_idx ON expenses (group_id) WHERE deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS expense_splits (
    expense_id  BIGINT NOT NULL REFERENCES expenses(id) ON DELETE CASCADE,
    member_id   BIGINT NOT NULL REFERENCES members(id),
    share_paise BIGINT NOT NULL CHECK (share_paise >= 0),
    PRIMARY KEY (expense_id, member_id)
);

-- Work queue. The webhook only inserts here; workers claim rows with
-- SELECT ... FOR UPDATE SKIP LOCKED so several workers never take the same job.
CREATE TABLE IF NOT EXISTS jobs (
    id           BIGSERIAL PRIMARY KEY,
    kind         TEXT NOT NULL,
    payload      JSONB NOT NULL,
    status       TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'done', 'dead')),
    attempts     INT NOT NULL DEFAULT 0,
    max_attempts INT NOT NULL DEFAULT 5,
    run_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_error   TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS jobs_ready_idx ON jobs (run_at) WHERE status = 'queued';

-- Jobs that failed max_attempts times (or hit a permanent error), kept for inspection.
CREATE TABLE IF NOT EXISTS dead_letters (
    id        BIGSERIAL PRIMARY KEY,
    job_id    BIGINT NOT NULL REFERENCES jobs(id),
    kind      TEXT NOT NULL,
    payload   JSONB NOT NULL,
    error     TEXT,
    attempts  INT NOT NULL,
    failed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Who did what, for debugging and trust ("who deleted my expense?").
CREATE TABLE IF NOT EXISTS audit_log (
    id         BIGSERIAL PRIMARY KEY,
    group_id   BIGINT,
    actor_id   BIGINT,               -- members.id
    action     TEXT NOT NULL,
    details    JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One row per LLM call: which model, how many tokens, how long, did it work.
-- This is what makes the cost-aware routing measurable (/stats).
CREATE TABLE IF NOT EXISTS llm_calls (
    id            BIGSERIAL PRIMARY KEY,
    group_id      BIGINT,
    update_id     BIGINT,
    model         TEXT NOT NULL,
    purpose       TEXT NOT NULL,     -- 'text' | 'receipt'
    input_tokens  INT,
    output_tokens INT,
    latency_ms    INT NOT NULL,
    ok            BOOLEAN NOT NULL,  -- produced valid, confident output
    error         TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
