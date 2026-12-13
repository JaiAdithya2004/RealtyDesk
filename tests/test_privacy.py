"""Privacy: agreeing to the notice, and deleting someone's data within 30 days."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from frontdesk.config import Settings
from frontdesk.db import models as m
from frontdesk.followups.runner import FollowupError, approve
from frontdesk.privacy import consent, notice
from frontdesk.privacy.erase import (
    cancel_account,
    cancel_chat,
    erase,
    request_account,
    request_chat,
    run_due,
)
from frontdesk.tools import call_tool
from tests.conftest import NOW
from tests.test_api import BUYER, OTHER, T, client, llm, make_client, new_conv, say, staff_h, tracer  # noqa: F401
from tests.test_engine import script_simple

pytestmark = pytest.mark.db
CFG = Settings(_env_file=None, consent_required=True)
PASSWORD = "a-long-password"


class Saver:
    """Stands in for the conversation-state store."""

    def __init__(self, fail=False):
        self.deleted, self.fail = [], fail

    def delete_thread(self, thread_id):
        if self.fail:
            raise RuntimeError("store down")
        self.deleted.append(thread_id)


def make_chat(
    db, tenant=T, name="Priya", phone="+919876500001", email="priya@example.com", account=None
):
    """A buyer with everything we keep about them."""
    thread = f"{tenant}:conv{uuid.uuid4().hex}"
    facts = {"account": account} if account else {}
    lead = m.Lead(
        tenant_id=tenant, thread_id=thread, name=name, phone=phone, email=email, facts=facts
    )
    db.add(lead)
    db.flush()
    slot = db.scalars(
        select(m.Slot)
        .where(m.Slot.tenant_id == tenant, m.Slot.status == "free", m.Slot.starts_at > NOW)
        .order_by(m.Slot.id)
    ).first()
    slot.status = "booked"
    db.add_all(
        [
            m.Visit(tenant_id=tenant, lead_id=lead.id, slot_id=slot.id, status="confirmed"),
            m.LeadBrief(tenant_id=tenant, lead_id=lead.id, body="Priya wants 2 BHK"),
            m.Handoff(
                tenant_id=tenant, lead_id=lead.id, thread_id=thread, reason="asked for a call"
            ),
            m.FollowUp(
                tenant_id=tenant,
                lead_id=lead.id,
                trigger="quiet",
                status="pending_approval",
                body="Hi",
            ),
            m.Message(
                tenant_id=tenant, thread_id=thread, role="buyer", content="my number is 98765 00001"
            ),
            m.UnitEvent(tenant_id=tenant, thread_id=thread, kind="shown"),
            m.GuardEvent(
                tenant_id=tenant,
                thread_id=thread,
                guard="pii",
                stage="pre",
                action="flag",
                detail={"t": "x"},
            ),
            m.Consent(
                tenant_id=tenant, thread_id=thread, notice_version=notice.version(), followups=True
            ),
        ]
    )
    db.flush()
    return lead, slot


def counts(db, thread, tenant=T):
    lead = db.scalar(select(m.Lead).where(m.Lead.tenant_id == tenant, m.Lead.thread_id == thread))

    def n(model, col):
        return db.scalar(
            select(func.count()).select_from(model).where(model.tenant_id == tenant, col == thread)
        )

    return {
        "lead": int(lead is not None),
        "messages": n(m.Message, m.Message.thread_id),
        "events": n(m.UnitEvent, m.UnitEvent.thread_id) + n(m.GuardEvent, m.GuardEvent.thread_id),
        "agreement": n(m.Consent, m.Consent.thread_id),
        "handoffs": n(m.Handoff, m.Handoff.thread_id),
    }


# ============================================================ agreeing to the notice
def test_the_notice_comes_in_both_languages_with_a_version():
    en, hi = notice.text("en"), notice.text("hinglish")
    assert en["version"] == hi["version"] == notice.version()
    assert "30 days" in en["rights"] and "30 din" in hi["rights"]
    assert "{company}" in en["title"] and en["followups"] and hi["agree"]
    assert notice.text("klingon")["title"] == en["title"]


def test_agreement_is_per_chat_for_visitors_and_per_account_for_buyers(db):
    thread = f"{T}:conv{uuid.uuid4().hex}"
    assert consent.current(db, T, thread, None) is None
    consent.record(db, T, thread, None, followups=False, now=NOW)
    assert consent.current(db, T, thread, None).followups is False
    assert consent.current(db, T, thread + "x", None) is None  # a different chat is not covered
    assert consent.current(db, OTHER, thread, None) is None  # nor another company

    b = m.Buyer(email="r@example.com", name="R", phone="+919000000001", password_hash="x")
    db.add(b)
    db.flush()
    consent.record(db, None, None, b.id, followups=True, now=NOW)
    assert consent.current(db, T, "any:thing", b.id).followups is True  # covers every company
    consent.record(
        db, T, thread, None, followups=True, now=NOW
    )  # renewing updates, never duplicates
    assert (
        db.scalar(select(func.count()).select_from(m.Consent).where(m.Consent.thread_id == thread))
        == 1
    )


def test_a_new_version_of_the_notice_asks_everyone_again(db, monkeypatch):
    thread = f"{T}:conv{uuid.uuid4().hex}"
    consent.record(db, T, thread, None, False, NOW)
    assert consent.current(db, T, thread, None)
    monkeypatch.setattr(notice, "version", lambda: "2099-01-01")
    assert consent.current(db, T, thread, None) is None


def test_follow_ups_need_their_own_yes_and_stop_when_deletion_is_requested(db):
    lead, _ = make_chat(db)
    assert consent.followups_ok(db, lead, CFG) is True  # they ticked it
    assert consent.followups_ok(db, lead, Settings(_env_file=None, consent_required=False)) is True
    db.query(m.Consent).filter_by(thread_id=lead.thread_id).update({"followups": False})
    assert consent.followups_ok(db, lead, CFG) is False  # agreed to chat, not to follow-ups
    db.query(m.Consent).filter_by(thread_id=lead.thread_id).delete()
    assert consent.followups_ok(db, lead, CFG) is False  # an old lead that never agreed
    db.add(
        m.Consent(
            tenant_id=T, thread_id=lead.thread_id, notice_version=notice.version(), followups=True
        )
    )
    db.flush()
    request_chat(db, T, lead.thread_id, "buyer", NOW, CFG)
    assert consent.followups_ok(db, lead, CFG) is False  # asked to be deleted


def test_a_drafted_follow_up_is_not_sent_if_the_buyer_then_asked_for_deletion(db):
    from frontdesk.engine.graph import Deps
    from frontdesk.engine.llm import FakeLLM
    from frontdesk.notifications.notify import NoopNotifier

    lead, _ = make_chat(db)
    request_chat(db, T, lead.thread_id, "buyer", NOW, CFG)
    f = db.scalars(select(m.FollowUp).where(m.FollowUp.lead_id == lead.id)).one()
    deps = Deps(lambda: _Same(db), FakeLLM(), lambda: NOW)
    with pytest.raises(FollowupError) as e:
        approve(deps, NoopNotifier(), CFG, T, f.id, "staff", None, NOW)
    assert e.value.code == "no_consent"


class _Same:
    """Lets code that opens its own session reuse the test's rolled-back one."""

    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return _Proxy(self.db)

    def __exit__(self, *a):
        return False


class _Proxy:
    def __init__(self, db):
        self._db = db

    def begin(self):  # the test already holds the outer transaction
        return self._db.begin_nested()

    def __getattr__(self, name):
        return getattr(self._db, name)


# =================================================================== the countdown
def test_a_request_is_due_in_30_days_and_asking_twice_changes_nothing(db):
    lead, _ = make_chat(db)
    a = request_chat(db, T, lead.thread_id, "buyer", NOW, CFG)
    assert a.due_at == NOW + timedelta(days=30) and a.status == "pending"
    again = request_chat(db, T, lead.thread_id, "staff", NOW + timedelta(days=5), CFG)
    assert again.id == a.id and again.due_at == a.due_at  # the clock does not restart


def test_cancelling_keeps_the_data_and_forgets_the_request(db):
    lead, _ = make_chat(db)
    req = request_chat(db, T, lead.thread_id, "buyer", NOW, CFG)
    assert cancel_chat(db, T, lead.thread_id) and not cancel_chat(db, T, lead.thread_id)
    assert req.status == "cancelled" and req.thread_id is None
    assert counts(db, lead.thread_id)["lead"] == 1
    assert erase(db, None, req.id, "staff", NOW) is None  # a cancelled request cannot be run


# ==================================================================== erasing
def test_erasing_a_chat_removes_everything_about_the_buyer_and_frees_their_visit(db):
    lead, slot = make_chat(db)
    keep, keep_slot = make_chat(
        db, name="Someone Else", phone="+919876500002", email="else@example.com"
    )
    saver = Saver()
    req = request_chat(db, T, lead.thread_id, "buyer", NOW, CFG)
    removed = erase(db, saver, req.id, "staff_anita", NOW)

    assert counts(db, lead.thread_id) == {
        "lead": 0,
        "messages": 0,
        "events": 0,
        "agreement": 0,
        "handoffs": 0,
    }
    assert (
        db.scalar(select(func.count()).select_from(m.Visit).where(m.Visit.lead_id == lead.id)) == 0
    )
    assert (
        db.scalar(select(func.count()).select_from(m.FollowUp).where(m.FollowUp.lead_id == lead.id))
        == 0
    )
    assert (
        db.scalar(
            select(func.count()).select_from(m.LeadBrief).where(m.LeadBrief.lead_id == lead.id)
        )
        == 0
    )
    db.refresh(slot)
    assert slot.status == "free"  # their visit time goes back to everyone
    assert saver.deleted == [lead.thread_id]  # the AI's saved conversation too
    assert removed["leads"] == 1 and removed["visits"] == 1 and removed["messages"] == 1
    # nobody else was touched
    assert counts(db, keep.thread_id)["lead"] == 1 and counts(db, keep.thread_id)["messages"] == 1
    db.refresh(keep_slot)
    assert keep_slot.status == "booked"
    # the record of the request holds no identifiers
    assert (req.status, req.completed_by, req.thread_id, req.buyer_id) == (
        "completed",
        "staff_anita",
        None,
        None,
    )
    blob = str(req.summary) + str(req.requested_by)
    assert "Priya" not in blob and "98765" not in blob and "example.com" not in blob


def test_if_the_saved_conversation_cannot_be_deleted_nothing_is_half_done(db):
    lead, _ = make_chat(db)
    req = request_chat(db, T, lead.thread_id, "buyer", NOW, CFG)
    with pytest.raises(RuntimeError):
        erase(db, Saver(fail=True), req.id, "system", NOW)
    assert req.status == "pending" and counts(db, lead.thread_id)["lead"] == 1  # tried again later


def test_erasing_an_account_removes_it_and_every_chat_made_with_it(db):
    b = m.Buyer(email="meera@example.com", name="Meera", phone="+919000000002", password_hash="x")
    db.add(b)
    db.flush()
    db.add(
        m.BuyerSession(
            token_hash=uuid.uuid4().hex, buyer_id=b.id, expires_at=NOW + timedelta(days=9)
        )
    )
    db.add(m.Consent(buyer_id=b.id, notice_version=notice.version(), followups=False))
    one, _ = make_chat(db, T, account="meera@example.com")
    two, _ = make_chat(db, OTHER, account="meera@example.com")
    other, _ = make_chat(db, T, name="Unrelated", account="someone@example.com")
    db.flush()

    req = request_account(db, b, "buyer", NOW, CFG)
    pending = db.scalars(
        select(m.DeletionRequest).where(m.DeletionRequest.status == "pending")
    ).all()
    scopes = sorted(
        (r.scope, r.tenant_id) for r in pending if r.id == req.id or r.tenant_id in (T, OTHER)
    )
    assert ("account", None) in scopes and ("chat", T) in scopes and ("chat", OTHER) in scopes

    saver = Saver()
    assert erase(db, saver, req.id, "system", NOW)["account"] == 1
    assert counts(db, one.thread_id)["lead"] == 0 and counts(db, two.thread_id, OTHER)["lead"] == 0
    assert counts(db, other.thread_id)["lead"] == 1  # a different person is untouched
    assert sorted(saver.deleted) == sorted([one.thread_id, two.thread_id])
    assert (
        db.scalar(
            select(func.count()).select_from(m.Buyer).where(m.Buyer.email == "meera@example.com")
        )
        == 0
    )
    assert (
        db.scalar(
            select(func.count()).select_from(m.BuyerSession).where(m.BuyerSession.buyer_id == b.id)
        )
        == 0
    )
    # the per-company requests are finished too, so none is left to run again
    left = db.scalars(
        select(m.DeletionRequest).where(
            m.DeletionRequest.status == "pending", m.DeletionRequest.tenant_id.in_([T, OTHER])
        )
    ).all()
    assert all(r.thread_id != one.thread_id and r.thread_id != two.thread_id for r in left)


def test_cancelling_an_account_request_cancels_the_company_requests_too(db):
    b = m.Buyer(email="meera2@example.com", name="Meera", phone="+919000000003", password_hash="x")
    db.add(b)
    db.flush()
    one, _ = make_chat(db, T, account="meera2@example.com")
    request_account(db, b, "buyer", NOW, CFG)
    assert consent.pending_deletion(db, T, one.thread_id, b.id)
    assert cancel_account(db, b)
    assert consent.pending_deletion(db, T, one.thread_id, b.id) is None
    assert counts(db, one.thread_id)["lead"] == 1


def test_the_timer_erases_only_what_is_due_and_survives_a_failure(db):
    due1, _ = make_chat(db)
    due2, _ = make_chat(db)
    later, _ = make_chat(db)
    request_chat(db, T, due1.thread_id, "buyer", NOW - timedelta(days=31), CFG)
    request_chat(db, T, due2.thread_id, "buyer", NOW - timedelta(days=30), CFG)  # due exactly now
    request_chat(db, T, later.thread_id, "buyer", NOW - timedelta(days=29), CFG)

    class Flaky(Saver):
        def delete_thread(self, thread_id):
            if thread_id == due1.thread_id:
                raise RuntimeError("store down")
            super().delete_thread(thread_id)

    done = run_due(lambda: _Same(db), Flaky(), NOW)
    assert done == 1  # the first failed and will be retried; the second was done
    assert counts(db, due1.thread_id)["lead"] == 1 and counts(db, due2.thread_id)["lead"] == 0
    assert counts(db, later.thread_id)["lead"] == 1  # not due yet


def test_the_chat_can_start_a_deletion_but_never_for_someone_else(db):
    lead, _ = make_chat(db)
    other, _ = make_chat(db, name="Other")
    res, dropped = call_tool(
        "request_data_deletion",
        {"thread_id": other.thread_id, "tenant_id": OTHER},
        db=db, tenant_id=T, now=NOW, ctx={"thread_id": lead.thread_id},
    )  # fmt: skip
    assert res.ok and sorted(dropped) == ["tenant_id", "thread_id"] and res.data.days == 30
    assert consent.pending_deletion(db, T, lead.thread_id, None).requested_by == "agent"
    assert consent.pending_deletion(db, T, other.thread_id, None) is None


# ===================================================================== over HTTP
@pytest.fixture
def web(make_client):  # noqa: F811
    return make_client(consent_required=True)


@pytest.fixture
def cleanup(engine):
    made = {"threads": [], "buyers": []}
    yield made
    from frontdesk.privacy.erase import _erase_thread

    with Session(engine) as s, s.begin():
        for tenant, thread in made["threads"]:
            _erase_thread(s, tenant, thread)
        s.query(m.DeletionRequest).filter(m.DeletionRequest.status == "pending").delete()
        for email in made["buyers"]:
            s.query(m.Buyer).filter_by(email=email).delete()


def body(**o):
    return {
        "name": "Meera Iyer",
        "email": f"m-{uuid.uuid4().hex[:8]}@example.com",
        "phone": "98765 43210",
        "password": PASSWORD,
        **o,
    }


def test_chat_waits_for_agreement_then_works(web, llm, cleanup):  # noqa: F811
    conv = new_conv()
    cleanup["threads"].append((T, f"{T}:{conv}"))
    r = say(web, conv)
    assert r.status_code == 403 and r.json()["error"]["code"] == "consent_required"
    st = web.get(f"/v1/privacy/status?conv_id={conv}", headers=BUYER).json()
    assert st["agreed"] is False and st["required"] and st["notice_version"] == notice.version()
    ok = web.post("/v1/privacy/consent", json={"conv_id": conv, "followups": True}, headers=BUYER)
    assert ok.status_code == 200
    script_simple(llm)
    assert say(web, conv).status_code == 200
    assert web.get(f"/v1/privacy/status?conv_id={conv}", headers=BUYER).json()["followups"] is True
    assert say(web, new_conv()).status_code == 403  # a new chat asks again


def test_the_notice_is_public(web):
    r = web.get("/v1/privacy/notice?lang=hinglish")
    assert r.status_code == 200 and r.json()["version"] == notice.version() and r.json()["points"]
    assert web.get("/v1/privacy/notice?lang=xx").status_code == 422


def test_asking_for_deletion_pauses_the_chat_and_cancelling_restores_it(web, llm, cleanup):  # noqa: F811
    conv = new_conv()
    cleanup["threads"].append((T, f"{T}:{conv}"))
    web.post("/v1/privacy/consent", json={"conv_id": conv}, headers=BUYER)
    script_simple(llm)
    say(web, conv)
    r = web.post("/v1/privacy/delete", json={"conv_id": conv}, headers=BUYER)
    assert r.status_code == 200 and r.json()["days"] == 30 and r.json()["requested"]
    blocked = say(web, conv)
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "deletion_pending"
    assert web.get(f"/v1/privacy/status?conv_id={conv}", headers=BUYER).json()["deletion"]["due_at"]
    assert web.post("/v1/privacy/consent", json={"conv_id": conv}, headers=BUYER).status_code == 409
    assert web.post("/v1/privacy/delete/cancel", json={"conv_id": conv}, headers=BUYER).json() == {
        "cancelled": True
    }
    script_simple(llm)
    assert say(web, conv).status_code == 200


def test_one_chat_cannot_ask_about_another_companys_chat(web, cleanup):  # noqa: F811
    conv = new_conv()
    web.post("/v1/privacy/delete", json={"conv_id": conv}, headers=BUYER)
    cleanup["threads"].append((T, f"{T}:{conv}"))
    other = web.get(
        f"/v1/privacy/status?conv_id={conv}", headers={"X-Site-Key": f"dev-site-key-{OTHER}"}
    ).json()
    assert other["deletion"] is None


def test_signing_up_needs_agreement_when_it_is_required(web, cleanup):  # noqa: F811
    b = body()
    cleanup["buyers"].append(b["email"])
    r = web.post("/v1/buyers/signup", json=b)
    assert r.status_code == 422 and r.json()["error"]["code"] == "privacy_consent_required"
    r = web.post("/v1/buyers/signup", json={**b, "accepted_privacy": True, "followups": True})
    assert r.status_code == 201


def test_a_signed_in_buyer_agrees_once_for_every_company(web, llm, cleanup):  # noqa: F811
    b = body(accepted_privacy=True)
    cleanup["buyers"].append(b["email"])
    token = web.post("/v1/buyers/signup", json=b).json()["token"]
    headers = {"X-Company": T, "X-Buyer-Token": token}
    conv = new_conv()
    cleanup["threads"].append((T, f"{T}:{conv}"))
    script_simple(llm)
    assert say(web, conv, headers=headers).status_code == 200  # no second question


def test_an_older_account_is_asked_to_agree_before_chatting(web, engine, llm, cleanup):  # noqa: F811
    b = body()
    cleanup["buyers"].append(b["email"])
    token = account_without_agreement(engine, b)
    headers = {"X-Company": T, "X-Buyer-Token": token}
    conv = new_conv()
    cleanup["threads"].append((T, f"{T}:{conv}"))
    assert say(web, conv, headers=headers).json()["error"]["code"] == "consent_required"
    assert (
        web.post(
            "/v1/privacy/consent", json={"conv_id": conv, "followups": False}, headers=headers
        ).status_code
        == 200
    )
    script_simple(llm)
    assert say(web, conv, headers=headers).status_code == 200


def account_without_agreement(engine, b) -> str:
    """An account made before the notice existed: it has no agreement on file."""
    from frontdesk.api.auth import sha256
    from frontdesk.api.buyers import hash_password

    token = "by_" + uuid.uuid4().hex
    with Session(engine) as s, s.begin():
        buyer = m.Buyer(
            email=b["email"],
            name=b["name"],
            phone="+919876543210",
            password_hash=hash_password(PASSWORD),
        )
        s.add(buyer)
        s.flush()
        s.add(
            m.BuyerSession(
                token_hash=sha256(token), buyer_id=buyer.id, expires_at=NOW + timedelta(days=30)
            )
        )
    return token


def test_account_deletion_needs_the_password_and_can_be_cancelled(web, cleanup):  # noqa: F811
    b = body(accepted_privacy=True)
    cleanup["buyers"].append(b["email"])
    token = {"X-Buyer-Token": web.post("/v1/buyers/signup", json=b).json()["token"]}
    assert (
        web.post(
            "/v1/privacy/account/delete", json={"password": "wrong-password"}, headers=token
        ).status_code
        == 403
    )
    assert web.post("/v1/privacy/account/delete", json={"password": PASSWORD}).status_code == 401
    r = web.post("/v1/privacy/account/delete", json={"password": PASSWORD}, headers=token)
    assert r.status_code == 200 and r.json()["days"] == 30
    assert web.get("/v1/privacy/account", headers=token).json()["deletion"]["scope"] == "account"
    assert web.post("/v1/privacy/account/cancel", headers=token).json() == {"cancelled": True}
    assert web.get("/v1/privacy/account", headers=token).json()["deletion"] is None


def test_staff_see_their_own_requests_and_can_erase_early(web, engine, cleanup):  # noqa: F811
    with Session(engine) as s, s.begin():
        mine, _ = make_chat(s, T)
        theirs, _ = make_chat(s, OTHER)
        request_chat(s, T, mine.thread_id, "buyer", NOW, CFG)
        request_chat(s, OTHER, theirs.thread_id, "buyer", NOW, CFG)
        mine_thread, theirs_thread, mine_id = mine.thread_id, theirs.thread_id, mine.id
    cleanup["threads"] += [(T, mine_thread), (OTHER, theirs_thread)]

    seen = web.get("/v1/staff/privacy", headers=staff_h()).json()
    ours = [r for r in seen["pending"] if r["lead"] and r["lead"]["id"] == mine_id]
    assert len(ours) == 1 and ours[0]["requested_by"] == "buyer" and seen["days"] == 30
    assert all(r["lead"]["name"] != "Priya" or r["lead"]["id"] == mine_id for r in seen["pending"])
    assert not any(theirs_thread in str(r) for r in seen["pending"])

    # the leads page flags it, and the export leaves the person out
    flagged = [
        x
        for x in web.get("/v1/staff/leads?limit=200", headers=staff_h()).json()["leads"]
        if x["id"] == mine_id
    ]
    assert flagged and flagged[0]["deletion_due"]
    assert "priya@example.com" not in web.get("/v1/staff/export/leads", headers=staff_h()).text

    rid = ours[0]["id"]
    assert web.post(f"/v1/staff/privacy/{rid}/erase", headers=staff_h(OTHER)).status_code == 404
    done = web.post(f"/v1/staff/privacy/{rid}/erase", headers=staff_h())
    assert (
        done.status_code == 200 and done.json()["erased"] and done.json()["removed"]["leads"] == 1
    )
    assert web.get(f"/v1/staff/leads/{mine_id}", headers=staff_h()).status_code == 404
    again = web.post(f"/v1/staff/privacy/{rid}/erase", headers=staff_h())
    assert again.status_code == 404
    hist = web.get("/v1/staff/privacy", headers=staff_h()).json()["done"]
    assert hist and hist[0]["lead"] is None and "Priya" not in str(hist)


def test_staff_can_start_a_request_for_a_buyer_who_asked_by_phone(web, engine, cleanup):  # noqa: F811
    with Session(engine) as s, s.begin():
        lead, _ = make_chat(s, T)
        lead_id, thread = lead.id, lead.thread_id
    cleanup["threads"].append((T, thread))
    r = web.post("/v1/staff/privacy/start", json={"lead_id": lead_id}, headers=staff_h())
    assert r.status_code == 200 and not r.json()["erased"]
    assert web.get(f"/v1/staff/leads/{lead_id}", headers=staff_h()).json()["lead"]["deletion_due"]
    assert (
        web.post(
            "/v1/staff/privacy/start", json={"lead_id": lead_id}, headers=staff_h(OTHER)
        ).status_code
        == 404
    )
    r = web.post(
        "/v1/staff/privacy/start", json={"lead_id": lead_id, "erase_now": True}, headers=staff_h()
    )
    assert (
        r.json()["erased"]
        and web.get(f"/v1/staff/leads/{lead_id}", headers=staff_h()).status_code == 404
    )


def test_privacy_staff_pages_need_a_staff_login(web):  # noqa: F811
    assert web.get("/v1/staff/privacy").status_code == 401
    assert web.post("/v1/staff/privacy/1/erase").status_code == 401
    assert web.post("/v1/staff/privacy/start", json={"lead_id": 1}).status_code == 401
