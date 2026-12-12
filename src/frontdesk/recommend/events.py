"""What buyers do with homes: shown, asked about, booked a visit.

This is the real training data the ranking model is waiting for. Rows are tied to a
conversation id and a home, never to a name, phone number or email.
"""

from collections import defaultdict

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from frontdesk.db.models import Project, Slot, Unit, UnitEvent
from frontdesk.recommend.cf import ItemCF
from frontdesk.recommend.content import Item, Prefs, score_item
from frontdesk.recommend.model import features, normalise

INTEREST = ("asked", "booked")  # being shown a home says nothing about wanting it
PREF_ARGS = ("budget_min_inr", "budget_max_inr", "bhk", "locality", "min_sqft", "possession_by")
HISTORY_ROWS = 5000  # most recent actions used for "similar buyers"


def interest_by_thread(db: Session, tenant_id: str) -> dict[str, set[int]]:
    rows = db.execute(
        select(UnitEvent.thread_id, UnitEvent.unit_id)
        .where(
            UnitEvent.tenant_id == tenant_id,
            UnitEvent.kind.in_(INTEREST),
            UnitEvent.unit_id.is_not(None),
        )
        .order_by(UnitEvent.id.desc())
        .limit(HISTORY_ROWS)
    ).all()
    out: dict[str, set[int]] = defaultdict(set)
    for thread, unit in rows:
        out[thread].add(unit)
    return dict(out)


def similar_scores(db: Session, tenant_id: str, thread_id: str | None) -> dict[int, float]:
    """0..1 per home, from buyers whose interest overlaps this one's. Empty for a new buyer."""
    if not thread_id:
        return {}
    everyone = interest_by_thread(db, tenant_id)
    mine = everyone.pop(thread_id, set())
    if not mine:
        return {}
    return normalise(ItemCF().fit(everyone).scores(mine))


def _shown(db: Session, tenant_id: str, thread_id: str, prefs: Prefs, unit_ids: list[int]):
    similar = similar_scores(db, tenant_id, thread_id)
    rows = db.execute(
        select(Unit, Project)
        .join(Project, and_(Project.tenant_id == Unit.tenant_id, Project.id == Unit.project_id))
        .where(Unit.tenant_id == tenant_id, Unit.id.in_(unit_ids))
    ).all()
    for u, p in rows:
        item = Item(u.id, p.id, p.name, p.locality, p.city, u.bhk, u.carpet_sqft, u.price_inr,
                    p.possession_date, u.floor)  # fmt: skip
        yield UnitEvent(
            tenant_id=tenant_id,
            thread_id=thread_id,
            kind="shown",
            unit_id=u.id,
            project_id=p.id,
            # what the model would have seen, so it can later learn from the outcome
            features=features(score_item(item, prefs), prefs, similar.get(u.id, 0.0)),
        )


def record_tool_use(db: Session, tenant_id: str, thread_id: str, tool: str, args: dict, result):
    """Note what a successful tool call tells us about the buyer's interest."""
    if not result.ok:
        return
    if tool == "recommend_units":
        wanted = {k: args[k] for k in PREF_ARGS if args.get(k) is not None}
        ids = [r.unit_id for r in result.data.recommendations]
        if ids:
            prefs = _prefs(wanted)
            db.add_all(list(_shown(db, tenant_id, thread_id, prefs, ids)))
    elif tool == "get_unit_fact":
        unit_id = int(args["unit_id"])
        project_id = db.scalar(
            select(Unit.project_id).where(Unit.tenant_id == tenant_id, Unit.id == unit_id)
        )
        db.add(
            UnitEvent(
                tenant_id=tenant_id, thread_id=thread_id, kind="asked",
                unit_id=unit_id, project_id=project_id,
            )
        )  # fmt: skip
    elif tool == "hold_visit":
        project_id = db.scalar(
            select(Slot.project_id).where(
                Slot.tenant_id == tenant_id, Slot.id == result.data.slot_id
            )
        )
        unit_id = args.get("unit_id")
        db.add(
            UnitEvent(
                tenant_id=tenant_id, thread_id=thread_id, kind="booked",
                unit_id=int(unit_id) if unit_id is not None else None, project_id=project_id,
            )
        )  # fmt: skip


def _prefs(wanted: dict) -> Prefs:
    """Tool arguments arrive as JSON, so a date is still a string here."""
    from frontdesk.tools.registry import RecommendUnitsArgs

    parsed = RecommendUnitsArgs(**wanted).model_dump()
    return Prefs(**{k: parsed[k] for k in PREF_ARGS})


def training_examples(db: Session) -> list[tuple[str, int, dict[str, float], int]]:
    """(conversation, home, features, label) for every home that was shown. The label is 1
    if that buyer then asked about it or booked a visit to it (or to its project)."""
    rows = db.scalars(select(UnitEvent).order_by(UnitEvent.id)).all()
    wanted: dict[tuple[str, str], list[UnitEvent]] = defaultdict(list)
    for e in rows:
        if e.kind in INTEREST:
            wanted[(e.tenant_id, e.thread_id)].append(e)

    seen: dict[tuple[str, str, int], tuple[str, int, dict[str, float], int]] = {}
    for e in rows:
        if e.kind != "shown":
            continue
        thread = (e.tenant_id, e.thread_id)
        label = int(
            any(
                later.id > e.id
                and (
                    later.unit_id == e.unit_id
                    or (later.unit_id is None and later.project_id == e.project_id)
                )
                for later in wanted.get(thread, [])
            )
        )
        key = (*thread, e.unit_id)
        if key not in seen or label > seen[key][3]:
            seen[key] = (f"{e.tenant_id}/{e.thread_id}", e.unit_id, e.features, label)
    return list(seen.values())
