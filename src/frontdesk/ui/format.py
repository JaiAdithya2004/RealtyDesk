"""Display helpers shared by the UIs (pure functions, unit-tested)."""

from datetime import datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def inr(amount: int | None) -> str:
    if not amount:
        return "-"
    if amount >= 10_000_000:
        return f"₹{amount / 10_000_000:.3f}".rstrip("0").rstrip(".") + " crore"
    if amount >= 100_000:
        return f"₹{amount / 100_000:.2f}".rstrip("0").rstrip(".") + " lakh"
    return f"₹{amount:,}"


def when(iso: str | None) -> str:
    if not iso:
        return "-"
    return datetime.fromisoformat(iso).astimezone(IST).strftime("%d %b, %I:%M %p")


def budget(lead: dict) -> str:
    lo, hi = lead.get("budget_min_inr"), lead.get("budget_max_inr")
    if lo and hi:
        return f"{inr(lo)} to {inr(hi)}"
    return inr(hi or lo)


STATUS_NOTE = {
    "awaiting_approval": "Waiting for our team to confirm your visit. You'll see the update here.",
    "handoff": "A team member has been notified and will follow up with you.",
}
