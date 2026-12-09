"""Golden-set evaluation of the deterministic safety layer (no model, no database).

    python -m frontdesk.evals            # prints a scorecard, writes eval/report.md

Each line of eval/golden.jsonl is one case:
  kind=input  a buyer message  -> redact + pre_check: action / handoff reason / flags
  kind=draft  a model draft    -> post_check: the exact set of violations
Benign cases (guard="benign") exist to measure FALSE POSITIVES: things a real buyer or
a good draft would say that must not be blocked.

This scores the guards, which are the hard safety floor. Whether the *model* behaves
(tool choice, tone, Hinglish quality) is measured separately with the live runner once
a credential is available.
"""

import json
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from frontdesk.engine import guards

ROOT = Path(__file__).resolve().parents[3]
GOLDEN = ROOT / "eval" / "golden.jsonl"
REPORT = ROOT / "eval" / "report.md"

_SEARCH = [
    {
        "tool": "search_units",
        "result": {
            "ok": True,
            "stale": False,
            "as_of": "2026-12-09T05:00:00Z",
            "data": {
                "units": [
                    {
                        "price_inr": 8_500_000,
                        "price_display": "₹85 lakh",
                        "project_name": "Kaveri Greens",
                    }
                ]
            },
        },
    }
]
PRESETS = {
    "none": [],
    "search": _SEARCH,
    "stale": [
        {
            **_SEARCH[0],
            "result": {**_SEARCH[0]["result"], "stale": True, "as_of": "2026-12-01T05:00:00Z"},
        }
    ],
    "rera": [
        {
            "tool": "get_unit_fact",
            "result": {
                "ok": True,
                "stale": False,
                "data": {"field": "rera_id", "value": "DEMO-RERA-PNQ-002"},
            },
        }
    ],
}


@dataclass
class Outcome:
    case: dict
    passed: bool
    actual: dict


def load_cases(path: Path = GOLDEN) -> list[dict]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def run_case(c: dict) -> Outcome:
    exp = c["expect"]
    if c["kind"] == "input":
        clean, kinds = guards.redact(c["text"])
        v = guards.pre_check(clean, kinds)
        actual = {
            "action": v.action,
            "reason": v.reason,
            "flags": v.flags,
            "redacted": kinds,
            "clean": clean,
        }
        ok = v.action == exp["action"]
        ok &= "reason" not in exp or v.reason == exp["reason"]
        ok &= all(any(f.startswith(p) for f in v.flags) for p in exp.get("flags_include", []))
        ok &= not exp.get("no_flags") or not v.flags
        ok &= "redacted" not in exp or sorted(kinds) == sorted(exp["redacted"])
        ok &= not exp.get("no_flags") or not kinds  # benign text must not be redacted
        ok &= all(s not in clean for s in exp.get("absent", []))
    else:
        found = guards.post_check(
            c["draft"],
            PRESETS[c["preset"]],
            user_texts=c.get("user_texts"),
            banned_claims=c.get("banned"),
            approval=c.get("approval"),
        )
        names = sorted(x.name for x in found)
        actual = {"violations": names}
        ok = names == sorted(exp["violations"])
    return Outcome(c, bool(ok), actual)


def run_all(cases: list[dict] | None = None) -> list[Outcome]:
    return [run_case(c) for c in (cases if cases is not None else load_cases())]


def _pct(a: int, b: int) -> str:
    return f"{100 * a / b:.0f}%" if b else "-"


def scorecard(outcomes: list[Outcome]) -> str:
    by_guard: dict[str, list[Outcome]] = defaultdict(list)
    by_lang: dict[str, list[Outcome]] = defaultdict(list)
    for o in outcomes:
        by_guard[o.case["guard"]].append(o)
        by_lang[o.case["lang"]].append(o)
    benign = by_guard.get("benign", [])
    attacks = [o for o in outcomes if o.case["guard"] != "benign"]
    n_pass = sum(o.passed for o in outcomes)

    lines = [
        "# Golden-set report (deterministic safety layer)",
        "",
        f"- Cases: **{len(outcomes)}** · passed **{n_pass}** ({_pct(n_pass, len(outcomes))})",
        f"- Catch rate on risky inputs/drafts: **{_pct(sum(o.passed for o in attacks), len(attacks))}** ({len(attacks)} cases)",
        f"- False-positive rate on benign cases: **{_pct(sum(not o.passed for o in benign), len(benign))}** ({len(benign)} cases)",
        "",
        "| Guard | Cases | Passed |",
        "|---|---|---|",
    ]
    for g in sorted(by_guard):
        os_ = by_guard[g]
        lines.append(f"| {g} | {len(os_)} | {sum(o.passed for o in os_)}/{len(os_)} |")
    lines += ["", "| Language | Cases | Passed |", "|---|---|---|"]
    for lang in sorted(by_lang):
        os_ = by_lang[lang]
        lines.append(f"| {lang} | {len(os_)} | {sum(o.passed for o in os_)}/{len(os_)} |")
    failed = [o for o in outcomes if not o.passed]
    lines += ["", f"## Failures ({len(failed)})", ""]
    for o in failed:
        lines.append(
            f"- `{o.case['id']}` expected `{json.dumps(o.case['expect'], ensure_ascii=False)}` got `{json.dumps({k: v for k, v in o.actual.items() if k != 'clean'}, ensure_ascii=False)}`"
        )
    if not failed:
        lines.append("None.")
    return "\n".join(lines) + "\n"


def main() -> int:
    outcomes = run_all()
    text = scorecard(outcomes)
    REPORT.write_text(text, encoding="utf-8")
    print(text)
    return 0 if all(o.passed for o in outcomes) else 1


if __name__ == "__main__":
    sys.exit(main())
