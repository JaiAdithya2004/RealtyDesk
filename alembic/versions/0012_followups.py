"""Follow-up agent: what it decided for each lead, and each company's switch.

Revision ID: 0012
Revises: 0011
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

OPEN = "('drafting', 'pending_approval', 'flagged')"


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("followup_mode", sa.Text(), server_default="approval", nullable=False),
        schema="app",
    )
    op.create_check_constraint(
        op.f("ck_tenants_followup_mode_valid"),
        "tenants",
        "followup_mode IN ('off', 'approval', 'auto')",
        schema="app",
    )
    op.create_table(
        "followups",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("lead_id", sa.BigInteger(), nullable=False),
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("steps", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("not_before", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_by", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("emailed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_followups")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_followups_tenant_id_id")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "lead_id"],
            ["app.leads.tenant_id", "app.leads.id"],
            name=op.f("fk_followups_tenant_id_leads"),
        ),
        sa.CheckConstraint(
            "trigger IN ('quiet', 'after_visit')", name=op.f("ck_followups_trigger_valid")
        ),
        sa.CheckConstraint(
            "status IN ('drafting', 'pending_approval', 'sent', 'rejected', 'flagged', "
            "'dismissed', 'waited')",
            name=op.f("ck_followups_status_valid"),
        ),
        schema="app",
    )
    # One open item per lead, enforced by the database, so two workers never both draft.
    op.create_index(
        "uq_followups_one_open_per_lead",
        "followups",
        ["tenant_id", "lead_id"],
        unique=True,
        schema="app",
        postgresql_where=sa.text(f"status IN {OPEN}"),
    )
    op.create_index(
        "ix_followups_queue", "followups", ["tenant_id", "status", "created_at"], schema="app"
    )
    op.execute("ALTER TABLE app.followups ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        DO $$
        DECLARE r text;
        BEGIN
          FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
              EXECUTE format('REVOKE ALL ON TABLE app.followups FROM %I', r);
            END IF;
          END LOOP;
        END $$;
        """
    )


def downgrade() -> None:
    op.drop_table("followups", schema="app")
    op.drop_constraint(op.f("ck_tenants_followup_mode_valid"), "tenants", schema="app")
    op.drop_column("tenants", "followup_mode", schema="app")
