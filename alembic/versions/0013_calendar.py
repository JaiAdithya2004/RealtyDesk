"""Company calendar: their own visit times, a calendar feed, and busy times from their calendar.

Revision ID: 0013
Revises: 0012
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # {} means "the default schedule", so every existing company keeps today's times.
    op.add_column(
        "tenants",
        sa.Column("calendar", JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        schema="app",
    )
    op.add_column("tenants", sa.Column("calendar_feed_token", sa.Text(), nullable=True), schema="app")
    op.add_column("tenants", sa.Column("calendar_busy_url", sa.Text(), nullable=True), schema="app")
    op.add_column(
        "tenants",
        sa.Column("calendar_busy_checked_at", sa.DateTime(timezone=True), nullable=True),
        schema="app",
    )
    op.add_column("tenants", sa.Column("calendar_busy_error", sa.Text(), nullable=True), schema="app")
    op.create_unique_constraint(
        op.f("uq_tenants_calendar_feed_token"), "tenants", ["calendar_feed_token"], schema="app"
    )

    # A slot the company closed (holiday, busy in their calendar, or no longer a visit time).
    op.drop_constraint(op.f("ck_slots_status_valid"), "slots", schema="app")
    op.create_check_constraint(
        op.f("ck_slots_status_valid"),
        "slots",
        "status IN ('free', 'held', 'booked', 'blocked')",
        schema="app",
    )

    # Times the company is busy, read from their own calendar. Times only, no titles.
    op.create_table(
        "calendar_busy",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_calendar_busy")),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["app.tenants.tenant_id"],
            name=op.f("fk_calendar_busy_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("ends_at > starts_at", name=op.f("ck_calendar_busy_ends_after_start")),
        schema="app",
    )
    op.create_index(
        "ix_calendar_busy_tenant_id", "calendar_busy", ["tenant_id", "starts_at"], schema="app"
    )
    op.execute("ALTER TABLE app.calendar_busy ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        DO $$
        DECLARE r text;
        BEGIN
          FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
              EXECUTE format('REVOKE ALL ON TABLE app.calendar_busy FROM %I', r);
            END IF;
          END LOOP;
        END $$;
        """
    )


def downgrade() -> None:
    op.drop_table("calendar_busy", schema="app")
    op.execute("UPDATE app.slots SET status = 'free' WHERE status = 'blocked'")
    op.drop_constraint(op.f("ck_slots_status_valid"), "slots", schema="app")
    op.create_check_constraint(
        op.f("ck_slots_status_valid"), "slots", "status IN ('free', 'held', 'booked')", schema="app"
    )
    op.drop_constraint(op.f("uq_tenants_calendar_feed_token"), "tenants", schema="app")
    for col in (
        "calendar_busy_error",
        "calendar_busy_checked_at",
        "calendar_busy_url",
        "calendar_feed_token",
        "calendar",
    ):
        op.drop_column("tenants", col, schema="app")
