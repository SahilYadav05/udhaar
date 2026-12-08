# Udhaar

An LLM-powered expense-splitting bot for Telegram group chats. You write what happened the way you'd say it to friends, in English, Hindi or Hinglish, or you send a photo of the bill. Udhaar turns it into a structured expense, keeps running balances, and tells the group who owes whom.

```
Sahil:  maine 450 diye pizza ke, me + Rahul + Aman
Udhaar: ✅ Added: pizza — ₹450 paid by Sahil
        Split equally: Sahil ₹150 · Rahul ₹150 · Aman ₹150
        Wrong? /undo

Sahil:  RK ne cab ka 300 pay kiya sabke liye        (RK is Rahul's nickname)
Udhaar: ✅ Added: cab — ₹300 paid by Rahul
        Split equally: Sahil ₹100 · Rahul ₹100 · Aman ₹100

Aman:   /settle
Udhaar: 💸 2 payment(s) settle everything:
        Aman → Sahil: ₹200
        Aman → Rahul: ₹50
```

Each part of the project shows one LLM-engineering skill:

| Concern | What Udhaar does |
|---|---|
| Structured outputs | Gemini returns JSON constrained to a Pydantic schema. We validate it again ourselves and then check business rules for each intent. |
| Cost-aware routing | Slash commands and chit-chat never reach an LLM. Text goes to a light model first. The strong model is used only when the light model's output is invalid or low-confidence. Bill photos go straight to the multimodal model. Every call is logged with model, tokens and latency. |
| Evals | 58 labelled cases (Hinglish, Devanagari, typos, uneven splits, ambiguous messages, receipts). They measure intent, amount and *ledger* accuracy. The run fails on a regression against a baseline. |
| Reliable webhooks | Secret-token check, idempotent on `update_id`, a durable Postgres job queue (`FOR UPDATE SKIP LOCKED`), exponential backoff, and dead letters. |
| Memory / context | Per-group nickname map. Only the members a message mentions go into the prompt. Names are resolved deterministically on our side. |

## Architecture

```mermaid
flowchart LR
    TG[Telegram] -- "POST /telegram/webhook<br/>X-Telegram-Bot-Api-Secret-Token" --> WH[FastAPI webhook]
    WH -- "one transaction:<br/>INSERT updates ON CONFLICT DO NOTHING<br/>+ INSERT jobs" --> PG[(Postgres)]
    WH -- "200 OK (fast)" --> TG
    W[Worker loop] -- "SELECT … FOR UPDATE SKIP LOCKED" --> PG
    W --> R{Router}
    R -- "/balance /settle /undo /alias" --> M[Money logic<br/>pure functions]
    R -- "chit-chat" --> X[ignore: no LLM call]
    R -- "text" --> L[Light model]
    L -- "invalid JSON / rule broken /<br/>confidence < 0.7" --> S[Strong model]
    R -- "bill photo" --> S
    L & S --> V[Pydantic + business rules<br/>+ name resolution]
    V --> M
    M --> PG
    W -- "sendMessage" --> TG
    W -. "failed N times" .-> DL[(dead_letters)]
```

### Life of a message

1. **Webhook** ([udhaar/app.py](udhaar/app.py)). The handler checks the secret header with a constant-time compare. It then stores the raw update and a job **in one transaction** and returns 200. It does no slow work, so Telegram never times out and re-sends.
2. **Idempotency**. `updates.update_id` is the primary key, so a duplicate delivery hits `ON CONFLICT DO NOTHING` and no second job is created.
3. **Queue** ([udhaar/jobs.py](udhaar/jobs.py)). The worker claims one job with `FOR UPDATE SKIP LOCKED`, which lets several workers run without taking the same job. The handler runs inside a **savepoint**:
   - On failure, the handler's partial writes are rolled back, the attempt is recorded, and the job is rescheduled with exponential backoff plus jitter.
   - After `max_attempts` failures, or after a `PermanentError`, the job moves to `dead_letters`.
   - If the worker crashes, the row lock is released and the job runs again.
4. **Routing** ([udhaar/router.py](udhaar/router.py), [udhaar/extractor.py](udhaar/extractor.py)). See the diagram. An API outage is reported as `LLMUnavailable`, so the *job* is retried. Telling the user "I didn't understand" would be wrong, because no model read the message.
5. **Validation** ([udhaar/extraction.py](udhaar/extraction.py)). There are two layers. Pydantic checks shape and types. `problems()` checks the business rules: an expense needs an amount and people, percentages must sum to 100, a settle-up has exactly one receiver, and so on.
6. **Names** ([udhaar/memory.py](udhaar/memory.py)). The model's names are resolved in this order:
   - "me" becomes the sender
   - exact name or alias
   - a unique first name
   - a unique close typo match ("Rahl" becomes Rahul)

   Ambiguous names are never guessed. Unknown names become placeholder members, and the placeholder is claimed when that person first writes in the group.
7. **Money** ([udhaar/money.py](udhaar/money.py)). All amounts are integer **paise**. Splits use the largest-remainder method, so ₹100 / 3 is 33.34 + 33.33 + 33.33 and always adds up. Settle-up plans are greedy and need at most n−1 payments. A repayment is stored as a `settlement` expense, so a single balance formula covers everything.

Delivery is **at-least-once**. Database effects are exactly-once, because they commit with the job. The Telegram reply could be sent twice only if the process dies between sending the reply and committing.

## Evals

`evals/cases.jsonl` holds 58 hand-labelled cases. The tags cover English, Hinglish, Devanagari (including Devanagari digits), typos, aliases, "everyone", number words ("dhai sau", "1.5k"), uneven splits (exact, percent, ratio), settle-ups, undo, chit-chat, deliberately ambiguous messages, and 3 bill images.

The bill images are **synthetic** and rendered by [evals/make_receipts.py](evals/make_receipts.py). They are cleaner than real phone photos.

| Metric | Meaning |
|---|---|
| `intent_accuracy` | correct intent (no answer counts as wrong) |
| `amount_accuracy` | correct total, to the paisa |
| `split_accuracy` | correct payer **and** every share within ₹1. The model's answer is run through the same name-resolution and split code the bot uses, so this measures whether the ledger would be right. |
| `ambiguous_not_saved` | for unclear messages, the bot asked instead of saving a guess |

The runner also reports the escalation rate, and the calls, tokens and average latency per model.

```powershell
python -m evals.run                    # full run; exit code 1 on regression
python -m evals.run --tag devanagari   # a slice
python -m evals.run --update-baseline  # accept current numbers as the new floor
```

**Latest results:** *not run yet.* This table gets filled in from `evals/results/latest.json` after the first real run with an API key. Numbers here always come from a real run.

## Setup

Requirements: Python 3.11+, a Postgres database (the [Neon](https://neon.tech) free tier works), a Telegram bot token from [@BotFather](https://t.me/BotFather), and a [Gemini API key](https://aistudio.google.com/apikey).

```powershell
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
copy .env.example .env          # then fill it in
python scripts/list_models.py   # check the model ids in .env exist for your key
```

Run it locally. The worker runs inside the web process by default.

```powershell
uvicorn udhaar.app:create_app --factory --port 8000
cloudflared tunnel --url http://localhost:8000        # or: ngrok http 8000
python scripts/set_webhook.py https://<your-tunnel-host>
```

Then add the bot to a group. In @BotFather, use `/setprivacy` → **Disable** so the bot can see normal messages and not only commands. The router keeps cost down by sending only money-looking messages to the LLM.

To run the worker separately, set `RUN_WORKER_IN_PROCESS=false` and run `python -m udhaar.worker`. You can start as many workers as you like.

### Commands

| | |
|---|---|
| `/balance` | who owes what |
| `/settle` | the fewest payments to settle up |
| `/settle Rahul 200` | record that you paid Rahul ₹200 |
| `/undo` | remove your last entry |
| `/alias RK = Rahul` | teach a nickname |
| `/people` | members and nicknames |
| `/stats` | LLM calls, tokens and latency per model in this group |

## Tests

```powershell
pytest
```

- **Money logic** has example tests plus property tests (Hypothesis). They check that splits always sum to the total and that settlement zeroes every balance in at most n−1 payments.
- **Routing and validation** tests use a scripted fake LLM.
- **Webhook** tests use an in-memory store.
- **Database tests** cover the queue, retries, dead letters, `SKIP LOCKED` concurrency, and end-to-end bot flows. They run when `TEST_DATABASE_URL` points to a Postgres instance and work in a throwaway `udhaar_test` schema. CI provides a Postgres service.

GitHub Actions runs lint and tests on every push. The eval job runs on demand (Run workflow) or on `main` when a `GEMINI_API_KEY` repository secret is set.

## Project layout

```
udhaar/
  app.py         FastAPI webhook + wiring
  jobs.py        Postgres job queue: enqueue, claim, retry, dead-letter
  worker.py      worker loop
  bot.py         what to do with one update
  router.py      slash commands + "is this worth an LLM call?"
  extractor.py   light→strong model routing, validation
  extraction.py  output schema + business rules
  prompts.py     system prompt and per-message context
  memory.py      relevant-people selection, name/alias resolution
  money.py       paise, splits, balances, settlement (pure)
  repo.py        all SQL
  llm.py         Gemini wrapper (behind a small protocol)
  telegram.py    Telegram Bot API client
  schema.sql     tables
evals/           cases, runner, baseline, synthetic receipts
scripts/         set_webhook.py, list_models.py
tests/
```

## Design decisions

- **Postgres as the queue** instead of Redis or Celery. There is one less moving part. Enqueueing happens in the same transaction as storing the update, so we can never store an update and lose its job.
- **Plain SQL** (psycopg 3) instead of an ORM, so every query is visible and easy to explain.
- **We do our own name resolution.** The LLM extracts names as text, and deterministic code maps them to members. A wrong match can be fixed with `/alias`, and the fix applies from then on. Prompt-only "memory" can't do that.
- **The model doesn't do arithmetic.** It reports what was said ("Aman 500, rest equal"). `money.py` computes the shares in integer paise.
- **Only ₹ for now.** Mixed-currency ledgers need exchange rates and a per-currency balance. Messages in other currencies get a polite refusal and nothing is saved.
