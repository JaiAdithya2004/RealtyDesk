"""Privacy: what each buyer agreed to, and requests to delete their data (done within 30 days).

Revision ID: 0014
Revises: 0013
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def _lock(table: str) -> None:
    op.execute(f"ALTER TABLE app.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"""
        DO $$
        DECLARE r text;
        BEGIN
          FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
              EXECUTE format('REVOKE ALL ON TABLE app.{table} FROM %I', r);
            END IF;
          END LOOP;
        END $$;
        """
    )


def upgrade() -> None:
    # One row per chat (tenant + thread) for visitors, or per account (buyer) for signed-in
    # buyers. A row for an older notice version no longer counts.
    op.create_table(
        "consents",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=True),
        sa.Column("thread_id", sa.Text(), nullable=True),
        sa.Column("buyer_id", sa.BigInteger(), nullable=True),
        sa.Column("notice_version", sa.Text(), nullable=False),
        sa.Column("followups", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("given_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_consents")),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["app.tenants.tenant_id"], name=op.f("fk_consents_tenant_id_tenants"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["buyer_id"], ["app.buyers.id"], name=op.f("fk_consents_buyer_id_buyers"), ondelete="CASCADE"
        ),
        sa.CheckConstraint(
            "(buyer_id IS NOT NULL AND thread_id IS NULL) OR (buyer_id IS NULL AND thread_id IS NOT NULL "
            "AND tenant_id IS NOT NULL)",
            name=op.f("ck_consents_one_subject"),
        ),
        schema="app",
    )
    op.create_index(
        "uq_consents_thread",
        "consents",
        ["tenant_id", "thread_id"],
        unique=True,
        schema="app",
        postgresql_where=sa.text("thread_id IS NOT NULL"),
    )
    op.create_index(
        "uq_consents_buyer",
        "consents",
        ["buyer_id"],
        unique=True,
        schema="app",
        postgresql_where=sa.text("buyer_id IS NOT NULL"),
    )

    # A request to delete someone's data. `due_at` is the latest day we may take; staff can
    # erase earlier, and a timer erases anything due. Identifiers are cleared once done.
    op.create_table(
        "deletion_requests",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=True),
        sa.Column("thread_id", sa.Text(), nullable=True),
        sa.Column("buyer_id", sa.BigInteger(), nullable=True),
        sa.Column("requested_by", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="pending", nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_by", sa.Text(), nullable=True),
        sa.Column("summary", JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_deletion_requests")),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["app.tenants.tenant_id"],
            name=op.f("fk_deletion_requests_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("scope IN ('chat', 'account')", name=op.f("ck_deletion_requests_scope_valid")),
        sa.CheckConstraint(
            "status IN ('pending', 'completed', 'cancelled')", name=op.f("ck_deletion_requests_status_valid")
        ),
        sa.CheckConstraint(
            "requested_by IN ('buyer', 'staff', 'agent')", name=op.f("ck_deletion_requests_requested_by_valid")
        ),
        schema="app",
    )
    # Pending identifiers are needed to find the data; after completion they are cleared.
    op.create_index(
        "uq_deletion_pending_chat",
        "deletion_requests",
        ["tenant_id", "thread_id"],
        unique=True,
        schema="app",
        postgresql_where=sa.text("status = 'pending' AND scope = 'chat'"),
    )
    op.create_index(
        "uq_deletion_pending_account",
        "deletion_requests",
        ["buyer_id"],
        unique=True,
        schema="app",
        postgresql_where=sa.text("status = 'pending' AND scope = 'account'"),
    )
    op.create_index(
        "ix_deletion_requests_due", "deletion_requests", ["status", "due_at"], schema="app"
    )
    _lock("consents")
    _lock("deletion_requests")


def downgrade() -> None:
    op.drop_table("deletion_requests", schema="app")
    op.drop_table("consents", schema="app")
