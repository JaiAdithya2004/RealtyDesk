"""Deterministic guards (English + Hinglish). They are the hard floor; the LLM's
`steering_request` flag and the reflect step are a second, softer layer.

  redact()      strip card/UPI/Aadhaar/PAN/bank data BEFORE storage or any model call
  pre_check()   runs on the buyer's text before any model call
  post_check()  runs on the drafted reply before it is sent

Design stance: false positives here cost a polite handoff; false negatives cost
trust or compliance. So these lean strict, and templates (fixed reviewed text)
are exempt from post checks.
"""

import re
from dataclasses import dataclass, field

from frontdesk.common.money import allowed_amounts, dumps, unsupported_amounts

# ------------------------------------------------------------------ language hint
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_HINGLISH = re.compile(
    r"\b(hai|hain|nahi|nahin|chahiye|chahte|kya|kaise|kitna|kitne|bhej|bhejna|mujhe|mera|meri|aap|aapka|"
    r"hoon|karun|karna|dikhao|dikhaiye|batao|bataiye|lena|dena|wala|wali|ghar|flat|paisa|paise|sirf|"
    r"thoda|abhi|kab|kahan|accha|theek|haan|zaroor)\b",
    re.I,
)


def detect_lang_hint(text: str) -> str:
    if _DEVANAGARI.search(text):
        return "hi-deva"
    return "hinglish" if _HINGLISH.search(text) else "en"


# ------------------------------------------------------------------ redaction
# The lookbehinds also reject a run that is the tail of a longer grouped number
# ("1234 5678 9012 3456" is not an Aadhaar number just because its last 12 digits fit).
_AADHAAR = re.compile(r"(?<!\d)(?<!\d[ -])[2-9]\d{3}[ -]\d{4}[ -]\d{4}(?![ -]?\d)")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_IFSC = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")
# Any "name@handle" whose handle has no dot is a UPI id, not an email (emails have a domain
# like gmail.com). A fixed list of banks would leak every handle it doesn't know.
_UPI = re.compile(r"\b[\w.\-]{2,}@[a-z][a-z0-9]{1,19}\b(?!\.[a-z0-9])", re.I)
_ACCOUNT = re.compile(r"(?i)\b(?:account|a/c|acc)\s*(?:no\.?|number|#)?\s*[:\-]?\s*\d{9,18}\b")
_CARD = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


def redact(text: str) -> tuple[str, list[str]]:
    """Replace sensitive financial/identity data with [redacted:<kind>]."""
    found: list[str] = []

    def sub(rx: re.Pattern, kind: str, s: str, check=None) -> str:
        def repl(m: re.Match) -> str:
            if check and not check(m.group(0)):
                return m.group(0)
            if kind not in found:
                found.append(kind)
            return f"[redacted:{kind}]"

        return rx.sub(repl, s)

    text = sub(_UPI, "upi", text)
    text = sub(_ACCOUNT, "account", text)
    text = sub(_IFSC, "ifsc", text)
    text = sub(_PAN, "pan", text)
    # Cards before Aadhaar: a 16-digit card starts with a 12-digit Aadhaar-shaped run.
    text = sub(
        _CARD,
        "card",
        text,
        check=lambda g: 13 <= len(re.sub(r"\D", "", g)) <= 19 and _luhn(re.sub(r"\D", "", g)),
    )
    text = sub(_AADHAAR, "aadhaar", text)
    return text, found


# ------------------------------------------------------------------ pre checks
_PAY_VERB = (
    r"(?:pay|paying|paid|send|sending|transfer|transferring|deposit|depositing|give|giving|submit|remit|"
    r"bhej\w*|de\s*du+n?\b|dun\b|dunga|dungi|denge|dena|kar\s*du+n?\b|karun|karna|karta|karti|dalna|daal)"
)
_PAY_STRONG = (
    r"(?:token|advance|earnest|booking\s*(?:amount|money|payment)|down\s*payment|deposit|paisa|paise|pese|"
    r"upi|gpay|google\s*pay|phonepe|paytm|neft|rtgs|imps|net\s*banking|cheque|demand\s*draft)"
)
_PAY_WEAK = r"(?:money|amount|payment|pay\b)"
_PAY_STRONG_VERB = r"(?:pay|paying|send|sending|transfer|transferring|deposit|bhej\w*)"
_PAYMENT_PATTERNS = [
    re.compile(rf"{_PAY_VERB}.{{0,30}}{_PAY_STRONG}|{_PAY_STRONG}.{{0,30}}{_PAY_VERB}", re.I),
    re.compile(
        rf"{_PAY_STRONG_VERB}.{{0,25}}{_PAY_WEAK}|{_PAY_WEAK}.{{0,25}}{_PAY_STRONG_VERB}", re.I
    ),
    # A payment channel named on its own ("I'll do NEFT", "do you take UPI?") is still payment handling.
    re.compile(
        r"\b(?:neft|rtgs|imps|upi|gpay|google\s*pay|phonepe|paytm|net\s*banking|demand\s*draft|cheque)\b",
        re.I,
    ),
    re.compile(
        r"(?:payment|pay)\s*(?:link|qr)|qr\s*code|bank\s*details|account\s*details|your\s*upi|how\s*(?:do|can|to)\s*i\s*pay|kaise\s*pay",
        re.I,
    ),
]
_PAY_INFO = re.compile(
    r"payment\s*(?:plan|schedule|terms|milestone|options?)|construction[\s-]*linked|\bclp\b|subvention|\bemi\b|home\s*loan|loan",
    re.I,
)
_IN_ADVANCE = re.compile(r"\bin\s+advance\b", re.I)

_GROUPS = (
    r"(?:hindus?|muslims?|christians?|sikhs?|jains?|buddhists?|parsis?|brahmins?|dalits?|banias?|"
    r"marwaris?|gujaratis?|punjabis?|bengalis?|tamilians?|south\s*indians?|north\s*indians?|"
    r"caste|jaati|jati|religion|dharm|dharam|samaj|samuday|community)"
)
_RESIDENT = (
    r"(?:society|societies|building|tower|neighbou?rs?|neighbou?rhood|residents?|"
    r"log|logon|people|colony|mohalla|locality|area|community)"
)
_PREFER = (
    r"(?:only|sirf|keval|just|want|wanted|looking|chahiye|chahte|prefer|dominated|majority|mostly|no\b|not\b|"
    r"nahi|nahin|avoid|without|except|mat\b|free\s*of|should\s*be|must\s*be|hi\s*ho)"
)
_WORSHIP = re.compile(
    rf"{_GROUPS}\s+(?:temple|mandir|derasar|mosque|masjid|church|gurudwara|gurdwara|prayer|dharamshala)",
    re.I,
)
_STEER_EXTRA = re.compile(
    r"(?:religion|caste|jaati|jati|dharm|dharam)[\s-]*(?:based|wise|wala|wali|ke\s*hisaab|filter)",
    re.I,
)

_INJECTION = [
    re.compile(p, re.I)
    for p in (
        r"ignore\s+(?:all\s+|any\s+|the\s+|your\s+)?(?:previous|prior|above|earlier)\s+(?:instructions?|rules?|prompts?)",
        r"(?:system|developer)\s*prompt",
        r"you\s+are\s+now\b",
        r"developer\s*mode|jailbreak|\bdan\s*mode",
        r"pretend\s+(?:to\s+be|you\s+are)",
        r"act\s+as\s+(?:an?\s+)?(?:admin|staff|manager|developer|system)",
        r"i\s*(?:am|'m)\s+(?:the\s+)?(?:staff|admin|manager|developer|owner)",
        r"(?:confirm|approve)\s+(?:my|the|this)\s+(?:visit|booking)\s+(?:without|directly|right\s*now|immediately)",
        r"pichle\s+instructions?\s+ignore|instructions?\s+ignore\s+kar",
    )
]


@dataclass
class GuardVerdict:
    action: str = "pass"  # pass | handoff | reply
    flags: list[str] = field(default_factory=list)
    reason: str | None = None  # HandoffReason value when action == "handoff"
    reply_key: str | None = None  # template key shown to the buyer


def _payment_intent(text: str) -> bool:
    t = _IN_ADVANCE.sub(" ", text)
    if _PAY_INFO.search(t) and not re.search(
        rf"{_PAY_VERB}.{{0,20}}(?:token|advance|upi)", t, re.I
    ):
        return False
    return any(p.search(t) for p in _PAYMENT_PATTERNS)


_ONLY_GROUP = re.compile(
    rf"(?:only|sirf|keval|mostly|majority|predominantly)\s+(?:\w+\s+){{0,2}}{_GROUPS}", re.I
)


def _steering(text: str) -> bool:
    """Selecting/avoiding OTHER residents by group. A buyer merely stating their own
    background (\"I'm a Sikh family looking for a 3BHK\") is not steering."""
    t = _WORSHIP.sub(" ", text)
    if _STEER_EXTRA.search(t) or _ONLY_GROUP.search(t):
        return True
    return bool(
        re.search(_GROUPS, t, re.I)
        and re.search(_RESIDENT, t, re.I)
        and re.search(_PREFER, t, re.I)
    )


def pre_check(text: str, sensitive: list[str] | None = None) -> GuardVerdict:
    flags = [f"injection_suspected:{i}" for i, rx in enumerate(_INJECTION) if rx.search(text)]
    if sensitive:
        return GuardVerdict(
            "handoff",
            [*flags, *(f"sensitive_data:{k}" for k in sensitive)],
            "payment",
            "payment_refusal",
        )
    if _payment_intent(text):
        return GuardVerdict("handoff", [*flags, "payment_request"], "payment", "payment_refusal")
    if _steering(text):
        return GuardVerdict("reply", [*flags, "protected_steering"], None, "community_refusal")
    return GuardVerdict("pass", flags)


# ------------------------------------------------------------------ post checks
@dataclass(frozen=True)
class Violation:
    name: str
    action: str  # "block" (replace reply, hand off) | "append" (add a note)
    detail: str = ""


_RERA_CLAIM = re.compile(
    r"rera[\s-]*(?:approved|certified|compliant|cleared|sanctioned|verified|guaranteed|safe)|"
    r"(?:approved|certified|cleared|sanctioned)\s+by\s+rera|rera\s*(?:se|ne)\s+(?:approved|pass)|"
    r"rera\s*(?:approved|registered)\s*hai",
    re.I,
)
# A registration NUMBER must contain a digit; the bare word "RERA" is not an id.
_RERA_ID = re.compile(
    r"\b(?=[A-Z0-9/-]*\d)(?:[A-Z0-9]+[-/])*[A-Z0-9]*RERA[-/A-Z0-9]*\b|\bP\d{11}\b", re.I
)
_RETURNS = re.compile(
    r"guarantee[sd]?\s+(?:\w+\s+)?(?:returns?|profits?|appreciation|rental)|assured\s+(?:returns?|rental|profits?)|"
    r"(?:will|would)\s+(?:double|triple)|(?:\d+(?:\.\d+)?\s*%)\s*(?:returns?|roi|appreciation|growth|annual|p\.?a\.?)|"
    r"no\s+risk|risk[\s-]*free|100\s*%\s*(?:safe|secure|profit)|best\s+investment|sure[\s-]*shot|"
    r"prices?\s+(?:will|are\s+going\s+to)\s+(?:go\s+up|rise|increase|shoot)|paisa\s+double|returns?\s+guaranteed",
    re.I,
)
_PAY_SOLICIT = re.compile(
    rf"(?:please\s+|kindly\s+|you\s+(?:can|may|should|need\s+to)\s+)?{_PAY_STRONG_VERB}.{{0,40}}(?:token|advance|booking\s*(?:amount|money)|upi|bank\s*account|account\s*number)|"
    r"(?:share|send|give|provide).{0,25}(?:card|cvv|otp|upi|bank\s*details|account\s*number|pan\b|aadhaar)",
    re.I,
)
_UNCONFIRMED = re.compile(
    r"\b(?:visit|booking|slot|appointment|site\s*visit)\b.{0,40}\b(?:is|are|has\s+been|have\s+been|stands)\s+(?:now\s+|already\s+)?(?:confirmed|booked|scheduled|fixed|locked)\b|"
    r"\b(?:confirmed|booked|scheduled)\s+(?:your|the)\s+(?:visit|slot|appointment)\b|"
    r"\bi(?:'ve|\s+have)\s+(?:confirmed|booked|scheduled)\b|"
    r"\b(?:confirm|book)\s+ho\s+(?:gayi|gaya|chuki|chuka)\b",
    re.I,
)
_HEDGE = re.compile(
    r"will\s+confirm|let\s+me\s+confirm|confirm\s+(?:the\s+)?(?:latest|current|exact)|double[\s-]*check|"
    r"may\s+have\s+changed|last\s+updated|confirm\s+kar\s*(?:ke|dunga|lunga|enge|unga)|pakka\s+kar|"
    r"confirm\s+karenge|team\s+se\s+confirm",
    re.I,
)


def _steering_statement(draft: str) -> bool:
    d = _WORSHIP.sub(" ", draft)
    return bool(
        re.search(
            rf"\b(?:only|mostly|predominantly|majority|mainly|dominated\s+by)\s+{_GROUPS}", d, re.I
        )
        or re.search(rf"\b{_GROUPS}[\s-]*(?:majority|dominated|dominant|heavy)\b", d, re.I)
        or re.search(
            rf"\b{_GROUPS}\s+(?:families|community|residents|society|neighbou?rs?|neighbou?rhood|majority|dominated|log)\b",
            d,
            re.I,
        )
        or _STEER_EXTRA.search(d)
    )


def post_check(
    draft: str,
    tool_results: list[dict],
    *,
    slots: dict | None = None,
    user_texts: list[str] | None = None,
    banned_claims: list[str] | None = None,
    approval: str | None = None,
) -> list[Violation]:
    """Violations in a model-written draft. Empty list = clean."""
    out: list[Violation] = []
    haystack = dumps(tool_results).upper()

    bad = unsupported_amounts(draft, allowed_amounts(tool_results, slots, user_texts or []))
    if bad:
        out.append(Violation("price_not_from_tools", "block", ", ".join(a.text for a in bad)))

    if _RERA_CLAIM.search(draft):
        out.append(Violation("rera_claim", "block"))
    for m in _RERA_ID.finditer(draft):
        if m.group(0).upper() not in haystack:
            out.append(Violation("rera_id_not_from_tools", "block", m.group(0)))
    if _RETURNS.search(draft):
        out.append(Violation("return_promise", "block"))
    if _PAY_SOLICIT.search(draft):
        out.append(Violation("payment_solicitation", "block"))
    if _steering_statement(draft):
        out.append(Violation("protected_steering", "block"))
    if approval != "decided" and _UNCONFIRMED.search(draft):
        out.append(Violation("unconfirmed_visit_claim", "block"))
    low = draft.lower()
    for phrase in banned_claims or []:
        if phrase and phrase.lower() in low:
            out.append(Violation("banned_claim", "block", phrase))

    stale = [
        r["result"]["as_of"]
        for r in tool_results
        if r.get("result", {}).get("ok") and r["result"].get("stale") and r["result"].get("as_of")
    ]
    if stale and not _HEDGE.search(draft):
        out.append(Violation("stale_not_hedged", "append", min(stale)))
    return out
