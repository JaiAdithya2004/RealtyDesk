import dataclasses
from datetime import date

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from frontdesk.recommend import Item, Prefs, content, rank, score_item
from frontdesk.recommend.cf import ItemCF
from frontdesk.recommend.evaluate import evaluate
from frontdesk.recommend.metrics import ndcg_at_k, precision_at_k, recall_at_k
from frontdesk.tools import LLM_TOOL_SPECS
from frontdesk.tools.recommend import recommend_units
from tests.conftest import NOW

PROTECTED = {
    "religion", "caste", "gender", "sex", "marital", "married", "nationality", "family", "kids",
    "children", "age", "disability", "ethnicity", "race", "community", "name", "surname",
    "origin", "orientation", "occupation",
}  # fmt: skip


def item(uid, price=8_000_000, bhk=2, loc="Baner", sqft=950, poss=date(2027, 6, 1)):
    return Item(uid, 1, "P", loc, "Pune", bhk, sqft, price, poss)


# ----------------------------------------------------------------------- metrics
def test_metrics_known_values():
    ranked, rel = [1, 2, 3, 4], {2, 4, 9}
    assert precision_at_k(ranked, rel, 2) == 0.5
    assert recall_at_k(ranked, rel, 4) == pytest.approx(2 / 3)
    assert ndcg_at_k([2, 4, 1], {2, 4}, 3) == 1.0
    assert 0 < ndcg_at_k([1, 2, 4], {2, 4}, 3) < 1
    assert recall_at_k([1], set(), 1) == 0.0 and ndcg_at_k([1], set(), 1) == 0.0


# ---------------------------------------------------------------- content scoring
def test_exact_fit_beats_partial_and_far_misses_score_zero():
    p = Prefs(budget_max_inr=9_000_000, bhk=2, locality="Baner")
    exact = score_item(item(1), p)
    off_bhk = score_item(item(2, bhk=3), p)
    way_over = score_item(item(3, price=14_000_000), p)
    assert exact.score == 1.0 > off_bhk.score > 0
    assert way_over.score == 0.0  # >25% over the stated maximum is disqualifying


def test_unstated_preferences_do_not_penalise():
    only_budget = score_item(item(1, bhk=4, loc="Hadapsar"), Prefs(budget_max_inr=9_000_000))
    assert only_budget.score == 1.0


def test_reasons_come_from_the_data():
    r = score_item(item(1), Prefs(budget_max_inr=9_000_000, bhk=2, locality="Baner"))
    text = " ".join(r.reasons)
    assert "₹" in text and "2 BHK" in text and "Baner" in text


def test_rank_orders_and_breaks_ties_deterministically():
    items = [item(3, price=8_500_000), item(1, price=8_000_000), item(2, price=8_000_000)]
    out = rank(items, Prefs(budget_max_inr=9_000_000, bhk=2), k=3)
    assert [r.item.unit_id for r in out] == [1, 2, 3]


# --------------------------------------------------------------------- fairness
def test_no_protected_characteristic_is_a_feature_anywhere():
    names = {f.name.lower() for f in dataclasses.fields(Prefs)} | set(content.WEIGHTS)
    names |= set(LLM_TOOL_SPECS["recommend_units"].args_model.model_fields)
    for n in names:
        assert not any(tok in n.split("_") for tok in PROTECTED), n
    assert set(content.WEIGHTS) == {"budget", "bhk", "locality", "area", "possession"}


def test_tool_rejects_unknown_arguments_such_as_personal_attributes():
    with pytest.raises(ValidationError):
        LLM_TOOL_SPECS["recommend_units"].args_model(bhk=2, religion="x")


# --------------------------------------------------------------------------- CF
def test_cf_recommends_co_interacted_items_and_excludes_history():
    cf = ItemCF().fit({"a": {1, 2}, "b": {1, 2}, "c": {1, 3}, "d": {9}})
    s = cf.scores({1})
    assert 1 not in s and s[2] > s[3] > 0 and 9 not in s
    assert cf.scores(set()) == {}


# ------------------------------------------------------------------- evaluation
def test_evaluation_is_deterministic_and_methods_beat_baselines():
    a, b = evaluate(seed=3, n_buyers=120), evaluate(seed=3, n_buyers=120)
    assert a.table == b.table
    t = a.table
    for m in ("content", "cf", "hybrid"):
        assert t[m]["NDCG@10"][0] > 3 * max(
            t["random"]["NDCG@10"][0], t["popularity"]["NDCG@10"][0]
        )


# ----------------------------------------------------------------- DB-backed tool
pytestmark_db = pytest.mark.db
T, OTHER = "demo_builder", "demo_broker"


@pytest.mark.db
def test_tool_is_tenant_scoped_explained_and_validates(db: Session):
    a = recommend_units(db, T, budget_max_inr=20_000_000, bhk=2, limit=10, now=NOW)
    b = recommend_units(db, OTHER, budget_max_inr=20_000_000, bhk=2, limit=10, now=NOW)
    assert a.ok and b.ok and a.data.recommendations
    na = {r.project_name for r in a.data.recommendations}
    nb = {r.project_name for r in b.data.recommendations}
    assert not na & nb
    top = a.data.recommendations[0]
    assert top.reasons and 0 < top.match_pct <= 100 and top.price_display.startswith("₹")
    scores = [r.match_pct for r in a.data.recommendations]
    assert scores == sorted(scores, reverse=True)

    assert recommend_units(db, T, now=NOW).error_code == "invalid_argument"
    assert recommend_units(db, T, bhk=9, now=NOW).error_code == "invalid_argument"
    assert (
        recommend_units(db, T, budget_min_inr=9, budget_max_inr=5, now=NOW).error_code
        == "invalid_argument"
    )
    assert recommend_units(db, "nope", bhk=2, now=NOW).error_code == "unknown_tenant"
