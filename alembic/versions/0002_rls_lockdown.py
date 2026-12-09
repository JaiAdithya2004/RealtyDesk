"""Row-level security on, API roles locked out.

Supabase auto-exposes `public` through its REST API. Our tables live in
`app` (not exposed), but we add defence in depth: RLS enabled with no
policies, and no privileges for the `anon` / `authenticated` API roles.
The engine connects as a privileged role and is unaffected.

Revision ID: 0002
Revises: 0001
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TABLES = [
    "tenants",
    "projects",
    "units",
    "slots",
    "leads",
    "visits",
    "lead_briefs",
    "handoffs",
    "messages",
    "guard_events",
]


def upgrade() -> None:
    for t in TABLES:
        op.execute(f"ALTER TABLE app.{t} ENABLE ROW LEVEL SECURITY")
    # Roles only exist on Supabase, not on a plain Postgres test DB.
    op.execute(
        """
        DO $$
        DECLARE r text;
        BEGIN
          FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
              EXECUTE format('REVOKE ALL ON SCHEMA app FROM %I', r);
              EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA app FROM %I', r);
              EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA app FROM %I', r);
            END IF;
          END LOOP;
        END $$;
        """
    )


def downgrade() -> None:
    for t in TABLES:
        op.execute(f"ALTER TABLE app.{t} DISABLE ROW LEVEL SECURITY")
