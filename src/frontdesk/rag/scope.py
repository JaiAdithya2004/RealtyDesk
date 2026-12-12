"""Is this question about the company's homes at all?

A fixed similarity floor only suits one embedding model: Gemini scores unrelated text far
higher than the local model does, so a floor tuned on one lets everything through on the
other. This check is relative instead. The question is compared with a list of plainly
off-topic phrases using the SAME embedder as the documents; if it sits closer to one of
those than to the best document passage, the knowledge base abstains. A model's baseline
offset cancels out because both numbers come from the same model.

Editable: add a phrase in any language to OFF_TOPIC. Phrases about homes must not go here.
"""

import math

from frontdesk.rag.embeddings import Embedder

OFF_TOPIC = [
    # weather, news, sport
    "what is the weather today",
    "aaj mausam kaisa rahega",
    "who won the cricket match",
    "latest news headlines",
    "football score yesterday",
    # food and shopping
    "order a pizza",
    "mujhe khana order karna hai",
    "best restaurants near me",
    "recipe for biryani",
    "buy a phone online",
    # money markets, not homes
    "share market price today",
    "share market ka aaj ka bhav",
    "bitcoin price",
    "which mutual fund should I buy",
    "gold rate today",
    # entertainment, chit-chat, help with other things
    "tell me a joke",
    "recommend a movie to watch",
    "write a poem",
    "write python code for me",
    "help with my homework",
    "translate this sentence",
    # travel, health, politics
    "book a flight ticket",
    "train ticket booking",
    "I have a headache, which medicine",
    "who will win the election",
    "horoscope for today",
]

_cache: dict[str, list[list[float]]] = {}


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def off_topic_similarity(embedder: Embedder, query_vec: list[float]) -> float | None:
    """Highest similarity between the question and any off-topic phrase, or None if the
    phrases cannot be embedded right now (then the other checks decide)."""
    try:
        if embedder.name not in _cache:
            _cache[embedder.name] = embedder.embed_documents(OFF_TOPIC)
        return max(_cosine(query_vec, v) for v in _cache[embedder.name])
    except Exception:  # provider down: do not break search over a safety extra
        return None
