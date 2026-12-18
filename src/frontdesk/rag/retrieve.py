"""Hybrid retrieval: Postgres full-text (keyword leg) + pgvector cosine (meaning leg),
fused with reciprocal rank fusion, optionally reranked by a cross-encoder.

Why both legs: keywords catch exact tokens (project names, "EV", "RERA") that embeddings
blur; embeddings catch paraphrase and Hinglish phrasing that keywords miss. RRF needs no
score calibration between the two. Everything is tenant-scoped in SQL.
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Literal, Protocol

from sqlalchemy import text
from sqlalchemy.orm import Session

from frontdesk.rag.embeddings import Embedder

log = logging.getLogger("frontdesk.rag")

Mode = Literal["fts", "dense", "hybrid"]
RRF_K = 60
# Keyword-leg weight per embedding model, chosen on the dev queries (python -m frontdesk.rag.tune).
# Gemini's meaning leg is strong enough that the keyword leg only helps as a tie-breaker; the
# local model has not been tuned, so it keeps equal weights.
GEMINI_KEYWORD_WEIGHT = 0.1

# Words that carry no retrieval signal in English or romanised Hinglish.
_STOP = {
    "a",
    "an",
    "the",
    "is",
    "are",
    "was",
    "were",
    "be",
    "to",
    "of",
    "in",
    "on",
    "at",
    "for",
    "and",
    "or",
    "if",
    "it",
    "its",
    "this",
    "that",
    "these",
    "those",
    "with",
    "from",
    "by",
    "as",
    "do",
    "does",
    "did",
    "can",
    "could",
    "will",
    "would",
    "should",
    "i",
    "me",
    "my",
    "we",
    "our",
    "you",
    "your",
    "what",
    "which",
    "who",
    "how",
    "when",
    "where",
    "why",
    "please",
    "tell",
    "show",
    "give",
    "about",
    "any",
    "there",
    "here",
    "have",
    "has",
    "had",
    "not",
    "no",
    "yes",
    "hai",
    "hain",
    "ho",
    "kya",
    "kaun",
    "kab",
    "kahan",
    "kaise",
    "kyun",
    "mein",
    "main",
    "ka",
    "ki",
    "ke",
    "ko",
    "se",
    "par",
    "pe",
    "aur",
    "ya",
    "bhi",
    "toh",
    "kitna",
    "kitni",
    "kitne",
    "wala",
    "wali",
    "hum",
    "aap",
    "mujhe",
    "mera",
    "meri",
    "hamara",
    "chahiye",
    "batao",
    "bataiye",
    "hota",
    "hoti",
}
_TOKEN = re.compile(r"\w+", re.UNICODE)


def default_weights(embedder) -> dict[str, float]:
    name = getattr(embedder, "name", "") or ""
    return {"fts": GEMINI_KEYWORD_WEIGHT} if name.startswith("gemini") else {}


def query_tokens(q: str) -> list[str]:
    seen, out = set(), []
    for t in _TOKEN.findall(q.lower()):
        if len(t) > 1 and t not in _STOP and t not in seen:
            seen.add(t)
            out.append(t)
    return out[:24]


@dataclass
class Hit:
    chunk_id: int
    doc_slug: str
    doc_title: str
    section_id: str
    heading: str
    text: str
    score: float = 0.0
    ranks: dict[str, int] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.doc_slug}#{self.section_id}"


@dataclass
class Outcome:
    hits: list[Hit]
    top_dense_sim: float | None
    mode: str
    top_rerank: float | None = None
    query_vec: list[float] | None = None  # kept so callers can run a scope check


class Reranker(Protocol):
    def rerank(self, query: str, hits: list[Hit]) -> list[Hit]: ...


_SCOPE = """
FROM app.kb_chunks c
JOIN app.kb_documents d ON d.tenant_id = c.tenant_id AND d.id = c.document_id
WHERE c.tenant_id = :tenant
  AND (CAST(:project AS text) IS NULL OR d.project_name IS NULL
       OR lower(d.project_name) = lower(CAST(:project AS text)))
"""
_COLS = "c.id, d.slug, d.title, c.section_id, c.heading, c.text"


def _fts(db: Session, tenant: str, project: str | None, tokens: list[str], n: int):
    if not tokens:
        return []
    q = " | ".join(tokens)  # \w+ tokens only, so no tsquery syntax can be injected
    return db.execute(
        text(
            f"SELECT {_COLS}, ts_rank_cd(c.tsv, to_tsquery('simple', :q)) AS s {_SCOPE} "
            "AND c.tsv @@ to_tsquery('simple', :q) ORDER BY s DESC, c.id LIMIT :n"
        ),
        {"tenant": tenant, "project": project, "q": q, "n": n},
    ).all()


def _dense(db: Session, tenant: str, project: str | None, qvec: list[float], n: int):
    vec = "[" + ",".join(f"{x:.7g}" for x in qvec) + "]"
    return db.execute(
        text(
            f"SELECT {_COLS}, 1 - (c.embedding OPERATOR(extensions.<=>) CAST(:v AS extensions.vector)) AS s "
            f"{_SCOPE} AND c.embedding IS NOT NULL "
            "ORDER BY c.embedding OPERATOR(extensions.<=>) CAST(:v AS extensions.vector), c.id LIMIT :n"
        ),
        {"tenant": tenant, "project": project, "v": vec, "n": n},
    ).all()


def _hit(r) -> Hit:
    return Hit(r.id, r.slug, r.title, r.section_id, r.heading, r.text)


def search(
    db: Session,
    tenant_id: str,
    query: str,
    *,
    embedder: Embedder | None,
    mode: Mode = "hybrid",
    k: int = 4,
    pool: int = 20,
    project_name: str | None = None,
    reranker: Reranker | None = None,
    weights: dict[str, float] | None = None,
    rrf_k: int = RRF_K,
) -> Outcome:
    """Top-k passages. Without an embedder, hybrid degrades to keyword-only.

    ``weights`` scales each leg's reciprocal-rank contribution ({"fts": 0.5} halves the
    keyword leg); left out, it is the tuned default for the embedder (equal legs for any model
    that has not been tuned). ``rrf_k`` is the fusion constant.
    """
    weights = default_weights(embedder) if weights is None else weights
    legs: dict[str, list] = {}
    top_sim = None
    vec = None
    if mode in ("fts", "hybrid"):
        legs["fts"] = _fts(db, tenant_id, project_name, query_tokens(query), pool)
    if mode in ("dense", "hybrid") and embedder is not None:
        try:
            vec = embedder.embed_query(query)
        except Exception:  # provider down / rate limited: keyword search still answers
            log.warning("query embedding failed; using keyword search only", exc_info=True)
            vec = None
        if vec is not None:
            legs["dense"] = _dense(db, tenant_id, project_name, vec, pool)
            top_sim = float(legs["dense"][0].s) if legs["dense"] else None

    hits: dict[int, Hit] = {}
    for name, rows in legs.items():
        for rank, r in enumerate(rows, 1):
            h = hits.setdefault(r.id, _hit(r))
            h.ranks[name] = rank
            h.score += weights.get(name, 1.0) / (rrf_k + rank)
    ordered = sorted(hits.values(), key=lambda h: (-h.score, h.chunk_id))
    top_rerank = None
    if reranker is not None and ordered:
        ordered = reranker.rerank(query, ordered[:pool])
        top_rerank = ordered[0].score
    return Outcome(
        ordered[:k],
        top_sim,
        mode if legs.get("dense") or mode == "fts" else "fts",
        top_rerank,
        vec,
    )
