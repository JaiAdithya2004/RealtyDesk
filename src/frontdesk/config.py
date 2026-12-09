from functools import lru_cache
from urllib.parse import quote, unquote

from pydantic_settings import BaseSettings, SettingsConfigDict


def _normalise(url: str, scheme_out: str) -> str:
    """Rewrite a postgres URL's scheme, tolerating unencoded special characters
    (e.g. '@') in the password by splitting on the LAST '@' and re-encoding."""
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            rest = url[len(prefix) :]
            if "@" in rest:
                userinfo, hostpart = rest.rsplit("@", 1)
                user, sep, password = userinfo.partition(":")
                creds = quote(unquote(user), safe="")
                if sep:
                    creds += ":" + quote(unquote(password), safe="")
                rest = f"{creds}@{hostpart}"
            return scheme_out + rest
    return url


def to_sqlalchemy_url(url: str) -> str:
    """For SQLAlchemy + psycopg3."""
    return _normalise(url, "postgresql+psycopg://")


def to_libpq_url(url: str) -> str:
    """For raw psycopg / LangGraph checkpointer."""
    return _normalise(url, "postgresql://")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = ""
    test_database_url: str = "postgresql://postgres:postgres@localhost:54329/frontdesk_test"
    default_tenant: str = "demo_builder"

    @property
    def sqlalchemy_url(self) -> str:
        return to_sqlalchemy_url(self.database_url)

    @property
    def sqlalchemy_test_url(self) -> str:
        return to_sqlalchemy_url(self.test_database_url)


@lru_cache
def get_settings() -> Settings:
    return Settings()
