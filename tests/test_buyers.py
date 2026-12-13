"""Buyer accounts, and what a visitor can see before and after signing in."""

import json
import uuid

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from frontdesk.common.visibility import hide
from frontdesk.db import models as m
from frontdesk.engine.schemas import Critique, ToolDecision, Understanding
from tests.test_api import T, client, llm, make_client, new_conv, say, tracer  # noqa: F401
from tests.test_engine import script_simple

pytestmark = pytest.mark.db
ORIGIN = "http://localhost:3000"
PASSWORD = "a-long-password"


def new_buyer(client, **over):  # noqa: F811
    body = {
        "name": "Meera Iyer",
        "email": f"meera-{uuid.uuid4().hex[:8]}@example.com",
        "phone": "98765 43210",
        "password": PASSWORD,
        **over,
    }
    return client.post("/v1/buyers/signup", json=body), body


def signed_in(client) -> dict:  # noqa: F811
    r, _ = new_buyer(client)
    return {"X-Buyer-Token": r.json()["token"]}


def company(client, headers=None):  # noqa: F811
    r = client.get("/v1/directory", headers=headers or {}).json()
    return next(c for c in r["companies"] if c["id"] == T)


@pytest.fixture
def hide_fields(engine, seeded):
    def set_to(fields):
        with Session(engine) as s, s.begin():
            s.execute(update(m.Tenant).where(m.Tenant.tenant_id == T).values(hidden_fields=fields))

    yield set_to
    set_to([])


# ------------------------------------------------------------------- accounts
def test_sign_up_sign_in_and_sign_out(client):  # noqa: F811
    r, body = new_buyer(client)
    assert r.status_code == 201
    token = {"X-Buyer-Token": r.json()["token"]}
    assert client.get("/v1/buyers/me", headers=token).json()["email"] == body["email"]

    login = {"email": body["email"].upper(), "password": PASSWORD}
    assert client.post("/v1/buyers/login", json=login).status_code == 200

    client.post("/v1/buyers/logout", headers=token)
    assert client.get("/v1/buyers/me", headers=token).status_code == 401


def test_passwords_and_tokens_are_never_stored_readable(client, engine):  # noqa: F811
    r, body = new_buyer(client)
    with Session(engine) as s:
        b = s.scalars(select(m.Buyer).where(m.Buyer.email == body["email"])).one()
        sessions = s.scalars(select(m.BuyerSession.token_hash)).all()
    assert PASSWORD not in b.password_hash and b.password_hash.startswith("scrypt$")
    assert r.json()["token"] not in sessions


def test_wrong_password_and_unknown_email_look_the_same(client):  # noqa: F811
    _, body = new_buyer(client)
    wrong = client.post("/v1/buyers/login", json={"email": body["email"], "password": "x" * 12})
    unknown = client.post("/v1/buyers/login", json={"email": "no@one.in", "password": "x" * 12})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["error"]["message"] == unknown.json()["error"]["message"]


@pytest.mark.parametrize(
    "change", [{"password": "short"}, {"email": "nope"}, {"phone": "12345 67890"}, {"name": "  "}]
)
def test_bad_sign_up_details_are_refused(client, change):  # noqa: F811
    r, _ = new_buyer(client, **change)
    assert r.status_code == 422


def test_an_email_can_only_have_one_account(client):  # noqa: F811
    _, body = new_buyer(client)
    again, _ = new_buyer(client, email=body["email"])
    assert again.status_code == 409


def test_password_guessing_is_rate_limited(client):  # noqa: F811
    guess = {"email": "target@example.com", "password": "guess-guess"}
    codes = [client.post("/v1/buyers/login", json=guess).status_code for _ in range(15)]
    assert 429 in codes


# ---------------------------------------------------------------- what is shown
def test_a_visitor_sees_no_prices_until_signing_in(client):  # noqa: F811
    public = company(client)["projects"][0]
    assert set(public) == {"name", "city", "locality", "rera_id", "bhk"}
    forged = company(client, {"X-Buyer-Token": "by_made_up"})["projects"][0]
    assert "price_from_inr" not in forged
    full = company(client, signed_in(client))["projects"][0]
    assert full["price_from_inr"] and full["available_units"] is not None


def test_a_company_can_hide_details_even_from_signed_in_buyers(client, hide_fields):  # noqa: F811
    hide_fields(["price", "availability"])
    project = company(client, signed_in(client))["projects"][0]
    assert "price_from_inr" not in project and "available_units" not in project


def test_chatting_from_the_directory_needs_an_account(client, llm):  # noqa: F811
    h = {"X-Company": T, "Origin": ORIGIN}
    r = say(client, new_conv(), headers=h)
    assert r.status_code == 401 and r.json()["error"]["code"] == "sign_in_required"
    assert llm.calls == []
    script_simple(llm)
    assert say(client, new_conv(), headers={**h, **signed_in(client)}).status_code == 200


def test_a_signed_in_buyer_becomes_a_lead_with_contact_details(client, llm, engine):  # noqa: F811
    script_simple(llm)
    conv = new_conv()
    say(client, conv, headers={"X-Company": T, "Origin": ORIGIN, **signed_in(client)})
    with Session(engine) as s:
        lead = s.scalars(select(m.Lead).where(m.Lead.thread_id == f"{T}:{conv}")).one()
    assert lead.name == "Meera Iyer" and lead.phone.endswith("9876543210")


def test_the_assistant_is_never_given_a_hidden_price(client, llm, hide_fields):  # noqa: F811
    hide_fields(["price"])
    llm.queue(Understanding, Understanding(intent="search_units", lang="en"))
    llm.queue(
        ToolDecision,
        ToolDecision(action="call", tool="search_units", args={"bhk": 2}),
        ToolDecision(action="finish"),
    )
    llm.queue(str, "Our team can share prices. Would you like to visit?")
    llm.queue(Critique, Critique(ok=True))
    assert say(client, new_conv(), "price of a 2 bhk?").status_code == 200
    shown = next(c for c in llm.calls if c["kind"] == "str")["messages"][-1]["content"]
    context = json.loads(shown.removeprefix("CONTEXT "))
    units = context["tool_results"][0]["result"]["data"]["units"]
    assert units and all("price_inr" not in u and "price_display" not in u for u in units)
    assert context["not_shared"] == ["price"]


def test_hiding_covers_single_facts_and_recommendation_text():
    fact = {"data": {"field": "price_inr", "value": 8_500_000, "display": "₹85 L"}}
    assert hide(fact, ["price"])["data"] == {
        "field": "price_inr",
        "value": None,
        "display": None,
        "note": "not_shared",
    }
    rec = {"data": [{"bhk": 2, "price_inr": 1, "reasons": ["₹85 L is within budget"]}]}
    assert hide(rec, ["price"]) == {"data": [{"bhk": 2}]}
    assert hide(rec, []) == rec


# ------------------------------------------------------------------ Google sign-in
CID = "cid.apps.googleusercontent.com"
TOKEN = "ok-token-" + "x" * 30


def google_client(make_client, **who):  # noqa: F811
    """A client where Google 'says' the token belongs to this person."""
    from frontdesk.api import google

    person = {
        "sub": f"g-{uuid.uuid4().hex[:10]}",
        "email": f"gina-{uuid.uuid4().hex[:8]}@example.com",
        "name": "Gina Rao",
        **who,
    }

    def verifier(credential, client_id):
        if not credential.startswith("ok-token-") or client_id != CID:
            raise google.GoogleError("rejected")
        return person

    c = make_client(google_client_id=CID)
    c.app.state.google_verifier = verifier
    return c, person


def test_auth_config_shows_google_only_when_set(make_client):  # noqa: F811
    assert make_client().get("/v1/auth/config").json() == {"google_client_id": None}
    assert make_client(google_client_id=CID).get("/v1/auth/config").json() == {
        "google_client_id": CID
    }


def test_google_first_time_asks_for_phone_then_creates_the_account(make_client):  # noqa: F811
    c, who = google_client(make_client)
    r = c.post("/v1/buyers/google", json={"credential": TOKEN})
    assert r.status_code == 200 and r.json() == {
        "needs_profile": True,
        "name": "Gina Rao",
        "email": who["email"],
    }
    r = c.post("/v1/buyers/google", json={"credential": TOKEN, "phone": "98765 43210"})
    assert r.status_code == 200 and r.json()["buyer"]["email"] == who["email"]
    token = r.json()["token"]
    assert c.get("/v1/buyers/me", headers={"X-Buyer-Token": token}).json()["email"] == who["email"]
    # Second visit: straight in, no questions.
    again = c.post("/v1/buyers/google", json={"credential": TOKEN})
    assert again.status_code == 200 and "token" in again.json()


def test_google_account_cannot_be_used_with_a_password(make_client, engine):  # noqa: F811
    c, who = google_client(make_client)
    c.post("/v1/buyers/google", json={"credential": TOKEN, "phone": "98765 43210"})
    for guess in ("a-long-password", ""):
        r = c.post("/v1/buyers/login", json={"email": who["email"], "password": guess or "x" * 12})
        assert r.status_code == 401


def test_google_never_takes_over_a_password_account(make_client):  # noqa: F811
    c, who = google_client(make_client)
    new_buyer(c, email=who["email"])
    r = c.post("/v1/buyers/google", json={"credential": TOKEN, "phone": "98765 43210"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "email_taken"


def test_google_new_account_needs_a_valid_phone_and_consent(make_client):  # noqa: F811
    c, _ = google_client(make_client)
    assert (
        c.post("/v1/buyers/google", json={"credential": TOKEN, "phone": "123"}).status_code == 422
    )
    c2 = make_client(google_client_id=CID, consent_required=True)
    c2.app.state.google_verifier = c.app.state.google_verifier
    r = c2.post("/v1/buyers/google", json={"credential": TOKEN, "phone": "98765 43210"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "privacy_consent_required"
    ok = c2.post(
        "/v1/buyers/google",
        json={"credential": TOKEN, "phone": "98765 43210", "accepted_privacy": True},
    )
    assert ok.status_code == 200


def test_google_rejects_a_bad_token_and_a_missing_client_id(make_client):  # noqa: F811
    c, _ = google_client(make_client)
    r = c.post("/v1/buyers/google", json={"credential": "forged-" + "y" * 30})
    assert r.status_code == 401 and r.json()["error"]["code"] == "google_failed"
    off = make_client()  # no GOOGLE_CLIENT_ID: the real check refuses everything
    assert off.post("/v1/buyers/google", json={"credential": TOKEN}).status_code == 401


def test_google_token_checks(monkeypatch):
    """The real checker: wrong app, unverified email and rejected tokens are all refused."""
    import httpx

    from frontdesk.api import google

    def answer(status, body):
        monkeypatch.setattr(google.httpx, "get", lambda *a, **k: httpx.Response(status, json=body))

    good = {
        "aud": CID,
        "iss": "accounts.google.com",
        "email_verified": "true",
        "sub": "1",
        "email": "A@Example.com",
        "name": " Gina  Rao ",
    }
    answer(200, good)
    assert google.verify("t", CID) == {"sub": "1", "email": "a@example.com", "name": "Gina Rao"}
    for bad in ({"aud": "other"}, {"iss": "evil.com"}, {"email_verified": "false"}, {"sub": ""}):
        answer(200, {**good, **bad})
        with pytest.raises(google.GoogleError):
            google.verify("t", CID)
    answer(400, {"error": "invalid_token"})
    with pytest.raises(google.GoogleError):
        google.verify("t", CID)
    with pytest.raises(google.GoogleError):
        google.verify("t", "")


# ------------------------------------------------------------------ chat history
def test_a_signed_in_buyer_can_list_their_earlier_chats(client, llm):  # noqa: F811
    mine = signed_in(client)
    other = signed_in(client)
    for headers, text in ((mine, "hello from me"), (other, "hello from someone else")):
        script_simple(llm)
        say(client, new_conv(), text, headers={"X-Company": T, "Origin": ORIGIN, **headers})
    script_simple(llm)
    say(client, new_conv(), "a visitor with no account")  # anonymous (site key) chat

    r = client.get("/v1/buyers/chats", headers=mine)
    assert r.status_code == 200
    chats = r.json()["chats"]
    assert len(chats) == 1
    c = chats[0]
    assert c["company_id"] == T and c["started_with"] == "hello from me"
    assert c["last_message"] and len(c["conv_id"]) >= 16
    assert c["company_name"]
    # The id is enough to reopen it through the normal chat route.
    again = client.get(
        f"/v1/chat/{c['conv_id']}/messages", headers={"X-Company": T, "Origin": ORIGIN, **mine}
    )
    assert [x["role"] for x in again.json()["messages"]][:1] == ["buyer"]


def test_chat_history_needs_sign_in_and_is_empty_for_new_accounts(client):  # noqa: F811
    assert client.get("/v1/buyers/chats").status_code == 401
    assert client.get("/v1/buyers/chats", headers=signed_in(client)).json() == {"chats": []}
