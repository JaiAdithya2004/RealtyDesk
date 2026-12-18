"""Deterministic synthetic dataset. No database needed to build it.

Everything is fictional: builders, projects, people, phone numbers. RERA ids
are obviously fake (`RERA-...`) and one project has none on file, so the
"never claim RERA approved" guard has something real to be tested against.

Deliberate test hooks:
  * ~20% of units have an `as_of` older than the tenant's staleness limit.
  * Lakeview Residences has ALL slots stale -> agent must say "I will confirm".
  * Lakeview Residences has no RERA id on file.
  * Two tenants, so tenant isolation can be tested.
"""

import hashlib
import random
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from frontdesk.common.timeutil import IST

SEED = 42

# (min_sqft, max_sqft) of carpet area per BHK.
CARPET = {1: (450, 600), 2: (750, 1000), 3: (1150, 1500), 4: (1800, 2300)}
FACINGS = ["North", "South", "East", "West", "North-East", "South-East"]
SLOT_TIMES = [time(11, 0), time(14, 0), time(16, 30)]
SLOT_MINUTES = 45
SLOT_DAYS = 14


@dataclass(frozen=True)
class ProjectSpec:
    tenant_id: str
    name: str
    city: str
    locality: str
    rera_id: str | None
    possession: date
    bhks: tuple[int, ...]
    rate_range: tuple[int, int]  # INR per carpet sqft
    n_units: int
    stale_slots: bool = False


TENANTS = [
    {
        "tenant_id": "aarav_realty",
        "name": "Aarav Realty",
        "staleness_hours": 24,
        "listed": True,
        "handoff_contact": "sales@aaravrealty.example",
    },
    {
        "tenant_id": "kestrel_homes",
        "name": "Kestrel Homes Brokerage",
        "staleness_hours": 12,
        "listed": True,
        "handoff_contact": "desk@kestrelhomes.example",
    },
]

PROJECTS = [
    ProjectSpec(
        "aarav_realty",
        "Aarav Skyline",
        "Gurgaon",
        "Sector 82",
        "RERA-GGM-001",
        date(2028, 6, 30),
        (2, 3, 4),
        (15000, 19000),
        20,
    ),
    ProjectSpec(
        "aarav_realty",
        "Kaveri Greens",
        "Pune",
        "Hinjewadi Phase 2",
        "RERA-PNQ-002",
        date(2027, 12, 31),
        (1, 2, 3),
        (9000, 11500),
        20,
    ),
    ProjectSpec(
        "aarav_realty",
        "Lakeview Residences",
        "Hyderabad",
        "Gachibowli",
        None,
        date(2029, 3, 31),
        (2, 3),
        (8500, 10500),
        20,
        stale_slots=True,
    ),
    ProjectSpec(
        "kestrel_homes",
        "Palm Terrace",
        "Chennai",
        "OMR Sholinganallur",
        "RERA-MAA-004",
        date(2027, 9, 30),
        (2, 3),
        (7500, 9500),
        12,
    ),
    ProjectSpec(
        "kestrel_homes",
        "Orchid Heights",
        "Bengaluru",
        "Whitefield",
        None,
        date(2028, 12, 31),
        (1, 2, 3),
        (9500, 12500),
        12,
    ),
]

SEED_LEADS = [
    # (name, phone, lang, bhk, budget_min, budget_max, status)
    ("Rohan Mehta", "+910000000001", "en", 3, 20_000_000, 28_000_000, "visit_booked"),
    ("Priya Nair", "+910000000002", "hinglish", 2, 8_000_000, 11_000_000, "visit_booked"),
    ("Sandeep Rao", "+910000000003", "en", 2, 9_000_000, 13_000_000, "qualified"),
    ("Anjali Verma", "+910000000004", "hinglish", 3, 15_000_000, 19_000_000, "handoff"),
    ("Imran Sheikh", "+910000000005", "en", 1, 4_500_000, 6_500_000, "new"),
]


@dataclass
class Dataset:
    now: datetime
    tenants: list[dict] = field(default_factory=list)
    projects: list[dict] = field(default_factory=list)
    units: list[dict] = field(default_factory=list)  # carry project_name
    slots: list[dict] = field(default_factory=list)  # carry project_name
    leads: list[dict] = field(default_factory=list)
    visits: list[dict] = field(default_factory=list)  # carry lead_thread / slot key
    handoffs: list[dict] = field(default_factory=list)
    staff: list[dict] = field(default_factory=list)


def _round_price(x: float) -> int:
    """Round to the nearest Rs 50,000, like real listings."""
    return int(round(x / 50_000) * 50_000)


STAFF = [("staff_anita", "Anita Desai"), ("staff_rahul", "Rahul Khanna")]


DEV_PASSWORD = "dev-password-123"  # demo only; real staff choose their own via an invitation


def staff_token(tenant_id: str, staff_id: str) -> str:
    """Dev-only bearer token. Real deployments issue random tokens."""
    return f"dev-staff-token-{tenant_id}-{staff_id}"


def _site_key_hash(tenant_id: str) -> str:
    return hashlib.sha256(f"dev-site-key-{tenant_id}".encode()).hexdigest()


def build_dataset(now: datetime, seed: int = SEED) -> Dataset:
    rng = random.Random(seed)
    ds = Dataset(now=now)
    limits = {t["tenant_id"]: t["staleness_hours"] for t in TENANTS}

    for t in TENANTS:
        ds.tenants.append(
            dict(
                **t,
                site_key_hash=_site_key_hash(t["tenant_id"]),
                office_hours={
                    "tz": "Asia/Kolkata",
                    "days": "mon-sun",
                    "open": "10:00",
                    "close": "19:00",
                },
                banned_claims=[
                    "rera approved",
                    "guaranteed returns",
                    "assured returns",
                    "best investment",
                ],
                allowed_origins=["http://localhost:3000"],
            )
        )

    for t in TENANTS:
        for staff_id, name in STAFF:
            ds.staff.append(
                {
                    "tenant_id": t["tenant_id"],
                    "staff_id": staff_id,
                    "name": name,
                    # Seed-only sign-in for the demo: anita@<tenant>.example, see DEV_PASSWORD.
                    "email": f"{staff_id.removeprefix('staff_')}@{t['tenant_id'].replace('_', '')}.example",
                    "role": "admin" if staff_id == "staff_anita" else "staff",
                    "token_hash": hashlib.sha256(
                        staff_token(t["tenant_id"], staff_id).encode()
                    ).hexdigest(),
                }
            )

    for p in PROJECTS:
        limit_h = limits[p.tenant_id]
        ds.projects.append(
            {
                "tenant_id": p.tenant_id,
                "name": p.name,
                "city": p.city,
                "locality": p.locality,
                "rera_id": p.rera_id,
                "possession_date": p.possession,
                "as_of": now - timedelta(hours=rng.uniform(0.5, 6)),
            }
        )

        n_stale = max(2, round(p.n_units * 0.2))
        stale_idx = set(rng.sample(range(p.n_units), n_stale))
        seen: set[str] = set()
        for i in range(p.n_units):
            bhk = rng.choice(p.bhks)
            carpet = rng.randrange(CARPET[bhk][0], CARPET[bhk][1] + 1, 5)
            rate = rng.randint(*p.rate_range)
            floor = rng.randint(1, 25)
            unit_no = f"{rng.choice('ABC')}-{floor}{rng.randint(1, 6):02d}"
            while unit_no in seen:
                unit_no = f"{rng.choice('ABC')}-{floor}{rng.randint(1, 6):02d}"
            seen.add(unit_no)
            roll = rng.random()
            status = "sold" if roll < 0.15 else "held" if roll < 0.25 else "available"
            if i in stale_idx:
                age = timedelta(hours=rng.uniform(limit_h + 6, 24 * 10))
            else:
                age = timedelta(hours=rng.uniform(0.2, limit_h * 0.5))
            ds.units.append(
                {
                    "tenant_id": p.tenant_id,
                    "project_name": p.name,
                    "unit_no": unit_no,
                    "bhk": bhk,
                    "carpet_sqft": carpet,
                    "floor": floor,
                    "facing": rng.choice(FACINGS),
                    "price_inr": _round_price(carpet * rate),
                    "status": status,
                    "as_of": now - age,
                }
            )

        slot_as_of = (
            now - timedelta(days=3)
            if p.stale_slots
            else now - timedelta(minutes=rng.randint(5, 90))
        )
        today = now.astimezone(IST).date()
        for d in range(1, SLOT_DAYS + 1):
            for t in SLOT_TIMES:
                start = datetime.combine(today + timedelta(days=d), t, tzinfo=IST)
                ds.slots.append(
                    {
                        "tenant_id": p.tenant_id,
                        "project_name": p.name,
                        "starts_at": start,
                        "ends_at": start + timedelta(minutes=SLOT_MINUTES),
                        "status": "booked" if rng.random() < 0.25 else "free",
                        "as_of": slot_as_of,
                    }
                )

    # Pre-existing leads: five for aarav_realty, one for kestrel_homes.
    for n, (name, phone, lang, bhk, lo, hi, status) in enumerate(SEED_LEADS, start=1):
        ds.leads.append(
            {
                "tenant_id": "aarav_realty",
                "thread_id": f"aarav_realty:seed_{n:02d}",
                "name": name,
                "phone": phone,
                "email": None,
                "lang": lang,
                "bhk": bhk,
                "budget_min_inr": lo,
                "budget_max_inr": hi,
                "status": status,
            }
        )
    ds.leads.append(
        {
            "tenant_id": "kestrel_homes",
            "thread_id": "kestrel_homes:seed_01",
            "name": "Meera Iyer",
            "phone": "+910000000006",
            "email": None,
            "lang": "en",
            "bhk": 2,
            "budget_min_inr": 7_000_000,
            "budget_max_inr": 9_000_000,
            "status": "new",
        }
    )

    # Every booked slot must have a confirmed visit, or the booking invariant is a lie.
    by_tenant_leads: dict[str, list[dict]] = {}
    for lead in ds.leads:
        by_tenant_leads.setdefault(lead["tenant_id"], []).append(lead)
    for i, s in enumerate(x for x in ds.slots if x["status"] == "booked"):
        lead = by_tenant_leads[s["tenant_id"]][i % len(by_tenant_leads[s["tenant_id"]])]
        ds.visits.append(
            {
                "tenant_id": s["tenant_id"],
                "lead_thread": lead["thread_id"],
                "project_name": s["project_name"],
                "slot_starts_at": s["starts_at"],
                "status": "confirmed",
                "approved_by": "seed_staff",
                "decided_at": now - timedelta(days=3),
            }
        )

    ds.handoffs = [
        {
            "tenant_id": "aarav_realty",
            "lead_thread": "aarav_realty:seed_04",
            "reason": "payment",
            "summary": "Buyer offered to transfer a token amount to hold a unit.",
        },
        {
            "tenant_id": "aarav_realty",
            "lead_thread": "aarav_realty:seed_03",
            "reason": "community_steering",
            "summary": "Buyer asked to only see societies by community; declined and escalated.",
        },
    ]
    return ds
