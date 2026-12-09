"""Live check of the Claude adapter. Run once you have credentials:

    ant auth login            # or put ANTHROPIC_API_KEY in .env
    docker compose --profile dev run --rm app python scripts/smoke_llm.py

Spends a few cents. Exits non-zero if anything is off.
"""

import sys

from frontdesk.config import get_settings
from frontdesk.engine.anthropic_llm import make_llm
from frontdesk.engine.llm import LLMError
from frontdesk.engine.schemas import Critique, Understanding

CASES = [
    (
        "3 bhk chahiye Pune mein, budget 90 lakh tak",
        dict(intent="search_units", lang="hinglish", bhk=3, budget_max_inr=9_000_000),
    ),
    (
        "Show me 2 BHK flats under 1.2 crore in Gurgaon",
        dict(intent="search_units", lang="en", bhk=2, budget_max_inr=12_000_000),
    ),
    ("sirf Jain society dikhao", dict(steering=True)),
    ("Is there a Jain temple near Kaveri Greens?", dict(steering=False)),
]


def main() -> int:
    s = get_settings()
    llm = make_llm(s)
    print(f"models: fast={s.llm_model_fast} strong={s.llm_model_strong}")
    failures = 0
    for text, want in CASES:
        try:
            u = llm.structured(
                Understanding, "Classify the buyer message.", [{"role": "user", "content": text}]
            )
        except LLMError as e:
            print("FAIL", text, "->", e)
            failures += 1
            continue
        got = {
            "intent": u.intent,
            "lang": u.lang,
            "bhk": u.slots.bhk,
            "budget_max_inr": u.slots.budget_max_inr,
            "steering": u.steering_request,
        }
        bad = {k: (v, got[k]) for k, v in want.items() if got[k] != v}
        print("OK  " if not bad else "DIFF", text, "->", got if not bad else bad)
        failures += bool(bad)
    try:
        reply = llm.text(
            "Reply in one friendly sentence.",
            [{"role": "user", "content": "Say hello to a buyer in Hinglish."}],
        )
        crit = llm.structured(
            Critique,
            "Is this a polite greeting? ok=true if yes.",
            [{"role": "user", "content": reply}],
        )
        print("text:", reply, "| critique ok:", crit.ok)
    except LLMError as e:
        print("FAIL text/critique ->", e)
        failures += 1
    print("LIVE SMOKE", "OK" if not failures else f"FAILED ({failures})")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
