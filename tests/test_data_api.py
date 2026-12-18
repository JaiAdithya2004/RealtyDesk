"""Tenant management and the data routes the web app uses."""

import base64

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from frontdesk import tenants
from frontdesk.api.app import create_app
from frontdesk.config import Settings, get_settings
from frontdesk.db import models as m
from frontdesk.engine.checkpointer import close_checkpointer, make_checkpointer
from frontdesk.engine.deps import Deps
from frontdesk.engine.llm import FakeLLM
from frontdesk.engine.service import Engine
from frontdesk.rag.embeddings import HashEmbedder
from tests.conftest import NOW
from tests.test_api import BUYER, OTHER, T, staff_h

pytestmark = pytest.mark.db
NEW = "test_newfirm"
CSV = (
    "project_name,city,locality,unit_no,bhk,carpet_sqft,floor,price_inr,data_source\n"
    "Upload Park,Pune,Baner,U-1,2,950,3,85L,brochure\n"
)


def wipe(engine, tenant):
    with Session(engine) as s, s.begin():
        for model in (m.KbChunk, m.KbDocument, m.Slot, m.Unit, m.Project, m.StaffUser, m.Tenant):
            s.execute(delete(model).where(model.tenant_id == tenant))


@pytest.fixture
def firm(engine, seeded):
    """A brand-new tenant created the way an operator would, removed afterwards."""
    wipe(engine, NEW)
    with Session(engine) as s, s.begin():
        r = tenants.create_tenant(
            s, NEW, "New Firm", origins=["https://newfirm.example/"], staff=["Priya Shah"]
        )
    yield r
    wipe(engine, NEW)


@pytest.fixture
def api(engine, seeded):
    saver = make_checkpointer(get_settings().test_database_url, max_size=2)
    deps = Deps(lambda: Session(engine), FakeLLM(), lambda: NOW, embedder=HashEmbedder())
    yield TestClient(create_app(Engine(deps, saver), Settings(_env_file=None)))
    close_checkpointer(saver)


def creds(firm):
    _, token, _ = firm["staff"][0]
    return {"Authorization": f"Bearer {token}"}


def doc_body(text, name="brochure.md", **kw):
    return {"filename": name, "content_base64": base64.b64encode(text.encode()).decode(), **kw}


# ------------------------------------------------------------------ tenant admin
def test_new_tenant_secrets_work_and_only_hashes_are_stored(engine, api, firm):
    key, token = firm["site_key"], firm["staff"][0][1]
    assert key.startswith("pk_") and token.startswith("st_")
    with Session(engine) as s:
        t = s.get(m.Tenant, NEW)
        assert t.site_key_hash != key and t.allowed_origins == ["https://newfirm.example"]
        assert all(token != u.token_hash for u in s.scalars(select(m.StaffUser)))
    ok = api.get("/v1/site", headers={"X-Site-Key": key, "Origin": "https://newfirm.example"})
    assert ok.status_code == 200 and ok.json() == {"name": "New Firm", "sample_data": False}
    bad = api.get("/v1/site", headers={"X-Site-Key": key, "Origin": "https://evil.example"})
    assert bad.status_code == 403
    assert api.get("/v1/staff/me", headers=creds(firm)).json()["tenant_id"] == NEW


def test_disable_and_rotate_take_effect_immediately(engine, api, firm):
    staff_id = firm["staff"][0][0]
    with Session(engine) as s, s.begin():
        tenants.disable_staff(s, NEW, staff_id)
        new_key = tenants.rotate_site_key(s, NEW)
    assert api.get("/v1/staff/me", headers=creds(firm)).status_code == 401
    assert api.get("/v1/site", headers={"X-Site-Key": firm["site_key"]}).status_code == 401
    assert api.get("/v1/site", headers={"X-Site-Key": new_key}).status_code == 200


@pytest.mark.parametrize(
    "kwargs",
    [
        {"tenant_id": "Bad Id", "origins": []},
        {"tenant_id": "a:b", "origins": []},
        {"tenant_id": "okname", "origins": ["https://x.com/path"]},
        {"tenant_id": "okname", "origins": ["*"]},
        {"tenant_id": T, "origins": []},  # already exists
    ],
)
def test_invalid_tenant_input_is_refused(engine, seeded, kwargs):
    with Session(engine) as s, pytest.raises(tenants.TenantError):
        tenants.create_tenant(s, name="x", **kwargs)


# ------------------------------------------------------------------ inventory upload
def test_import_is_dry_run_by_default_then_applies(api, firm):
    h = creds(firm)
    dry = api.post("/v1/staff/inventory/import", json={"csv": CSV}, headers=h).json()
    assert dry["errors"] == 0 and dry["units"] == 1 and dry["applied"] is None
    assert api.get("/v1/staff/inventory", headers=h).json()["projects"] == []
    done = api.post("/v1/staff/inventory/import", json={"csv": CSV, "apply": True}, headers=h)
    assert done.json()["applied"]["units_created"] == 1
    projects = api.get("/v1/staff/inventory", headers=h).json()["projects"]
    assert [(p["name"], p["units"], p["available"]) for p in projects] == [("Upload Park", 1, 1)]
    others = api.get("/v1/staff/inventory", headers=staff_h(OTHER)).json()["projects"]
    assert "Upload Park" not in {p["name"] for p in others}


def test_import_with_errors_reports_them_and_refuses_to_apply(api, firm):
    bad = CSV.replace(",2,950,", ",9,950,")
    r = api.post("/v1/staff/inventory/import", json={"csv": bad}, headers=creds(firm)).json()
    assert r["errors"] == 1 and r["issues"][0]["line"] == 2
    again = api.post(
        "/v1/staff/inventory/import", json={"csv": bad, "apply": True}, headers=creds(firm)
    )
    assert again.status_code == 422 and again.json()["error"]["code"] == "file_has_errors"


# ------------------------------------------------------------------- document upload
def test_document_check_then_index_is_tenant_scoped(api, firm):
    h = creds(firm)
    text = "# Upload Park\n## Amenities\nRooftop yoga deck and a swimming pool."
    check = api.post("/v1/staff/documents", json=doc_body(text), headers=h).json()
    assert check["sections"] == 1 and check["indexed"] is None
    assert api.get("/v1/staff/documents", headers=h).json()["documents"] == []
    done = api.post("/v1/staff/documents", json=doc_body(text, apply=True), headers=h).json()
    assert done["indexed"]["chunks"] >= 1
    mine = api.get("/v1/staff/documents", headers=h).json()["documents"]
    assert [d["title"] for d in mine] == ["Upload Park"]
    theirs = api.get("/v1/staff/documents", headers=staff_h(OTHER)).json()["documents"]
    assert "Upload Park" not in {d["title"] for d in theirs}


@pytest.mark.security
def test_uploads_reject_bad_types_paths_and_encoding(api, firm):
    h = creds(firm)
    exe = api.post("/v1/staff/documents", json=doc_body("x", name="a.exe"), headers=h)
    assert exe.status_code == 415
    bad64 = api.post(
        "/v1/staff/documents", json={"filename": "a.md", "content_base64": "!!!"}, headers=h
    )
    assert bad64.status_code == 400
    sneaky = doc_body("# T\nsome text here", name="../../etc/passwd.md")
    r = api.post("/v1/staff/documents", json=sneaky, headers=h)
    assert r.status_code == 200 and r.json()["title"] == "T"  # only the file name is used


@pytest.mark.security
@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/v1/staff/inventory"),
        ("get", "/v1/staff/documents"),
        ("post", "/v1/staff/inventory/import"),
        ("post", "/v1/staff/documents"),
    ],
)
def test_staff_data_routes_need_a_staff_token(api, method, path):
    assert getattr(api, method)(path, headers=BUYER).status_code == 401
