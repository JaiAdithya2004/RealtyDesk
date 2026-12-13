"""Business tables (schema `app`). Every row is tenant-scoped.

Cross-table references use composite (tenant_id, id) foreign keys, so the
database itself rejects a row that points at another tenant's data.
"""

from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    MetaData,
    Numeric,
    Text,
    UniqueConstraint,
    cast,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import UserDefinedType

from frontdesk.db.enums import (
    ACTIVE_VISIT_STATUSES,
    OPEN_FOLLOWUP_STATUSES,
    DataSource,
    FollowUpMode,
    FollowUpStatus,
    FollowUpTrigger,
    HandoffStatus,
    Lang,
    LeadStatus,
    MessageRole,
    SlotStatus,
    UnitStatus,
    VisitStatus,
)

SCHEMA = "app"

NAMING = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA, naming_convention=NAMING)


def _in(column: str, enum: type[StrEnum]) -> str:
    values = ", ".join(f"'{m.value}'" for m in enum)
    return f"{column} IN ({values})"


def _now():
    return text("now()")


def _tenant_fk(table: str, *cols: str, name: str | None = None) -> ForeignKeyConstraint:
    """Composite FK (tenant_id, <col>) -> app.<table>(tenant_id, id)."""
    local = ["tenant_id", *cols]
    remote = [f"{SCHEMA}.{table}.tenant_id", f"{SCHEMA}.{table}.id"]
    return ForeignKeyConstraint(local, remote, name=name)


class Tenant(Base):
    __tablename__ = "tenants"

    tenant_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    site_key_hash: Mapped[str | None] = mapped_column(Text, unique=True)
    staleness_hours: Mapped[int] = mapped_column(Integer, server_default="24")
    office_hours: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    banned_claims: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    allowed_origins: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    handoff_contact: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(Text)
    # Shown in the public directory, where buyers can start a chat by company id.
    listed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # Details buyers are not shown (see frontdesk.common.visibility).
    hidden_fields: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    # What the follow-up agent may do for this company: off, draft for staff, or send.
    followup_mode: Mapped[str] = mapped_column(Text, server_default=FollowUpMode.APPROVAL.value)
    # Visit times the company offers (see frontdesk.schedule.config). {} = the default times.
    calendar: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # Secret part of the calendar feed address staff subscribe to in Google/Outlook/Apple.
    calendar_feed_token: Mapped[str | None] = mapped_column(Text, unique=True)
    # Private address of the company's own calendar; times in it are kept free of visits.
    calendar_busy_url: Mapped[str | None] = mapped_column(Text)
    calendar_busy_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    calendar_busy_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())

    __table_args__ = (
        CheckConstraint("staleness_hours > 0", name="staleness_positive"),
        CheckConstraint(_in("followup_mode", FollowUpMode), name="followup_mode_valid"),
    )


class Buyer(Base):
    """A person looking for a home. Platform-wide: one account works with every company."""

    __tablename__ = "buyers"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    email: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    phone: Mapped[str] = mapped_column(Text)
    password_hash: Mapped[str] = mapped_column(Text)
    # Google's stable id for this person; set only for accounts made through Sign in with Google.
    google_sub: Mapped[str | None] = mapped_column(Text, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())


class BuyerSession(Base):
    __tablename__ = "buyer_sessions"

    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    buyer_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.buyers.id", ondelete="CASCADE")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class StaffUser(Base):
    """Human staff who may see leads and approve visits. They sign in with email + password
    (a short-lived session token) or, for scripts, a long random access token; only hashes
    are stored. `role` admin may also invite and disable colleagues."""

    __tablename__ = "staff_users"

    tenant_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.tenants.tenant_id"), primary_key=True
    )
    staff_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    token_hash: Mapped[str | None] = mapped_column(Text, unique=True)
    email: Mapped[str | None] = mapped_column(Text, unique=True)  # stored lower-case
    password_hash: Mapped[str | None] = mapped_column(Text)  # NULL until an invite is accepted
    role: Mapped[str] = mapped_column(Text, server_default="staff")
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())

    __table_args__ = (CheckConstraint("role IN ('admin', 'staff')", name="role_valid"),)


class StaffSession(Base):
    """A signed-in browser. Only the sha256 of the token is stored."""

    __tablename__ = "staff_sessions"

    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    staff_id: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "staff_id"],
            [f"{SCHEMA}.staff_users.tenant_id", f"{SCHEMA}.staff_users.staff_id"],
            ondelete="CASCADE",
        ),
    )


class StaffLink(Base):
    """A single-use link sent by email: to accept an invite, or to reset a password."""

    __tablename__ = "staff_links"

    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    staff_id: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())

    __table_args__ = (
        CheckConstraint("kind IN ('invite', 'reset')", name="kind_valid"),
        ForeignKeyConstraint(
            ["tenant_id", "staff_id"],
            [f"{SCHEMA}.staff_users.tenant_id", f"{SCHEMA}.staff_users.staff_id"],
            ondelete="CASCADE",
        ),
    )


class TenantConnection(Base):
    """A company's own Gmail or Google Calendar, linked through Composio. The Google
    tokens live at Composio; we keep only the ids needed to use the connection."""

    __tablename__ = "tenant_connections"

    tenant_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.tenants.tenant_id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    composio_user_id: Mapped[str] = mapped_column(Text)
    composio_account_id: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())

    __table_args__ = (
        CheckConstraint("kind IN ('gmail', 'calendar')", name="kind_valid"),
        CheckConstraint("status IN ('pending', 'active')", name="status_valid"),
    )


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.tenants.tenant_id"))
    name: Mapped[str] = mapped_column(Text)
    city: Mapped[str] = mapped_column(Text)
    locality: Mapped[str] = mapped_column(Text)
    # Real RERA numbers are never invented; NULL means "not on file".
    rera_id: Mapped[str | None] = mapped_column(Text)
    possession_date: Mapped[date | None] = mapped_column(Date)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    data_source: Mapped[str] = mapped_column(Text, server_default=DataSource.SAMPLE.value)

    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "name"),
        CheckConstraint(_in("data_source", DataSource), name="data_source_valid"),
    )


class Unit(Base):
    __tablename__ = "units"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    project_id: Mapped[int] = mapped_column(BigInteger)
    unit_no: Mapped[str] = mapped_column(Text)
    bhk: Mapped[int] = mapped_column(Integer)
    carpet_sqft: Mapped[int] = mapped_column(Integer)
    floor: Mapped[int] = mapped_column(Integer)
    facing: Mapped[str | None] = mapped_column(Text)
    price_inr: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(Text, server_default=UnitStatus.AVAILABLE.value)
    # When this unit's price/status was last confirmed. Drives the stale-data guard.
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    data_source: Mapped[str] = mapped_column(Text, server_default=DataSource.SAMPLE.value)

    __table_args__ = (
        _tenant_fk("projects", "project_id"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "project_id", "unit_no"),
        CheckConstraint("price_inr > 0", name="price_positive"),
        CheckConstraint("bhk BETWEEN 1 AND 6", name="bhk_range"),
        CheckConstraint(_in("status", UnitStatus), name="status_valid"),
        CheckConstraint(_in("data_source", DataSource), name="data_source_valid"),
        Index("ix_units_search", "tenant_id", "status", "bhk", "price_inr"),
    )


class Slot(Base):
    __tablename__ = "slots"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    project_id: Mapped[int] = mapped_column(BigInteger)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, server_default=SlotStatus.FREE.value)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        _tenant_fk("projects", "project_id"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "project_id", "starts_at"),
        CheckConstraint("ends_at > starts_at", name="ends_after_start"),
        CheckConstraint(_in("status", SlotStatus), name="status_valid"),
        Index("ix_slots_lookup", "tenant_id", "project_id", "status", "starts_at"),
    )


class CalendarBusy(Base):
    """A time the company is busy, copied from their own calendar (times only)."""

    __tablename__ = "calendar_busy"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.tenants.tenant_id", ondelete="CASCADE")
    )
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="ends_after_start"),
        Index("ix_calendar_busy_tenant_id", "tenant_id", "starts_at"),
    )


class Lead(Base):
    __tablename__ = "leads"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.tenants.tenant_id"))
    thread_id: Mapped[str] = mapped_column(Text)
    name: Mapped[str | None] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(Text)
    lang: Mapped[str] = mapped_column(Text, server_default=Lang.EN.value)
    budget_min_inr: Mapped[int | None] = mapped_column(BigInteger)
    budget_max_inr: Mapped[int | None] = mapped_column(BigInteger)
    bhk: Mapped[int | None] = mapped_column(Integer)
    locality_pref: Mapped[str | None] = mapped_column(Text)
    timeline: Mapped[str | None] = mapped_column(Text)
    facts: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(Text, server_default=LeadStatus.NEW.value)
    score: Mapped[int | None] = mapped_column(Integer)
    # [{"label": ..., "points": ...}] behind `score`, so staff can see why.
    score_reasons: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    # What happened in the end, set by staff. NULL = not known yet (never treated as "lost").
    outcome: Mapped[str | None] = mapped_column(Text)
    outcome_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome_by: Mapped[str | None] = mapped_column(Text)
    outcome_note: Mapped[str | None] = mapped_column(Text)
    # The assistant's guess from the chat, with the buyer's own words, waiting for staff.
    outcome_suggestion: Mapped[dict | None] = mapped_column(JSONB)
    outcome_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())

    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "thread_id"),
        CheckConstraint(_in("status", LeadStatus), name="status_valid"),
        CheckConstraint(
            "outcome IS NULL OR outcome IN ('deciding', 'bought', 'lost')", name="outcome_valid"
        ),
        CheckConstraint(_in("lang", Lang), name="lang_valid"),
        CheckConstraint("score IS NULL OR score BETWEEN 0 AND 100", name="score_range"),
        CheckConstraint(
            "budget_min_inr IS NULL OR budget_max_inr IS NULL OR budget_min_inr <= budget_max_inr",
            name="budget_order",
        ),
    )


class Visit(Base):
    __tablename__ = "visits"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    lead_id: Mapped[int] = mapped_column(BigInteger)
    slot_id: Mapped[int] = mapped_column(BigInteger)
    unit_id: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(Text, server_default=VisitStatus.HELD.value)
    hold_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    # Set when the reminder email goes out, so a reminder is never sent twice.
    first_reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    second_reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The event made in the company's Google Calendar, so a cancelled visit can remove it.
    gcal_event_id: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        _tenant_fk("leads", "lead_id"),
        _tenant_fk("slots", "slot_id"),
        _tenant_fk("units", "unit_id"),
        UniqueConstraint("tenant_id", "id"),
        CheckConstraint(_in("status", VisitStatus), name="status_valid"),
        # Double-booking guard: at most one live visit per slot, enforced by the DB.
        Index(
            "uq_visits_one_active_per_slot",
            "tenant_id",
            "slot_id",
            unique=True,
            postgresql_where=text(
                "status IN (" + ", ".join(f"'{s.value}'" for s in ACTIVE_VISIT_STATUSES) + ")"
            ),
        ),
    )


class LeadBrief(Base):
    __tablename__ = "lead_briefs"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    lead_id: Mapped[int] = mapped_column(BigInteger)
    body: Mapped[str] = mapped_column(Text)
    # Numbers quoted in `body` and whether each matched the lead record.
    numbers_checked: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    verified: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())

    __table_args__ = (
        _tenant_fk("leads", "lead_id"),
        Index("ix_lead_briefs_lead", "tenant_id", "lead_id", "created_at"),
    )


class Handoff(Base):
    __tablename__ = "handoffs"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    lead_id: Mapped[int | None] = mapped_column(BigInteger)
    thread_id: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    summary: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=HandoffStatus.OPEN.value)
    resolved_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        _tenant_fk("leads", "lead_id"),
        CheckConstraint(_in("status", HandoffStatus), name="status_valid"),
        Index("ix_handoffs_queue", "tenant_id", "status", "created_at"),
    )


class Message(Base):
    """Conversation transcript and outbox; the chat UI polls this by id cursor."""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.tenants.tenant_id"))
    thread_id: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    lang: Mapped[str | None] = mapped_column(Text)
    meta: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())

    __table_args__ = (
        CheckConstraint(_in("role", MessageRole), name="role_valid"),
        Index("ix_messages_thread", "tenant_id", "thread_id", "id"),
    )


class UnitEvent(Base):
    """A home was shown to a buyer, asked about, or booked. Trains the ranking model."""

    __tablename__ = "unit_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.tenants.tenant_id"))
    thread_id: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    unit_id: Mapped[int | None] = mapped_column(BigInteger)
    project_id: Mapped[int | None] = mapped_column(BigInteger)
    # For "shown" rows: what the model saw at the time.
    features: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())

    __table_args__ = (
        CheckConstraint("kind IN ('shown', 'asked', 'booked')", name="kind_valid"),
        Index("ix_unit_events_thread", "tenant_id", "thread_id"),
    )


class GuardEvent(Base):
    """Every time a guard fires; feeds the staff page and the eval set."""

    __tablename__ = "guard_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.tenants.tenant_id"))
    thread_id: Mapped[str] = mapped_column(Text)
    guard: Mapped[str] = mapped_column(Text)
    stage: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    detail: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())

    __table_args__ = (
        CheckConstraint("stage IN ('pre', 'tool', 'post')", name="stage_valid"),
        CheckConstraint("action IN ('block', 'rewrite', 'handoff', 'flag')", name="action_valid"),
        Index("ix_guard_events_thread", "tenant_id", "thread_id", "created_at"),
    )


# ---------------------------------------------------------------- knowledge base (RAG)
EMBEDDING_DIM = 384  # must match the embedding model in frontdesk.rag.embeddings


class Vector(UserDefinedType):
    """pgvector column. The extension lives in schema `extensions` (as on Supabase), and
    every reference is schema-qualified so nothing depends on the connection's search_path."""

    cache_ok = True

    def __init__(self, dim: int) -> None:
        self.dim = dim

    def get_col_spec(self, **kw) -> str:
        return f"extensions.vector({self.dim})"

    def bind_processor(self, dialect):
        return lambda v: None if v is None else "[" + ",".join(f"{x:.7g}" for x in v) + "]"

    def bind_expression(self, bindvalue):
        return cast(bindvalue, self)

    def result_processor(self, dialect, coltype):
        return lambda v: None if v is None else [float(x) for x in v.strip("[]").split(",")]


class KbDocument(Base):
    __tablename__ = "kb_documents"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.tenants.tenant_id"))
    slug: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    project_name: Mapped[str | None] = mapped_column(Text)
    lang: Mapped[str] = mapped_column(Text, server_default="en")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())

    __table_args__ = (UniqueConstraint("tenant_id", "id"), UniqueConstraint("tenant_id", "slug"))


class KbChunk(Base):
    __tablename__ = "kb_chunks"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    document_id: Mapped[int] = mapped_column(BigInteger)
    section_id: Mapped[str] = mapped_column(Text)
    part: Mapped[int] = mapped_column(Integer, server_default="0")
    heading: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    tsv = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('simple', coalesce(heading, '') || ' ' || text)", persisted=True),
    )

    __table_args__ = (
        _tenant_fk("kb_documents", "document_id"),
        UniqueConstraint("tenant_id", "document_id", "section_id", "part"),
        Index("ix_kb_chunks_tsv", "tsv", postgresql_using="gin"),
        Index(
            "ix_kb_chunks_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "extensions.vector_cosine_ops"},
        ),
    )


class LlmUsage(Base):
    """Model spend per day and model. Deployment-wide, so no tenant_id."""

    __tablename__ = "llm_usage"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    model: Mapped[str] = mapped_column(Text, primary_key=True)
    calls: Mapped[int] = mapped_column(Integer)
    input_tokens: Mapped[int] = mapped_column(BigInteger)
    output_tokens: Mapped[int] = mapped_column(BigInteger)
    cost_usd: Mapped[float] = mapped_column(Numeric(12, 6))


class FollowUp(Base):
    """One decision of the follow-up agent about one lead (a draft, a flag, or a wait)."""

    __tablename__ = "followups"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    lead_id: Mapped[int] = mapped_column(BigInteger)
    trigger: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)  # the message, when there is one
    reason: Mapped[str | None] = mapped_column(Text)  # the agent's own explanation
    # What the agent looked at: [{"tool": ..., "ok": ...}]
    steps: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    not_before: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    emailed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())

    __table_args__ = (
        _tenant_fk("leads", "lead_id"),
        UniqueConstraint("tenant_id", "id"),
        CheckConstraint(_in("trigger", FollowUpTrigger), name="trigger_valid"),
        CheckConstraint(_in("status", FollowUpStatus), name="status_valid"),
        Index(
            "uq_followups_one_open_per_lead",
            "tenant_id",
            "lead_id",
            unique=True,
            postgresql_where=text(
                "status IN (" + ", ".join(f"'{s.value}'" for s in OPEN_FOLLOWUP_STATUSES) + ")"
            ),
        ),
        Index("ix_followups_queue", "tenant_id", "status", "created_at"),
    )


class Consent(Base):
    """What a buyer agreed to. Either one chat (a visitor) or one account (signed in)."""

    __tablename__ = "consents"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[str | None] = mapped_column(
        ForeignKey(f"{SCHEMA}.tenants.tenant_id", ondelete="CASCADE")
    )
    thread_id: Mapped[str | None] = mapped_column(Text)
    buyer_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.buyers.id", ondelete="CASCADE")
    )
    notice_version: Mapped[str] = mapped_column(Text)
    # May we message them with follow-ups about homes they looked at? Separate, off by default.
    followups: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    given_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())

    __table_args__ = (
        CheckConstraint(
            "(buyer_id IS NOT NULL AND thread_id IS NULL) OR (buyer_id IS NULL AND "
            "thread_id IS NOT NULL AND tenant_id IS NOT NULL)",
            name="one_subject",
        ),
        Index(
            "uq_consents_thread", "tenant_id", "thread_id", unique=True,
            postgresql_where=text("thread_id IS NOT NULL"),
        ),
        Index(
            "uq_consents_buyer", "buyer_id", unique=True,
            postgresql_where=text("buyer_id IS NOT NULL"),
        ),
    )  # fmt: skip


class DeletionRequest(Base):
    """A request to delete someone's data, finished by the due date at the latest."""

    __tablename__ = "deletion_requests"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    scope: Mapped[str] = mapped_column(Text)  # chat: one conversation; account: everything
    tenant_id: Mapped[str | None] = mapped_column(
        ForeignKey(f"{SCHEMA}.tenants.tenant_id", ondelete="CASCADE")
    )
    thread_id: Mapped[str | None] = mapped_column(Text)
    buyer_id: Mapped[int | None] = mapped_column(BigInteger)
    requested_by: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_by: Mapped[str | None] = mapped_column(Text)
    # How many rows of each kind were removed. No names, numbers or text.
    summary: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))

    __table_args__ = (
        CheckConstraint("scope IN ('chat', 'account')", name="scope_valid"),
        CheckConstraint("status IN ('pending', 'completed', 'cancelled')", name="status_valid"),
        CheckConstraint("requested_by IN ('buyer', 'staff', 'agent')", name="requested_by_valid"),
        Index(
            "uq_deletion_pending_chat", "tenant_id", "thread_id", unique=True,
            postgresql_where=text("status = 'pending' AND scope = 'chat'"),
        ),
        Index(
            "uq_deletion_pending_account", "buyer_id", unique=True,
            postgresql_where=text("status = 'pending' AND scope = 'account'"),
        ),
        Index("ix_deletion_requests_due", "status", "due_at"),
    )  # fmt: skip
