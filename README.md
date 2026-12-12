# Real estate front-desk agent

An AI front desk for Indian real-estate sellers. It chats with buyers in **English and Hinglish**, answers only from the company's own data, books site visits with **human approval**, and hands staff a verified lead brief.

Built with LangGraph, FastAPI, Postgres (pgvector) and React. The model decides what to say; code sets the limits and does anything that cannot be undone.

## What it does

- **Answers from data, not guesses.** Prices, areas and availability come from tools. A reply that states a figure no tool returned is blocked.
- **Books visits safely.** Real time slots, no double booking, staff approve before a visit is confirmed.
- **Knows when to stop.** Payments, religion-based steering, "RERA approved" claims and off-topic questions are refused in code. When unsure or when the model fails, it hands over to a person and sends nothing unchecked.
- **Searches the company's documents** (brochures, FAQs) with hybrid keyword and meaning search, and says "I don't have that" when the answer is not there.
- **Helps staff sell.** Lead scores with reasons, a follow-up agent that drafts messages for approval, visit reminders, sale outcomes (bought / lost), CSV and CRM export.
- **Respects privacy.** Consent before chatting, deletion within 30 days, personal data redacted before storage.
- **Runs many companies.** Every row carries a tenant id and the database itself rejects cross-company links. Each company manages its own listings, calendar and staff.

## Measured results

| Area | Result |
|---|---|
| Tests | 701 passing, with lint and type checks in CI |
| Safety guards (63 labelled cases: English, Hinglish, Devanagari) | 100% of risky inputs caught (41), 0% false alarms on 22 normal ones |
| Document search (104 chunks, 52 questions) | Recall@4 **0.95**, MRR **0.99**, nDCG **0.94** with reranking (keyword only: 0.83 / 0.75 / 0.74) |
| Off-topic questions | **14 of 14** refused; 2 of 38 in-scope questions wrongly refused |
| Home recommender (397 simulated buyers) | NDCG@5 **0.61** vs 0.02 random; trained ranker beats the formula (0.62 vs 0.38 for returning buyers) |
| Live model check (Claude Haiku) | 4 to 20 s per reply, roughly 0.1 to 0.25 cent per message; a daily and a total spend cap stop runaway cost |

The recommender numbers use simulated buyers, so they show the method works, not real-world accuracy. The live check covers a handful of conversations. Reports are in [`eval/`](eval/).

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

Keys are optional except the database and a model key. Without them the matching feature is simply off: Gemini (document search by meaning), Langfuse (tracing), Composio (email to the sales desk), Google (sign in with Google).

## Docs

[Technical reference](docs/REFERENCE.md) · [Architecture](docs/ARCHITECTURE.md) · [Deploy guide](docs/DEPLOY.md) · [Demo script](docs/DEMO.md) · [Design decisions](PLAN.md)

## Honest limits

Not yet deployed. Email, Gemini search and Langfuse tracing are built and unit-tested but not yet run live. No WhatsApp channel yet. Sample data is fictional.
