"""The privacy notice buyers agree to. The wording lives in prompts/privacy_notice.json.

Changing `version` there asks everybody to agree again. Have the text reviewed by a lawyer
before launch (India's DPDP Act 2023 applies to personal data collected here)."""

import json

from frontdesk.prompt_files import read


def load() -> dict:
    return json.loads(read("privacy_notice.json"))


def version() -> str:
    return load()["version"]


def text(lang: str) -> dict:
    n = load()
    return {"version": n["version"], **n.get(lang if lang in ("en", "hinglish") else "en", n["en"])}
