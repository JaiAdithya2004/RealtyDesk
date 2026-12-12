from enum import StrEnum


class UnitStatus(StrEnum):
    AVAILABLE = "available"
    HELD = "held"
    SOLD = "sold"


class SlotStatus(StrEnum):
    FREE = "free"
    HELD = "held"
    BOOKED = "booked"
    BLOCKED = "blocked"  # the company closed it: holiday, busy elsewhere, or not a visit time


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


class LeadOutcome(StrEnum):
    DECIDING = "deciding"
    BOUGHT = "bought"
    LOST = "lost"


class HandoffStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"


class FollowUpMode(StrEnum):
    OFF = "off"
    APPROVAL = "approval"  # the agent drafts, staff send
    AUTO = "auto"  # the agent sends within the limits


class FollowUpTrigger(StrEnum):
    QUIET = "quiet"
    AFTER_VISIT = "after_visit"


class FollowUpStatus(StrEnum):
    DRAFTING = "drafting"
    PENDING_APPROVAL = "pending_approval"
    SENT = "sent"
    REJECTED = "rejected"
    FLAGGED = "flagged"  # the agent asked a person to take over
    DISMISSED = "dismissed"
    WAITED = "waited"  # the agent chose to hold off for now


# At most one of these per lead at a time.
OPEN_FOLLOWUP_STATUSES = (
    FollowUpStatus.DRAFTING,
    FollowUpStatus.PENDING_APPROVAL,
    FollowUpStatus.FLAGGED,
)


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
