"""Retrieval evaluation: keyword-only vs dense-only vs hybrid (vs hybrid + rerank).

    python -m frontdesk.rag.evaluate [--embedder local|gemini|hash] [--rerank]

Runs against the throwaway test database (migrated and seeded here), so it never touches
real data. Writes eval/rag_report.md.

Relevance is judged per chunk key "<doc slug>#<section id>". Metrics at k=4 (what the
tool returns): Recall@k (share of relevant chunks found), MRR (1/rank of the first
relevant chunk), nDCG@k (binary gains), plus abstention: out-of-scope questions should
make the tool answer "not found", and in-scope ones should not.
"""

import argparse
import json
import math
import os
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from alembic.config import Config
from sqlalchemy.orm import Session

from alembic import command
from frontdesk.config import get_settings
from frontdesk.db.models import Tenant
from frontdesk.db.session import make_engine
from frontdesk.rag.corpus import build_corpus
from frontdesk.rag.embeddings import build_embedder
from frontdesk.rag.ingest import ingest
from frontdesk.rag.retrieve import search
from frontdesk.tools.knowledge import search_knowledge_base

ROOT = Path(__file__).resolve().parents[3]
GOLDEN = ROOT / "eval" / "rag_golden.jsonl"
REPORT = ROOT / "eval" / "rag_report.md"
TENANT = "demo_builder"
K = 4


def metrics(ranked: list[str], rel: set[str], k: int = K) -> dict[str, float]:
    top = ranked[:k]
    found = [x for x in top if x in rel]
    dcg = sum(1 / math.log2(i + 2) for i, x in enumerate(top) if x in rel)
    ideal = sum(1 / math.log2(i + 2) for i in range(min(len(rel), k)))
    first = next((i for i, x in enumerate(top) if x in rel), None)
    return {
        "recall": len(set(found)) / len(rel),
        "mrr": 0.0 if first is None else 1 / (first + 1),
        "ndcg": dcg / ideal if ideal else 0.0,
    }


def evaluate(db: Session, embedder, cases: list[dict], reranker=None) -> dict:
    scored = [c for c in cases if c["rel"]]
    configs = {
        "keyword (FTS)": ("fts", None),
        "dense": ("dense", None),
        "hybrid (RRF)": ("hybrid", None),
    }
    if reranker is not None:
        configs["hybrid + rerank"] = ("hybrid", reranker)
    out: dict = {"modes": {}, "by_lang": {}, "misses": defaultdict(list)}
    for name, (mode, rr) in configs.items():
        agg, by_lang = defaultdict(list), defaultdict(lambda: defaultdict(list))
        for c in scored:
            res = search(db, TENANT, c["q"], embedder=embedder, mode=mode, k=K, reranker=rr)
            m = metrics([h.key for h in res.hits], set(c["rel"]))
            for key, v in m.items():
                agg[key].append(v)
                by_lang[c["lang"]][key].append(v)
            if m["recall"] == 0:
                out["misses"][name].append(c["id"])
        out["modes"][name] = {k: sum(v) / len(v) for k, v in agg.items()}
        out["by_lang"][name] = {
            lang: {k: sum(v) / len(v) for k, v in d.items()} | {"n": len(d["mrr"])}
            for lang, d in by_lang.items()
        }

    # abstention uses the deployed tool (threshold included)
    def answerable(q: str) -> bool:
        return search_knowledge_base(
            db, TENANT, query=q, embedder=embedder, reranker=reranker
        ).data.answerable

    neg = [c for c in cases if not c["rel"]]
    out["abstain_ok"] = sum(not answerable(c["q"]) for c in neg), len(neg)
    out["false_abstain"] = sum(not answerable(c["q"]) for c in scored), len(scored)
    return out


def render(res: dict, embedder_name: str, n_chunks: int) -> str:
    L = [
        "# Retrieval evaluation",
        "",
        f"Embedder: `{embedder_name}` · chunks indexed: {n_chunks} · k={K}",
        "",
        "| Method | Recall@4 | MRR | nDCG@4 |",
        "|---|---|---|---|",
    ]
    for name, m in res["modes"].items():
        L.append(f"| {name} | {m['recall']:.2f} | {m['mrr']:.2f} | {m['ndcg']:.2f} |")
    L += [
        "",
        "MRR by language:",
        "",
        "| Method | "
        + " | ".join(sorted({lg for d in res["by_lang"].values() for lg in d}))
        + " |",
    ]
    langs = sorted({lg for d in res["by_lang"].values() for lg in d})
    L.append("|---|" + "---|" * len(langs))
    for name, d in res["by_lang"].items():
        L.append(
            f"| {name} | "
            + " | ".join(f"{d[lg]['mrr']:.2f} (n={d[lg]['n']})" if lg in d else "-" for lg in langs)
            + " |"
        )
    ok, n = res["abstain_ok"]
    fa, m = res["false_abstain"]
    L += [
        "",
        f"- Out-of-scope questions correctly answered 'not found': **{ok}/{n}**",
        f"- In-scope questions wrongly answered 'not found': **{fa}/{m}**",
        "",
        "Queries with no relevant chunk in the top 4: "
        + "; ".join(f"{k}: {', '.join(v) or 'none'}" for k, v in res["misses"].items()),
    ]
    return "\n".join(L) + "\n"


def prepare(embedder) -> tuple[Session, int]:
    url = get_settings().sqlalchemy_test_url
    os.environ["ALEMBIC_URL"] = url
    eng = make_engine(url)
    with eng.begin() as c:
        c.exec_driver_sql("DROP SCHEMA IF EXISTS app CASCADE")
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    from frontdesk.seed import load

    load.run(eng, datetime(2026, 12, 9, 6, 0, tzinfo=UTC))
    db = Session(eng)
    n = 0
    with db.begin():
        for t in db.query(Tenant):
            st = ingest(
                db,
                embedder,
                t.tenant_id,
                build_corpus(t.tenant_id, t.name, t.handoff_contact or ""),
                datetime.now(UTC),
            )
            n += st["chunks"]
    return db, n


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--embedder", choices=["local", "gemini", "hash"], default="local")
    ap.add_argument("--rerank", action="store_true")
    a = ap.parse_args()
    emb = build_embedder(a.embedder, get_settings())
    reranker = None
    if a.rerank:
        from frontdesk.rag.rerank import FastEmbedReranker

        reranker = FastEmbedReranker()
    db, n = prepare(emb)
    cases = [json.loads(x) for x in GOLDEN.read_text(encoding="utf-8").splitlines() if x.strip()]
    text = render(
        evaluate(db, emb, cases, reranker), emb.name + (" + reranker" if reranker else ""), n
    )
    out = REPORT.with_name("rag_report_rerank.md") if reranker else REPORT
    if a.embedder == "gemini":
        out = REPORT.with_name("rag_report_gemini.md")
    out.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
