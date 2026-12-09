# Real estate front-desk agent

A LangGraph agent that answers unit questions from tool data only, books site visits with human approval, and writes verified lead briefs. English and Hinglish. See [PLAN.md](PLAN.md) for the design and decisions.

**Status:** Day 4 of 7. Done: data layer, tools, LangGraph engine with staff approval + Postgres checkpointer, guards, Claude adapter. Next: lead brief, FastAPI, Langfuse, UIs.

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

`tenants`, `projects`, `units`, `slots`, `leads`, `visits`, `lead_briefs`, `handoffs`, `messages`, `guard_events`.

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

## Tests

```bash
docker compose --profile dev run --rm app python -m pytest            # everything
docker compose --profile dev run --rm app python -m pytest -m security  # attack / failure-mode suite
docker compose --profile dev run --rm app python scripts/smoke_engine.py  # pause/restart/resume on the real DB
docker compose --profile dev run --rm app python scripts/smoke_llm.py     # live Claude check (needs credentials)
```
