"""Item-based collaborative filtering (cosine over buyer co-interaction).

Pure Python on purpose: the catalogue is hundreds of units, not millions. This is an
*experiment* evaluated on simulated buyers (see evaluate.py); it is not wired into the
production tool, which stays content-based and explainable.
"""

import math
from collections import defaultdict


class ItemCF:
    def __init__(self) -> None:
        self.users_of: dict[int, set[int]] = defaultdict(set)
        self.popularity: dict[int, int] = {}
        self._sim: dict[int, dict[int, float]] = {}

    def fit(self, interactions: dict[str, set[int]]) -> "ItemCF":
        self.users_of = defaultdict(set)
        for user, items in interactions.items():
            for i in items:
                self.users_of[i].add(user)
        self.popularity = {i: len(u) for i, u in self.users_of.items()}
        by_user: dict[str, list[int]] = {u: sorted(items) for u, items in interactions.items()}
        co: dict[int, dict[int, int]] = defaultdict(lambda: defaultdict(int))
        for items in by_user.values():
            for a in items:
                for b in items:
                    if a != b:
                        co[a][b] += 1
        self._sim = {
            a: {b: n / math.sqrt(self.popularity[a] * self.popularity[b]) for b, n in row.items()}
            for a, row in co.items()
        }
        return self

    def scores(self, history: set[int]) -> dict[int, float]:
        out: dict[int, float] = defaultdict(float)
        for h in history:
            for other, s in self._sim.get(h, {}).items():
                if other not in history:
                    out[other] += s
        return dict(out)
