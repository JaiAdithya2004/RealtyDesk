from datetime import datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def iso(dt: datetime | None) -> str | None:
    """ISO 8601 text for an API response, or None when there is no time."""
    return dt.isoformat() if dt else None
