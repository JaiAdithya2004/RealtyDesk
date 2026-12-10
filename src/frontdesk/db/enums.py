from enum import StrEnum


class UnitStatus(StrEnum):
    AVAILABLE = "available"
    HELD = "held"
    SOLD = "sold"


class SlotStatus(StrEnum):
    FREE = "free"
    HELD = "held"
    BOOKED = "booked"


class VisitStatus(StrEnum):
    HELD = "held"
    PENDING_APPROVAL = "pending_approval"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


# Visits in these states occupy a slot (used by the partial unique index).
ACTIVE_VISIT_STATUSES = (
    VisitStatus.HELD,
    VisitStatus.PENDING_APPROVAL,
    VisitStatus.CONFIRMED,
)


class LeadStatus(StrEnum):
    NEW = "new"
    QUALIFIED = "qualified"
    VISIT_BOOKED = "visit_booked"
    HANDOFF = "handoff"
    CLOSED = "closed"


class HandoffStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"


class MessageRole(StrEnum):
    BUYER = "buyer"
    AGENT = "agent"
    STAFF = "staff"
    SYSTEM = "system"


class Lang(StrEnum):
    EN = "en"
    HINGLISH = "hinglish"
    HI_DEVA = "hi-deva"


class HandoffReason(StrEnum):
    PAYMENT = "payment"
    COMMUNITY_STEERING = "community_steering"
    PRICE_DISPUTE = "price_dispute"
    STALE_DATA = "stale_data"
    USER_REQUEST = "user_request"
    GUARD_FAILURE = "guard_failure"
    OTHER = "other"


class DataSource(StrEnum):
    """Provenance of a project/unit row. Only RERA-published facts are 'real'; unit prices
    and availability usually are not, so most demo rows are sample_illustrative."""

    RERA_PUBLIC = "rera_public"
    BROCHURE = "brochure"
    PARTNER_FEED = "partner_feed"
    SAMPLE = "sample_illustrative"
