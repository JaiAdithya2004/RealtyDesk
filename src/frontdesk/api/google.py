"""Check a Google sign-in token.

The browser gets a signed token from Google ("Sign in with Google"). We never see the
Google password. We ask Google to validate the token (signature and expiry), then check
that it was issued for OUR app and that Google has verified the email.
"""

import httpx

TOKENINFO = "https://oauth2.googleapis.com/tokeninfo"
ISSUERS = {"accounts.google.com", "https://accounts.google.com"}


class GoogleError(Exception):
    pass


def verify(credential: str, client_id: str) -> dict:
    """Returns {"sub", "email", "name"}; raises GoogleError for anything not trustworthy."""
    if not client_id:
        raise GoogleError("not configured")
    try:
        r = httpx.get(TOKENINFO, params={"id_token": credential}, timeout=8.0)
    except httpx.HTTPError:
        raise GoogleError("Google could not be reached") from None
    if r.status_code != 200:
        raise GoogleError("token rejected")
    try:
        d = r.json()
    except ValueError:
        raise GoogleError("bad answer") from None
    if d.get("aud") != client_id:  # a token made for some other app
        raise GoogleError("wrong audience")
    if d.get("iss") not in ISSUERS:
        raise GoogleError("wrong issuer")
    if str(d.get("email_verified")).lower() != "true":
        raise GoogleError("email not verified")
    sub, email = d.get("sub"), (d.get("email") or "").strip().lower()
    if not sub or "@" not in email:
        raise GoogleError("missing fields")
    return {"sub": str(sub), "email": email, "name": " ".join((d.get("name") or "").split())}
