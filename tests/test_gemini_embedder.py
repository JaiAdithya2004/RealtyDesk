import json

import httpx
import pytest

from frontdesk.db.models import EMBEDDING_DIM
from frontdesk.rag.embeddings import EmbeddingError, GeminiEmbedder, HashEmbedder, get_embedder
from frontdesk.rag.ingest import ingest
from frontdesk.rag.retrieve import search
from tests.conftest import NOW

KEY = "AIza-test-secret-key"
D = EMBEDDING_DIM


def vec(dim=D, v=0.1):
    return {"values": [v] * dim}


class Fake:
    """httpx.MockTransport that records requests and plays back scripted responses."""

    def __init__(self, *responses):
        self.calls: list[httpx.Request] = []
        self._responses = list(responses)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        r = self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]
        return r(request) if callable(r) else r

    def embedder(self, **kw):
        client = httpx.Client(transport=httpx.MockTransport(self))
        self.sleeps: list[float] = []
        return GeminiEmbedder(KEY, client=client, sleep=self.sleeps.append, **kw)

    def body(self, i=0):
        return json.loads(self.calls[i].content)


def batch_ok(request):
    n = len(json.loads(request.content)["requests"])
    return httpx.Response(200, json={"embeddings": [vec() for _ in range(n)]})


def test_documents_use_batch_endpoint_task_format_dimension_and_header():
    f = Fake(batch_ok)
    out = f.embedder().embed_documents(["alpha", "beta"])
    assert len(out) == 2 and len(out[0]) == D
    assert abs(sum(x * x for x in out[0]) - 1) < 1e-6  # normalised
    req, body = f.calls[0], f.body()
    assert req.url.path.endswith("gemini-embedding-2:batchEmbedContents")
    assert req.headers["x-goog-api-key"] == KEY and KEY not in str(req.url)
    first = body["requests"][0]
    assert first["model"] == "models/gemini-embedding-2"
    assert first["content"]["parts"][0]["text"] == "title: none | text: alpha"
    assert first["output_dimensionality"] == D
    assert "taskType" not in first and "task_type" not in first  # not supported on embedding-2


def test_large_inputs_are_split_into_batches_in_order():
    f = Fake(batch_ok)
    out = f.embedder(batch_size=50).embed_documents([f"t{i}" for i in range(120)])
    assert len(out) == 120 and len(f.calls) == 3
    assert [len(f.body(i)["requests"]) for i in range(3)] == [50, 50, 20]


def test_query_format_cache_and_pii_scrub():
    f = Fake(httpx.Response(200, json={"embedding": vec()}))
    e = f.embedder()
    e.embed_query("2bhk in Baner, call me on 9876543210 or a@b.com")
    e.embed_query("2bhk in Baner, call me on 9876543210 or a@b.com")
    assert len(f.calls) == 1  # cached
    text = f.body()["content"]["parts"][0]["text"]
    assert text.startswith("task: search result | query: ")
    assert "9876543210" not in text and "a@b.com" not in text


def test_retries_rate_limits_then_succeeds():
    f = Fake(httpx.Response(429), httpx.Response(503), batch_ok)
    out = f.embedder().embed_documents(["x"])
    assert len(out) == 1 and len(f.calls) == 3 and f.sleeps == [20.0, 2.0]


def test_gives_up_with_a_clean_error_that_never_contains_the_key():
    f = Fake(httpx.Response(429, text=f"quota exceeded for key {KEY}"))
    with pytest.raises(EmbeddingError) as ei:
        f.embedder(max_retries=2).embed_documents(["x"])
    assert KEY not in str(ei.value) and "429" in str(ei.value) and len(f.calls) == 3


def test_client_errors_are_not_retried():
    f = Fake(httpx.Response(400, text="bad request"))
    with pytest.raises(EmbeddingError, match="400"):
        f.embedder().embed_documents(["x"])
    assert len(f.calls) == 1


def test_wrong_dimension_or_count_is_rejected():
    f = Fake(httpx.Response(200, json={"embeddings": [vec(3072)]}))
    with pytest.raises(EmbeddingError, match="expected"):
        f.embedder().embed_documents(["x"])
    f = Fake(httpx.Response(200, json={"embeddings": []}))
    with pytest.raises(EmbeddingError, match="asked for"):
        f.embedder().embed_documents(["x"])


def test_missing_key_and_factory():
    with pytest.raises(EmbeddingError, match="GEMINI_API_KEY"):
        GeminiEmbedder("")

    class Cfg:
        embedding_provider = "gemini"
        gemini_api_key = KEY
        gemini_embedding_model = "gemini-embedding-2"
        embedding_model = "x"

    assert get_embedder(Cfg()).name == f"gemini:gemini-embedding-2:{D}"


@pytest.mark.db
def test_search_falls_back_to_keyword_when_the_provider_fails(db):
    from frontdesk.db.models import Tenant
    from frontdesk.rag.corpus import build_corpus

    t = db.get(Tenant, "aarav_realty")
    ingest(db, HashEmbedder(), t.tenant_id, build_corpus(t.tenant_id, t.name, ""), NOW)

    class Down:
        name, dim = "down", D

        def embed_query(self, q):
            raise EmbeddingError("provider down")

    out = search(db, t.tenant_id, "visit timings", embedder=Down())
    assert out.hits and out.mode == "fts"
