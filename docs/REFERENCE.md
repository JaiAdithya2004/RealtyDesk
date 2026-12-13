# Technical reference

The full detail behind the [README](../README.md): guards, API, privacy, calendar, exports and more.

A LangGraph agent that answers unit questions from tool data only, books site visits with human approval, and writes verified lead briefs. English and Hinglish. Design decisions are in [ARCHITECTURE.md](ARCHITECTURE.md).

**Status:** feature complete and tested locally: agent with staff approval, guards, verified lead briefs, FastAPI, React web app, knowledge search, MCP server, recommender, inventory and document import, email notifications, CI.

**Not yet verified live** (covered by tests with fakes or mocks; needs keys): the Claude adapter, Langfuse, Gemini embeddings, Composio email. Not yet deployed.

Docs: [architecture and design decisions](ARCHITECTURE.md) · [deploy guide](DEPLOY.md)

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

`tenants`, `projects`, `units`, `slots`, `leads`, `visits`, `lead_briefs`, `handoffs`, `messages`, `guard_events`, `staff_users`, `kb_documents`, `kb_chunks` (pgvector, in schema `extensions`).

- Every row carries `tenant_id`; cross-table references are composite `(tenant_id, id)` foreign keys, so the database rejects cross-tenant links.
- Double-booking is blocked by a partial unique index (one live visit per slot).
- RLS is enabled on every table and the Supabase API roles have no access.
- Synthetic data is fictional. RERA ids are visibly fake (`RERA-...`); one project has none on file, and one project has all-stale slots, to exercise the guards.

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
| Staff | `Authorization: Bearer <token>` (only the sha256 is stored) | `/v1/staff/me`, `leads`, `leads/{id}`, `leads/{id}/messages`, `POST leads/{id}/brief`, `handoffs`, `POST handoffs/{id}/resolve`, `approvals`, `POST approvals/{visit_id}`, `guard-events`, `export/leads`, `calendar` (+ `feed-link`, `busy-url`, `busy-refresh`), `privacy` (+ `start`, `{id}/erase`) |
| Buyer privacy | same as chat (site key, or company + buyer token) | `GET /v1/privacy/notice`, `status`, `POST consent`, `delete`, `delete/cancel`; account: `GET/POST /v1/privacy/account...` (`X-Buyer-Token`) |
| Calendar feed | secret address (the token in the URL) | `GET /v1/calendar/{company}/{token}.ics` |
| Ops | none | `/healthz`, `/readyz` |

- Approver identity comes from the token, never the request body. Other tenants' records answer 404, not 403.
- Rate limits (per minute, settings-driven): per IP (applied before auth, so key guessing is throttled), per conversation, per staff token. 429 + `Retry-After`. In-memory sliding window behind a small interface, so limits are per server instance.
- One error shape (`{"error": {code, message, request_id}}`), `X-Request-ID` on every response, validation errors never echo the submitted values, 500s never leak internals. Interactive docs are disabled unless `ENVIRONMENT=dev`.
- Two requests on the same conversation are serialised so the transcript cannot interleave.
- Dev credentials (seed only): site key `dev-site-key-<tenant>`, staff token `dev-staff-token-<tenant>-staff_anita`.

## Web app

React + TypeScript in [web/](../web/). It only calls the HTTP API.

```bash
docker compose --profile dev up api        # API on :8000
cd web && npm install && npm run dev       # web app on :3000
```

| Page | For | What it does |
|---|---|---|
| `/chat/<site key>` | Buyers | Chat that also picks up staff replies (for example an approval) without the buyer typing. |
| `/staff` | Sales team | Sign in with a staff token: approvals, leads with verified briefs and transcripts, handoffs, guard events, inventory CSV and document upload. |

Without a Claude credential the chat fails closed: the buyer gets the handoff message and a human is notified.

## Adding a firm

```bash
python -m frontdesk.tenants create <tenant_id> "Firm Name" --origin https://firm.example --contact sales@firm.example --staff "Anita"
```

Prints the site key and staff token **once** (only hashes are stored). `add-staff`, `disable-staff`, `set-origins`, `rotate-site-key` and `list` manage it afterwards. There is no self-serve signup by design: the platform owner creates each company.

To give a company a normal email + password login instead of a token, invite its first administrator:

```bash
python -m frontdesk.tenants create acme "Acme Realty" --origin https://acme.example --admin-email founder@acme.example --admin-name "Priya Shah"
python -m frontdesk.tenants invite acme "Rahul Khanna" rahul@acme.example --role staff
```

Each prints a single-use link (valid 7 days). The person opens it and chooses their own password.

## Company staff login

Staff sign in at `/staff` with **email + password** (a 12-hour session), with "Forgot password?" (an emailed single-use link, 2 hours) and, as a backup for scripts, the older access token. Administrators get a **Team** page to invite colleagues (the invitation is emailed, and the link is also shown once in case email is off), disable or re-enable people (which signs them out at once) and send a new invitation. Passwords are salted scrypt hashes, sign-in attempts are rate-limited per address and per email, a wrong email and a wrong password give the same answer, and a reset never reveals whether an email has a login. Seed data has `anita@<company>.example` (administrator) and `rahul@<company>.example` with the demo password `dev-password-123`; replace these before going public.

## My chats (buyers)

A signed-in buyer's own messages are stamped with their account email, so `GET /v1/buyers/chats` lists their earlier chats across companies (newest first) and the web app shows them at `/chats`. Opening one continues that conversation. Chats held before signing in are not linked.

## Email notifications (optional)

When a conversation produces a new visit awaiting approval or a new handoff, the firm's contact address gets an email through Composio (Gmail). It is sent by application code after the HTTP response, not by the model: there is no email tool for a buyer's message to trigger. The text is a fixed template with a link to the dashboard and no buyer data. Set `COMPOSIO_API_KEY` and `COMPOSIO_USER_ID` to turn it on.

## Visit reminders

With email on, a buyer who gave an email address gets a reminder about a day before a booked visit and another about two hours before (`REMINDER_FIRST_HOURS`, `REMINDER_SECOND_HOURS`; `REMINDERS_ENABLED=false` turns it off). It is a timer rule, not a model decision: `reminders.py` checks every `REMINDER_CHECK_SECONDS` (default 300), and the text is a fixed template filled only from our own tables, so nothing a buyer typed reaches the email. Each reminder is claimed in the database before it is sent, so restarts and several servers never send one twice. A visit booked after a reminder time has passed skips that reminder; a failed send is retried on the next check.

## Follow-up agent

A tool-using agent (`followups/agent.py`, instructions in `prompts/followup.md`) that decides whether and how to follow up. It is woken for a lead that has gone quiet (`FOLLOWUP_QUIET_HOURS`, default 48) or just had a site visit, and is told only why. It then chooses what to look at, one tool per step: the lead's file, the recent chat, their visits, matching homes, free times (read-only tools, so it cannot book, cancel or pay). It finishes with one decision: **send** a message it writes in the buyer's language, **flag** the lead for a person, or **wait**. Staff see what it checked and why.

Code, not the prompt, sets the limits (`followups/runner.py`): never someone who asked us to stop (the chat agent has a `stop_followups` tool for that), has an open handoff or an upcoming visit; at most 2 per buyer and 72 hours apart; daytime only (IST); a cap on leads per check; a drafted message is held back and sent to a person if it breaks a safety rule (a price it did not look up, payment talk, returns promises, links, phone numbers, unhedged stale data); and a buyer who writes before a draft is approved cancels the draft.

Each company picks a switch on the Company page: **Ask me first** (default: drafts appear under Follow-ups to approve, edit or skip), **Send automatically**, or **Off**. A message goes into the buyer's chat and, if we have their email, to their inbox with a fixed wrapper. `FOLLOWUPS_ENABLED=false` turns the whole thing off. It spends model credits only when there is a lead to look at (a few model calls each, subject to the spend caps).

## Lead score

Every lead gets a 0-100 score, shown to staff with a hot / warm / cold label and the reasons behind it (Leads page, sortable). It is plain points, not a model: a phone number, a stated budget, asking about a specific home, planning to buy soon, a booked visit and so on each add points, and cancelling a visit takes some away. The points, their wording and the hot (70) and warm (40) cut-offs are in `src/frontdesk/prompts/lead_score.json`, editable without code. The score is refreshed after every chat turn and when staff cancel or decide a visit. It is a rule of thumb, not a prediction: once real visits and sales are recorded it can be checked against them.

## Privacy and deleting data

- **Agreeing first.** A buyer reads the notice (English or Hinglish, wording in `src/frontdesk/prompts/privacy_notice.json`) and agrees before the first message. A visitor agrees once per chat; a signed-in buyer agrees once at sign-up, which covers every company. The server refuses to chat without it (`consent_required`). Changing `version` in that file asks everyone to agree again. Have a lawyer review the wording before launch (India's DPDP Act 2023 applies).
- **Follow-ups are a separate, optional yes**, off unless the buyer ticks it. The follow-up agent never contacts someone who did not agree, who asked us to stop, or who asked to be deleted, and a draft is checked again when staff approve it. Leads from before this existed count as "did not agree".
- **Deleting data, finished within 30 days.** A buyer can ask from the chat ("Delete my data" under the message box, or by saying so; the assistant uses the `request_data_deletion` tool), from their account page (`/privacy`, needs the password), or staff can start it for someone who phoned. The request is recorded with a due date, follow-ups stop and the chat pauses at once, and the buyer can cancel until it is done. Staff can **erase now** from the Privacy page; whatever is still waiting on its due date is erased automatically by a timer (`PRIVACY_CHECK_SECONDS`, default every 6 hours; it is always on).
- **What erasing removes:** the lead, visits (a held or booked time is given back), briefs, handoffs, follow-ups, every message, home-viewing events, guard events, the AI's saved conversation state (the LangGraph checkpoints), the agreement record and, for an account, the account and its sign-ins. What stays is the request itself with its dates and counts, with no name, number, email, chat id or text. The AI conversation state is erased first, so a failure leaves the request pending and it is retried; nothing is half-deleted and forgotten.
- **Not covered:** files staff already downloaded (the Privacy page says so), copies in database backups until they expire, and emails already sent.
- Settings: `CONSENT_REQUIRED` (default true; tests set it false), `DELETION_DAYS` (30), `PRIVACY_CHECK_SECONDS`.

## Visit calendar

Each company chooses its own visit times on the **Calendar** page: which times on each weekday (as many as it likes, with a quick-fill for "10:00 to 18:00 every hour"), how long a visit lasts, how many days ahead to open, whether same-day booking is allowed (with a notice period), and holidays. A company that never opens the page keeps the original three times a day for two weeks.

- Saving opens the new times and **closes** the free ones that no longer apply (status `blocked`, not deleted). A time someone holds or has booked is never changed.
- **See visits in your own calendar:** a secret feed address (`/v1/calendar/<company>/<token>.ics`) that Google Calendar, Outlook or Apple Calendar can subscribe to. It carries time, project and the buyer's first name only, never a phone or email. Replace the address if it leaks.
- **Keep visits out of your busy times:** paste the private address of your own calendar (Google: "Secret address in iCal format"). It is read only when a buyer is looking at or taking a visit time (at most once a minute), not on a timer, and only the busy *times* are kept; overlapping free visit times are closed, and a calendar that cannot be read keeps the last known times and shows the problem on the page. All-day events close the whole day. Repeating events are supported for the common rules (daily, weekly on chosen days, monthly, yearly); a rule we cannot read is counted and shown rather than guessed. The address is fetched only if it is public https, every redirect is re-checked, and the file is size-limited.
- This is a one-way read plus a feed, not a Google sign-in, so it needs no OAuth setup. Two visits at the same time for the same project are still not possible (one booking per time).

## Company Gmail and Google Calendar (Connections page)

An administrator opens **Connections** in the staff area and clicks **Connect** next to Gmail or Google Calendar. They sign in with Google on Composio's page and come back. Google's tokens stay at Composio; we keep only the ids (table `tenant_connections`).

- **Gmail:** that company's alerts (visit booked, needs approval, handoff), visit reminders and buyer follow-ups are sent from its own mailbox. A company that has not connected uses the shared sender, if one is set. Staff invites and password resets always use the shared sender.
- **Google Calendar:** each confirmed visit becomes an event (project, time, buyer's first name only) in the company's primary calendar; a cancelled or moved visit's event is removed. This runs after a chat message or an approval, and **Update now** does it on demand. Events send no invitations to anyone.
- **Switching it on:** in the Composio dashboard create an auth config for Gmail and one for Google Calendar and put their ids in `COMPOSIO_GMAIL_AUTH_CONFIG_ID` and `COMPOSIO_CALENDAR_AUTH_CONFIG_ID`. With those empty the buttons say "Not switched on".
- Application code does all of this, never the model; failures are logged and never stop a chat.

## Sign in with Google

Buyers can create an account or sign in with Google. The browser gets a signed token from Google; the server asks Google to validate it and checks that it was issued for this app and that the email is verified (`api/google.py`). Only a public Client ID is needed (`GOOGLE_CLIENT_ID`); with it empty the button is hidden. A new Google user is asked for a mobile number and privacy consent once. A Google sign-in never takes over an existing password account with the same email (it is refused with `email_taken`), because emails on password accounts are not verified.

## Reply progress

While a reply is being made, `GET /v1/chat/{conv_id}/progress` returns the current step (`reading`, `planning`, `lookup`, `writing`, `checking`) or null, and the chat page shows it ("Looking up homes and visit times…"). It holds step names only, in memory, and has its own rate limit (`POLL_RATE_PER_IP`).

## Lead export

Staff download leads from the Leads page: **CSV** (every field, with score and reasons) or **For CRM** (the column names HubSpot and Zoho recognise on import: First Name, Last Name, Email, Phone Number, Lead Status, Lead Source, ...). Optional filters `status` and `band` (`/v1/staff/export/leads?format=csv|crm&status=&band=`). Only the signed-in company's leads, people who asked for deletion are left out, each export is logged, and any cell a spreadsheet could run as a formula is neutralised.

## Sale outcomes

Staff record what became of each lead on the Leads page: **bought**, **lost** (with an optional reason) or **still deciding**. Until someone records it, the outcome is *not known*, which is never counted as lost. Bought and lost leads get no more follow-ups, and the outcome is in the export (CRM format shows Won / Lost). This is the answer a future conversion model would learn from, so the page shows how many answers there are against what is needed (`OUTCOME_LABELS_NEEDED`, default 200, with at least `OUTCOME_MIN_EACH` = 20 of each kind).

- **The assistant suggests, staff decide.** About once an hour (`OUTCOME_CHECK_SECONDS`) it reads chats where the buyer wrote something new since the last look (at most `OUTCOME_MAX_PER_CYCLE` = 10 leads, within `OUTCOME_LOOKBACK_DAYS` = 60) and may leave a suggestion: bought, lost or still deciding, with the buyer's exact words. Code checks that the quote really appears in a message the buyer wrote, and an invented quote is thrown away. A suggestion is shown on the lead with Yes / No; it only counts once staff accept it. The assistant never writes the outcome itself, because a model trained on the assistant's own guesses would only learn to copy the assistant.
- Cost: one short model call per lead looked at, only when there is something new. Switch off with `OUTCOMES_ENABLED=false`.
- A purchase usually happens offline (payment, registration), so the chat often cannot show it; staff entry stays the main source.

## Model cost and spending caps

Both model settings default to Claude Haiku. Every call's token use is priced and stored; once
`LLM_DAILY_BUDGET_USD` (default 0.50) or `LLM_TOTAL_BUDGET_USD` (default 4.50) is reached, no more
requests are sent and buyers are handed to a person. `python -m frontdesk.spend` shows what has
been spent. The figures are estimates from list prices. Scripts under `scripts/` are not counted.

Each call is also size-limited: at most the last 12 messages and `LLM_MAX_CONTEXT_CHARS` (24,000)
characters go in, oldest dropped first, and at most `LLM_MAX_OUTPUT_TOKENS` (2,000) come out.

## Tracing (Langfuse, optional)

Set `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` (and `LANGFUSE_HOST` if not EU cloud) to turn it on; without keys tracing is a no-op. One trace per chat turn with a span per graph node and a generation per model call, grouped by conversation (`session_id` = thread id) and tagged by tenant. Phones and emails are masked in payloads; cards, UPI, Aadhaar and PAN are redacted before anything is traced. Each turn also gets scores (`handoff`, `guard_flags`) so handoffs and guard hits can be filtered. Tracing failures never affect a chat. Verify your keys with `python scripts/smoke_langfuse.py`.

## Evaluation set

`eval/golden.jsonl` holds 63 labelled cases (about 40% Hinglish/Devanagari) for the deterministic safety layer: buyer messages (redaction + payment / steering / injection checks) and model drafts (invented prices, RERA claims and ids, return promises, payment solicitation, steering statements, unconfirmed visits, banned claims, stale data). A third of the cases are **benign** (payment *plans*, home-loan questions, "we are a Sikh family", a temple nearby, emails) so false positives are measured, not just catches.

```bash
docker compose --profile dev run --rm app python -m frontdesk.evals   # scorecard -> eval/report.md
```

It also runs under pytest as a regression gate. Building it found and fixed four real guard defects: UPI ids with an unlisted handle were not redacted, a 16-digit reference was mistaken for an Aadhaar number, and any mention of the word "RERA" was treated as an invented RERA id.

This scores the guards only. Model behaviour (tool choice, tone, Hinglish quality) needs a live run once a Claude credential is set.

## Knowledge search (RAG)

The agent's `search_knowledge_base` tool answers questions about amenities, parking, pets, possession, loans, RERA, visit policy and process from brochures and FAQs (24 synthetic documents, 104 chunks, English + Hinglish).

- **Hybrid retrieval:** Postgres full-text (keywords) and pgvector cosine (meaning) fused with reciprocal rank fusion, all in SQL and tenant-scoped. Embeddings are local (`paraphrase-multilingual-MiniLM-L12-v2`, ONNX via fastembed, about 220 MB, no API key). Without an embedder it degrades to keyword-only.
- **Citations:** every passage carries "Document › Section"; the agent names the source in plain words.
- **Prices never come from documents.** Every rupee amount in retrieved text is masked before the model sees it (brochures go stale), so prices can only come from the live units table. A passage that looks like an injected instruction is withheld. When nothing relevant is found the tool says so and the agent hands off instead of guessing.
- **Optional cross-encoder rerank** (`BAAI/bge-reranker-v2-m3-int8`, `RAG_RERANK=true`), off by default.

```bash
docker compose --profile dev run --rm app python -m frontdesk.rag             # index into Supabase
docker compose --profile dev run --rm app python -m frontdesk.rag.evaluate    # eval/rag_report.md (test DB)
docker compose --profile dev run --rm app python -m frontdesk.rag.evaluate --rerank
```

**Results** (52 labelled queries: 38 about our homes, 14 out of scope; 44% Hinglish/Devanagari; k=4; local embedder; [eval/rag_report.md](../eval/rag_report.md)):

| Method | Recall@4 | MRR | nDCG@4 |
|---|---|---|---|
| keyword (Postgres FTS) | 0.83 | 0.75 | 0.74 |
| dense | 0.84 | 0.85 | 0.81 |
| **hybrid (default)** | **0.91** | 0.87 | 0.84 |
| hybrid + rerank | 0.95 | 0.99 | 0.94 |

- Keyword search is strongest on exact names and Hinglish, but misses Devanagari entirely; dense is strongest on English paraphrase; hybrid recovers both.
- Reranking is a big quality win (MRR 0.87 to 0.99) but costs about **6.8 s per query on CPU** versus **46 ms**, so it is off by default. It would suit a GPU or a hosted reranker.
- **Out-of-scope questions** (weather, pizza, cricket, mutual funds, jokes, code...): the tool answers "not found" for **14 of 14**, and wrongly refuses **2 of 38** real questions (both short Hinglish ones, which then go to the team, the safe direction). This used to be 2 of 4 on the local model and **0 of 4 on Gemini**, because a fixed similarity floor only suits one embedding model: Gemini scores unrelated text much higher than the local model does, so everything passed. The tool now also compares the question with a list of plainly off-topic phrases (`rag/scope.py`) using the *same* embedder as the documents, and refuses if the question is closer to one of those than to any passage. A model's baseline offset cancels out, so it needs no per-model tuning. The agent's prompts also tell it to decline off-topic questions in one friendly line without calling a tool.
- **Gemini** (`gemini-embedding-2`, 384 dimensions), measured with `python -m frontdesk.rag.evaluate --embedder gemini` (report: `eval/rag_report_gemini.md`): equal-weight hybrid scored Recall 0.93 / MRR 0.92 / nDCG 0.88, below dense-only (0.99 / 0.97 / 0.97), a regression in the default. A keyword weight of 0.1, chosen on a separate dev set (`eval/rag_dev.jsonl`) by `python -m frontdesk.rag.tune` (`eval/rag_tuning_report.md`), restores 0.99 / 0.97 / 0.97 and ties dense-only on both sets (dev nDCG 0.967 vs 0.965), so the keyword leg adds nothing measurable here; the weight is kept because it preserves keyword ranking when the embedding call fails. Out-of-scope: 14 of 14 refused, 0 of 38 in-scope wrongly refused. `GEMINI_KEYWORD_WEIGHT` in `rag/retrieve.py` applies only to Gemini; other embedders keep equal weights. The 38 validation queries were seen during development, so they are not a held-out set.
- **Caveat:** the corpus and the queries were written by the same author, so these numbers are optimistic. They are good for comparing methods and for catching regressions, not a promise about real buyer traffic.

## Tests

```bash
docker compose --profile dev run --rm app python -m pytest            # everything
docker compose --profile dev run --rm app python -m pytest -m security  # attack / failure-mode suite
docker compose --profile dev run --rm app python scripts/smoke_engine.py  # pause/restart/resume on the real DB
docker compose --profile dev run --rm app python scripts/smoke_llm.py     # live Claude check (needs credentials)
```

## MCP server (read-only)

Exposes five read-only tools to MCP clients (Claude Desktop/Code, other agents): `search_units`, `get_unit_fact`, `find_slots`, `get_project_details`, `search_knowledge_base`. Write tools (holds, leads, handoffs) are deliberately **not** exposed.

- **Tenant is never an argument.** A staff bearer token is verified server-side and maps to a tenant; the tool schemas contain no `tenant_id`.
- **Read-only twice:** only read tools are registered, and each call runs in `SET TRANSACTION READ ONLY` and is always rolled back. `find_slots` no longer writes.
- Per-token rate limit applies.

```bash
# HTTP (streamable), port 8765
docker compose --profile dev run --rm -p 8765:8765 app python -m frontdesk.mcp_service --host 0.0.0.0
# stdio, e.g. for Claude Desktop/Code
MCP_TOKEN=<staff token> python -m frontdesk.mcp_service --stdio
```

## Recommender

`recommend_units` suggests available units for what the buyer *stated*. It is exposed to the agent and over MCP, read-only and tenant-scoped. Two layers:

1. **Fit score** (rules): budget 40%, BHK 25%, locality 20%, size 10%, possession 5%; unstated preferences are skipped and weights renormalised. This gives the match % and the reasons shown to buyers (e.g. "₹82 L is within your budget"), and drops homes far outside the budget.
2. **Ranking model** (logistic regression, plain Python): orders the remaining homes by how likely the buyer is to want them. Inputs are the fit score, its budget/BHK/locality parts, where the price sits against the stated maximum (and how far over it), and a collaborative-filtering signal ("buyers who looked at the same homes also looked at this one"). Set `RECOMMEND_RANKER=formula` to turn it off.

Tested on simulated buyers it never saw ([eval/ranker_report.md](../eval/ranker_report.md)), NDCG@10:

| | fit score only | with the model |
|---|---|---|
| New visitor | 0.392 | 0.429 |
| Returning buyer | 0.392 | 0.662 |

**These buyers are simulated**, so this shows the pipeline works, not that it predicts real people. The app records which homes are shown, asked about and booked (`app.unit_events`, no names or contact details) so the model can be retrained on real activity.

```bash
python -m frontdesk.recommend.train          # train on simulated buyers, save only if it wins
python -m frontdesk.recommend.train --real   # retrain on recorded activity (needs 200+ positives)
python -m frontdesk.recommend                # compare baselines: eval/recommender_report.md
```

**Protected characteristics are never features.** Preferences, model inputs and tool arguments contain only property attributes; tests fail if a religion/caste/gender/family/age/name-style field is added, and the tool rejects unknown arguments. Locality is used only when the buyer states it.

## Importing a firm's data

```bash
# 1. validate (dry run, writes nothing)
python -m frontdesk.importer data/private/firm.csv --tenant <tenant_id> --source brochure
# 2. import once the report is clean (--with-slots creates visit slots for NEW projects)
python -m frontdesk.importer data/private/firm.csv --tenant <tenant_id> --apply --with-slots
```

Template: [data/templates/inventory_template.csv](../data/templates/inventory_template.csv). Put real files in `data/private/` (git-ignored).

- Nothing is guessed. A missing required field rejects that row (with its line number); a missing RERA ID is stored as "not on file".
- Every row carries a `data_source` (`rera_public`, `brochure`, `partner_feed`, `sample_illustrative`). RERA does not publish unit prices, so a price tagged `rera_public` is flagged.
- Re-importing is safe: it upserts, never deletes (units missing from the file are only counted), and it will not free a unit the system is holding for a visit. Every imported row is re-stamped `as_of`, which drives the stale-data guard.

## Scope

Deliberately left out: multi-firm portal or marketplace, self-serve signup, embeddable chat widget, Redis-backed rate limits and background job queue.

## Indexing a firm's documents

```bash
# 1. dry run: parses and reports, writes nothing
python -m frontdesk.rag.files data/private/<firm>/docs --tenant <tenant_id> --project "Project Name"
# 2. index
python -m frontdesk.rag.files data/private/<firm>/docs --tenant <tenant_id> --project "Project Name" --apply
```

- Reads `.md`, `.txt` and `.pdf`. Markdown headings become sections; each PDF page is a section. Image-only (scanned) pages are reported, not OCR'd.
- Optional front matter in text files sets `title`, `project` and `lang`.
- Re-running only re-embeds what changed.
- Prices in documents are masked in answers (prices come only from the live inventory), and instruction-like passages are withheld.

**Embeddings.** `EMBEDDING_PROVIDER=local` (default) or `gemini` (`GEMINI_API_KEY`; `gemini-embedding-2` truncated to 384 dimensions). With Gemini, document text and search queries are sent to Google; phone numbers, emails and ID numbers are stripped from queries first. Re-index after switching provider. If the provider is unavailable at query time, search falls back to keyword-only. Compare quality with `python -m frontdesk.rag.evaluate --embedder gemini` (writes `eval/rag_report_gemini.md`). The Gemini path is covered by mocked tests; it has not yet been run against the live API.
