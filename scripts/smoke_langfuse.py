"""Send one real trace to Langfuse and confirm the keys work.

    docker compose --profile dev run --rm app python scripts/smoke_langfuse.py

Needs LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY (and LANGFUSE_HOST) in .env.
Sends no personal data: the payload is a fixed test string.
"""

import sys

from frontdesk.config import get_settings
from frontdesk.observability import LangfuseTracer, make_tracer

s = get_settings()
if not (s.langfuse_public_key and s.langfuse_secret_key):
    sys.exit("Set LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY in .env first.")

tracer = make_tracer(s)
if not isinstance(tracer, LangfuseTracer):
    sys.exit("Langfuse client could not be created (see warning above).")
if not tracer._lf.auth_check():
    sys.exit("Langfuse rejected the keys or host. Check LANGFUSE_HOST (EU/US/self-hosted).")

with tracer.trace(
    "smoke.test", session_id="smoke-session", tenant_id="smoke", input={"m": "ping"}
) as h:
    with tracer.span("smoke.child", kind="generation") as g:
        g.update(output="pong")
    h.update(output={"status": "ok"})
    tracer.score("smoke", 1.0, "keys work")
tracer.flush()
print(f"OK: trace sent to {s.langfuse_host} (session 'smoke-session'). Look for 'smoke.test'.")
