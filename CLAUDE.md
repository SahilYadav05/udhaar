# Udhaar — project brief

Udhaar is an LLM-powered expense-splitting bot for Telegram group chats (hostel friends, trips).
People type things like "maine 450 diye pizza ke, me + Rahul + Aman" or send a photo of a bill.
The bot extracts a structured expense, keeps running balances, and answers "who owes whom".

This is a portfolio project for an LLM application engineering internship. The point is to show
real understanding of: structured LLM outputs, cost-aware model routing, evals with regression
checks, reliable webhooks (idempotency, queues, retries), and memory/context assembly.
Keep the code clean and explainable — the owner (Sahil) must be able to walk through every part
in an interview. Prefer simple, readable designs over clever ones.

## Tech stack
- Python 3.11+, FastAPI
- Gemini API (`google-genai` SDK) — a lightweight model by default, a stronger multimodal model for escalation
- Telegram Bot API via webhooks
- PostgreSQL (Neon free tier), SQLAlchemy or plain psycopg — keep it simple
- pytest, GitHub Actions
- Secrets in a local `.env` (never committed): `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `DATABASE_URL`, `TELEGRAM_WEBHOOK_SECRET`
- Local dev: ngrok or cloudflared to expose the webhook

## Features (in build order)
1. **Webhook + storage** — `POST /telegram/webhook` verifies Telegram's secret-token header, stores the
   raw update, returns 200 fast. Tables: `groups`, `members`, `expenses`, `expense_splits`,
   `updates` (raw inbound), `jobs`, `dead_letters`, `audit_log`.
2. **Idempotency** — Telegram `update_id` is a unique key; a duplicate delivery is ignored.
3. **Job queue** — the webhook only enqueues; a worker loop pulls jobs from Postgres
   (`SELECT ... FOR UPDATE SKIP LOCKED`), retries failures with exponential backoff, and moves a job
   to `dead_letters` after N attempts.
4. **LLM extraction** — Hindi/English/Hinglish text → JSON expense
   `{intent, amount, currency, payer, participants, split_type, shares, description, confidence}`
   using Gemini structured output + Pydantic validation. Intents: `add_expense`, `query_balance`,
   `settle_up`, `undo`, `other`.
5. **Bill photos** — image messages go to the multimodal model to read the total and items.
6. **Cost-aware routing** — slash commands (`/balance`, `/settle`, `/undo`) skip the LLM entirely;
   text goes to the lightweight model; escalate to the stronger model only on invalid JSON or low
   confidence. Log model used, tokens and latency per call.
7. **Balances** — compute net balances per group and a minimal "who pays whom" settlement list.
8. **Group memory** — per-group nickname/alias map ("RK", "Rahul bhai" → Rahul) injected into the
   prompt; only relevant context goes in, to keep tokens low.
9. **Evals** — `evals/cases.jsonl` with ~50 labelled messages (+ a few receipts) covering Hinglish,
   Hindi script, typos, uneven splits, ambiguous cases. `evals/run.py` reports intent accuracy,
   amount accuracy and split accuracy, and exits non-zero if below the baseline in
   `evals/baseline.json`. GitHub Actions runs unit tests on every push; the eval runs on demand /
   when the API key secret is present.

## Working style
- Build in small, working steps; commit after each step with a clear message.
- Write tests for the money logic (splits, balances, settlement) — no LLM needed for those.
- Never hardcode secrets. Never commit `.env`.
- Keep a README with setup steps, an architecture diagram (Mermaid) and the latest eval numbers.
- Don't invent results: eval numbers in the README must come from real runs.
