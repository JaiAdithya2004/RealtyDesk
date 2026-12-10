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
    # LLM: leave the key empty to use `ant auth login` credentials or ANTHROPIC_API_KEY from the environment.
    anthropic_api_key: str = ""
    llm_model_fast: str = "claude-haiku-5-5"  # understand / tool planning / reflect
    llm_model_strong: str = "claude-haiku-5-5"  # buyer-facing text; sonnet costs 20x more
    # Spending caps in USD. Over either one, chats go to a person instead of the model.
    llm_daily_budget_usd: float = 0.50
    llm_total_budget_usd: float = 4.50
    # Size limits per model call
    llm_max_context_chars: int = 24_000  # oldest chat turns are dropped beyond this
    llm_max_output_tokens: int = 2000

    # Knowledge search (RAG)
    embedding_provider: str = "local"  # "local" (fastembed, 512 MB+ RAM) or "gemini" (hosted)
    gemini_api_key: str = ""
    gemini_embedding_model: str = "gemini-embedding-2"
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    rag_rerank: bool = (
        False  # cross-encoder rerank; enable only if eval/rag_report.md shows it helps
    )
    rag_enabled: bool = True  # False -> keyword-only knowledge search, no model download

    # API
    max_message_chars: int = 2000
    chat_rate_per_ip: int = 30  # requests / minute
    chat_rate_per_conversation: int = 12  # requests / minute
    staff_rate_per_token: int = 120  # requests / minute
    trust_proxy_headers: bool = False  # honour X-Forwarded-For (only behind a trusted proxy)

    # Email to the sales desk via Composio + Gmail (optional: no keys -> no email)
    composio_api_key: str = ""
    composio_user_id: str = ""
    composio_connected_account_id: str = ""
    dashboard_url: str = "http://localhost:3000"  # linked from notification emails

    # Langfuse tracing (optional: no keys -> tracing is a no-op)
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"
    environment: str = "dev"

    @property
    def sqlalchemy_url(self) -> str:
        return to_sqlalchemy_url(self.database_url)

    @property
    def sqlalchemy_test_url(self) -> str:
        return to_sqlalchemy_url(self.test_database_url)


@lru_cache
def get_settings() -> Settings:
    return Settings()
