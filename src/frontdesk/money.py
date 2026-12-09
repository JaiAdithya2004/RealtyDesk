"""INR display helpers (Indian lakh/crore system)."""

LAKH = 100_000
CRORE = 10_000_000


def _trim(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".")


def format_inr(amount: int) -> str:
    """8_500_000 -> '₹85 lakh'; 23_200_000 -> '₹2.32 crore'; 45_000 -> '₹45,000'."""
    if amount >= CRORE:
        return f"₹{_trim(amount / CRORE)} crore"
    if amount >= LAKH:
        return f"₹{_trim(amount / LAKH)} lakh"
    return f"₹{amount:,}"
