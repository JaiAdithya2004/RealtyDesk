# Real estate front-desk agent

A LangGraph agent that answers unit questions from tool data only, books site visits with human approval, and writes verified lead briefs. English and Hinglish. See [PLAN.md](PLAN.md) for the design and decisions.

**Status:** core build complete (Day 7 of 7). Data layer, tools, LangGraph engine with staff approval and a Postgres checkpointer, guards, Claude adapter, verified lead briefs, FastAPI, Langfuse tracing, Gradio chat, Streamlit staff console, 63-case golden set, 330 tests.

**Not yet verified live:** the Claude adapter and Langfuse (no credentials were available; both are covered by tests with fakes, and the app fails closed without a model key).

Docs: [architecture and diagrams](docs/ARCHITECTURE.md) · [demo script](docs/DEMO.md) · [plan and decisions](PLAN.md)

**Next (approved extras, see PLAN.md section 10):** RAG over brochures/FAQs, an MCP server and client, a recommender, then production items (Redis rate limits, background jobs, structured logging).

## Dev setup

Python runs in a Linux container (`app` service), so it behaves the same on any machine. The real database is Supabase; `testdb` is a throwaway local Postgres used only for migrations and tests.

```bash
docker compose up -d testdb
docker compose --profile dev run --rm app python -m pytest          # tests
docker compose --profile dev run --rm app python -m ruff check src tests
docker compose --profile dev run --rm app python -m frontdesk.seed --dry-run
```

### Point at Supabase

1. Copy `.env.example` to `.env` and set `DATABASE_URL` (Supabase -> Connect -> **Session pooler**, port 5432).
2. Create the schema and tables, then load demo data:

```bash
docker compose --profile dev run --rm app python -m alembic upgrade head
docker compose --profile dev run --rm app python -m frontdesk.seed
```

## Data model (schema `app`)

`tenants`, `projects`, `units`, `slots`, `leads`, `visits`, `lead_briefs`, `handoffs`, `messages`, `guard_events`, `staff_users`.

- Every row carries `tenant_id`; cross-table references are composite `(tenant_id, id)` foreign keys, so the database rejects cross-tenant links.
- Double-booking is blocked by a partial unique index (one live visit per slot).
- RLS is enabled on every table and the Supabase API roles have no access.
- Synthetic data is fictional. RERA ids are visibly fake (`DEMO-RERA-...`); one project has none on file, and one project has all-stale slots, to exercise the guards.

## Guards (English + Hinglish, deterministic)

| Guard | Where | What it does |
|---|---|---|
| Payment / token money | pre + post | Intent patterns ("token de du", "pay via UPI", payment channels) -> fixed refusal + handoff, no model call. A model reply that solicits payment is blocked. |
| Sensitive data | before storage | Cards (Luhn-checked), UPI ids, Aadhaar, PAN, bank accounts are redacted before they reach the database, the checkpoint or any model. |
| Religion / community steering | pre + post | Deterministic rules, plus a `steering_request` flag from the model as a second layer. Asking about a nearby temple/mosque, or stating your own background, is not steering. A reply that steers is blocked. |
| Prices only from tools | post | Parses lakh/crore/karod/`85L`/Devanagari amounts and ranges; every rupee figure must match a tool result or the buyer's own words (tolerance follows the precision written, capped at 1%). |
| Stale data -> "I will confirm" | post | A reply built on stale results gets a dated "I'll confirm the latest" note appended. |
| No "RERA approved" / return promises | post | Blocked. A RERA id may appear only if it came from a tool. |
| No unconfirmed-visit claims | post | A reply may not say a visit is confirmed until staff approve. |
| Tenant banned claims | post | Per-tenant phrase list from `tenants.banned_claims`. |
| Model failure | graph | Outage, refusal or invalid output fails closed: fixed handoff message, human notified, nothing unreviewed is sent. |

Fixed templates are exempt from post checks. Every guard hit is written to `app.guard_events`.

## Lead brief

Handover note for the human who takes over. The facts block (contact, requirements, budget, visits, handoffs, guard flags) is rendered by code from the database. The model only writes a short narrative, and it is machine-checked before storage: every rupee amount must equal one of the lead's recorded budget figures, every "N BHK" must equal the lead's BHK, and no other digits are allowed. One retry; after that, or if the model is down, the brief is the facts block alone. A brief is only regenerated when the facts change.

## API

```bash
docker compose --profile dev run --rm -p 8000:8000 app uvicorn --factory frontdesk.api.main:create_default_app --host 0.0.0.0 --port 8000
```

| Caller | Auth | Routes |
|---|---|---|
| Buyer (web chat) | `X-Site-Key` (public by design) + per-tenant `Origin` allow-list + unguessable `conv_id` (16-64 chars) | `POST /v1/chat`, `GET /v1/chat/{conv_id}/messages?after=` (outbox cursor) |
| Staff | `Authorization: Bearer <token>` (only the sha256 is stored) | `/v1/staff/me`, `leads`, `leads/{id}`, `leads/{id}/messages`, `POST leads/{id}/brief`, `handoffs`, `POST handoffs/{id}/resolve`, `approvals`, `POST approvals/{visit_id}`, `guard-events` |
| Ops | none | `/healthz`, `/readyz` |

- Approver identity comes from the token, never the request body. Other tenants' records answer 404, not 403.
- Rate limits (per minute, settings-driven): per IP (applied before auth, so key guessing is throttled), per conversation, per staff token. 429 + `Retry-After`. In-memory sliding window behind a small interface; Redis comes in the production phase.
- One error shape (`{"error": {code, message, request_id}}`), `X-Request-ID` on every response, validation errors never echo the submitted values, 500s never leak internals. Interactive docs are disabled unless `ENVIRONMENT=dev`.
- Two requests on the same conversation are serialised so the transcript cannot interleave.
- Dev credentials (seed only): site key `dev-site-key-<tenant>`, staff token `dev-staff-token-<tenant>-staff_anita`.

## UIs (thin clients of the API)

```bash
docker compose --profile dev up api chat staff     # API :8000, buyer chat :7860, staff console :8501
```

Neither UI imports the engine or the database; they only call the HTTP API through `frontdesk.ui.client`, so either can be replaced or hosted elsewhere. The real buyer page is the tenant's own website calling the same API.

- **Buyer chat (Gradio, dev only):** new conversation id per page load, polls the outbox every 3 s so a staff approval appears without the buyer typing, shows a status note while waiting for approval or after a handoff, keeps your text if a send fails.
- **Staff console (Streamlit):** sign in with a staff token. Tabs: approvals (auto-refresh, optional note, Approve/Reject), handoffs (resolve), leads (table, verified brief, visits, transcript), guard events. Dev tokens: `dev-staff-token-<tenant>-staff_anita`.
- Without a Claude credential the chat fails closed: the buyer gets the handoff message and a human is notified.

## Tracing (Langfuse, optional)

Set `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` (and `LANGFUSE_HOST` if not EU cloud) to turn it on; without keys tracing is a no-op. One trace per chat turn with a span per graph node and a generation per model call, grouped by conversation (`session_id` = thread id) and tagged by tenant. Phones and emails are masked in payloads; cards, UPI, Aadhaar and PAN are redacted before anything is traced. Each turn also gets scores (`handoff`, `guard_flags`) so handoffs and guard hits can be filtered. Tracing failures never affect a chat. Verify your keys with `python scripts/smoke_langfuse.py`.

## Evaluation set

`eval/golden.jsonl` holds 63 labelled cases (about 40% Hinglish/Devanagari) for the deterministic safety layer: buyer messages (redaction + payment / steering / injection checks) and model drafts (invented prices, RERA claims and ids, return promises, payment solicitation, steering statements, unconfirmed visits, banned claims, stale data). A third of the cases are **benign** (payment *plans*, home-loan questions, "we are a Sikh family", a temple nearby, emails) so false positives are measured, not just catches.

```bash
docker compose --profile dev run --rm app python -m frontdesk.evals   # scorecard -> eval/report.md
```

It also runs under pytest as a regression gate. Building it found and fixed four real guard defects: UPI ids with an unlisted handle were not redacted, a 16-digit reference was mistaken for an Aadhaar number, and any mention of the word "RERA" was treated as an invented RERA id.

This scores the guards only. Model behaviour (tool choice, tone, Hinglish quality) needs a live run once a Claude credential is set.

## Tests

```bash
docker compose --profile dev run --rm app python -m pytest            # everything
docker compose --profile dev run --rm app python -m pytest -m security  # attack / failure-mode suite
docker compose --profile dev run --rm app python scripts/smoke_engine.py  # pause/restart/resume on the real DB
docker compose --profile dev run --rm app python scripts/smoke_llm.py     # live Claude check (needs credentials)
```
