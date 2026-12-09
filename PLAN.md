# Real Estate Front-Desk Agent: Project Plan

Portfolio project. Market: India (INR, lakh/crore, RERA). Languages: English + Hinglish.
Status: PLANNING. Nothing built yet.

## 1. Goal
A LangGraph front-desk agent for property developers/brokers: answers unit questions from tool data only, books site visits with human approval, captures leads, writes verified lead briefs, and is fully traced.
Engine is one shared codebase; clients are configured via `tenant_id`, never forked.

## 2. Decisions (with alternatives considered)

| Decision | Alternatives | Pick | Why |
|---|---|---|---|
| Orchestration | Plain state machine, CrewAI, PydanticAI | LangGraph | `interrupt()` + Postgres checkpointer; in brief |
| LLM | GPT-4o-mini, Gemini free, local Ollama | Claude (Haiku-class: understand/reflect; Sonnet-class: compose) behind `init_chat_model`; Gemini free tier as fallback | Strong Hinglish + structured output; swappable. Ollama rejected (weak Hinglish/JSON) |
| Structured output | Prompt-JSON, JSON mode | Pydantic schema + provider structured output, 1 repair retry | Validated |
| Human approval | `interrupt_before` | `interrupt()` in `approve_visit` node with payload | Staff UI needs context; resume via `Command(resume=...)` |
| Database | Docker Postgres, Neon | Supabase (Postgres), session pooler :5432 | User choice. Transaction pooler breaks checkpointer |
| DB schemas | everything in `public` | `app` + `checkpoints` schemas, not exposed via REST, RLS on | Lead data must not be reachable via Supabase REST |
| DB access | raw psycopg, SQLModel | SQLAlchemy 2 + Alembic | Reproducible migrations |
| Unit search | pgvector | SQL filters wk 1; pgvector later | Deterministic, testable |
| Guards | NeMo Guardrails, Guardrails AI, LLM classifier | Deterministic rules (EN + Hinglish lists) as hard floor; `reflect` LLM judge as 2nd layer | Testable, free, fast |
| Numbers | Post-hoc check only | Placeholders `{price:U12}` filled by code + post-guard verifier (parses lakh/cr/karod/L/Devanagari digits) | Invented prices become structurally impossible |
| Engine API | Direct import | FastAPI service | Needed anyway: Vercel landing page + Streamlit both call it |
| Buyer chat (final) | Gradio | Node.js landing page on Vercel (built later by user) calling the engine over HTTPS | User choice |
| Buyer chat (dev) | none | Gradio, dev/test only | Fast way to exercise the engine before the landing page exists |
| Staff UI | n/a | Streamlit | In brief |
| Tracing | Self-hosted Langfuse, LangSmith | Langfuse Cloud free | Self-host needs ClickHouse/Redis/MinIO |
| Tests | manual only | pytest + fake LLM + ~40 golden conversations (~half Hinglish) | Portfolio differentiator |
| Tooling | pip, Poetry | uv, Python 3.12, ruff, pytest | Fast, simple on Windows |

## 3. Architecture

```
Vercel landing page (Node) --HTTPS--> FastAPI engine <-- Streamlit staff page
        (Gradio = dev only)               |
                                  LangGraph graph
                                          |
                              Supabase Postgres
                      schema app: tenants, units, slots, visits, leads,
                                  briefs, handoffs, outbox
                      schema checkpoints: LangGraph state
```

Graph: pre_guards -> understand -> router -> tool_loop (step cap) -> compose -> reflect (1 retry) -> post_guards -> send. `approve_visit` interrupt sits before `confirm_visit`.

Failure behaviour: step cap hit or reflect fails twice -> safe fallback ("a team member will confirm") + handoff. A draft that fails a guard is never sent.

### Engine API contract (designed for the Vercel frontend)
- `POST /v1/chat` `{session_id, message}` + header `X-Site-Key` -> `{reply, lang, status: ok | awaiting_approval | handoff}`
- `GET /v1/chat/{session_id}/messages?after=<id>` -> outbox polling, so replies delayed by staff approval still reach the buyer
- Staff: `GET /v1/leads`, `GET /v1/approvals`, `POST /v1/approvals/{id}` `{approved, note}`
- `tenant_id` is derived server-side from the site key, never trusted from the browser
- CORS allowlist per tenant domain; per-session rate limit; LLM keys never leave the server
- Polling chosen over SSE/WebSocket: simplest to run behind Vercel; revisit later
- Hosting note: Vercel hosts the landing page; the Python engine needs a separate host later (Render/Railway/Fly). Landing page should call it via a Next.js/Node route handler (proxy), not directly from the browser.

## 4. Tools (plain Python, no LLM)
All take `tenant_id`, return `{data, as_of}`.
`search_units`, `get_unit_fact`, `find_slots`, `hold_visit` (15-min TTL, unique constraint + SELECT FOR UPDATE), `confirm_visit` (only after approval), `raise_handoff`, later `score_lead`.

## 5. Language handling (English + Hinglish)
- `understand` returns `lang` (en | hinglish | hi-deva) + intent/slots normalised to English
- `compose` replies in the buyer's language/script
- Guard term lists include Hinglish (e.g. "token de du", "advance bhej", "sirf hindu/jain society")
- Number parser: "80 lakh", "1.2 cr", "karod", "80L", "Rs 80,00,000", Devanagari digits -> integer rupees

## 6. Guards
| Guard | Where | Method |
|---|---|---|
| Payment / token money | pre + post | patterns (UPI, token, advance, card) -> hard handoff, no LLM call |
| Religion / community steering | pre + post | refuse neutrally, log |
| Prices only from tools + as-of | post | number-provenance check |
| Stale data -> "I will confirm" | tool + compose | `as_of` vs tenant staleness limit |
| No "RERA approved" / return promises | post | phrase blocklist; only RERA ID from tool data |

## 7. Multi-tenancy seams (from day 1)
`tenant_id` on every table and tool (default `demo_builder`); `tenant_config` (staleness limit, banned claims, office hours, allowed origins, site key); thread_id = `tenant:conv_id`; Streamlit filters by tenant.

## 8. Timeline

| Day | Work | Needs from user |
|---|---|---|
| 1 | Repo, uv, Alembic migrations, synthetic data (INR, Gurgaon/Pune/Hyderabad, some stale as_of). **Supabase connect is the LAST step of day 1.** | Supabase project + connection string in `.env` |
| 2 | Tools + unit tests | none |
| 3 | Graph skeleton, fake LLM, checkpointer, pause/resume test | none |
| 4 | Real prompts + guards | LLM API key |
| 5 | Approval flow, lead brief + verifier, FastAPI | Langfuse keys |
| 6 | Gradio (dev), Streamlit, Langfuse | none |
| 7 | Eval set, README, architecture diagram, demo GIF | none |

Stretch: score_lead, pgvector, RLS tenant isolation, Node landing-page widget, deploy engine.

## 9. Open items
- [ ] LLM API key (Anthropic recommended; Gemini free fallback)
- [ ] Supabase project (steps in chat)
- [ ] Langfuse Cloud account (day 5)
- [ ] Landing page: user builds later; engine API contract above is the integration point
