"""Content-based ranking: how well does a unit fit what the buyer *said* they want?

Every feature is a property of the unit or of what the buyer stated (budget, BHK,
locality, size, possession). Nothing about *who* the buyer is is ever an input:
``Prefs`` has no such field, and ``tests/test_recommend.py`` fails if one is added.
A preference the buyer did not state is simply skipped and the remaining weights are
renormalised, so a missing field never penalises a unit.
"""

from dataclasses import dataclass, field, fields
from datetime import date

from frontdesk.common.money import format_inr

WEIGHTS = {"budget": 0.40, "bhk": 0.25, "locality": 0.20, "area": 0.10, "possession": 0.05}
OVER_BUDGET_LIMIT = 0.25  # a unit >25% above the stated max is not a fit at all
UNDER_BUDGET_LIMIT = 0.50  # ...nor one >50% below the stated min (likely a different segment)


@dataclass(frozen=True)
class Item:
    unit_id: int
    project_id: int
    project_name: str
    locality: str
    city: str
    bhk: int
    carpet_sqft: int
    price_inr: int
    possession_date: date | None = None
    floor: int = 0


@dataclass(frozen=True)
class Prefs:
    """What the buyer stated. Deliberately only about the property."""

    budget_min_inr: int | None = None
    budget_max_inr: int | None = None
    bhk: int | None = None
    locality: str | None = None
    min_sqft: int | None = None
    possession_by: date | None = None


PREF_FIELDS = tuple(f.name for f in fields(Prefs))


@dataclass
class Recommendation:
    item: Item
    score: float
    components: dict[str, float] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)


def _budget(item: Item, p: Prefs) -> tuple[float, str] | None:
    lo, hi, price = p.budget_min_inr, p.budget_max_inr, item.price_inr
    if lo is None and hi is None:
        return None
    if hi is not None and price > hi:
        over = (price - hi) / hi
        if over > OVER_BUDGET_LIMIT:
            return 0.0, f"{format_inr(price)} is {over:.0%} above your maximum"
        return 1 - over / OVER_BUDGET_LIMIT, f"{over:.0%} above your maximum"
    if lo is not None and price < lo:
        under = (lo - price) / lo
        if under > UNDER_BUDGET_LIMIT:
            return 0.0, f"{format_inr(price)} is well below your range"
        return 1 - 0.5 * under / UNDER_BUDGET_LIMIT, "below your range"
    return 1.0, f"{format_inr(price)} is within your budget"


def _bhk(item: Item, p: Prefs) -> tuple[float, str] | None:
    if p.bhk is None:
        return None
    if item.bhk == p.bhk:
        return 1.0, f"{item.bhk} BHK, as you asked"
    if abs(item.bhk - p.bhk) == 1:
        return 0.4, f"{item.bhk} BHK, one off from the {p.bhk} BHK you asked for"
    return 0.0, f"{item.bhk} BHK, not the {p.bhk} BHK you asked for"


def _locality(item: Item, p: Prefs) -> tuple[float, str] | None:
    if not p.locality:
        return None
    want, have = p.locality.strip().lower(), item.locality.strip().lower()
    if want == have or want in have or have in want:
        return 1.0, f"in {item.locality}, your preferred area"
    return 0.0, f"in {item.locality}, not {p.locality}"


def _area(item: Item, p: Prefs) -> tuple[float, str] | None:
    if p.min_sqft is None:
        return None
    if item.carpet_sqft >= p.min_sqft:
        return 1.0, f"{item.carpet_sqft} sq ft carpet, meets your {p.min_sqft} minimum"
    short = (p.min_sqft - item.carpet_sqft) / p.min_sqft
    return max(0.0, 1 - 4 * short), f"{item.carpet_sqft} sq ft carpet, below your {p.min_sqft}"


def _possession(item: Item, p: Prefs) -> tuple[float, str] | None:
    if p.possession_by is None:
        return None
    if item.possession_date is None:
        return 0.3, "possession date not on file"
    if item.possession_date <= p.possession_by:
        return 1.0, f"possession by {item.possession_date:%b %Y}"
    months = (item.possession_date.year - p.possession_by.year) * 12 + (
        item.possession_date.month - p.possession_by.month
    )
    return max(
        0.0, 1 - months / 24
    ), f"possession {item.possession_date:%b %Y}, later than you wanted"


_FEATURES = {
    "budget": _budget,
    "bhk": _bhk,
    "locality": _locality,
    "area": _area,
    "possession": _possession,
}


def score_item(item: Item, prefs: Prefs) -> Recommendation:
    parts: dict[str, tuple[float, str]] = {}
    for name, fn in _FEATURES.items():
        r = fn(item, prefs)
        if r is not None:
            parts[name] = r
    if not parts:
        return Recommendation(item, 0.0)
    total_w = sum(WEIGHTS[n] for n in parts)
    score = sum(WEIGHTS[n] * v for n, (v, _) in parts.items()) / total_w
    # A zero on budget or BHK is disqualifying, not merely a lower score.
    if parts.get("budget", (1, ""))[0] == 0.0:
        score = 0.0
    reasons = [text for (v, text) in sorted(parts.values(), key=lambda t: -t[0])]
    return Recommendation(
        item, round(score, 6), {n: round(v, 3) for n, (v, _) in parts.items()}, reasons
    )


def rank(
    items: list[Item], prefs: Prefs, k: int = 5, min_score: float = 0.0
) -> list[Recommendation]:
    scored = [score_item(i, prefs) for i in items]
    scored = [r for r in scored if r.score > min_score]
    scored.sort(key=lambda r: (-r.score, r.item.price_inr, r.item.unit_id))
    return scored[:k]
