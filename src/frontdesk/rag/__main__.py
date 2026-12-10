"""Index the knowledge base.

python -m frontdesk.rag                      # Supabase (DATABASE_URL), real embeddings
python -m frontdesk.rag --target test        # throwaway test database
python -m frontdesk.rag --embedder hash      # no model download (not meaningful for retrieval quality)
"""

import argparse
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from frontdesk.config import get_settings
from frontdesk.db.models import Tenant
from frontdesk.db.session import make_engine
from frontdesk.rag.corpus import build_corpus
from frontdesk.rag.embeddings import FastEmbedder, HashEmbedder
from frontdesk.rag.ingest import ingest


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", choices=["real", "test"], default="real")
    ap.add_argument("--embedder", choices=["fastembed", "hash"], default="fastembed")
    a = ap.parse_args()
    s = get_settings()
    eng = make_engine(s.sqlalchemy_test_url if a.target == "test" else s.sqlalchemy_url)
    emb = FastEmbedder() if a.embedder == "fastembed" else HashEmbedder()
    with Session(eng) as db, db.begin():
        for t in db.query(Tenant).order_by(Tenant.tenant_id):
            stats = ingest(
                db, emb, t.tenant_id, build_corpus(t.tenant_id, t.name, t.handoff_contact or ""),
                datetime.now(UTC),
            )  # fmt: skip
            print(t.tenant_id, stats)


if __name__ == "__main__":
    main()
