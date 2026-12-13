"""Company staff sign in with email + password: roles, sessions, and invite / reset links.

Revision ID: 0017
Revises: 0016
"""

import sqlalchemy as sa

from alembic import op

revision = "0017"
down_revision = "0016"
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
    op.add_column("staff_users", sa.Column("email", sa.Text(), nullable=True), schema="app")
    op.add_column("staff_users", sa.Column("password_hash", sa.Text(), nullable=True), schema="app")
    op.add_column(
        "staff_users",
        sa.Column("role", sa.Text(), server_default="staff", nullable=False),
        schema="app",
    )
    # People invited by email have no access token, only a password once they accept.
    op.alter_column("staff_users", "token_hash", nullable=True, schema="app")
    op.create_unique_constraint(
        op.f("uq_staff_users_email"), "staff_users", ["email"], schema="app"
    )
    op.create_check_constraint(
        op.f("ck_staff_users_role_valid"), "staff_users", "role IN ('admin', 'staff')", schema="app"
    )
    # Everyone who exists today could already do everything, so they stay administrators.
    op.execute("UPDATE app.staff_users SET role = 'admin'")

    for table, extra in (
        ("staff_sessions", []),
        (
            "staff_links",
            [
                sa.Column("kind", sa.Text(), nullable=False),
                sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
            ],
        ),
    ):
        op.create_table(
            table,
            sa.Column("token_hash", sa.Text(), nullable=False),
            sa.Column("tenant_id", sa.Text(), nullable=False),
            sa.Column("staff_id", sa.Text(), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            *extra,
            sa.PrimaryKeyConstraint("token_hash", name=op.f(f"pk_{table}")),
            sa.ForeignKeyConstraint(
                ["tenant_id", "staff_id"],
                ["app.staff_users.tenant_id", "app.staff_users.staff_id"],
                name=op.f(f"fk_{table}_tenant_id_staff_id_staff_users"),
                ondelete="CASCADE",
            ),
            schema="app",
        )
        _lock(table)
    op.create_check_constraint(
        op.f("ck_staff_links_kind_valid"),
        "staff_links",
        "kind IN ('invite', 'reset')",
        schema="app",
    )


def downgrade() -> None:
    op.drop_table("staff_links", schema="app")
    op.drop_table("staff_sessions", schema="app")
    op.drop_constraint(
        op.f("ck_staff_users_role_valid"), "staff_users", schema="app", type_="check"
    )
    op.drop_constraint(op.f("uq_staff_users_email"), "staff_users", schema="app", type_="unique")
    # Rows made by invitation have no token; they cannot go back to the old shape.
    op.execute("DELETE FROM app.staff_users WHERE token_hash IS NULL")
    op.alter_column("staff_users", "token_hash", nullable=False, schema="app")
    op.drop_column("staff_users", "role", schema="app")
    op.drop_column("staff_users", "password_hash", schema="app")
    op.drop_column("staff_users", "email", schema="app")
