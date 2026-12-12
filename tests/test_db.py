import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from frontdesk.seed import load
from tests.conftest import NOW

pytestmark = pytest.mark.db


def one(engine, sql, **p):
    with engine.connect() as c:
        return c.execute(text(sql), p).scalar_one()


def test_seed_counts_in_db(engine, seeded):
    assert one(engine, "select count(*) from app.units where tenant_id='aarav_realty'") == 60
    assert one(engine, "select count(*) from app.units where tenant_id='kestrel_homes'") == 24


def test_reseed_is_idempotent(engine, seeded):
    load.run(engine, NOW)
    assert one(engine, "select count(*) from app.units") == 84
    assert one(engine, "select count(*) from app.tenants") == 2


def test_rls_enabled_on_every_app_table(engine, seeded):
    off = one(
        engine,
        """select count(*) from pg_tables t join pg_class c on c.relname=t.tablename
        join pg_namespace n on n.oid=c.relnamespace and n.nspname=t.schemaname
        where t.schemaname='app' and t.tablename <> 'alembic_version' and not c.relrowsecurity""",
    )
    assert off == 0


def test_cross_tenant_reference_is_rejected(engine, seeded):
    # A kestrel_homes unit may not point at a aarav_realty project.
    pid = one(engine, "select id from app.projects where tenant_id='aarav_realty' limit 1")
    with pytest.raises(IntegrityError), engine.begin() as c:
        c.execute(
            text("""insert into app.units
            (tenant_id, project_id, unit_no, bhk, carpet_sqft, floor, price_inr, as_of)
            values ('kestrel_homes', :pid, 'X-1', 2, 800, 1, 5000000, now())"""),
            {"pid": pid},
        )


def test_double_booking_is_rejected(engine, seeded):
    row = (
        engine.connect()
        .execute(
            text("""
        select s.id, s.tenant_id from app.slots s where s.status='free' and s.tenant_id='aarav_realty' limit 1
    """)
        )
        .one()
    )
    lead = one(engine, "select id from app.leads where tenant_id='aarav_realty' limit 1")
    ins = text("""insert into app.visits (tenant_id, lead_id, slot_id, status)
                  values (:t, :l, :s, 'held')""")
    args = {"t": row.tenant_id, "l": lead, "s": row.id}
    with engine.begin() as c:
        c.execute(ins, args)
    with pytest.raises(IntegrityError), engine.begin() as c:
        c.execute(ins, args)
    # A cancelled visit frees the slot again.
    with engine.begin() as c:
        c.execute(text("update app.visits set status='cancelled' where slot_id=:s"), {"s": row.id})
        c.execute(ins, args)


def test_check_constraints(engine, seeded):
    pid = one(engine, "select id from app.projects where tenant_id='aarav_realty' limit 1")
    with pytest.raises(IntegrityError), engine.begin() as c:
        c.execute(
            text("""insert into app.units
            (tenant_id, project_id, unit_no, bhk, carpet_sqft, floor, price_inr, as_of)
            values ('aarav_realty', :pid, 'Z-9', 2, 800, 1, 0, now())"""),
            {"pid": pid},
        )
