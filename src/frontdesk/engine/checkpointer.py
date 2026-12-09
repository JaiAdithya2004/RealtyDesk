"""LangGraph Postgres checkpointer, isolated in schema `checkpoints`.

Supabase exposes `public` over its REST API, so conversation state must not
live there. We create the schema, point every pooled connection's search_path
at it (via `configure`, which works through poolers where startup options may
not), then lock the tables down with RLS and no API-role privileges.
"""

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from frontdesk.config import to_libpq_url

SCHEMA = "checkpoints"

_LOCKDOWN = f"""
DO $$
DECLARE t record; r text;
BEGIN
  FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = '{SCHEMA}' LOOP
    EXECUTE format('ALTER TABLE {SCHEMA}.%I ENABLE ROW LEVEL SECURITY', t.tablename);
  END LOOP;
  FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('REVOKE ALL ON SCHEMA {SCHEMA} FROM %I', r);
      EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA {SCHEMA} FROM %I', r);
    END IF;
  END LOOP;
END $$;
"""


def _use_schema(conn: Connection) -> None:
    conn.execute(f"SET search_path TO {SCHEMA}")
    conn.commit()


def make_checkpointer(url: str, max_size: int = 5) -> PostgresSaver:
    conninfo = to_libpq_url(url)
    with Connection.connect(conninfo, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
    pool = ConnectionPool(
        conninfo,
        min_size=1,
        max_size=max_size,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        configure=_use_schema,
        open=True,
    )
    saver = PostgresSaver(pool)
    saver.setup()
    with pool.connection() as c:
        c.execute(_LOCKDOWN)
    return saver


def close_checkpointer(saver: PostgresSaver) -> None:
    saver.conn.close()
