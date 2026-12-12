import csv
import io

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from frontdesk.api.app import create_app
from frontdesk.api.export_routes import safe_cell
from frontdesk.config import Settings, get_settings
from frontdesk.db import models as m
from frontdesk.engine.checkpointer import close_checkpointer, make_checkpointer
from frontdesk.engine.graph import Deps
from frontdesk.engine.llm import FakeLLM
from frontdesk.engine.service import Engine
from frontdesk.observability import RecordingTracer
from tests.conftest import NOW
from tests.test_api import OTHER, T, staff_h

pytestmark = pytest.mark.db


@pytest.fixture
def client(engine, seeded):
    saver = make_checkpointer(get_settings().test_database_url, max_size=2)
    d = Deps(lambda: Session(engine), FakeLLM(), lambda: NOW, tracer=RecordingTracer())
    yield TestClient(create_app(Engine(d, saver), Settings(_env_file=None)))
    close_checkpointer(saver)


def rows(resp) -> list[dict]:
    text = resp.content.decode("utf-8")
    assert text.startswith("\ufeff")  # Excel reads ₹ and Hindi correctly
    return list(csv.DictReader(io.StringIO(text.lstrip("\ufeff"))))


def test_formula_text_is_neutralised_but_phone_numbers_are_not():
    assert safe_cell('=HYPERLINK("http://evil","x")').startswith("'=")
    assert safe_cell("@SUM(A1)").startswith("'@")
    assert safe_cell("+cmd|' /C calc'!A0").startswith("'+")
    assert safe_cell("-2+3+cmd").startswith("'-")
    assert safe_cell("+91 98765 43210") == "+91 98765 43210"
    assert safe_cell("9876543210") == "9876543210"
    assert safe_cell(None) == "" and safe_cell("Aarav Sharma") == "Aarav Sharma"


def test_csv_has_the_company_leads_and_nobody_elses(client):
    r = client.get("/v1/staff/export/leads", headers=staff_h())
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert 'attachment; filename="leads-aarav_realty-' in r.headers["content-disposition"]
    assert r.headers["cache-control"] == "no-store"
    out = rows(r)
    assert len(out) >= 3
    assert {"id", "name", "phone", "email", "score", "band", "score_reasons", "status"} <= set(
        out[0]
    )
    other = rows(client.get("/v1/staff/export/leads", headers=staff_h(OTHER)))
    assert {x["id"] for x in out}.isdisjoint({x["id"] for x in other})


def test_crm_format_uses_import_friendly_column_names(client):
    out = rows(client.get("/v1/staff/export/leads?format=crm", headers=staff_h()))
    assert list(out[0])[:5] == ["First Name", "Last Name", "Email", "Phone Number", "Lead Status"]
    assert all(x["Lead Source"] == "RealtyDesk chat" and x["Last Name"] for x in out)


def test_filters_by_status_and_band(client):
    everyone = rows(client.get("/v1/staff/export/leads", headers=staff_h()))
    status = everyone[0]["status"]
    only = rows(client.get(f"/v1/staff/export/leads?status={status}", headers=staff_h()))
    assert only and all(x["status"] == status for x in only)
    hot = rows(client.get("/v1/staff/export/leads?band=hot", headers=staff_h()))
    assert all(x["band"] == "hot" for x in hot)
    assert client.get("/v1/staff/export/leads?band=lukewarm", headers=staff_h()).status_code == 422
    assert client.get("/v1/staff/export/leads?format=xml", headers=staff_h()).status_code == 422


def test_a_buyers_malicious_name_cannot_run_in_the_spreadsheet(client, engine):
    with Session(engine) as s, s.begin():
        s.add(m.Lead(tenant_id=T, thread_id=f"{T}:evil", name='=HYPERLINK("http://x","click")'))
    out = rows(client.get("/v1/staff/export/leads", headers=staff_h()))
    evil = next(x for x in out if "HYPERLINK" in x["name"])
    assert evil["name"].startswith("'=")
    crm = rows(client.get("/v1/staff/export/leads?format=crm", headers=staff_h()))
    assert all(not x["First Name"].startswith("=") for x in crm)


def test_export_needs_a_staff_login(client):
    assert client.get("/v1/staff/export/leads").status_code == 401
    assert (
        client.get(
            "/v1/staff/export/leads", headers={"X-Site-Key": f"dev-site-key-{T}"}
        ).status_code
        == 401
    )
