from sqlalchemy.engine import make_url

from frontdesk.config import to_sqlalchemy_url


def parse(u):
    return make_url(to_sqlalchemy_url(u))


def test_plain_url():
    u = parse("postgresql://postgres:pw@localhost:5432/db")
    assert (u.drivername, u.username, u.password, u.host) == (
        "postgresql+psycopg",
        "postgres",
        "pw",
        "localhost",
    )


def test_unencoded_at_sign_in_password():
    u = parse("postgresql://postgres.ref:p@ss1234@aws-1-x.pooler.supabase.com:5432/postgres")
    assert u.password == "p@ss1234" and u.host == "aws-1-x.pooler.supabase.com"


def test_already_encoded_password_is_not_double_encoded():
    assert parse("postgres://u:p%40ss1234@h:5432/db").password == "p@ss1234"


def test_langfuse_host_accepts_either_name():
    from frontdesk.config import Settings

    assert Settings(_env_file=None).langfuse_host == "https://cloud.langfuse.com"
    assert (
        Settings(_env_file=None, LANGFUSE_HOST="https://a.example").langfuse_host
        == "https://a.example"
    )
    assert (
        Settings(_env_file=None, LANGFUSE_BASE_URL="https://b.example").langfuse_host
        == "https://b.example"
    )
