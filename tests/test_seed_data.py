from collections import Counter
from datetime import timedelta

from frontdesk.seed.data import PROJECTS, TENANTS, build_dataset
from tests.conftest import NOW

LIMIT = {t["tenant_id"]: t["staleness_hours"] for t in TENANTS}


def test_deterministic():
    assert build_dataset(NOW).units == build_dataset(NOW).units
    assert build_dataset(NOW, seed=1).units != build_dataset(NOW, seed=2).units


def test_counts(dataset):
    assert len(dataset.tenants) == 2
    assert len(dataset.projects) == len(PROJECTS) == 5
    assert len(dataset.units) == sum(p.n_units for p in PROJECTS)
    assert len(dataset.slots) == len(PROJECTS) * 14 * 3


def test_every_row_has_a_known_tenant(dataset):
    known = {t["tenant_id"] for t in dataset.tenants}
    for rows in (dataset.projects, dataset.units, dataset.slots, dataset.leads):
        assert {r["tenant_id"] for r in rows} <= known


def test_unit_numbers_unique_per_project(dataset):
    c = Counter((u["tenant_id"], u["project_name"], u["unit_no"]) for u in dataset.units)
    assert max(c.values()) == 1


def test_prices_are_plausible_inr(dataset):
    for u in dataset.units:
        assert 3_000_000 <= u["price_inr"] <= 80_000_000, u
        assert u["price_inr"] % 50_000 == 0


def test_some_but_not_most_units_are_stale(dataset):
    for p in PROJECTS:
        units = [u for u in dataset.units if u["project_name"] == p.name]
        limit = timedelta(hours=LIMIT[p.tenant_id])
        stale = [u for u in units if NOW - u["as_of"] > limit]
        assert 2 <= len(stale) <= len(units) * 0.4, (p.name, len(stale))


def test_lakeview_slots_all_stale_and_no_rera(dataset):
    slots = [s for s in dataset.slots if s["project_name"] == "Lakeview Residences"]
    assert slots and all(NOW - s["as_of"] > timedelta(hours=24) for s in slots)
    proj = next(p for p in dataset.projects if p["name"] == "Lakeview Residences")
    assert proj["rera_id"] is None


def test_rera_ids_are_visibly_fake(dataset):
    for p in dataset.projects:
        assert p["rera_id"] is None or p["rera_id"].startswith("DEMO-RERA-")


def test_slots_are_future_and_ordered(dataset):
    for s in dataset.slots:
        assert s["starts_at"] > NOW and s["ends_at"] > s["starts_at"]


def test_every_booked_slot_has_a_confirmed_visit(dataset):
    booked = {
        (s["tenant_id"], s["project_name"], s["starts_at"])
        for s in dataset.slots
        if s["status"] == "booked"
    }
    visits = {(v["tenant_id"], v["project_name"], v["slot_starts_at"]) for v in dataset.visits}
    assert booked == visits


def test_visit_lead_belongs_to_same_tenant(dataset):
    tenant_of = {lead["thread_id"]: lead["tenant_id"] for lead in dataset.leads}
    assert all(tenant_of[v["lead_thread"]] == v["tenant_id"] for v in dataset.visits)
