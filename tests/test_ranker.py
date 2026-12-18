"""The learned ranking model and the buyer activity it will learn from."""

from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.config import get_settings
from frontdesk.db import models as m
from frontdesk.recommend import Item, Prefs, score_item
from frontdesk.recommend.events import (
    record_tool_use,
    similar_scores,
    training_examples,
)
from frontdesk.recommend.model import FEATURES, Ranker, features, fit_logistic, saved_ranker
from frontdesk.recommend.train import compare, make_world, train_simulated, wins
from frontdesk.tools.recommend import recommend_units
from tests.conftest import NOW
from tests.test_recommend import PROTECTED

T = "aarav_realty"


def item(uid, price=8_000_000, bhk=2, loc="Baner"):
    return Item(uid, 1, "P", loc, "Pune", bhk, 950, price, date(2027, 6, 1))


def test_the_model_only_sees_the_home_and_what_was_asked():
    x = features(score_item(item(1), Prefs(budget_max_inr=9_000_000, bhk=2)), Prefs(), 0.5)
    assert set(x) == set(FEATURES)
    for name in FEATURES:
        assert not any(tok in name.split("_") for tok in PROTECTED - {"origin"}), name


def test_training_learns_which_way_a_feature_points():
    rows = [{"bhk_fit": float(i % 2)} for i in range(40)]
    ranker = fit_logistic(rows, [i % 2 for i in range(40)], epochs=200)
    assert ranker.weights["bhk_fit"] > 1
    assert ranker.probability({"bhk_fit": 1.0}) > ranker.probability({"bhk_fit": 0.0})
    assert fit_logistic(rows, [i % 2 for i in range(40)], epochs=200) == ranker


def test_a_saved_model_loads_and_a_broken_one_is_ignored(tmp_path):
    path = tmp_path / "model.json"
    ranker = Ranker(dict.fromkeys(FEATURES, 0.5), -1.0, "test")
    ranker.save(path)
    assert Ranker.load(path) == ranker
    path.write_text('{"weights": {}}', encoding="utf-8")
    assert Ranker.load(path) is None
    assert Ranker.load(tmp_path / "missing.json") is None


def test_a_freshly_trained_model_beats_the_formula_on_unseen_buyers():
    ranker = train_simulated(seeds=(21,), n_buyers=150)
    unseen = make_world(22, 150)
    results = {
        "new": compare(ranker, unseen, with_history=False),
        "returning": compare(ranker, unseen, with_history=True),
    }
    assert wins(results), results


def test_the_model_that_ships_loads():
    assert saved_ranker() is not None


@pytest.mark.db
def test_formula_setting_orders_by_match(db: Session, monkeypatch):
    monkeypatch.setattr(get_settings(), "recommend_ranker", "formula")
    r = recommend_units(db, T, budget_max_inr=20_000_000, bhk=2, limit=10, now=NOW)
    scores = [x.match_pct for x in r.data.recommendations]
    assert scores == sorted(scores, reverse=True)


@pytest.mark.db
def test_buyer_activity_is_recorded_and_becomes_training_data(db: Session):
    args = {"budget_max_inr": 20_000_000, "bhk": 2, "possession_by": "2029-01-01"}
    result = recommend_units(
        db, T, budget_max_inr=20_000_000, bhk=2, possession_by=date(2029, 1, 1), now=NOW
    )
    record_tool_use(db, T, f"{T}:a", "recommend_units", args, result)
    shown = [r.unit_id for r in result.data.recommendations]
    picked = shown[1]

    class Ok:
        ok = True

    record_tool_use(db, T, f"{T}:a", "get_unit_fact", {"unit_id": picked}, Ok())
    db.flush()

    rows = db.scalars(select(m.UnitEvent).where(m.UnitEvent.thread_id == f"{T}:a")).all()
    assert sorted(e.unit_id for e in rows if e.kind == "shown") == sorted(shown)
    assert all(set(e.features) == set(FEATURES) for e in rows if e.kind == "shown")
    labels = {unit: label for thread, unit, _, label in training_examples(db)}
    assert labels[picked] == 1 and sum(labels.values()) == 1


@pytest.mark.db
def test_similar_buyers_need_history_and_stay_inside_one_company(db: Session):
    ids = db.scalars(select(m.Unit.id).where(m.Unit.tenant_id == T).order_by(m.Unit.id)).all()
    a, b = ids[0], ids[1]
    for thread, units in (("x", (a, b)), ("y", (a, b)), ("me", (a,))):
        db.add_all(
            m.UnitEvent(tenant_id=T, thread_id=thread, kind="asked", unit_id=u) for u in units
        )
    db.flush()
    assert similar_scores(db, T, "me") == {b: 1.0}
    assert similar_scores(db, T, "someone new") == {}
    assert similar_scores(db, T, None) == {}
    assert similar_scores(db, "kestrel_homes", "me") == {}
