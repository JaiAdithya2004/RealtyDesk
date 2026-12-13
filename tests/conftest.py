import os
from datetime import UTC, datetime

import pytest
from alembic.config import Config
from sqlalchemy import text

from alembic import command
from frontdesk.config import get_settings
from frontdesk.db.session import make_engine
from frontdesk.seed.data import build_dataset

# Chat tests do not click through the privacy notice; the privacy tests turn it back on.
os.environ["CONSENT_REQUIRED"] = "false"  # forced: a real .env may say true

# Tests never talk to real outside services, whatever keys a developer has in .env.
for _name in (
    "GOOGLE_CLIENT_ID",
    "COMPOSIO_API_KEY",
    "COMPOSIO_USER_ID",
    "COMPOSIO_CONNECTED_ACCOUNT_ID",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
):
    os.environ[_name] = ""
for _name in ("LANGFUSE_HOST", "LANGFUSE_BASE_URL"):
    os.environ.pop(_name, None)

# Fixed clock so seeded data is identical on every run.
NOW = datetime(2026, 12, 9, 6, 0, tzinfo=UTC)


@pytest.fixture(scope="session")
def dataset():
    return build_dataset(NOW)


@pytest.fixture(scope="session")
def engine():
    url = get_settings().sqlalchemy_test_url
    eng = make_engine(url)
    try:
        with eng.begin() as c:
            c.execute(text("DROP SCHEMA IF EXISTS app CASCADE"))
    except Exception as e:  # pragma: no cover
        pytest.skip(f"test database unavailable: {e}")
    os.environ["ALEMBIC_URL"] = url
    command.upgrade(Config("alembic.ini"), "head")
    yield eng
    eng.dispose()


@pytest.fixture(scope="module")
def seeded(engine):
    from frontdesk.seed import load

    return load.run(engine, NOW)


@pytest.fixture
def db(engine, seeded):
    """A session whose work is rolled back after each test."""
    from sqlalchemy.orm import Session

    conn = engine.connect()
    outer = conn.begin()
    session = Session(bind=conn, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    outer.rollback()
    conn.close()
