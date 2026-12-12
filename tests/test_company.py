"""Home screen, company profile and manual listing entry."""

from datetime import timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from frontdesk.db import models as m
from tests.conftest import NOW
from tests.test_api import OTHER, T, staff_h
from tests.test_data_api import api, creds, firm  # noqa: F401

pytestmark = pytest.mark.db

PROFILE = {
    "name": "New Firm Homes",
    "description": "Flats in Baner.",
    "city": "Pune",
    "phone": "+91 98765 43210",
    "alert_email": "sales@newfirm.example",
}
PROJECT = {"name": "Maple Court", "city": "Pune", "locality": "Baner"}
HOME = {"unit_no": "A-101", "bhk": 2, "carpet_sqft": 900, "floor": 1, "price": "85L"}


@pytest.fixture
def auth(firm):  # noqa: F811
    return creds(firm)


def add_project(api, auth, **over):  # noqa: F811
    return api.post("/v1/staff/projects", json={**PROJECT, **over}, headers=auth)


def add_home(api, auth, project_id, **over):  # noqa: F811
    return api.post(f"/v1/staff/projects/{project_id}/units", json={**HOME, **over}, headers=auth)


def overview(api, auth):  # noqa: F811
    return api.get("/v1/staff/overview", headers=auth).json()


def test_every_route_needs_a_staff_token(api):  # noqa: F811
    for path in ("/v1/staff/overview", "/v1/staff/company", "/v1/staff/listings"):
        assert api.get(path).status_code == 401
    assert api.post("/v1/staff/company", json=PROFILE).status_code == 401
    assert api.post("/v1/staff/projects", json=PROJECT).status_code == 401
    assert api.post("/v1/staff/units/1", json={"status": "sold"}).status_code == 401


def test_a_new_company_goes_from_empty_to_set_up(api, auth):  # noqa: F811
    start = overview(api, auth)
    assert start["setup"] == {
        "profile": False,
        "alert_email": False,
        "listings": False,
        "documents": False,
        "listed": False,
    }
    assert start["counts"]["available_homes"] == 0

    saved = api.post("/v1/staff/company", json=PROFILE, headers=auth)
    assert saved.status_code == 200 and saved.json()["alert_email"] == "sales@newfirm.example"
    project = add_project(api, auth)
    assert project.status_code == 201
    home = add_home(api, auth, project.json()["id"])
    assert home.status_code == 201 and home.json()["price_inr"] == 8_500_000

    done = overview(api, auth)
    assert done["company"] == "New Firm Homes"
    assert done["setup"]["profile"] and done["setup"]["alert_email"] and done["setup"]["listings"]
    assert done["counts"]["available_homes"] == 1 and done["counts"]["stale_prices"] == 0
    # saving a profile never puts a company in the public directory
    assert done["listed"] is False


def test_a_new_project_gets_visit_times(api, auth, engine):  # noqa: F811
    pid = add_project(api, auth).json()["id"]
    with Session(engine) as s:
        slots = s.scalars(select(m.Slot).where(m.Slot.project_id == pid)).all()
    assert len(slots) == 42 and all(x.starts_at > NOW for x in slots)


@pytest.mark.parametrize(
    "change",
    [
        {"alert_email": "not-an-email"},
        {"alert_email": "a@x.com, b@y.com"},
        {"phone": "call me"},
        {"name": "   "},
        {"description": "x" * 501},
    ],
)
def test_bad_profile_values_are_refused(api, auth, change):  # noqa: F811
    r = api.post("/v1/staff/company", json={**PROFILE, **change}, headers=auth)
    assert r.status_code == 422


def test_a_company_name_cannot_carry_line_breaks(api, auth):  # noqa: F811
    r = api.post("/v1/staff/company", json={**PROFILE, "name": "Firm\r\nBcc: x@y.z"}, headers=auth)
    assert r.json()["name"] == "Firm Bcc: x@y.z"


@pytest.mark.parametrize(
    "change",
    [{"bhk": 9}, {"carpet_sqft": 5}, {"price": "cheap"}, {"price": "0"}, {"facing": "up"}],
)
def test_a_home_follows_the_importer_limits(api, auth, change):  # noqa: F811
    pid = add_project(api, auth).json()["id"]
    assert add_home(api, auth, pid, **change).status_code == 422


def test_duplicates_are_refused(api, auth):  # noqa: F811
    pid = add_project(api, auth).json()["id"]
    assert add_project(api, auth, name="maple court").status_code == 409
    assert add_home(api, auth, pid).status_code == 201
    assert add_home(api, auth, pid).status_code == 409


def test_price_and_status_can_be_changed(api, auth):  # noqa: F811
    pid = add_project(api, auth).json()["id"]
    uid = add_home(api, auth, pid).json()["id"]
    r = api.post(f"/v1/staff/units/{uid}", json={"price": "1.2 Cr"}, headers=auth)
    assert r.json()["price_inr"] == 12_000_000
    r = api.post(f"/v1/staff/units/{uid}", json={"status": "sold"}, headers=auth)
    assert r.json()["status"] == "sold"
    assert overview(api, auth)["counts"]["available_homes"] == 0
    assert api.post(f"/v1/staff/units/{uid}", json={}, headers=auth).status_code == 422
    held = api.post(f"/v1/staff/units/{uid}", json={"status": "held"}, headers=auth)
    assert held.status_code == 422


def test_a_home_held_for_a_visit_keeps_its_status(api, auth, engine):  # noqa: F811
    pid = add_project(api, auth).json()["id"]
    uid = add_home(api, auth, pid).json()["id"]
    with Session(engine) as s, s.begin():
        s.execute(update(m.Unit).where(m.Unit.id == uid).values(status="held"))
    r = api.post(f"/v1/staff/units/{uid}", json={"status": "sold"}, headers=auth)
    assert r.status_code == 409 and r.json()["error"]["code"] == "unit_held"


def test_old_prices_are_flagged_until_confirmed(api, auth, engine):  # noqa: F811
    pid = add_project(api, auth).json()["id"]
    uid = add_home(api, auth, pid).json()["id"]
    with Session(engine) as s, s.begin():
        s.execute(update(m.Unit).where(m.Unit.id == uid).values(as_of=NOW - timedelta(days=3)))
    assert overview(api, auth)["counts"]["stale_prices"] == 1
    listing = api.get("/v1/staff/listings", headers=auth).json()["projects"][0]
    assert listing["units"][0]["stale"] is True

    r = api.post(f"/v1/staff/projects/{pid}/confirm-prices", headers=auth, json={})
    assert r.json() == {"confirmed": 1}
    assert overview(api, auth)["counts"]["stale_prices"] == 0


def test_another_companys_listings_cannot_be_seen_or_changed(api, auth, engine):  # noqa: F811
    with Session(engine) as s:
        theirs = s.scalars(select(m.Unit).where(m.Unit.tenant_id == T).limit(1)).one()
        uid, pid, price = theirs.id, theirs.project_id, theirs.price_inr
    assert api.post(f"/v1/staff/units/{uid}", json={"price": "1L"}, headers=auth).status_code == 404
    assert add_home(api, auth, pid).status_code == 404
    assert api.post(f"/v1/staff/projects/{pid}", json=PROJECT, headers=auth).status_code == 404
    r = api.post(f"/v1/staff/projects/{pid}/confirm-prices", headers=auth, json={})
    assert r.status_code == 404
    assert api.get("/v1/staff/listings", headers=auth).json() == {"projects": []}
    with Session(engine) as s:
        assert s.scalar(select(m.Unit.price_inr).where(m.Unit.id == uid)) == price


def test_overview_counts_only_this_company(api, auth):  # noqa: F811
    demo = api.get("/v1/staff/overview", headers=staff_h(T)).json()
    other = api.get("/v1/staff/overview", headers=staff_h(OTHER)).json()
    assert demo["company"] != other["company"]
    assert demo["counts"]["available_homes"] > 0
    assert overview(api, auth)["counts"]["available_homes"] == 0
