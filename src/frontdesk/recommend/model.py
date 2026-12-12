"""Learned ranking: logistic regression that estimates how likely a buyer is to want a home.

The formula in ``content.py`` fixes the weights by hand; this learns them from examples.
It sees only what the formula sees (the home, and what the buyer *said* they want) plus
one signal from behaviour: how often buyers who looked at the same homes also looked at
this one. Nothing about who the buyer is is ever an input.

Plain Python on purpose: a handful of weights does not justify adding a numeric library
to the deployment. The trained weights live in ``model.json`` next to this file.
"""

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from frontdesk.recommend.content import Item, Prefs, Recommendation

MODEL_PATH = Path(__file__).with_name("model.json")

FEATURES = (
    "formula_score",  # the hand-weighted fit, so size and move-in date still count
    "budget_fit",
    "bhk_fit",
    "locality_fit",
    "price_position",  # where the price sits against the stated maximum
    "price_position_sq",  # lets the model prefer a sweet spot over "cheaper is better"
    "over_budget",  # how far above the maximum: interest drops sharply there
    "similar_buyers",  # 0 for a new visitor
)
# Buyers tend to pay a little under the maximum they state; positions are measured from here.
_TYPICAL_SHARE_OF_MAX = 0.9


def features(fit: Recommendation, prefs: Prefs, similar: float = 0.0) -> dict[str, float]:
    """``fit`` is the formula's verdict on one home; ``similar`` is 0..1."""
    position = over = 0.0
    if prefs.budget_max_inr:
        share = fit.item.price_inr / prefs.budget_max_inr
        position = max(-1.0, min(1.0, share - _TYPICAL_SHARE_OF_MAX))
        over = max(0.0, min(1.0, share - 1))
    return {
        "formula_score": fit.score,
        "budget_fit": fit.components.get("budget", 0.0),
        "bhk_fit": fit.components.get("bhk", 0.0),
        "locality_fit": fit.components.get("locality", 0.0),
        "price_position": position,
        "price_position_sq": position * position,
        "over_budget": over,
        "similar_buyers": similar,
    }


def normalise(scores: dict[int, float]) -> dict[int, float]:
    top = max(scores.values(), default=0.0)
    return {k: v / top for k, v in scores.items()} if top > 0 else {}


def _sigmoid(z: float) -> float:
    return 1 / (1 + math.exp(-max(-30.0, min(30.0, z))))


@dataclass(frozen=True)
class Ranker:
    weights: dict[str, float]
    bias: float
    trained_on: str = ""

    def probability(self, x: dict[str, float]) -> float:
        return _sigmoid(self.bias + sum(w * x.get(n, 0.0) for n, w in self.weights.items()))

    def order(
        self, fits: Sequence[Recommendation], prefs: Prefs, similar: dict[int, float]
    ) -> list[Recommendation]:
        """The same homes, most likely to be wanted first."""

        def key(r: Recommendation) -> tuple[float, int, int]:
            x = features(r, prefs, similar.get(r.item.unit_id, 0.0))
            item: Item = r.item
            return (-self.probability(x), item.price_inr, item.unit_id)

        return sorted(fits, key=key)

    def save(self, path: Path = MODEL_PATH) -> None:
        path.write_text(
            json.dumps(
                {"trained_on": self.trained_on, "bias": self.bias, "weights": self.weights},
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    @classmethod
    def load(cls, path: Path = MODEL_PATH) -> "Ranker | None":
        """None if there is no usable model, so callers fall back to the formula."""
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            weights = {n: float(raw["weights"][n]) for n in FEATURES}
            return cls(weights, float(raw["bias"]), raw.get("trained_on", ""))
        except (OSError, ValueError, KeyError, TypeError):
            return None


def fit_logistic(
    rows: Sequence[dict[str, float]],
    labels: Sequence[int],
    *,
    epochs: int = 600,
    rate: float = 1.0,
    l2: float = 1e-4,
    trained_on: str = "",
) -> Ranker:
    """Batch gradient descent. Deterministic: same rows give the same weights."""
    if not rows or len(rows) != len(labels):
        raise ValueError("need one label per row")
    xs = [[r.get(n, 0.0) for n in FEATURES] for r in rows]
    n, d = len(xs), len(FEATURES)
    w, b = [0.0] * d, 0.0
    for _ in range(epochs):
        grad, grad_b = [0.0] * d, 0.0
        for x, y in zip(xs, labels, strict=True):
            error = _sigmoid(b + sum(wi * xi for wi, xi in zip(w, x, strict=True))) - y
            grad_b += error
            for j in range(d):
                grad[j] += error * x[j]
        b -= rate * grad_b / n
        w = [wi - rate * (g / n + l2 * wi) for wi, g in zip(w, grad, strict=True)]
    return Ranker(
        {name: round(v, 5) for name, v in zip(FEATURES, w, strict=True)}, round(b, 5), trained_on
    )


@lru_cache
def saved_ranker() -> Ranker | None:
    return Ranker.load()
