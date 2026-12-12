"""Buyer accounts, and the details a company chooses not to show.

Buyers belong to the platform, not to one company, so these tables have no tenant_id.

Revision ID: 0009
Revises: 0008
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def _lock_down(table: str) -> None:
    """Only the application's own database role may read these."""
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
    op.add_column(
        "tenants",
        sa.Column("hidden_fields", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        schema="app",
    )
    op.create_table(
        "buyers",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("phone", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_buyers")),
        sa.UniqueConstraint("email", name=op.f("uq_buyers_email")),
        schema="app",
    )
    op.create_table(
        "buyer_sessions",
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("buyer_id", sa.BigInteger(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("token_hash", name=op.f("pk_buyer_sessions")),
        sa.ForeignKeyConstraint(
            ["buyer_id"],
            ["app.buyers.id"],
            name=op.f("fk_buyer_sessions_buyer_id_buyers"),
            ondelete="CASCADE",
        ),
        schema="app",
    )
    _lock_down("buyers")
    _lock_down("buyer_sessions")


def downgrade() -> None:
    op.drop_table("buyer_sessions", schema="app")
    op.drop_table("buyers", schema="app")
    op.drop_column("tenants", "hidden_fields", schema="app")
