"""Fixed, reviewed wording for situations where we do not let the model improvise."""

from datetime import datetime

from frontdesk.timeutil import IST


def _lang(lang: str | None) -> str:
    return lang if lang in ("en", "hinglish") else "en"  # hi-deva falls back to English for now


_T = {
    "handoff": {
        "en": "I'm passing this to a member of our team, who will get back to you shortly.",
        "hinglish": "Main isse hamari team ke member ko de raha hoon, woh jaldi aapse sampark karenge.",
    },
    "pending": {
        "en": "Your visit request for {when} has been sent to our team for confirmation. "
        "I'll let you know as soon as it's approved.",
        "hinglish": "Aapki {when} ki visit request confirmation ke liye hamari team ko bhej di gayi hai. "
        "Approve hote hi main aapko bata dunga.",
    },
    "still_pending": {
        "en": "Your visit request is still waiting for our team's confirmation. "
        "I'll message you here as soon as there's an update.",
        "hinglish": "Aapki visit request abhi hamari team ke confirmation ka wait kar rahi hai. "
        "Update aate hi main yahin bata dunga.",
    },
    "confirmed": {
        "en": "Good news: your site visit on {when} is confirmed. We look forward to seeing you.",
        "hinglish": "Khushkhabri: aapki {when} ki site visit confirm ho gayi hai. Aapka intezaar rahega.",
    },
    "rejected": {
        "en": "Sorry, we couldn't confirm the visit on {when}. Would you like to pick another time?",
        "hinglish": "Maaf kijiye, {when} ki visit confirm nahi ho saki. Kya aap koi aur time chunna chahenge?",
    },
    "payment_refusal": {
        "en": "For your security, I can't take or handle any payments, card, UPI or bank details in this chat, "
        "so please don't share them here. A member of our team will contact you to explain the official booking process.",
        "hinglish": "Aapki suraksha ke liye main is chat mein koi payment, card, UPI ya bank details nahi le sakta, "
        "isliye kripya unhe yahan share na karein. Hamari team ka member aapse sampark karke official booking process samjha dega.",
    },
    "community_refusal": {
        "en": "I can't filter or recommend homes by religion, caste or community. I'm happy to search by budget, "
        "size, location, amenities or possession date instead. What matters most to you?",
        "hinglish": "Main religion, caste ya community ke aadhaar par ghar filter ya recommend nahi kar sakta. "
        "Budget, size, location, amenities ya possession date ke hisaab se zaroor madad kar sakta hoon. "
        "Aapke liye sabse zaroori kya hai?",
    },
    "verify_fallback": {
        "en": "I want to be sure you get accurate details, so I'll confirm this with our team and get back to you shortly.",
        "hinglish": "Main chahta hoon ki aapko sahi jaankari mile, isliye main hamari team se confirm karke jaldi aapko bata dunga.",
    },
    "stale_note": {
        "en": "Note: these details were last updated on {as_of}. I'll confirm the latest price and availability "
        "with our team before you decide.",
        "hinglish": "Dhyan dein: ye details {as_of} ko last update hui thi. Aapke decide karne se pehle main latest "
        "price aur availability team se confirm kar lunga.",
    },
    "expired": {
        "en": "That visit request timed out before it was confirmed. Please pick a time again "
        "and I'll resend it.",
        "hinglish": "Woh visit request confirm hone se pehle expire ho gayi. Kripya time dobara chunein, "
        "main phir se bhej dunga.",
    },
}


def render(key: str, lang: str | None, **kw) -> str:
    return _T[key][_lang(lang)].format(**kw)


def when(dt: datetime | None) -> str:
    if dt is None:
        return "the requested time"
    return dt.astimezone(IST).strftime("%a %d %b, %I:%M %p IST").replace(" 0", " ")


def stale_date(iso: str) -> str:
    """'2026-12-04T05:12:00+00:00' -> '4 Dec 2026' (IST)."""
    dt = datetime.fromisoformat(iso)
    return dt.astimezone(IST).strftime("%d %b %Y").lstrip("0")
