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
