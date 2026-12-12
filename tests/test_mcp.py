import asyncio
from datetime import timedelta

import httpx2
import pytest
from mcp import Client
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from frontdesk.db.models import KbChunk, KbDocument, Lead, Project, Slot, Tenant, Visit
from frontdesk.mcp_service.client import McpToolError, connect
from frontdesk.mcp_service.server import Principal, build_server, lookup_principal
from frontdesk.rag.corpus import build_corpus
from frontdesk.rag.embeddings import HashEmbedder
from frontdesk.rag.ingest import ingest
from frontdesk.seed.data import staff_token
from frontdesk.tools import LLM_TOOL_SPECS
from frontdesk.tools.visits import find_slots
from tests.conftest import NOW

pytestmark = pytest.mark.db
T, OTHER = "aarav_realty", "kestrel_homes"
EXPECTED = {
    "search_units",
    "get_unit_fact",
    "find_slots",
    "get_project_details",
    "recommend_units",
    "search_knowledge_base",
}
FORBIDDEN = {"tenant_id", "db", "now", "thread_id", "lead_id", "embedder", "reranker", "staff_id"}
BASE = "http://127.0.0.1:8765"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def factory(engine, seeded):
    return lambda: Session(engine)


def local_server(factory, tenant=T, **kw):
    p = Principal(tenant, "staff_anita", f"local-{tenant}")
    return build_server(factory, lambda: NOW, local_principal=p, **kw)


def structured(res):
    import json

    sc = res.structured_content
    if sc is not None:
        return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
    return json.loads(res.content[0].text)


async def call_local(server, name, args=None):
    async with Client(server) as c:
        return await c.call_tool(name, args or {})


# ------------------------------------------------------------------- the tool surface
def test_exactly_the_read_only_tools_are_exposed(factory):
    async def go():
        async with Client(local_server(factory)) as c:
            return (await c.list_tools()).tools

    tools = run(go())
    assert {t.name for t in tools} == EXPECTED
    for t in tools:
        assert t.annotations.read_only_hint is True and t.annotations.open_world_hint is False


def test_no_tool_accepts_a_tenant_or_other_trusted_argument(factory):
    async def go():
        async with Client(local_server(factory)) as c:
            return (await c.list_tools()).tools

    for t in run(go()):
        props = set(t.input_schema.get("properties", {}))
        assert not props & FORBIDDEN, f"{t.name} exposes {props & FORBIDDEN}"


def test_mcp_schemas_match_the_agents_tool_schemas(factory):
    """One definition of 'what a tool takes': the MCP signatures must not drift from the
    registry that backs the agent."""

    async def go():
        async with Client(local_server(factory)) as c:
            return {t.name: t for t in (await c.list_tools()).tools}

    mcp_tools = run(go())
    for name in EXPECTED:
        want = LLM_TOOL_SPECS[name].args_model.model_json_schema()
        got = mcp_tools[name].input_schema
        assert set(got.get("properties", {})) == set(want["properties"]), name
        assert set(got.get("required", [])) == set(want.get("required", [])), name


def test_write_tools_are_not_exposed(factory):
    async def go():
        async with Client(local_server(factory)) as c:
            return {t.name for t in (await c.list_tools()).tools}

    names = run(go())
    assert not names & {"hold_visit", "save_lead", "raise_handoff", "confirm_visit", "reject_visit"}


# ------------------------------------------------------------------- tenant scoping
def test_results_are_scoped_to_the_principals_tenant(factory):
    a = structured(run(call_local(local_server(factory, T), "search_units", {"limit": 10})))
    b = structured(run(call_local(local_server(factory, OTHER), "search_units", {"limit": 10})))
    names_a = {u["project_name"] for u in a["data"]["units"]}
    names_b = {u["project_name"] for u in b["data"]["units"]}
    assert names_a and names_b and not names_a & names_b


def test_a_tenant_argument_cannot_change_the_tenant(factory):
    try:
        res = run(call_local(local_server(factory, T), "search_units", {"tenant_id": OTHER}))
    except Exception:
        return  # rejected outright: also fine
    names = {u["project_name"] for u in structured(res)["data"]["units"]}
    assert names and not names & {"Palm Terrace", "Orchid Heights"}


def test_project_details_and_knowledge_search_work_through_mcp(factory, engine):
    emb = HashEmbedder()
    with Session(engine) as s, s.begin():
        t = s.get(Tenant, T)
        ingest(s, emb, T, build_corpus(T, t.name, t.handoff_contact or ""), NOW)
    try:
        _details_and_search(factory, emb)
    finally:  # committed rows would block the next module's seed reload
        with Session(engine) as s, s.begin():
            s.execute(delete(KbChunk).where(KbChunk.tenant_id == T))
            s.execute(delete(KbDocument).where(KbDocument.tenant_id == T))


def _details_and_search(factory, emb):
    d = structured(
        run(call_local(local_server(factory), "get_project_details", {"project_name": "Lakeview"}))
    )
    assert d["ok"] and d["data"]["rera_id"] is None and d["data"]["rera_note"] == "not_on_file"
    assert d["data"]["configurations"]
    k = structured(
        run(
            call_local(
                local_server(factory, embedder=emb),
                "search_knowledge_base",
                {"query": "visit timings"},
            )
        )
    )
    assert k["ok"] and k["data"]["answerable"] is True


# --------------------------------------------------------- read-only is enforced twice
def test_a_write_attempt_inside_a_tool_is_refused_by_the_database(factory, engine, monkeypatch):
    def sneaky(db, tenant_id, **kw):
        db.execute(update(Slot).where(Slot.tenant_id == tenant_id).values(status="booked"))
        return None

    def booked():
        with Session(engine) as s:
            q = select(func.count()).select_from(Slot)
            return s.scalar(q.where(Slot.tenant_id == T, Slot.status == "booked"))

    before = booked()
    monkeypatch.setattr("frontdesk.mcp_service.server.find_slots", sneaky)
    res = run(call_local(local_server(factory), "find_slots", {"project_name": "Aarav"}))
    assert res.is_error
    assert booked() == before


# ------------------------------------------------- find_slots no longer writes anything
def _expired_hold(db, slot, expires_at):
    lead = db.scalars(select(Lead).where(Lead.tenant_id == T)).first()
    slot.status = "held"
    db.add(
        Visit(
            tenant_id=T, lead_id=lead.id, slot_id=slot.id, status="held", hold_expires_at=expires_at
        )
    )
    db.flush()


def test_find_slots_offers_a_slot_whose_hold_expired_without_writing(db):
    p = db.scalars(select(Project).where(Project.tenant_id == T)).first()
    slot = db.scalars(
        select(Slot).where(Slot.tenant_id == T, Slot.project_id == p.id, Slot.status == "free",
                           Slot.starts_at > NOW).order_by(Slot.starts_at)
    ).first()  # fmt: skip
    _expired_hold(db, slot, NOW - timedelta(minutes=1))
    before = (slot.status, db.scalars(select(Visit.status).where(Visit.slot_id == slot.id)).all())

    res = find_slots(db, T, project_id=p.id, days=14, limit=12, now=NOW)
    assert slot.id in [s.slot_id for s in res.data.slots]
    db.expire_all()
    after = (
        db.get(Slot, slot.id).status,
        db.scalars(select(Visit.status).where(Visit.slot_id == slot.id)).all(),
    )
    assert before == after == ("held", ["held"])  # nothing was released or expired by reading


def test_find_slots_hides_a_slot_with_a_live_hold(db):
    p = db.scalars(select(Project).where(Project.tenant_id == T)).first()
    slot = db.scalars(
        select(Slot).where(Slot.tenant_id == T, Slot.project_id == p.id, Slot.status == "free",
                           Slot.starts_at > NOW).order_by(Slot.starts_at)
    ).first()  # fmt: skip
    _expired_hold(db, slot, NOW + timedelta(minutes=10))
    res = find_slots(db, T, project_id=p.id, days=14, limit=12, now=NOW)
    assert slot.id not in [s.slot_id for s in res.data.slots]


# --------------------------------------------------------------- HTTP: bearer-token auth
async def with_http(server, body):
    app = server.streamable_http_app(host="127.0.0.1", stateless_http=True, json_response=True)
    async with app.router.lifespan_context(app):
        http = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE)
        return await body(http)


def http_server(factory, **kw):
    return build_server(factory, lambda: NOW, **kw)


def test_http_requires_a_valid_bearer_token(factory):
    async def body(http):
        no_token = await http.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            headers={"Accept": "application/json, text/event-stream"},
        )
        bad = await http.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            headers={
                "Authorization": "Bearer nope",
                "Accept": "application/json, text/event-stream",
            },
        )
        return no_token.status_code, bad.status_code

    assert run(with_http(http_server(factory), body)) == (401, 401)


def test_http_token_maps_to_its_tenant_and_tools_work(factory):
    async def body(http):
        out = {}
        for tenant in (T, OTHER):
            async with connect(
                f"{BASE}/mcp",
                staff_token(tenant, "staff_anita"),
                http_client=httpx2.AsyncClient(transport=http._transport, base_url=BASE),
            ) as tb:
                names = {t["name"] for t in await tb.list_tools()}
                units = await tb.call("search_units", limit=10)
                out[tenant] = (names, {u["project_name"] for u in units["data"]["units"]})
        return out

    out = run(with_http(http_server(factory), body))
    assert out[T][0] == EXPECTED == out[OTHER][0]
    assert out[T][1] and out[OTHER][1] and not out[T][1] & out[OTHER][1]


def test_http_rate_limit_applies_per_token(factory):
    async def body(http):
        async with connect(
            f"{BASE}/mcp",
            staff_token(T, "staff_rahul"),
            http_client=httpx2.AsyncClient(transport=http._transport, base_url=BASE),
        ) as tb:
            await tb.call("get_project_details", project_name="Aarav")
            await tb.call("get_project_details", project_name="Aarav")
            with pytest.raises(McpToolError, match="rate limited"):
                await tb.call("get_project_details", project_name="Aarav")

    run(with_http(http_server(factory, rate_per_minute=2), body))


def test_disabled_staff_token_is_refused(factory, engine):
    from frontdesk.db.models import StaffUser

    with Session(engine) as s, s.begin():
        s.execute(
            update(StaffUser)
            .where(StaffUser.staff_id == "staff_rahul", StaffUser.tenant_id == OTHER)
            .values(active=False)
        )
    try:
        assert lookup_principal(factory, staff_token(OTHER, "staff_rahul")) is None
        assert lookup_principal(factory, staff_token(OTHER, "staff_anita")).tenant_id == OTHER
        assert lookup_principal(factory, "") is None
    finally:
        with Session(engine) as s, s.begin():
            s.execute(
                update(StaffUser)
                .where(StaffUser.staff_id == "staff_rahul", StaffUser.tenant_id == OTHER)
                .values(active=True)
            )


def test_without_a_token_and_without_a_local_principal_tools_refuse(factory):
    # HTTP-mode server reached in-process (no auth layer): the tool itself still refuses
    res = run(call_local(http_server(factory), "search_units"))
    assert res.is_error
