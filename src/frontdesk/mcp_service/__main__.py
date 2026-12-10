"""Run the MCP server.

python -m frontdesk.mcp_service                       # HTTP on :8765 (bearer tokens)
MCP_TOKEN=... python -m frontdesk.mcp_service --stdio # for Claude Desktop / Claude Code
"""

import argparse
import os
import sys
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from frontdesk.config import get_settings
from frontdesk.db.session import make_engine
from frontdesk.mcp_service.server import build_server, lookup_principal
from frontdesk.rag.embeddings import get_embedder


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stdio", action="store_true", help="serve one local client over stdin/stdout")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()

    cfg = get_settings()
    db = make_engine()

    def factory() -> Session:
        return Session(db)

    embedder = None
    if cfg.rag_enabled:
        try:
            embedder = get_embedder(cfg)
            if cfg.embedding_provider == "local":
                embedder.embed_query("warm up")
        except Exception as e:  # keyword-only knowledge search still works
            print(
                f"embedding model unavailable ({type(e).__name__}); keyword search only",
                file=sys.stderr,
            )
            embedder = None
    clock = lambda: datetime.now(UTC)  # noqa: E731

    if a.stdio:
        p = lookup_principal(factory, os.environ.get("MCP_TOKEN", ""))
        if p is None:
            sys.exit("MCP_TOKEN is missing or not a valid staff token.")
        build_server(factory, clock, embedder=embedder, local_principal=p).run("stdio")
        return

    import uvicorn

    server = build_server(
        factory, clock, embedder=embedder, resource_url=f"http://{a.host}:{a.port}/mcp",
    )  # fmt: skip
    uvicorn.run(server.streamable_http_app(host=a.host), host=a.host, port=a.port)


if __name__ == "__main__":
    main()
