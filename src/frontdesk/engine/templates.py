"""Fixed, reviewed wording for situations where we do not let the model improvise.

The wording lives in ``frontdesk/prompts/replies.json``; edit it there.
"""

import json
from datetime import datetime

from frontdesk.common.timeutil import IST
from frontdesk.prompt_files import read


def _lang(lang: str | None) -> str:
    return lang if lang in ("en", "hinglish") else "en"  # hi-deva falls back to English for now


def render(key: str, lang: str | None, **kw) -> str:
    return json.loads(read("replies.json"))[key][_lang(lang)].format(**kw)


def when(dt: datetime | None) -> str:
    if dt is None:
        return "the requested time"
    return dt.astimezone(IST).strftime("%a %d %b, %I:%M %p IST").replace(" 0", " ")


def stale_date(iso: str) -> str:
    """'2026-12-04T05:12:00+00:00' -> '4 Dec 2026' (IST)."""
    dt = datetime.fromisoformat(iso)
    return dt.astimezone(IST).strftime("%d %b %Y").lstrip("0")
