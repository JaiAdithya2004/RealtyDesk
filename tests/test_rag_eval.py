import json

import pytest

from frontdesk.rag.embeddings import HashEmbedder
from frontdesk.rag.evaluate import GOLDEN, evaluate, metrics, render
from tests.test_rag import T, index

CASES = [json.loads(x) for x in GOLDEN.read_text(encoding="utf-8").splitlines() if x.strip()]


# ------------------------------------------------------------------- metrics (pure)
def test_metrics_perfect_and_empty():
    assert metrics(["a", "b"], {"a"}) == {"recall": 1.0, "mrr": 1.0, "ndcg": 1.0}
    assert metrics(["x", "y"], {"a"}) == {"recall": 0.0, "mrr": 0.0, "ndcg": 0.0}


def test_metrics_rank_matters():
    first = metrics(["a", "x", "y", "z"], {"a"})
    third = metrics(["x", "y", "a", "z"], {"a"})
    assert first["mrr"] == 1.0 and third["mrr"] == pytest.approx(1 / 3)
    assert first["ndcg"] > third["ndcg"] and first["recall"] == third["recall"] == 1.0


def test_metrics_partial_recall_and_cutoff():
    m = metrics(["a", "x", "y", "z", "b"], {"a", "b"})  # b is outside the top 4
    assert m["recall"] == 0.5
    assert metrics(["a", "b"], {"a", "b"})["ndcg"] == pytest.approx(1.0)


# --------------------------------------------------------------- golden set shape
def test_golden_queries_are_well_formed():
    ids = [c["id"] for c in CASES]
    assert len(ids) == len(set(ids)) and len(CASES) >= 40
    langs = {c["lang"] for c in CASES}
    assert langs == {"en", "hinglish", "hi-deva"}
    assert sum(c["lang"] != "en" for c in CASES) / len(CASES) >= 0.4
    assert sum(not c["rel"] for c in CASES) >= 4, "keep out-of-scope queries to test abstention"


@pytest.mark.db
def test_every_relevant_key_exists_in_the_corpus(db):
    from sqlalchemy import select

    from frontdesk.db.models import KbChunk, KbDocument

    index(db)
    have = {
        f"{slug}#{sec}"
        for slug, sec in db.execute(
            select(KbDocument.slug, KbChunk.section_id)
            .join(
                KbChunk,
                (KbChunk.tenant_id == KbDocument.tenant_id)
                & (KbChunk.document_id == KbDocument.id),
            )
            .where(KbDocument.tenant_id == T)
        )
    }
    missing = {k for c in CASES for k in c["rel"]} - have
    assert not missing, f"golden set points at chunks that do not exist: {missing}"


# --------------------------------------------------- plumbing floor (hash embedder)
@pytest.mark.db
def test_pipeline_clears_a_basic_quality_floor_and_hybrid_is_not_worse_than_a_leg(db):
    """A regression tripwire for the retrieval plumbing, not a quality claim: the hashing
    embedder has no semantic knowledge. Real numbers come from `python -m frontdesk.rag.evaluate`."""
    index(db)
    res = evaluate(db, HashEmbedder(), CASES)
    hybrid, fts = res["modes"]["hybrid (RRF)"], res["modes"]["keyword (FTS)"]
    assert hybrid["mrr"] >= 0.6 and hybrid["recall"] >= 0.6
    assert hybrid["mrr"] >= fts["mrr"] - 0.1
    text = render(res, "hash", 104)
    assert "Recall@4" in text and "hybrid (RRF)" in text
