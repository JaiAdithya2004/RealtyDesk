"""INR helpers: formatting for display, and parsing for verification.

The parser reads money the way Indian buyers and agents write it: "85 lakh",
"1.2 cr", "₹2,32,00,000", "85L", "1.5-2 crore", "80 lakh se 1 crore",
"₹85 लाख", Devanagari digits. The verifier uses it to prove every price in a
drafted reply came from a tool result (or from the buyer's own words).
"""

import json
import re
from dataclasses import dataclass
from typing import Any

LAKH = 100_000
CRORE = 10_000_000


def _trim(x: float, places: int) -> str:
    return f"{x:.{places}f}".rstrip("0").rstrip(".")


def format_inr(amount: int) -> str:
    """8_500_000 -> '₹85 lakh'; 23_250_000 -> '₹2.325 crore'; 45_000 -> '₹45,000'.
    Exact for multiples of Rs 10,000, so display strings round-trip through the parser."""
    if amount >= CRORE:
        return f"₹{_trim(amount / CRORE, 3)} crore"
    if amount >= LAKH:
        return f"₹{_trim(amount / LAKH, 2)} lakh"
    return f"₹{amount:,}"


# ------------------------------------------------------------------ parsing
_DEVA = str.maketrans("०१२३४५६७८९", "0123456789")
_CUR = r"(?:₹|rs\.?|inr)"
_NUM = r"\d[\d,]*(?:\.\d+)?"
_UNIT = r"(?:crores?|crs?\.?|karod|करोड़|करोड|lakhs?|lacs?|lakh|lac|लाख)"
_NOT_LETTER = r"(?![A-Za-z])"

_RANGE = re.compile(
    rf"(?:{_CUR}\s*)?(?P<a>{_NUM})\s*(?:-|–|—|to|se|and)\s*(?:{_CUR}\s*)?(?P<b>{_NUM})\s*(?P<u>{_UNIT}){_NOT_LETTER}",
    re.I,
)
_UNITED = re.compile(rf"(?:{_CUR}\s*)?(?P<n>{_NUM})\s*(?P<u>{_UNIT}){_NOT_LETTER}", re.I)
_SHORT_L = re.compile(rf"(?:(?i:{_CUR})\s*)?(?P<n>{_NUM})L{_NOT_LETTER}")  # uppercase L only: "85L"
_CURRENCY = re.compile(rf"{_CUR}\s*(?P<n>{_NUM})", re.I)
_BARE = re.compile(r"(?<![\w.,])\d[\d,]{5,}(?![\w])")


def _multiplier(unit: str) -> int:
    u = unit.lower().rstrip(".")
    if u.startswith(("cr", "karod", "करो")):
        return CRORE
    return LAKH


@dataclass(frozen=True)
class Amount:
    value: int
    tol: float  # half a unit in the last digit written, capped at 1% of value
    text: str


def _amount(num: str, mult: int, text: str) -> Amount:
    clean = num.replace(",", "")
    decimals = len(clean.split(".")[1]) if "." in clean else 0
    value = float(clean) * mult
    step = mult / (10**decimals)
    return Amount(round(value), min(0.5 * step, 0.01 * value) if mult > 1 else 0.0, text)


def _phone_like(digits: str) -> bool:
    if len(digits) == 10 and digits[0] in "6789":
        return True
    return len(digits) == 12 and digits.startswith("91") and digits[2] in "6789"


def parse_amounts(text: str) -> list[Amount]:
    """Every monetary figure in `text`, as integer rupees with a rounding tolerance."""
    text = text.translate(_DEVA)
    used: list[tuple[int, int]] = []
    out: list[Amount] = []

    def free(span: tuple[int, int]) -> bool:
        return all(span[1] <= s or span[0] >= e for s, e in used)

    def take(span: tuple[int, int], *amounts: Amount) -> None:
        used.append(span)
        out.extend(amounts)

    for m in _RANGE.finditer(text):
        if free(m.span()):
            mult = _multiplier(m["u"])
            take(
                m.span(),
                _amount(m["a"], mult, m["a"] + " " + m["u"]),
                _amount(m["b"], mult, m["b"] + " " + m["u"]),
            )
    for rx in (_UNITED, _SHORT_L):
        for m in rx.finditer(text):
            if free(m.span()):
                mult = _multiplier(m["u"]) if "u" in rx.groupindex else LAKH
                take(m.span(), _amount(m["n"], mult, m.group(0).strip()))
    for m in _CURRENCY.finditer(text):
        if free(m.span()):
            take(m.span(), _amount(m["n"], 1, m.group(0).strip()))
    for m in _BARE.finditer(text):
        digits = m.group(0).replace(",", "")
        if free(m.span()) and not _phone_like(digits):
            take(m.span(), _amount(m.group(0), 1, m.group(0)))
    return out


def _walk(obj: Any, found: set[int]) -> None:
    if isinstance(obj, dict):
        if obj.get("field") == "price_inr" and isinstance(obj.get("value"), int | float):
            found.add(int(obj["value"]))
        for k, v in obj.items():
            key = str(k).lower()
            if (
                isinstance(v, int | float)
                and not isinstance(v, bool)
                and ("price" in key or key.endswith("_inr") or "budget" in key or "amount" in key)
            ):
                found.add(int(v))
            elif isinstance(v, str) and ("price" in key or key in ("display", "value")):
                found.update(a.value for a in parse_amounts(v))
            else:
                _walk(v, found)
    elif isinstance(obj, list):
        for item in obj:
            _walk(item, found)


def allowed_amounts(
    tool_results: list[dict], slots: dict | None, user_texts: list[str]
) -> set[int]:
    """Rupee figures a reply may legitimately contain: those in tool results, those
    the buyer stated (slots or their own messages). Everything else is invented."""
    found: set[int] = set()
    _walk(tool_results, found)
    for k, v in (slots or {}).items():
        if k.startswith("budget") and isinstance(v, int | float):
            found.add(int(v))
    for t in user_texts:
        found.update(a.value for a in parse_amounts(t))
    return found


def unsupported_amounts(draft: str, allowed: set[int]) -> list[Amount]:
    return [
        a for a in parse_amounts(draft) if not any(abs(a.value - x) <= a.tol + 0.5 for x in allowed)
    ]


def dumps(obj: Any) -> str:
    return json.dumps(obj, default=str, ensure_ascii=False)
