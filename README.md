# Real-estate front-desk agent

An AI front desk for Indian real-estate sellers. It chats with buyers in **English and Hinglish**, answers only from the company's own data, books site visits with **human approval**, and gives the sales team a verified lead brief.

## The problem

Developers and brokers get buyer enquiries at all hours, in mixed Hindi and English, on the same few questions: price, size, availability, "can I visit this weekend?". Replies are slow or inconsistent, leads are lost between a first message and a booked visit, and a careless reply can create legal risk (an unsupported "RERA approved" claim, a promised return, a token payment taken in chat).

This project answers instantly, stays inside the company's data and the rules above, and hands every serious lead to a person with the facts already collected.

## What it does

**For buyers**
- Chat in English or Hinglish. Prices, areas, floors and availability come from the company's database, never from the model's memory.
- Search the company's brochures and FAQs, and say "I don't have that" when the answer is not there.
- Pick a home, see real open visit times, and book. Cancel or move a visit later, even from a new chat.
- Sign up with email or Google, see past chats, ask for data deletion at any time.

**For the company's team**
- Staff dashboard: visit approvals, leads with a verified brief, handoffs, follow-ups, listings, visit calendar, uploads, team, privacy requests.
- Lead scores with reasons, a follow-up agent that drafts messages for approval, visit reminders, sale outcomes (bought / lost), CSV export.
- Company sign-up or invite-only staff login (email and password, roles admin / staff).
- Connect the company's own Gmail (alerts and reminders sent from it) and Google Calendar (confirmed visits become events), or subscribe to a calendar feed.
- Many companies on one system; each company's data is isolated by the database itself.

## Safety by design

The model decides what to say. **Code** sets the limits and does anything that cannot be undone.

| Rule | How it is enforced |
|---|---|
| Numbers come from tools | Every rupee figure in a reply must match a tool result or the buyer's own words, or the reply is blocked |
| No payment, ever | Payment requests are refused with fixed text and a human is alerted, before any model call |
| No steering by religion or community | Rule-based check plus a second model check, on both the buyer's message and the reply |
| No "RERA approved", return promises or banned phrases | Blocked after generation; a RERA id may appear only if it came from the database |
| Visits need approval | The agent can hold a time, only staff can confirm; a time is only booked if the buyer actually chose it |
| Failure means a person takes over | If the model fails or the reviewer cannot approve a reply, nothing unchecked is sent |
| Privacy | Cards, UPI, Aadhaar and PAN are redacted before storage; consent before chatting; deletion within 30 days |
| Cost | Daily ($0.50) and total ($4.50) spend caps; over a cap, chats go to a person |

## Measured results

| Area | Result |
|---|---|
| Automated tests | **749** (29 attack and failure-mode tests); lint, format check, migration check and web build run in CI |
| Safety guards (63 labelled cases: 40 English, 21 Hinglish, 2 Devanagari) | **41 of 41** risky inputs caught, **0 of 22** normal messages blocked |
| Document search (104 chunks, 52 questions) | keyword only: Recall@4 0.83, MRR 0.75, nDCG 0.74. Hybrid: 0.91 / 0.87 / 0.84. Hybrid with reranking: **0.95 / 0.99 / 0.94** |
| Off-topic questions | **14 of 14** refused; 2 of 38 in-scope questions wrongly refused |
| Home recommender (397 simulated buyers) | NDCG@5 **0.61** vs 0.02 random and 0.01 most-popular; learned ranker 0.62 vs 0.38 for the plain formula (returning buyers) |
| Live model check (Claude Haiku 5.5) | 4 to 20 s per reply, about 0.1 to 0.25 cent per message; 3 booking conversations: 0 handoffs, 0 premature bookings |

Reranking is optional (`RAG_RERANK=true`) and off by default. The recommender numbers use simulated buyers, so they show the method works, not real-world accuracy. The live check covers a handful of conversations. Full reports are in [`eval/`](eval/).

## Technology

| Layer | What is used |
|---|---|
| Agent | Python 3.12, LangGraph (state graph with checkpoints), Anthropic Claude Haiku 5.5, structured outputs (Pydantic v2) |
| Search | Postgres full-text + pgvector, reciprocal-rank fusion, `paraphrase-multilingual-MiniLM-L12-v2` embeddings (or Gemini embeddings), optional `bge-reranker-v2-m3` cross-encoder |
| Recommender | Content score + item-based collaborative filtering + a learned ranking model (trained on simulated buyers) |
| API | FastAPI, SQLAlchemy 2, Alembic (18 migrations), psycopg 3, 80 endpoints, per-IP and per-conversation rate limits |
| Database | Postgres (Supabase); composite tenant foreign keys and row-level security; checkpoints in their own schema |
| Integrations | Composio (Gmail send, Google Calendar events), Google Identity Services (sign-in), MCP server (agent tools as a service), Langfuse (tracing) |
| Web | React 19, TypeScript, Vite 8, Tailwind 4, React Router 7 |
| Quality | pytest, ruff, GitHub Actions CI, Docker Compose (pgvector test database) |
| Size | about 15,500 lines of Python, 8,900 lines of tests, 4,600 lines of TypeScript |

## How a message is handled

```
buyer -> consent / rate limit -> read -> plan tool -> look up -> write -> check -> code guards -> send
                                                  (units, slots, documents)        |
                                       risky action -> staff approve  <------------+
```

Details and diagrams: [architecture](docs/ARCHITECTURE.md).

## Run it

Python runs in Docker, so it behaves the same on any machine.

```bash
cp .env.example .env                       # add your keys; never commit this file
docker compose up -d testdb
docker compose --profile dev run --rm app python -m pytest
docker compose --profile dev run --rm app python -m alembic upgrade head
docker compose --profile dev run --rm app python -m frontdesk.seed
docker compose --profile dev run --rm -p 8000:8000 app uvicorn --factory frontdesk.api.main:create_default_app --host 0.0.0.0 --port 8000
cd web && npm install && npm run dev      # http://localhost:3000
```

Only the database and a model key are required. Without the others the matching feature is simply off: Gemini (search by meaning), Langfuse (tracing), Composio (email and calendar), Google (sign in).

## Docs

[Technical reference](docs/REFERENCE.md) · [Architecture](docs/ARCHITECTURE.md) · [Deploy guide](docs/DEPLOY.md) · [Demo script](docs/DEMO.md) · [Design decisions](PLAN.md)

## Honest limits

- **Not deployed yet.** It runs locally against a Supabase database.
- **Not measured on real traffic.** Sample data is fictional; the recommender is evaluated on simulated buyers; the live model check is small.
- **Built and unit-tested, but not proven live end to end:** per-company Gmail and Google Calendar connections, Google sign-in, Langfuse dashboards, Gemini search quality.
- **Slower than a person typing:** replies take 4 to 20 seconds because each one uses several model calls. There is no streaming yet.
- **Not built:** a WhatsApp channel, and CRM sync beyond CSV export.
