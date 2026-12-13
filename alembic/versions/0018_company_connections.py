"""Each company can connect its own Gmail and Google Calendar (through Composio).

Revision ID: 0018
Revises: 0017
"""

import sqlalchemy as sa

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tenant_connections",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("composio_user_id", sa.Text(), nullable=False),
        sa.Column("composio_account_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="pending", nullable=False),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("tenant_id", "kind", name=op.f("pk_tenant_connections")),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["app.tenants.tenant_id"],
            name=op.f("fk_tenant_connections_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "kind IN ('gmail', 'calendar')", name=op.f("ck_tenant_connections_kind_valid")
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'active')", name=op.f("ck_tenant_connections_status_valid")
        ),
        schema="app",
    )
    op.execute("ALTER TABLE app.tenant_connections ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        DO $$
        DECLARE r text;
        BEGIN
          FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
              EXECUTE format('REVOKE ALL ON TABLE app.tenant_connections FROM %I', r);
            END IF;
          END LOOP;
        END $$;
        """
    )
    # The Google Calendar event made for a confirmed visit, so it can be removed if it is cancelled.
    op.add_column("visits", sa.Column("gcal_event_id", sa.Text(), nullable=True), schema="app")


def downgrade() -> None:
    op.drop_column("visits", "gcal_event_id", schema="app")
    op.drop_table("tenant_connections", schema="app")
