"""Optional cross-encoder reranker (multilingual, int8, runs locally on CPU).

A cross-encoder reads the query and a passage together, so it is more precise than the
first-stage scores but too slow to run over everything: it only reorders the fused
top-N. Off by default; enable it only if the evaluation shows it helps on your data."""

from frontdesk.rag.retrieve import Hit

DEFAULT_RERANKER = "BAAI/bge-reranker-v2-m3-int8"


class FastEmbedReranker:
    def __init__(self, model_name: str = DEFAULT_RERANKER) -> None:
        self.name = model_name
        self._model = None

    def rerank(self, query: str, hits: list[Hit]) -> list[Hit]:
        if not hits:
            return hits
        if self._model is None:
            from fastembed.rerank.cross_encoder import TextCrossEncoder

            self._model = TextCrossEncoder(self.name)
        scores = list(self._model.rerank(query, [f"{h.heading}. {h.text}" for h in hits]))
        for h, s in zip(hits, scores, strict=True):
            h.score = float(s)
        return sorted(hits, key=lambda h: (-h.score, h.chunk_id))
