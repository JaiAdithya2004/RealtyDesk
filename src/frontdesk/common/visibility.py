"""Details a company can choose not to show buyers.

Applied in two places: the public directory, and every tool result before the model
sees it. The model cannot repeat what it was never given.

The RERA number is deliberately not on this list: it is meant to be public.
"""

HIDEABLE: dict[str, frozenset[str]] = {
    "price": frozenset(
        {
            "price_inr",
            "price_display",
            "price_from_inr",
            "price_from_display",
            "price_to_inr",
            "price_to_display",
        }
    ),
    "availability": frozenset({"available_units", "total_matches", "considered"}),
    "possession": frozenset({"possession_date"}),
    "unit_details": frozenset({"floor", "facing"}),
}
# Recommendation reasons are sentences that can quote these.
_IN_REASONS = {"price", "possession", "unit_details"}


def hide(result: dict, hidden: list[str] | None) -> dict:
    """A copy of a tool result without the hidden details."""
    names = [h for h in (hidden or []) if h in HIDEABLE]
    if not names:
        return result
    keys = frozenset().union(*(HIDEABLE[n] for n in names))
    if _IN_REASONS & set(names):
        keys |= {"reasons"}

    def clean(value):
        if isinstance(value, list):
            return [clean(v) for v in value]
        if not isinstance(value, dict):
            return value
        if value.get("field") in keys:  # a single fact: {"field": "price_inr", "value": ...}
            return {**value, "value": None, "display": None, "note": "not_shared"}
        return {k: clean(v) for k, v in value.items() if k not in keys}

    return clean(result)
