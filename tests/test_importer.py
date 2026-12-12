from datetime import date

import pytest
from sqlalchemy import func, select

from frontdesk.db import models as m
from frontdesk.importer.inventory import apply_inventory, parse_date, parse_inventory, parse_price
from tests.conftest import NOW

HEAD = (
    "project_name,city,locality,rera_id,possession_date,unit_no,bhk,carpet_sqft,floor,facing,"
    "price_inr,status,data_source\n"
)
TODAY = date(2026, 12, 10)
T, OTHER = "aarav_realty", "kestrel_homes"


def parse(*rows, source=None):
    return parse_inventory(HEAD + "\n".join(rows) + "\n", today=TODAY, default_source=source)


GOOD = 'Zen Park,Pune,Baner,,Dec 2027,A-1,2,950,3,ne,"85,00,000",open,brochure'


# ------------------------------------------------------------------ field parsers
@pytest.mark.parametrize(
    "raw,want",
    [("8500000", 8_500_000), ("85,00,000", 8_500_000), ("₹85 L", 8_500_000), ("1.2 Cr", 12_000_000),
     ("85", None), ("abc", None), ("85 L to 90 L", None)],
)  # fmt: skip
def test_parse_price(raw, want):
    assert parse_price(raw) == want


def test_parse_date_formats():
    assert parse_date("2027-12-31") == date(2027, 12, 31)
    assert parse_date("31/12/2027") == date(2027, 12, 31)
    assert parse_date("Dec 2027") == date(2027, 12, 31)  # month only -> month end
    assert parse_date("soon") is None


# -------------------------------------------------------------------- validation
def test_clean_row_is_normalised_and_nothing_invented():
    p = parse(GOOD)
    assert not p.errors
    u = p.units[0]
    assert (u.price_inr, u.facing, u.status, u.bhk) == (8_500_000, "North-East", "available", 2)
    proj = p.projects["Zen Park"]
    assert proj.rera_id is None and proj.possession_date == date(2027, 12, 31)
    assert any("not on file" in w.message for w in p.warnings)


def test_missing_columns_and_missing_source_are_file_level_errors():
    p = parse_inventory("project_name,city\nA,B\n", today=TODAY)
    assert {i.field for i in p.errors} >= {"locality", "unit_no", "price_inr", "data_source"}
    assert not p.units


def test_bad_rows_are_rejected_individually_with_line_numbers():
    p = parse(
        GOOD,
        "Zen Park,Pune,Baner,,Dec 2027,A-2,9,950,3,ne,85L,available,brochure",  # bhk 9
        "Zen Park,Pune,Baner,,Dec 2027,A-3,2,950,3,ne,85,available,brochure",  # price ambiguous
        "Zen Park,Pune,Baner,,Dec 2027,,2,950,3,ne,85L,available,brochure",  # no unit_no
        "Zen Park,Pune,Baner,,Dec 2027,A-4,2,950,3,ne,85L,flying,brochure",  # bad status
        "Zen Park,Pune,Baner,,Dec 2027,A-1,2,950,3,ne,85L,available,brochure",  # duplicate
    )
    bad_lines = {i.line for i in p.errors}
    assert bad_lines == {3, 4, 5, 6, 7}
    assert [u.unit_no for u in p.units] == ["A-1"]


def test_project_level_conflicts_are_errors():
    p = parse(GOOD, "Zen Park,Mumbai,Baner,,Dec 2027,A-2,2,950,3,ne,85L,available,brochure")
    assert any(i.field == "city" and "conflicts" in i.message for i in p.errors)


def test_warnings_for_implausible_but_possible_data():
    p = parse(
        "Zen Park,Pune,Baner,P1,2020-01-01,A-1,2,950,3,xx,85,00,000,available,rera_public".replace(
            "85,00,000", '"85,00,000"'
        ),
        'Zen Park,Pune,Baner,P1,2020-01-01,A-2,2,950,3,east,"50,000",available,brochure',
    )
    msgs = " | ".join(w.message for w in p.warnings)
    assert "does not publish unit prices" in msgs  # rera_public tag on a price
    assert "unrecognised facing" in msgs
    assert "in the past" in msgs
    assert "looks wrong" in msgs  # ₹5/sq ft
    assert "RERA registration" in msgs  # 'P1' too short


def test_default_source_fills_missing_column_only_when_given():
    rows = "Zen Park,Pune,Baner,,Dec 2027,A-1,2,950,3,east,85L,available"
    h = HEAD.rsplit(",data_source", 1)[0] + "\n"
    assert parse_inventory(h + rows, today=TODAY).errors
    ok = parse_inventory(h + rows, today=TODAY, default_source="sample_illustrative")
    assert not ok.errors and ok.units[0].data_source == "sample_illustrative"


# ------------------------------------------------------------------------ apply
pytestmark_db = pytest.mark.db


def counts(db, tenant):
    return (
        db.scalar(select(func.count()).select_from(m.Project).where(m.Project.tenant_id == tenant)),
        db.scalar(select(func.count()).select_from(m.Unit).where(m.Unit.tenant_id == tenant)),
    )


@pytest.mark.db
def test_apply_creates_updates_is_idempotent_and_tenant_scoped(db):
    before_other = counts(db, OTHER)
    p = parse(GOOD, "Zen Park,Pune,Baner,,Dec 2027,A-2,3,1300,4,east,1.2 Cr,sold,brochure")
    s1 = apply_inventory(db, T, p, NOW, with_slots=True)
    assert (s1.projects_created, s1.units_created, s1.slots_created) == (1, 2, 42)
    zen = db.scalars(
        select(m.Project).where(m.Project.tenant_id == T, m.Project.name == "Zen Park")
    ).one()
    assert zen.data_source == "brochure" and zen.rera_id is None

    s2 = apply_inventory(db, T, p, NOW, with_slots=True)  # same file again
    assert (s2.projects_created, s2.units_created, s2.units_unchanged, s2.slots_created) == (
        0,
        0,
        2,
        0,
    )

    p3 = parse(GOOD.replace('"85,00,000"', '"90,00,000"'))  # price change only
    s3 = apply_inventory(db, T, p3, NOW)
    assert s3.units_updated == 1 and s3.missing_from_file == 1  # A-2 absent from this file: kept
    unit = db.scalars(select(m.Unit).where(m.Unit.tenant_id == T, m.Unit.unit_no == "A-1")).one()
    assert unit.price_inr == 9_000_000
    assert counts(db, OTHER) == before_other  # other tenant untouched


@pytest.mark.db
def test_import_cannot_free_a_unit_the_system_is_holding(db):
    apply_inventory(db, T, parse(GOOD), NOW)
    u = db.scalars(select(m.Unit).where(m.Unit.tenant_id == T, m.Unit.unit_no == "A-1")).one()
    u.status = "held"
    db.flush()
    s = apply_inventory(db, T, parse(GOOD), NOW)  # file says available
    db.refresh(u)
    assert u.status == "held" and s.held_preserved == 1


@pytest.mark.db
def test_apply_refuses_errors_and_unknown_tenant(db):
    with pytest.raises(ValueError, match="errors"):
        apply_inventory(db, T, parse(GOOD.replace(",2,950,", ",9,950,")), NOW)
    with pytest.raises(ValueError, match="unknown tenant"):
        apply_inventory(db, "nope", parse(GOOD), NOW)
