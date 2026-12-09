"""Alembic environment.

DB URL precedence: `-x url=...` (used by tests) > DATABASE_URL from .env.
The version table lives in schema `app` so nothing is added to Supabase's
exposed `public` schema.
"""

import os

from sqlalchemy import create_engine, pool, text

from alembic import context
from frontdesk.config import get_settings, to_sqlalchemy_url
from frontdesk.db.models import SCHEMA, Base

config = context.config
target_metadata = Base.metadata


def _url() -> str:
    x = context.get_x_argument(as_dictionary=True)
    url = x.get("url") or os.environ.get("ALEMBIC_URL") or get_settings().sqlalchemy_url
    if not url:
        raise RuntimeError("DATABASE_URL is not set (see .env.example)")
    return to_sqlalchemy_url(url)


def _include_object(obj, name, type_, reflected, compare_to):
    # Only manage our own schema (LangGraph owns `checkpoints`).
    if type_ == "table" and getattr(obj, "schema", None) != SCHEMA:
        return False
    return True


def _include_name(name, type_, parent_names):
    # Reflect only our schema; skips Supabase's auth/storage/etc (slow over the network).
    return name == SCHEMA if type_ == "schema" else True


def _configure(**kw):
    context.configure(
        target_metadata=target_metadata,
        include_schemas=True,
        include_name=_include_name,
        include_object=_include_object,
        version_table_schema=SCHEMA,
        **kw,
    )


def run_migrations_offline() -> None:
    _configure(url=_url(), literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_url(), poolclass=pool.NullPool)
    with engine.connect() as conn:
        conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
        conn.commit()
        _configure(connection=conn)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
