# Deploy guide

API on FastAPI Cloud, database on Supabase, web app on Vercel. Do the steps in order.
Never put keys in the repository or paste them into a chat.

## 1. Keys to collect

| Key | Where | Needed? |
|---|---|---|
| `DATABASE_URL` | Supabase -> Connect -> **Session pooler** (port 5432) | Required |
| `ANTHROPIC_API_KEY` | Claude Console | Required |
| `GEMINI_API_KEY` | Google AI Studio | For knowledge search by meaning |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` | Langfuse project settings | For tracing |
| `COMPOSIO_API_KEY`, `COMPOSIO_USER_ID` | Composio dashboard | For email |
| `GOOGLE_CLIENT_ID` | Google Cloud Console (see below) | For "Continue with Google" |

For Composio: connect Gmail using a **dedicated** mailbox, not a personal one. The default
connection grants access to the whole mailbox. `COMPOSIO_USER_ID` is the user id you
connected it under.

## 2. Check the keys locally

Put them in `.env`, then:

```bash
docker compose --profile dev run --rm app python scripts/smoke_llm.py        # Claude
docker compose --profile dev run --rm app python scripts/smoke_langfuse.py   # Langfuse
docker compose --profile dev run --rm app python -m frontdesk.rag.evaluate --embedder gemini
```

## 3. Database

```bash
docker compose --profile dev run --rm app python -m alembic upgrade head
```

Then create your firm. The site key and staff token are printed once, so save them:

```bash
docker compose --profile dev run --rm app python -m frontdesk.tenants create <tenant_id> "Firm Name" \
  --origin https://<your-app>.vercel.app --contact <sales desk email> --staff "Your Name"
```

Use `python -m frontdesk.seed` instead only for a throwaway demo: its logins are public in this repository.

## 4. API on FastAPI Cloud

From the repository root, on a machine with `uv`:

```bash
uv run fastapi login
uv run fastapi deploy
```

On this Windows setup there is no local Python, so run both in one container (the login is
forgotten when the container exits). Open the link it prints to sign in:

```bash
docker compose --profile dev run --rm app sh -c "fastapi login && fastapi deploy"
```

Set these environment variables in the dashboard (mark keys as secret), then redeploy:

```
DATABASE_URL, ANTHROPIC_API_KEY
ENVIRONMENT=prod
TRUST_PROXY_HEADERS=true
EMBEDDING_PROVIDER=gemini
GEMINI_API_KEY
DASHBOARD_URL=https://<your-app>.vercel.app
LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_HOST   (optional)
COMPOSIO_API_KEY, COMPOSIO_USER_ID                        (optional)
```

`EMBEDDING_PROVIDER=gemini` matters: the in-process model is not installed on the host.

Check `https://<your-api>/readyz` returns `{"status":"ready"}`.

## 5. Knowledge documents

Index with the same provider the server uses, or search will not match:

```bash
docker compose --profile dev run --rm app python -m frontdesk.rag.files data/private/<firm>/docs \
  --tenant <tenant_id> --embedder gemini --apply
```

## 6. Web app on Vercel

Import the GitHub repository, set **Root Directory** to `web`, add
`VITE_API_URL=https://<your-api>`, and deploy. If the final domain differs from the one used
in step 3, update it:

```bash
docker compose --profile dev run --rm app python -m frontdesk.tenants set-origins <tenant_id> https://<domain>
```

## 7. Smoke test

1. Open `https://<domain>/chat/<site key>` and ask for a 2 BHK.
2. Ask to book a visit with a name and phone number. An email should arrive.
3. Approve it at `https://<domain>/staff`; the chat should update by itself.

## Railway (API in Docker)

Railway can run the API instead of FastAPI Cloud, using the `Dockerfile`.

1. New Project -> Deploy from GitHub repo -> pick this repository. Railway finds the `Dockerfile`.
2. Variables tab: add the variables from step 4 above. Railway sets `PORT` itself; the image already listens on it.
3. Settings -> Networking -> Generate Domain. Check `https://<domain>/readyz` returns `{"status":"ready"}`.
4. Keep `EMBEDDING_PROVIDER=gemini` unless the service has about 1 GB of memory or more (the local model is loaded into memory).
5. Run the migrations and the seed once against Supabase from your machine (steps 2 and 3), not from Railway.
6. Deploy the web app on Vercel as in step 6, with `VITE_API_URL` set to the Railway domain.

## Sign in with Google (optional)

Google Cloud Console -> APIs & Services -> Credentials -> Create credentials -> OAuth client ID -> Web application.
Add `http://localhost:3000` and your Vercel domain under **Authorized JavaScript origins** (no redirect URI is needed).
Put the Client ID in `GOOGLE_CLIENT_ID` on the API. Apply migration 0016 first. With the variable empty, the button is hidden.
