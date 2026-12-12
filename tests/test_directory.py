import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session

from frontdesk.db.models import Tenant
from tests.test_api import OTHER, T, client, llm, make_client, new_conv, say, tracer  # noqa: F401
from tests.test_buyers import signed_in
from tests.test_engine import script_simple

pytestmark = pytest.mark.db
ORIGIN = "http://localhost:3000"


def set_listed(engine, tenant_id, value):
    with Session(engine) as s:
        s.execute(update(Tenant).where(Tenant.tenant_id == tenant_id).values(listed=value))
        s.commit()


@pytest.fixture
def unlisted_broker(engine, seeded):
    set_listed(engine, OTHER, False)
    yield
    set_listed(engine, OTHER, True)


def test_directory_needs_no_key_and_shows_only_public_facts(client):  # noqa: F811
    r = client.get("/v1/directory")
    assert r.status_code == 200
    companies = {c["id"]: c for c in r.json()["companies"]}
    assert {T, OTHER} <= set(companies)
    project = companies[T]["projects"][0]
    assert project["name"] and project["bhk"]
    for private in ("sales@aaravrealty.example", "token", "phone", "site_key"):
        assert private not in r.text


def test_unlisted_companies_are_hidden_and_cannot_be_chatted_by_name(
    client,  # noqa: F811
    unlisted_broker,
):
    assert OTHER not in {c["id"] for c in client.get("/v1/directory").json()["companies"]}
    r = say(client, new_conv(), headers={"X-Company": OTHER, "Origin": ORIGIN})
    assert r.status_code == 401


def test_a_listed_company_can_be_chatted_by_name(client, llm):  # noqa: F811
    script_simple(llm)
    h = {"X-Company": T, "Origin": ORIGIN, **signed_in(client)}
    assert say(client, new_conv(), headers=h).status_code == 200
    assert client.get("/v1/site", headers=h).json()["name"].startswith("Aarav")


def test_choosing_by_name_still_enforces_the_origin_list(client, llm):  # noqa: F811
    r = say(client, new_conv(), headers={"X-Company": T, "Origin": "https://evil.example"})
    assert r.status_code == 403
    assert llm.calls == []
