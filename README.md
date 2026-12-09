# Real estate front-desk agent

A LangGraph agent that answers unit questions from tool data only, books site visits with human approval, and writes verified lead briefs. English and Hinglish. See [PLAN.md](PLAN.md) for the design and decisions.

**Status:** Day 1 of 7 (data layer). The agent graph is not built yet.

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
