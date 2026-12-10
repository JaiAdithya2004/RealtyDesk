# Architecture

## System

```mermaid
flowchart LR
    subgraph Clients
      W["Buyer web page<br/>(tenant site / Gradio dev)"]
      S["Staff console<br/>(Streamlit)"]
    end
    subgraph API["FastAPI (sync, threadpool)"]
      A1["Auth: site key + Origin / staff bearer token"]
      A2["Rate limits, request ids, uniform errors"]
    end
    E["Engine service<br/>(per-conversation lock)"]
    G["LangGraph agent"]
    L["LLM seam<br/>(Claude adapter / fake in tests)"]
    T["Tools<br/>(search_units, get_unit_fact, find_slots,<br/>hold_visit, save_lead, raise_handoff)"]
    DB[("Supabase Postgres<br/>schema app: business data<br/>schema checkpoints: LangGraph state")]
    LF["Langfuse (optional)"]

    W -->|"POST /v1/chat, poll outbox"| A1
    S -->|"approvals, handoffs, leads, briefs"| A1
    A1 --> A2 --> E --> G
    G --> L
    G --> T --> DB
    G <-->|checkpoints| DB
    E -. traces .-> LF
```

Both UIs are thin clients of the HTTP API. Neither imports the engine or touches the database.

## Agent graph

```mermaid
flowchart TD
    START([buyer message]) --> R["redact card / UPI / Aadhaar / PAN"]
    R --> PRE["pre_guards<br/>payment, steering, injection"]
    PRE -->|payment or sensitive| HO["handoff<br/>fixed reply, human notified"]
    PRE -->|steering| POST
    PRE -->|ok| U["understand<br/>(intent, language, slots)"]
    U --> CL["capture_lead"] --> RT{router}
    RT -->|needs data| TT["tool_think"]
    TT <--> TA["tool_act<br/>(tenant injected by code,<br/>step cap)"]
    TT -->|visit held| SA["submit_approval"] --> C
    TT -->|done| C["compose"]
    RT -->|chat only| C
    RT -->|asked for a human| HO
    C --> RF{"reflect<br/>(LLM judge)"}
    RF -->|"issues, 1 retry"| C
    RF -->|"still failing"| HO
    RF -->|ok| POST["post_guards<br/>prices only from tools, no RERA / return claims,<br/>no payment asks, no steering, no unconfirmed visits"]
    HO --> POST
    POST --> SEND["send (to outbox)"]
    SEND -->|visit pending| AW["await_approval<br/>interrupt: graph pauses,<br/>state in Postgres"]
    SEND -->|otherwise| END([done])
    AW -->|"staff decision (token identity)"| FV["finalize_visit<br/>confirm or reject"] --> POST
```

Any model failure (outage, refusal, bad structure, missing credential) fails **closed**: the buyer gets the fixed handoff message and nothing unreviewed is sent.

## Visit lifecycle

`held` (15 min) -> `submit_for_approval` -> `pending_approval` (4 h) -> `confirmed` or `rejected` by a named staff member. Expiry frees the slot. The database blocks double-booking with a partial unique index; the model cannot confirm a visit (that tool is not model-callable).

## Where each safety property is enforced

| Property | Enforced by |
|---|---|
| A tenant never sees another tenant's data | `tenant_id` injected by code (never a model argument); composite `(tenant_id, id)` foreign keys; 404 on foreign ids |
| No invented prices | post-guard parses lakh/crore/karod/`85L`/Devanagari and requires a match in tool results or the buyer's own words |
| No payments or card data | pre-guard refusal + redaction before storage, checkpoint, model or trace |
| Human approves visits | graph `interrupt()`; approver comes from the bearer token |
| Survives restarts | Postgres checkpointer (verified: pause, restart, resume) |
| Regression safety | 63-case golden set + 330 tests |
