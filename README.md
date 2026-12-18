<p align="center">
  <img src="docs/brand/realtydesk-logo.png" alt="RealtyDesk" width="360">
</p>

<p align="center">
  <b>An AI front desk for Indian real-estate sellers.</b><br>
  Answers buyer enquiries in English and Hinglish, books site visits, and hands the sales team a verified lead brief.
</p>

<p align="center">
  <a href="https://github.com/JaiAdithya2004/Real-estate-Agent-/actions/workflows/ci.yml"><img src="https://github.com/JaiAdithya2004/Real-estate-Agent-/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.12-blue" alt="Python 3.12">
  <img src="https://img.shields.io/badge/tests-753%20passing-brightgreen" alt="753 tests passing">
</p>

**Live demo:** https://real-estate-agent-zeta.vercel.app
(web on Vercel, API on FastAPI Cloud, database on Supabase; free tiers, so the first request after a quiet period is slow.)

---

## Overview

RealtyDesk is a multi-tenant conversational agent. A real-estate company embeds it on its site; buyers chat with it at any hour, and it answers from that company's own inventory and documents, books visits, and passes a structured summary of each lead to the sales team.

**The design rule:** the language model never has the last word on anything that matters. It plans and drafts; deterministic code validates, executes and sends.

### The problem

Enquiries arrive at all hours in mixed Hindi and English and repeat the same questions: price, size, availability, visit times. Slow or inconsistent replies lose leads between the first message and a booked visit. Unconstrained model replies add legal exposure: an unsupported "RERA approved" claim, a promised return, a token payment accepted in chat, or steering buyers by religion or community.

## How it works

```
message -> consent + rate limit -> redact (card, UPI, Aadhaar, PAN) -> pre-guards
        -> understand (intent, language, slots) -> capture lead
        -> tool loop (plan -> execute, step cap 4) -> compose -> review (LLM, 1 retry)
        -> post-guards -> send
                                  hold_visit -> confirm (default)
                                             or interrupt() -> staff decision -> confirm / reject
```

| Concern | Approach |
|---|---|
| Orchestration | LangGraph state graph with a Postgres checkpointer. With approval switched on, a visit waiting for staff survives a process restart. |
| Tools | Plain Python with Pydantic argument models. `tenant_id` is injected by code and is never a model argument; unknown arguments are rejected. |
| Failure mode | An LLM outage, refusal, invalid output, or a reviewer that cannot approve a draft fails closed: a fixed handoff message is sent and a human is notified. |
| Search | Postgres full-text and pgvector fused with reciprocal-rank fusion, optional cross-encoder rerank. Questions outside the corpus return "not found", never a guess. |
| Tenancy | Every table carries `tenant_id`; composite `(tenant_id, id)` foreign keys make cross-company references impossible at the database level. |
| Visits | `held` (15 min) then `confirmed` by code. With `AUTO_CONFIRM_VISITS=false`: `pending_approval` (4 h) then `confirmed` or `rejected` by a named staff member. A partial unique index prevents double-booking, and the model has no tool that confirms a visit. |

Diagrams and design decisions: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Guarantees and where they are enforced

| Property | Enforcement |
|---|---|
| Rupee figures come from tools | A post-guard parses lakh / crore / karod / `85L` / Devanagari amounts; each must match a tool result or the buyer's own words, otherwise the reply is blocked. |
| No payment handling | Pre-guard refusal with a fixed reply and a handoff, before any model call; a model reply that solicits payment is blocked. |
| No steering by religion or community | Rule-based check plus an LLM flag, applied to the buyer message and the reply. Protected attributes are never recommender features, and a test fails if one is added. |
| No "RERA approved" or return promises | Post-guard. A RERA id may appear only if a tool returned it; banned phrases are configured per tenant. |
| Sensitive data | Cards (Luhn-checked), UPI, Aadhaar, PAN and bank accounts are redacted before storage, checkpointing, any model call or tracing. |
| Privacy | Consent before chat. Erasure within 30 days covers messages, leads, visits, briefs and the LangGraph checkpoints. |
| Spend | Daily ($0.50) and total ($4.50) caps in code; over a cap, chats go to a person. |

## Features

**Buyers**
- Chat in English and Hinglish, answered from the seller's inventory and uploaded documents
- Visit booking, cancelling and rescheduling, including from a new chat when signed in
- Email or Google sign-in, chat history, and data deletion on request

**Companies**
- Staff dashboard: approvals, leads with a verified brief, handoffs, follow-ups, listings, visit calendar, uploads, team and privacy requests
- Lead scoring (0 to 100) with the reasons behind each score, follow-up drafts for approval, visit reminders, sale outcome tracking, CSV and CRM export
- Company sign-up or invite-only staff accounts with admin and staff roles
- The company's own Gmail and Google Calendar through Composio, or an iCal feed; visit times avoid the company's busy calendar

**Lead brief.** Facts are rendered by code from the database. The model writes only a short narrative, which is machine-checked: every rupee amount and BHK count must match recorded values, and no other digits are allowed.

## Tech stack

| Layer | Technology |
|---|---|
| Agent | Python 3.12, LangGraph, Anthropic Claude Haiku 5.5, Pydantic v2 structured output |
| Retrieval | Postgres FTS, pgvector, `paraphrase-multilingual-MiniLM-L12-v2` or Gemini embeddings, optional `bge-reranker-v2-m3` |
| Recommender | Content score, item-based collaborative filtering, learned ranking model |
| API | FastAPI, SQLAlchemy 2, Alembic (18 migrations), psycopg 3, per-IP and per-conversation rate limits |
| Data | Postgres on Supabase, row-level security, composite tenant foreign keys |
| Integrations | Composio (Gmail, Google Calendar), Google Identity Services, MCP server, Langfuse tracing |
| Web | React 19, TypeScript, Vite 8, Tailwind 4, React Router 7 |
| Tooling | pytest, ruff, GitHub Actions, Docker Compose |

## Project structure

```
src/frontdesk/
  api/            FastAPI app: routers, auth, rate limits, background jobs
  engine/         Agent: graph wiring, nodes/ (intake, tools, visits, reply), guards, prompts
  tools/          Tools the model may call (search, slots, visits, handoff, ...)
  rag/            Hybrid retrieval, embeddings, rerank, evaluation
  recommend/      Fit score, collaborative filtering, learned ranker
  followups/      Follow-up agent and its safety limits
  outcomes/       Suggested sale outcomes, confirmed by staff
  notifications/  Email through Composio, visit reminders
  schedule/       Visit calendar, iCal feed, busy-time sync
  privacy/        Consent and data erasure
  importer/       Inventory CSV import
  mcp_service/    Read-only MCP server
  db/             SQLAlchemy models and session handling
  seed/           Demo data
alembic/          Database migrations
tests/            753 tests (pytest)
eval/             Evaluation sets and generated reports
web/              React app: buyer chat and staff dashboard
docs/             Architecture, reference, evaluation, deployment
```

## Getting started

Python runs in Docker, so it behaves the same on any machine. You need Docker, Node 24 and a Postgres database (Supabase works; a throwaway local one is included for tests).

```bash
cp .env.example .env        # add DATABASE_URL and ANTHROPIC_API_KEY; secrets stay out of git
make test                   # start the test database and run the suite
make migrate                # create the schema
make seed                   # load demo data
make api                    # API on http://localhost:8000
make web                    # web app on http://localhost:3000
```

`make help` lists every target. Only the database and a model key are required; Gemini embeddings, Langfuse, Composio and Google sign-in are optional and switch off when their keys are absent. Adding a company, importing inventory and indexing documents are covered in the [technical reference](docs/REFERENCE.md).

## Evaluation

These are self-authored test sets, not independent benchmarks. I wrote the guard cases, retrieval queries and simulator (with AI assistance) and tuned the settings while looking at them, so read them as regression checks that show the components work, not as evidence of accuracy on real traffic.

| Component | n | Result |
|---|---|---|
| Rule-based guards | 63 hand-written messages (41 risky, 22 benign; English, Hinglish, Devanagari) | 41 of 41 risky caught; 0 of 22 benign blocked |
| Retrieval (Gemini embeddings, k = 4) | 38 validation queries, 40 separate dev queries | nDCG 0.97 with the tuned hybrid; equal-weight hybrid was lower (0.88) |
| Out-of-scope questions | 14 out of scope, 38 in scope | 14 of 14 refused; 0 of 38 in-scope wrongly refused |
| Recommender | Simulated buyers only | Learned ranker NDCG@10 0.59 ± 0.02 vs 0.35 ± 0.02 for the rule formula, on 6 unseen simulated seeds |
| Live conversations | 3 scripted booking dialogues against Claude Haiku 5.5 | 0 handoffs, 0 premature bookings; 4 to 20 s per reply; about 0.1 to 0.25 cent per message |
| Test suite | 753 tests (29 attack and failure-mode) | CI runs ruff, format check, pytest, `alembic check`, web type-check and build |

With no failures in n cases, the 95% upper bound on the true failure rate is about 3/n, so 41 of 41 means "under about 7%", not "zero". Full data sources, confidence bounds and the fusion finding (equal-weight hybrid scored below dense-only with Gemini) are in [docs/EVALUATION.md](docs/EVALUATION.md).

## Documentation

- [Architecture and design decisions](docs/ARCHITECTURE.md)
- [Technical reference](docs/REFERENCE.md): guards, API, privacy, calendar, exports, retrieval
- [Evaluation](docs/EVALUATION.md)
- [Deployment](docs/DEPLOY.md)

## Limitations

- The live demo runs on free tiers: the API sleeps when idle, which pauses reminders and follow-ups, and no email keys are set there. AI spend is capped, after which chats go to a person.
- No real traffic: the sample data is fictional, the recommender is trained on simulated buyers, and the live conversation check is small.
- Unit-tested but not validated live end to end: per-company Gmail and Calendar connections, Google sign-in, Langfuse dashboards.
- Latency is 4 to 20 s per reply (several sequential model calls) and responses are not streamed.
- No WhatsApp channel, and no CRM sync beyond CSV export.

## Author

Built by [JaiAdithya2004](https://github.com/JaiAdithya2004).
