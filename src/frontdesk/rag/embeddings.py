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
