import pytest
from sqlalchemy import select

from frontdesk.db.models import Lead, Unit
from frontdesk.tools import LLM_TOOL_SPECS, call_tool
from tests.conftest import NOW

pytestmark = pytest.mark.db
T = "aarav_realty"


def run(db, name, args, ctx=None):
    return call_tool(name, args, db=db, tenant_id=T, now=NOW, ctx=ctx or {})


def test_every_spec_exposes_a_json_schema_without_injected_params():
    for spec in LLM_TOOL_SPECS.values():
        props = spec.schema()["input_schema"]["properties"]
        assert not {"tenant_id", "db", "now", "thread_id", "lead_id"} & set(props), spec.name


def test_model_cannot_override_tenant(db):
    res, dropped = run(db, "search_units", {"tenant_id": "kestrel_homes", "limit": 10})
    assert dropped == ["tenant_id"]
    assert res.ok and {u.city for u in res.data.units} <= {"Gurgaon", "Pune", "Hyderabad"}


def test_model_cannot_pick_the_lead(db):
    other = db.scalar(select(Lead.id).where(Lead.tenant_id == "kestrel_homes"))
    res, dropped = run(db, "hold_visit", {"slot_id": 1, "lead_id": other}, ctx={"lead_id": None})
    assert dropped == ["lead_id"] and res.error_code == "lead_required"


def test_invalid_and_unknown_arguments(db):
    assert run(db, "search_units", {"bhk": 99})[0].error_code == "invalid_arguments"
    assert run(db, "search_units", {"colour": "red"})[0].error_code == "invalid_arguments"
    assert run(db, "get_unit_fact", {})[0].error_code == "invalid_arguments"
    assert run(db, "drop_tables", {})[0].error_code == "unknown_tool"
    assert (
        run(db, "confirm_visit", {"visit_id": 1, "approved_by": "me"})[0].error_code
        == "unknown_tool"
    )


def test_valid_call_runs(db):
    uid = db.scalar(select(Unit.id).where(Unit.tenant_id == T))
    res, dropped = run(db, "get_unit_fact", {"unit_id": uid, "field": "price_inr"})
    assert res.ok and not dropped
