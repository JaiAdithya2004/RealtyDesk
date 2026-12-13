# Real-estate front-desk agent

A multi-tenant conversational agent for Indian real-estate sellers. It answers buyer enquiries in English and Hinglish from the seller's own inventory and documents, books site visits behind a human-approval step, and produces a verified lead brief for the sales team.

The design constraint is that the language model never has the last word on anything that matters: it plans and drafts, while deterministic code validates, executes and sends.

## Problem

Enquiries arrive at all hours in mixed Hindi and English and repeat the same questions: price, size, availability, visit times. Slow or inconsistent replies lose leads between the first message and a booked visit. Unconstrained model replies add legal exposure: an unsupported "RERA approved" claim, a promised return, a token payment accepted in chat, or steering by religion or community.

## Architecture

```
message -> consent + rate limit -> redact (card, UPI, Aadhaar, PAN) -> pre-guards
        -> understand (intent, language, slots) -> capture lead
        -> tool loop (plan -> execute, step cap 4) -> compose -> review (LLM, 1 retry)
        -> post-guards -> send
                                  hold_visit -> interrupt() -> staff decision -> confirm / reject
```

- **Orchestration:** LangGraph state graph, Postgres checkpointer (schema `checkpoints`). A visit waiting for approval survives a process restart.
- **Tools:** plain Python with Pydantic argument models and a registry. `tenant_id` is injected by code and is never a model argument; unknown arguments are rejected.
- **Failure mode:** an LLM outage, refusal, invalid output or a reviewer that cannot approve a draft fails closed to a fixed handoff message and a human is notified.
- **Search:** Postgres full-text and pgvector results fused with reciprocal-rank fusion, optional cross-encoder rerank. Questions outside the corpus return "not found" rather than a guess.
- **Tenancy:** every table carries `tenant_id`; composite `(tenant_id, id)` foreign keys make cross-company references impossible at the database level. The `app` and `checkpoints` schemas are not exposed to Supabase REST (RLS enabled, `anon`/`authenticated` revoked).
- **Visits:** `held` (15 min) -> `pending_approval` (4 h) -> `confirmed` or `rejected` by a named staff member. A partial unique index prevents double-booking. The model has no tool that confirms a visit, and it can only hold a time the buyer chose.

Diagrams and design decisions: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Guarantees and where they are enforced

| Property | Enforcement |
|---|---|
| Rupee figures come from tools | Post-guard parses lakh / crore / karod / `85L` / Devanagari amounts; each must match a tool result or the buyer's own words, otherwise the reply is blocked |
| No payment handling | Pre-guard refusal with a fixed reply and a handoff, before any model call; a model reply that solicits payment is blocked |
| No steering by religion or community | Rule-based check plus an LLM flag, applied to the buyer message and the reply; protected attributes are never recommender features (a test fails if one is added) |
| No "RERA approved", return promises, banned phrases | Post-guard; a RERA id may appear only if returned by a tool; banned phrases are per tenant |
| Sensitive data | Cards (Luhn-checked), UPI, Aadhaar, PAN and bank accounts are redacted before storage, checkpointing, any model call or tracing |
| Privacy | Consent before chat; erasure within 30 days covers messages, leads, visits, briefs and the LangGraph checkpoints |
| Spend | Daily ($0.50) and total ($4.50) caps in code; over a cap, chats go to a person |

## Evaluation

| Component | Dataset | Result |
|---|---|---|
| Rule-based guards | 63 labelled cases (40 English, 21 Hinglish, 2 Devanagari) | 41 of 41 risky inputs caught; 0 of 22 benign messages blocked |
| Retrieval | 104 chunks, 52 queries (38 in scope, 14 out of scope), k = 4 | keyword only: Recall 0.83, MRR 0.75, nDCG 0.74. Hybrid (RRF): 0.91 / 0.87 / 0.84. Hybrid + rerank: **0.95 / 0.99 / 0.94** |
| Out-of-scope handling | the 52 queries above | 14 of 14 out-of-scope refused; 2 of 38 in-scope wrongly refused |
| Recommender | 397 simulated buyers, 420 units, held-out relevant items | NDCG@5: hybrid **0.61**, collaborative filtering 0.52, content 0.42, random 0.02, popularity 0.01. Learned ranker vs formula for returning buyers: 0.62 vs 0.38 |
| Live conversations | 3 booking dialogues, Claude Haiku 5.5 | 0 handoffs, 0 premature bookings; 4 to 20 s per reply; about 0.1 to 0.25 cent per message |
| Test suite | 749 tests (29 attack and failure-mode) | CI: ruff, format check, pytest, `alembic check`, web type-check and build |

Reports and datasets are in [`eval/`](eval/). Reranking is optional (`RAG_RERANK=true`). The recommender is trained and tested on simulated buyers, so its numbers validate the method, not real-world accuracy.

## Features

**Buyer:** English and Hinglish chat; answers from inventory and uploaded documents; visit booking, cancelling and rescheduling, including from a new chat when signed in; email or Google sign-in; chat history; data deletion on request.

**Company:** staff dashboard (approvals, leads with a verified brief, handoffs, follow-ups, listings, visit calendar, uploads, team, privacy requests); lead scoring with reasons; follow-up drafts for approval; visit reminders; sale outcome tracking; CSV export; company sign-up or invite-only staff accounts with admin and staff roles; the company's own Gmail and Google Calendar through Composio, or an iCal feed; visit times that avoid the company's busy calendar, read at booking time.

**Lead brief:** facts are rendered by code from the database. The model writes only a short narrative, which is machine-checked: every rupee amount and BHK count must match recorded values, and no other digits are allowed.

## Stack

| Layer | Technology |
|---|---|
| Agent | Python 3.12, LangGraph, Anthropic Claude Haiku 5.5, Pydantic v2 structured output |
| Retrieval | Postgres FTS, pgvector, `paraphrase-multilingual-MiniLM-L12-v2` (or Gemini embeddings), optional `bge-reranker-v2-m3` |
| Recommender | Content score, item-based collaborative filtering, learned ranking model |
| API | FastAPI, SQLAlchemy 2, Alembic (18 migrations), psycopg 3, 80 endpoints, per-IP and per-conversation rate limits |
| Data | Postgres on Supabase, row-level security, composite tenant foreign keys |
| Integrations | Composio (Gmail, Google Calendar), Google Identity Services, MCP server, Langfuse tracing |
| Web | React 19, TypeScript, Vite 8, Tailwind 4, React Router 7 |
| Tooling | pytest, ruff, GitHub Actions, Docker Compose (pgvector test database) |

About 15,500 lines of Python, 8,900 lines of tests and 4,600 lines of TypeScript.

## Run locally

Python runs in Docker.

```bash
cp .env.example .env                       # secrets stay out of git
docker compose up -d testdb
docker compose --profile dev run --rm app python -m pytest
docker compose --profile dev run --rm app python -m alembic upgrade head
docker compose --profile dev run --rm app python -m frontdesk.seed
docker compose --profile dev run --rm -p 8000:8000 app uvicorn --factory frontdesk.api.main:create_default_app --host 0.0.0.0 --port 8000
cd web && npm install && npm run dev      # http://localhost:3000
```

Only the database and a model key are required. Gemini embeddings, Langfuse, Composio and Google sign-in are optional and disabled when their keys are absent.

## Documentation

[Architecture and design decisions](docs/ARCHITECTURE.md) · [Technical reference](docs/REFERENCE.md) · [Deployment](docs/DEPLOY.md)

## Limitations

- Not deployed; runs locally against Supabase.
- No real traffic: sample data is fictional, the recommender uses simulated buyers, and the live conversation check is small.
- Unit-tested but not validated live end to end: per-company Gmail and Calendar connections, Google sign-in, Langfuse dashboards, Gemini retrieval quality.
- Latency is 4 to 20 s per reply (several sequential model calls); responses are not streamed.
- No WhatsApp channel; no CRM sync beyond CSV export.
