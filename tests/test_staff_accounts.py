"""Company staff: email + password sign-in, invitations, password reset, roles."""

import re

import pytest
from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from frontdesk.db import models as m
from tests import test_api
from tests.test_api import NOW, T

client, llm, make_client, tracer = (  # the API fixtures, reused here
    test_api.client,
    test_api.llm,
    test_api.make_client,
    test_api.tracer,
)

pytestmark = pytest.mark.db
PASSWORD = "dev-password-123"
SEED_STAFF = ("staff_anita", "staff_rahul")


def addr(who: str, tenant: str = T) -> str:
    return f"{who}@{tenant.replace('_', '')}.example"


class Mail:
    """Stands in for Composio: keeps what would have been sent."""

    def __init__(self, enabled=True):
        self.enabled = enabled
        self.sent = []

    def send(self, to, subject, body, tenant_id=None):
        self.sent.append((to, subject, body))
        return True

    def link(self, to) -> str:
        body = next(b for t, _, b in reversed(self.sent) if t == to)
        return re.search(r"token=([\w-]+)", body).group(1)


@pytest.fixture
def mail():
    return Mail()


@pytest.fixture
def web(make_client, mail, engine):  # noqa: F811
    yield make_client(notifier=mail)
    # People made by a test go away again; the seeded staff and their passwords stay.
    with Session(engine) as s, s.begin():
        s.execute(delete(m.StaffUser).where(m.StaffUser.staff_id.not_in(SEED_STAFF)))
        s.execute(delete(m.StaffSession))
        s.execute(delete(m.StaffLink))


def login(c, who="anita", password=PASSWORD, tenant=T):
    return c.post("/v1/staff/login", json={"email": addr(who, tenant), "password": password})


def auth(r) -> dict:
    return {"Authorization": f"Bearer {r.json()['token']}"}


def invite(c, headers, name="Priya Shah", email="priya@example.com", role="staff"):
    return c.post(
        "/v1/staff/team/invite", json={"name": name, "email": email, "role": role}, headers=headers
    )


def joined(web, mail, email="priya@example.com", password="a-fresh-password-1", **kw):
    """Anita invites someone and they accept; returns their login response."""
    r = invite(web, auth(login(web)), email=email, **kw)
    assert r.status_code == 201
    token = mail.link(email)
    return web.post("/v1/staff/accept", json={"token": token, "password": password})


# ------------------------------------------------------------------ sign in
def test_staff_signs_in_with_email_and_password(web):
    r = login(web)
    assert r.status_code == 200 and r.json()["token"].startswith("ss_")
    assert r.json()["me"]["role"] == "admin" and r.json()["me"]["tenant_id"] == T
    me = web.get("/v1/staff/me", headers=auth(r)).json()
    assert me["staff_id"] == "staff_anita" and me["role"] == "admin"


def test_wrong_password_and_unknown_email_look_the_same(web):
    a = login(web, password="not-the-password")
    b = web.post("/v1/staff/login", json={"email": "nobody@example.com", "password": "whatever-1"})
    assert a.status_code == b.status_code == 401
    assert a.json()["error"]["code"] == b.json()["error"]["code"] == "bad_login"
    assert a.json()["error"]["message"] == b.json()["error"]["message"]


def test_the_old_access_token_still_works(web):
    h = {"Authorization": f"Bearer dev-staff-token-{T}-staff_anita"}
    me = web.get("/v1/staff/me", headers=h).json()
    assert me["staff_id"] == "staff_anita" and me["role"] == "admin"


def test_logout_ends_the_session(web):
    r = login(web)
    assert web.post("/v1/staff/logout", headers=auth(r)).json() == {"ok": True}
    assert web.get("/v1/staff/me", headers=auth(r)).status_code == 401


def test_a_session_expires(web, engine):
    r = login(web)
    with Session(engine) as s, s.begin():
        s.execute(update(m.StaffSession).values(expires_at=NOW.replace(year=2020)))
    assert web.get("/v1/staff/me", headers=auth(r)).status_code == 401


def test_a_made_up_session_token_is_refused(web):
    h = {"Authorization": "Bearer ss_" + "a" * 40}
    assert web.get("/v1/staff/me", headers=h).status_code == 401


def test_too_many_wrong_passwords_are_slowed_down(web):
    codes = [login(web, password=f"wrong-password-{i}").status_code for i in range(14)]
    assert codes[0] == 401 and 429 in codes


# ------------------------------------------------------------------ invitations
def test_an_admin_invites_and_the_person_chooses_a_password(web, mail):
    r = invite(web, auth(login(web)))
    assert r.status_code == 201 and r.json()["emailed"] is True
    assert "/staff/accept?token=" in r.json()["link"]
    to, subject, body = mail.sent[-1]
    assert to == "priya@example.com" and "invited" in subject and "accept?token=" in body
    # Not usable before accepting.
    assert (
        web.post(
            "/v1/staff/login", json={"email": "priya@example.com", "password": "x" * 12}
        ).status_code
        == 401
    )
    ok = web.post(
        "/v1/staff/accept",
        json={"token": mail.link("priya@example.com"), "password": "a-fresh-password-1"},
    )
    assert ok.status_code == 200 and ok.json()["me"]["role"] == "staff"
    assert login(web, "priya", "a-fresh-password-1").status_code == 401  # wrong address style
    again = web.post(
        "/v1/staff/login", json={"email": "priya@example.com", "password": "a-fresh-password-1"}
    )
    assert again.status_code == 200


def test_an_invitation_link_works_once(web, mail):
    assert joined(web, mail).status_code == 200
    r = web.post(
        "/v1/staff/accept",
        json={"token": mail.link("priya@example.com"), "password": "another-password-2"},
    )
    assert r.status_code == 410 and r.json()["error"]["code"] == "link_invalid"


def test_an_expired_invitation_is_refused(web, mail, engine):
    invite(web, auth(login(web)))
    with Session(engine) as s, s.begin():
        s.execute(update(m.StaffLink).values(expires_at=NOW.replace(year=2020)))
    r = web.post(
        "/v1/staff/accept",
        json={"token": mail.link("priya@example.com"), "password": "a-fresh-password-1"},
    )
    assert r.status_code == 410


def test_a_short_password_is_refused_and_does_not_use_up_the_link(web, mail):
    invite(web, auth(login(web)))
    token = mail.link("priya@example.com")
    assert (
        web.post("/v1/staff/accept", json={"token": token, "password": "short"}).status_code == 422
    )
    assert (
        web.post(
            "/v1/staff/accept", json={"token": token, "password": "long-enough-pw-1"}
        ).status_code
        == 200
    )


def test_the_link_is_returned_when_email_is_off(make_client):  # noqa: F811
    off = make_client(notifier=Mail(enabled=False))
    r = invite(off, auth(login(off)))
    assert r.status_code == 201 and r.json()["emailed"] is False and r.json()["link"]


def test_only_administrators_can_manage_the_team(web, mail):
    rahul = login(web, "rahul")
    assert rahul.json()["me"]["role"] == "staff"
    assert web.get("/v1/staff/team", headers=auth(rahul)).status_code == 403
    assert invite(web, auth(rahul)).status_code == 403
    assert web.get("/v1/staff/team").status_code == 401


def test_the_same_email_cannot_be_invited_twice(web, mail):
    assert invite(web, auth(login(web))).status_code == 201
    r = invite(web, auth(login(web)), name="Someone Else")
    assert r.status_code == 409 and r.json()["error"]["code"] == "email_taken"


def test_the_team_list_shows_invited_then_active(web, mail):
    h = auth(login(web))
    invite(web, h)
    row = next(
        x
        for x in web.get("/v1/staff/team", headers=h).json()["members"]
        if x["email"] == "priya@example.com"
    )
    assert row["status"] == "invited" and row["role"] == "staff"
    web.post(
        "/v1/staff/accept",
        json={"token": mail.link("priya@example.com"), "password": "a-fresh-password-1"},
    )
    row = next(
        x
        for x in web.get("/v1/staff/team", headers=h).json()["members"]
        if x["email"] == "priya@example.com"
    )
    assert row["status"] == "active"


def test_the_team_list_only_shows_your_own_company(web):
    members = web.get("/v1/staff/team", headers=auth(login(web))).json()["members"]
    assert {x["staff_id"] for x in members} >= set(SEED_STAFF)
    assert all(x["email"].endswith(T.replace("_", "") + ".example") for x in members)


# ------------------------------------------------------------------ disable / enable
def test_disabling_someone_signs_them_out_and_blocks_login(web, mail):
    priya = joined(web, mail)
    h = auth(login(web))
    sid = priya.json()["me"]["staff_id"]
    assert web.post(f"/v1/staff/team/{sid}/disable", headers=h).status_code == 200
    assert web.get("/v1/staff/me", headers=auth(priya)).status_code == 401
    assert (
        web.post(
            "/v1/staff/login", json={"email": "priya@example.com", "password": "a-fresh-password-1"}
        ).status_code
        == 401
    )
    assert web.post(f"/v1/staff/team/{sid}/enable", headers=h).status_code == 200
    assert (
        web.post(
            "/v1/staff/login", json={"email": "priya@example.com", "password": "a-fresh-password-1"}
        ).status_code
        == 200
    )


def test_you_cannot_disable_yourself_or_other_companies(web):
    h = auth(login(web))
    assert web.post("/v1/staff/team/staff_anita/disable", headers=h).status_code == 409
    other = auth(login(web, "anita", PASSWORD, "kestrel_homes"))
    assert (
        web.post("/v1/staff/team/staff_rahul/disable", headers=h).status_code == 200
    )  # own company
    web.post("/v1/staff/team/staff_rahul/enable", headers=h)
    mine = web.get("/v1/staff/team", headers=other).json()["members"]
    assert all(x["email"].endswith("kestrelhomes.example") for x in mine)


# ------------------------------------------------------------------ forgot / reset
def test_forgot_password_sends_a_link_and_reset_works_once(web, mail):
    joined(web, mail)
    old = auth(
        web.post(
            "/v1/staff/login", json={"email": "priya@example.com", "password": "a-fresh-password-1"}
        )
    )
    mail.sent.clear()
    r = web.post("/v1/staff/forgot", json={"email": "priya@example.com"})
    assert r.status_code == 200 and len(mail.sent) == 1 and "Reset" in mail.sent[0][1]
    token = mail.link("priya@example.com")
    ok = web.post("/v1/staff/reset", json={"token": token, "password": "brand-new-password-3"})
    assert ok.status_code == 200
    assert web.get("/v1/staff/me", headers=old).status_code == 401  # signed out everywhere
    assert (
        web.post(
            "/v1/staff/login", json={"email": "priya@example.com", "password": "a-fresh-password-1"}
        ).status_code
        == 401
    )
    assert (
        web.post(
            "/v1/staff/login",
            json={"email": "priya@example.com", "password": "brand-new-password-3"},
        ).status_code
        == 200
    )
    assert (
        web.post(
            "/v1/staff/reset", json={"token": token, "password": "yet-another-pass-4"}
        ).status_code
        == 410
    )


def test_forgot_password_gives_the_same_answer_for_unknown_emails(web, mail):
    a = web.post("/v1/staff/forgot", json={"email": "nobody@example.com"})
    b = web.post("/v1/staff/forgot", json={"email": addr("anita")})
    assert a.status_code == b.status_code == 200 and a.json() == b.json()
    assert [t for t, *_ in mail.sent] == [addr("anita")]


def test_a_disabled_person_gets_no_reset_link(web, mail):
    priya = joined(web, mail)
    web.post(f"/v1/staff/team/{priya.json()['me']['staff_id']}/disable", headers=auth(login(web)))
    mail.sent.clear()
    web.post("/v1/staff/forgot", json={"email": "priya@example.com"})
    assert mail.sent == []


def test_an_invitation_link_cannot_be_used_as_a_reset_link(web, mail):
    invite(web, auth(login(web)))
    token = mail.link("priya@example.com")
    assert (
        web.post(
            "/v1/staff/reset", json={"token": token, "password": "a-fresh-password-1"}
        ).status_code
        == 410
    )


# ------------------------------------------------------------------ command line
def test_the_command_line_can_invite_a_first_administrator(engine, make_client, mail):  # noqa: F811
    from frontdesk.tenants import invite_admin

    with Session(engine) as s, s.begin():
        staff_id, token = invite_admin(s, T, "Founder One", "founder@example.com", "admin")
    web = make_client(notifier=mail)
    try:
        ok = web.post("/v1/staff/accept", json={"token": token, "password": "founders-password-1"})
        assert ok.status_code == 200 and ok.json()["me"]["role"] == "admin"
        assert web.get("/v1/staff/team", headers=auth(ok)).status_code == 200
    finally:
        with Session(engine) as s, s.begin():
            s.execute(delete(m.StaffUser).where(m.StaffUser.staff_id == staff_id))


# ------------------------------------------------------------------ company sign-up
@pytest.fixture
def signed_up(engine, seeded):
    """Companies made by sign-up are removed again so other tests see only the seeded ones."""
    yield
    from frontdesk.tenants import Tenant  # noqa: F401

    with Session(engine) as s, s.begin():
        keep = (T, "kestrel_homes")
        for table in (m.StaffSession, m.StaffLink, m.StaffUser):
            s.execute(delete(table).where(table.tenant_id.not_in(keep)))
        s.execute(delete(m.Tenant).where(m.Tenant.tenant_id.not_in(keep)))


SIGNUP = {
    "company": "Blue Sky Homes",
    "name": "Meera Iyer",
    "email": "meera@bluesky.test",
    "password": "a-long-password",
}


def test_a_new_company_can_sign_itself_up_and_becomes_its_admin(signed_up, client):
    assert client.get("/v1/companies/config").json() == {"signup": True}
    r = client.post("/v1/companies/signup", json=SIGNUP)
    assert r.status_code == 200
    me = r.json()["me"]
    assert me["role"] == "admin" and me["tenant_id"].startswith("blue_sky_homes")
    h = {"Authorization": f"Bearer {r.json()['token']}"}
    assert client.get("/v1/staff/team", headers=h).json()["members"][0]["email"] == SIGNUP["email"]
    login = client.post(
        "/v1/staff/login", json={"email": SIGNUP["email"], "password": SIGNUP["password"]}
    )
    assert login.status_code == 200 and login.json()["me"]["tenant_id"] == me["tenant_id"]


def test_signup_refuses_a_taken_email_and_a_short_password(signed_up, client):
    assert (
        client.post(
            "/v1/companies/signup", json={**SIGNUP, "email": "dup@bluesky.test"}
        ).status_code
        == 200
    )
    again = client.post("/v1/companies/signup", json={**SIGNUP, "email": "DUP@bluesky.test"})
    assert again.status_code == 409 and again.json()["error"]["code"] == "email_taken"
    assert (
        client.post("/v1/companies/signup", json={**SIGNUP, "password": "short"}).status_code == 422
    )


def test_two_companies_with_the_same_name_get_different_ids(signed_up, client):
    a = client.post(
        "/v1/companies/signup", json={**SIGNUP, "email": "a1@twin.test", "company": "Twin Co"}
    )
    b = client.post(
        "/v1/companies/signup", json={**SIGNUP, "email": "b1@twin.test", "company": "Twin Co"}
    )
    assert a.json()["me"]["tenant_id"] != b.json()["me"]["tenant_id"]


def test_signup_can_be_switched_off(signed_up, make_client):
    c = make_client(company_signup=False)
    assert c.get("/v1/companies/config").json() == {"signup": False}
    r = c.post("/v1/companies/signup", json=SIGNUP)
    assert r.status_code == 403 and r.json()["error"]["code"] == "signup_closed"
