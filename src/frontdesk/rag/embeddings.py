"""Embedding seam. `FastEmbedder` runs a multilingual ONNX model locally (no API key,
no data leaves the machine). `HashEmbedder` is a deterministic, download-free stand-in
for tests: bag-of-words hashing, so overlapping words give similar vectors."""

import hashlib
import math
import re
from typing import Protocol

from frontdesk.db.models import EMBEDDING_DIM

DEFAULT_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


class Embedder(Protocol):
    name: str
    dim: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


def _normalise(v) -> list[float]:
    n = math.sqrt(sum(float(x) * float(x) for x in v)) or 1.0
    return [float(x) / n for x in v]


class FastEmbedder:
    def __init__(self, model_name: str = DEFAULT_MODEL, cache_dir: str | None = None) -> None:
        self.name, self.dim = model_name, EMBEDDING_DIM
        self._cache_dir = cache_dir
        self._model = None
        self._qcache: dict[str, list[float]] = {}
        # e5 models are trained with these prefixes; others ignore them.
        self._q, self._d = ("query: ", "passage: ") if "e5" in model_name.lower() else ("", "")

    def _load(self):
        if self._model is None:
            from fastembed import TextEmbedding

            self._model = TextEmbedding(self.name, cache_dir=self._cache_dir)
        return self._model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [_normalise(v) for v in self._load().embed([self._d + t for t in texts])]

    def embed_query(self, text: str) -> list[float]:
        if text not in self._qcache:
            if len(self._qcache) > 2000:
                self._qcache.clear()
            self._qcache[text] = _normalise(next(iter(self._load().embed([self._q + text]))))
        return self._qcache[text]


_WORD = re.compile(r"\w+", re.UNICODE)


class HashEmbedder:
    name = "hash-bow-v1"
    dim = EMBEDDING_DIM

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        for w in _WORD.findall(text.lower()):
            h = int.from_bytes(hashlib.md5(w.encode()).digest()[:4], "big")
            v[h % self.dim] += 1.0 if (h >> 31) & 1 else -1.0
        return _normalise(v)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<![\w])(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?![\w])")


def scrub_for_provider(text: str) -> str:
    """Remove identifiers before text leaves for a third-party API: financial/ID numbers
    (the guards' redaction), plus phone numbers and emails, which are fine to *store* for a
    lead but are never needed for searching a brochure."""
    from frontdesk.engine.guards import redact

    text, _ = redact(text)
    return _PHONE.sub("[phone]", _EMAIL.sub("[email]", text))


class EmbeddingError(RuntimeError):
    """The embedding provider failed. Never carries credentials."""


class GeminiEmbedder:
    """Google AI Studio `gemini-embedding-2` over plain REST (no SDK, no extra dependency).

    * Output is truncated to ``dim`` with Matryoshka dimensionality (the API re-normalises).
    * gemini-embedding-2 has no task_type field: the task goes in the text, as documented.
    * Documents are sent one-per-request inside ``batchEmbedContents`` because several inputs
      in a single ``embedContent`` call would be aggregated into ONE vector.
    * 429/5xx are retried with backoff; anything else raises EmbeddingError.
    * Queries are scrubbed of phone/email/ID numbers before they leave the machine.
    """

    BASE = "https://generativelanguage.googleapis.com/v1beta"

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-embedding-2",
        dim: int = EMBEDDING_DIM,
        *,
        client=None,
        batch_size: int = 50,
        max_retries: int = 5,
        sleep=None,
    ) -> None:
        import time

        import httpx

        if not api_key:
            raise EmbeddingError("GEMINI_API_KEY is not set")
        self._key, self._model, self.dim = api_key, model, dim
        self.name = f"gemini:{model}:{dim}"
        self._client = client or httpx.Client(timeout=30.0)
        self._batch, self._retries = batch_size, max_retries
        self._sleep = sleep or time.sleep
        self._qcache: dict[str, list[float]] = {}

    def _post(self, path: str, body: dict, retries: int | None = None) -> dict:
        retries = self._retries if retries is None else retries
        delay = 1.0
        for attempt in range(retries + 1):
            try:
                r = self._client.post(
                    f"{self.BASE}/models/{self._model}:{path}",
                    json=body,
                    headers={"x-goog-api-key": self._key},
                )
            except Exception as e:  # network error: retry, then fail without leaking details
                if attempt == retries:
                    raise EmbeddingError(f"embedding request failed ({type(e).__name__})") from None
                self._sleep(delay)
                delay = min(delay * 2, 30)
                continue
            if r.status_code == 200:
                return r.json()
            if r.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                wait = r.headers.get("retry-after")
                pause = min(float(wait), 60) if wait and wait.isdigit() else delay
                if r.status_code == 429:  # quota is per minute: a few seconds never clears it
                    pause = max(pause, 20.0)
                self._sleep(pause)
                delay = min(delay * 2, 30)
                continue
            raise EmbeddingError(f"embedding API returned HTTP {r.status_code}")
        raise EmbeddingError("embedding request failed")  # pragma: no cover

    def _check(self, values: list[float]) -> list[float]:
        if len(values) != self.dim:
            raise EmbeddingError(f"expected {self.dim} dimensions, got {len(values)}")
        return _normalise(values)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self._batch):
            chunk = texts[i : i + self._batch]
            body = {
                "requests": [
                    {
                        "model": f"models/{self._model}",
                        "content": {"parts": [{"text": f"title: none | text: {t}"}]},
                        "output_dimensionality": self.dim,
                    }
                    for t in chunk
                ]
            }
            embs = self._post("batchEmbedContents", body).get("embeddings", [])
            if len(embs) != len(chunk):
                raise EmbeddingError(f"asked for {len(chunk)} embeddings, got {len(embs)}")
            out.extend(self._check(e["values"]) for e in embs)
        return out

    def embed_query(self, text: str) -> list[float]:
        clean = scrub_for_provider(text)
        if clean not in self._qcache:
            if len(self._qcache) > 2000:
                self._qcache.clear()
            body = {
                "content": {"parts": [{"text": f"task: search result | query: {clean}"}]},
                "output_dimensionality": self.dim,
            }
            data = self._post("embedContent", body, retries=2)  # keep chat latency bounded
            self._qcache[clean] = self._check(data["embedding"]["values"])
        return self._qcache[clean]


def get_embedder(cfg) -> "Embedder":
    """The configured embedder. EMBEDDING_PROVIDER=gemini|local."""
    if cfg.embedding_provider == "gemini":
        return GeminiEmbedder(cfg.gemini_api_key, cfg.gemini_embedding_model)
    return FastEmbedder(cfg.embedding_model)


def build_embedder(kind: str, cfg) -> "Embedder":
    """kind: gemini | local | hash (CLIs and the evaluation harness)."""
    if kind == "hash":
        return HashEmbedder()
    if kind == "gemini":
        return GeminiEmbedder(cfg.gemini_api_key, cfg.gemini_embedding_model)
    return FastEmbedder(cfg.embedding_model)
