"""Synthetic knowledge base (brochures, FAQs, process guides). All fictional.

Each project gets a brochure and an FAQ whose facts differ (pool, EV charging, pets,
distances...), so retrieval has to find the *right* project, not just any brochure.
Brochures deliberately carry an outdated "launch offer" price: the search tool must
mask money in retrieved text, because prices may only come from the live units table.

A chunk is one section. Keys are "<doc slug>#<section id>".
"""

from dataclasses import dataclass

from frontdesk.seed.data import PROJECTS, ProjectSpec


@dataclass(frozen=True)
class Section:
    id: str
    heading: str
    text: str


@dataclass(frozen=True)
class Doc:
    slug: str
    title: str
    lang: str
    sections: tuple[Section, ...]
    project_name: str | None = None


def slugify(s: str) -> str:
    return "-".join("".join(c.lower() if c.isalnum() else " " for c in s).split())


# project name -> facts
FACTS: dict[str, dict] = {
    "Aarav Skyline": {
        "towers": 3,
        "floors": 32,
        "pool": "a rooftop infinity pool",
        "clubhouse": 18000,
        "sports": "a squash court, a table-tennis room and a jogging track",
        "ev": "EV charging points in every basement bay",
        "school": 1.5,
        "hospital": 3,
        "transit": "the expressway is 4 km away and a metro station is planned about 2 km from the gate",
        "parking": "two covered car spaces per 3 BHK and one per 2 BHK",
        "pets": "pets are welcome with a registered vaccination card",
        "progress": 55,
        "power": "100% DG backup for common areas and 2 kVA per flat",
        "water": "treated-water supply and rainwater harvesting",
        "launch": 9800000,
    },
    "Kaveri Greens": {
        "towers": 5,
        "floors": 14,
        "pool": "a family pool with a separate kids' pool",
        "clubhouse": 12000,
        "sports": "a cricket net, a badminton court and a yoga lawn",
        "ev": "EV charging in visitor parking only",
        "school": 0.8,
        "hospital": 2.5,
        "transit": "the IT park shuttle stop is 600 m away and the nearest suburban rail station is 5 km away",
        "parking": "one covered car space per flat and visitor parking near each tower",
        "pets": "pets are allowed on the ground-floor garden side only",
        "progress": 78,
        "power": "full DG backup for lifts and common areas",
        "water": "a sewage treatment plant and drip-irrigated gardens",
        "launch": 6200000,
    },
    "Lakeview Residences": {
        "towers": 2,
        "floors": 24,
        "pool": "a lake-facing sky deck with a lap pool",
        "clubhouse": 15000,
        "sports": "a tennis court, a skating rink and a cycling track",
        "ev": "no EV charging yet, conduits are laid for future installation",
        "school": 2,
        "hospital": 4,
        "transit": "the outer ring road is 3 km away and the nearest metro station is 7 km away",
        "parking": "two covered car spaces for every 3 BHK",
        "pets": "pets are not allowed in the towers; a pet park is provided",
        "progress": 22,
        "power": "partial DG backup, lifts and pumps only",
        "water": "lake-front landscaping with a groundwater recharge pit",
        "launch": 7400000,
    },
    "Palm Terrace": {
        "towers": 4,
        "floors": 18,
        "pool": "a palm-court pool and an indoor heated pool",
        "clubhouse": 16000,
        "sports": "a basketball half-court, a gym and a meditation hall",
        "ev": "EV charging at 20 percent of parking bays",
        "school": 1,
        "hospital": 2,
        "transit": "the IT corridor bus stop is 400 m away and the beach road is 6 km away",
        "parking": "one covered car space per 2 BHK and two per 3 BHK",
        "pets": "pets are welcome, a vet visits the clubhouse monthly",
        "progress": 85,
        "power": "100% DG backup and solar lighting in common areas",
        "water": "a desalination-free borewell plus metro water connection",
        "launch": 5800000,
    },
    "Orchid Heights": {
        "towers": 2,
        "floors": 28,
        "pool": "a sky lounge with a plunge pool",
        "clubhouse": 10000,
        "sports": "a co-working lounge, a squash court and a kids' play zone",
        "ev": "EV charging in all tower basements",
        "school": 1.2,
        "hospital": 3.5,
        "transit": "the purple-line style metro station is 1.5 km away and the tech park is 3 km away",
        "parking": "one covered car space per 1 BHK and two per 3 BHK",
        "pets": "small pets are allowed; large breeds need society approval",
        "progress": 40,
        "power": "DG backup for lifts, pumps and 1 kVA per flat",
        "water": "greywater recycling for gardens and flushing",
        "launch": 7100000,
    },
}


def _lakh(x: int) -> str:
    return f"₹{x / 100000:g} lakh"


def _project_docs(p: ProjectSpec) -> list[Doc]:
    f = FACTS[p.name]
    slug = slugify(p.name)
    possession = p.possession.strftime("%B %Y")
    rera = (
        f"Its RERA registration is {p.rera_id}."
        if p.rera_id
        else "Its RERA registration number is not on file with us yet."
    )
    bhks = ", ".join(f"{b} BHK" for b in p.bhks)
    brochure = Doc(
        slug=f"{slug}-brochure",
        title=f"{p.name} brochure",
        lang="en",
        project_name=p.name,
        sections=(
            Section(
                "overview",
                "Overview",
                f"{p.name} is a residential community in {p.locality}, {p.city}, with {f['towers']} towers of up to "
                f"{f['floors']} floors offering {bhks} homes. {rera} Launch offer from {_lakh(f['launch'])}* "
                "(terms apply, subject to change).",
            ),
            Section(
                "amenities",
                "Amenities",
                f"Residents get {f['pool']}, a {f['clubhouse']:,} sq ft clubhouse, and sports facilities including "
                f"{f['sports']}. Gardens, a children's play area and 24x7 security with CCTV are included.",
            ),
            Section(
                "connectivity",
                "Location and connectivity",
                f"{p.name} is in {p.locality}, {p.city}. Nearby: a school about {f['school']} km away and a hospital "
                f"about {f['hospital']} km away. Getting around: {f['transit']}.",
            ),
            Section(
                "construction",
                "Construction status and possession",
                f"Construction is about {f['progress']} percent complete. Possession is planned for {possession}, "
                "subject to approvals and force majeure. Exact dates are confirmed by the sales team.",
            ),
            Section(
                "parking",
                "Parking and utilities",
                f"Parking: {f['parking']}. EV: {f['ev']}. Power: {f['power']}. Water: {f['water']}.",
            ),
            Section(
                "units",
                "Unit types",
                f"Available configurations are {bhks}. Carpet areas, floors and facings vary by tower; "
                "current availability and prices are shown by our live inventory, not this brochure.",
            ),
        ),
    )
    faq = Doc(
        slug=f"{slug}-faq",
        title=f"{p.name} FAQ (English + Hinglish)",
        lang="hinglish",
        project_name=p.name,
        sections=(
            Section(
                "faq-parking",
                "Parking",
                f"Q: {p.name} mein parking kitni milti hai? A: {f['parking']}. EV ke baare mein: {f['ev']}.",
            ),
            Section(
                "faq-pets",
                "Pets",
                f"Q: Kya {p.name} mein pets allowed hain? A: {f['pets']}.",
            ),
            Section(
                "faq-pool",
                "Pool and clubhouse",
                f"Q: {p.name} mein swimming pool aur clubhouse hai kya? A: Haan, {f['pool']} hai aur "
                f"{f['clubhouse']:,} sq ft ka clubhouse hai.",
            ),
            Section(
                "faq-possession",
                "Possession",
                f"Q: {p.name} ka possession kab milega? A: Possession {possession} tak planned hai, "
                f"abhi construction lagbhag {f['progress']} percent complete hai. Final date team confirm karegi.",
            ),
            Section(
                "faq-school",
                "Schools and hospitals",
                f"Q: {p.locality} mein school aur hospital kitna door hai? A: School lagbhag {f['school']} km aur "
                f"hospital lagbhag {f['hospital']} km door hai.",
            ),
            Section(
                "faq-transit",
                "Metro and commute",
                f"Q: {p.name} se metro ya main road kitna door hai? A: {f['transit']}.",
            ),
        ),
    )
    return [brochure, faq]


def _generic_docs(tenant_name: str, contact: str) -> list[Doc]:
    return [
        Doc(
            "buying-process",
            "How buying a home works",
            "en",
            sections=(
                Section(
                    "steps",
                    "Steps from enquiry to possession",
                    "The usual journey is: enquiry, site visit, shortlisting a unit, booking with an application form, "
                    "loan sanction if needed, agreement for sale, registration, construction-linked instalments and possession.",
                ),
                Section(
                    "booking",
                    "Booking",
                    f"{tenant_name} does not take any payment in chat. Booking amounts and payment instructions are given "
                    "only by a sales executive in person or on the official booking form.",
                ),
                Section(
                    "agreement",
                    "Agreement for sale",
                    "The agreement for sale lists the unit, carpet area, payment schedule and possession date. "
                    "Read it fully and take legal advice before signing.",
                ),
            ),
        ),
        Doc(
            "home-loan-guide",
            "Home loan guide",
            "en",
            sections=(
                Section(
                    "eligibility",
                    "Eligibility",
                    "Banks look at income, existing EMIs, credit score, age and the property. Salaried and self-employed "
                    "buyers can apply; co-applicants can improve eligibility.",
                ),
                Section(
                    "documents",
                    "Documents for a loan",
                    "Typically: ID and address proof, income proof such as salary slips or ITR, bank statements, "
                    "and the property documents shared by the developer.",
                ),
                Section(
                    "subvention",
                    "Payment plans and loans",
                    "Construction-linked plans release the loan in stages as each construction milestone is reached, so "
                    "EMI starts on the amount disbursed so far. Ask the sales team which plans are open for a project.",
                ),
                Section(
                    "faq-loan-hinglish",
                    "Home loan FAQ (Hinglish)",
                    "Q: Home loan kaise milega? A: Bank income, credit score aur property ke documents dekhta hai. "
                    "Hum approved banks ke saath coordination mein madad karte hain, loan ka final decision bank ka hota hai.",
                ),
            ),
        ),
        Doc(
            "visit-policy",
            "Site visit policy",
            "en",
            sections=(
                Section(
                    "booking-visit",
                    "Booking a visit",
                    "Site visits are by appointment. You choose a slot and our team confirms it. A visit is never "
                    "final until a team member approves it.",
                ),
                Section(
                    "what-to-bring",
                    "What to bring",
                    "Carry a photo ID. Wear comfortable shoes; some tours include an under-construction area.",
                ),
                Section(
                    "reschedule",
                    "Rescheduling and cancelling",
                    "You can reschedule or cancel a visit by telling the chat or calling the sales desk at "
                    f"{contact}. Please give at least a few hours' notice.",
                ),
                Section(
                    "visit-hours",
                    "Visit timings",
                    "Site visits run from 10 AM to 7 PM, seven days a week, in 45 minute slots.",
                ),
            ),
        ),
        Doc(
            "documents-checklist",
            "Documents checklist for buyers",
            "en",
            sections=(
                Section(
                    "identity",
                    "Identity and address",
                    "PAN, Aadhaar or passport, and a recent address proof. Please never share these in chat; "
                    "bring copies to the site visit.",
                ),
                Section(
                    "property-docs",
                    "Property documents to ask for",
                    "Ask for the RERA registration certificate, approved plans, commencement certificate, title "
                    "documents and the draft agreement for sale before paying anything.",
                ),
                Section(
                    "nri-docs",
                    "Extra documents for NRIs",
                    "Passport, visa or OCI card, overseas address proof, a power of attorney if someone signs for you, "
                    "and remittance through an NRE or NRO account.",
                ),
            ),
        ),
        Doc(
            "rera-explained",
            "RERA explained",
            "en",
            sections=(
                Section(
                    "what-is-rera",
                    "What is RERA",
                    "RERA is the Real Estate (Regulation and Development) Act. Projects above a size threshold must "
                    "register with the state authority and publish their details.",
                ),
                Section(
                    "check-registration",
                    "Checking a project's RERA registration",
                    "Take the registration number and look it up on your state RERA website. We never claim a project is "
                    "'RERA approved'; registration is shown by its number on the authority's site.",
                ),
                Section(
                    "faq-rera-hinglish",
                    "RERA FAQ (Hinglish)",
                    "Q: RERA number kaise check karein? A: State RERA website par project ka registration number "
                    "daalkar details dekh sakte hain. Jis project ka number hamare paas nahi hai, wahan team se confirm kijiye.",
                ),
            ),
        ),
        Doc(
            "nri-buyers",
            "Guide for NRI buyers",
            "en",
            sections=(
                Section(
                    "nri-eligibility",
                    "Can NRIs buy",
                    "NRIs and OCI holders can generally buy residential property in India. Agricultural land and "
                    "plantation property have restrictions.",
                ),
                Section(
                    "nri-payments",
                    "Payments for NRIs",
                    "Payments go through banking channels from an NRE, NRO or FCNR account. Cash is not accepted.",
                ),
                Section(
                    "nri-visit",
                    "Virtual visits",
                    "If you cannot travel, our team can arrange a video walkthrough of the sample flat and site.",
                ),
            ),
        ),
        Doc(
            "cancellation-policy",
            "Booking cancellation and refunds",
            "en",
            sections=(
                Section(
                    "process",
                    "Cancellation process",
                    "Cancellations are handled in writing by the sales team. Deductions and refund timelines depend "
                    "on the signed agreement and the stage of the booking.",
                ),
                Section(
                    "what-chat-cannot-do",
                    "What chat cannot do",
                    "This chat cannot promise a refund amount or waive charges. A team member will explain the "
                    "terms that apply to your booking.",
                ),
            ),
        ),
    ]


def build_corpus(tenant_id: str, tenant_name: str, contact: str) -> list[Doc]:
    docs: list[Doc] = []
    for p in PROJECTS:
        if p.tenant_id == tenant_id:
            docs += _project_docs(p)
    return docs + _generic_docs(tenant_name, contact)
