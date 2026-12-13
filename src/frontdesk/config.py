from functools import lru_cache
from urllib.parse import quote, unquote

from pydantic import AliasChoices, Field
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
    default_tenant: str = "aarav_realty"
    # LLM: leave the key empty to use `ant auth login` credentials or ANTHROPIC_API_KEY from the environment.
    anthropic_api_key: str = ""
    llm_provider: str = "anthropic"  # "ollama": a free local model, for testing
    ollama_url: str = "http://host.docker.internal:11434"  # outside Docker: http://localhost:11434
    ollama_model: str = "qwen2.5:3b"
    llm_model_fast: str = "claude-haiku-5-5"  # understand / tool planning / reflect
    llm_model_strong: str = "claude-haiku-5-5"  # buyer-facing text; sonnet costs 20x more
    # Spending caps in USD. Over either one, chats go to a person instead of the model.
    llm_daily_budget_usd: float = 0.50
    llm_total_budget_usd: float = 4.50
    # Size limits per model call
    llm_max_context_chars: int = 24_000  # oldest chat turns are dropped beyond this
    llm_max_output_tokens: int = 2000
    # Token savings
    llm_prompt_cache: bool = True  # reuse the unchanging part of each prompt
    llm_thinking_on_checks: bool = False  # thinking while classifying and reviewing

    # How the assistant behaves. Its wording is in src/frontdesk/prompts/.
    agent_max_steps: int = 4  # tool calls allowed per buyer message
    agent_history_messages: int = 8  # how much of the chat the model is shown
    agent_max_upcoming_visits: int = 3  # per buyer
    agent_review: str = "smart"  # "always" checks every reply, "smart" skips small talk

    # Knowledge search (RAG)
    embedding_provider: str = "local"  # "local" (fastembed, 512 MB+ RAM) or "gemini" (hosted)
    gemini_api_key: str = ""
    gemini_embedding_model: str = "gemini-embedding-2"
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    rag_rerank: bool = (
        False  # cross-encoder rerank; enable only if eval/rag_report.md shows it helps
    )
    rag_enabled: bool = True  # False -> keyword-only knowledge search, no model download

    # Recommendations: "model" (learned ranking, formula if no model file) or "formula"
    recommend_ranker: str = "model"

    # API
    max_message_chars: int = 2000
    chat_rate_per_ip: int = 30  # requests / minute
    poll_rate_per_ip: int = 180  # progress checks / minute (the page asks about once a second)
    chat_rate_per_conversation: int = 12  # requests / minute
    staff_rate_per_token: int = 120  # requests / minute
    trust_proxy_headers: bool = False  # honour X-Forwarded-For (only behind a trusted proxy)

    # Email to the sales desk via Composio + Gmail (optional: no keys -> no email)
    composio_api_key: str = ""
    composio_user_id: str = ""
    composio_connected_account_id: str = ""
    # Lets each company connect its own Gmail / Google Calendar (the ids of two "auth configs"
    # made in the Composio dashboard). Empty -> that connect button is hidden.
    # Anyone can create a company from the staff sign-in page. None = on in dev, off elsewhere.
    company_signup: bool | None = None
    composio_gmail_auth_config_id: str = ""
    composio_calendar_auth_config_id: str = ""
    dashboard_url: str = "http://localhost:3000"  # linked from notification emails
    auto_confirm_visits: bool = True  # false: staff must approve each visit
    # Reminder emails to buyers before a booked visit (needs the email keys above).
    reminders_enabled: bool = True
    reminder_first_hours: int = 24
    reminder_second_hours: int = 2
    reminder_check_seconds: int = 300

    # Follow-up agent: looks at quiet leads and recent visitors and decides what, if anything,
    # to send. Each company chooses off / ask-me-first / automatic (default: ask first).
    # Privacy: buyers must agree before chatting; deletion requests are finished within this.
    consent_required: bool = True
    deletion_days: int = 30
    privacy_check_seconds: int = 21600
    # Sale outcomes: the assistant reads chats for hints of a sale or a loss and suggests an
    # outcome (staff decide). It only looks at leads with new buyer messages, a few per check.
    outcomes_enabled: bool = True
    outcome_check_seconds: int = 3600
    outcome_max_per_cycle: int = 10
    outcome_lookback_days: int = 60
    # What a conversion model would need before it is worth training.
    outcome_labels_needed: int = 200
    outcome_min_each: int = 20
    # Company calendars: read their busy times and keep the window of visit times moving.
    calendar_enabled: bool = True
    calendar_check_seconds: int = 900
    followups_enabled: bool = True
    followup_check_seconds: int = 1800
    followup_quiet_hours: int = 48  # no message from the buyer for this long
    followup_max_age_days: int = 14  # stop chasing after this long
    followup_after_visit_hours: int = 2  # a visit this long past counts as "visited"
    followup_max_per_lead: int = 2
    followup_min_gap_hours: int = 72
    followup_max_per_cycle: int = 10  # cost cap: leads the agent looks at per check
    followup_max_steps: int = 5  # tool looks before it must decide
    followup_max_chars: int = 600
    followup_window_start_hour: int = 9  # IST: nothing is drafted or sent outside this window
    followup_window_end_hour: int = 20

    # Sign in with Google (optional: empty -> the button is hidden). Public id only, no secret.
    google_client_id: str = ""

    # Langfuse tracing (optional: no keys -> tracing is a no-op)
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    # Langfuse's own setup page calls this LANGFUSE_BASE_URL; both names work.
    langfuse_host: str = Field(
        "https://cloud.langfuse.com",
        validation_alias=AliasChoices("LANGFUSE_HOST", "LANGFUSE_BASE_URL"),
    )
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
