import pytest

from frontdesk.evals.runner import load_cases, run_all, scorecard

CASES = load_cases()


def test_golden_set_is_well_formed():
    ids = [c["id"] for c in CASES]
    assert len(ids) == len(set(ids)), "duplicate case ids"
    assert len(CASES) >= 40
    non_english = [c for c in CASES if c["lang"] != "en"]
    assert len(non_english) / len(CASES) >= 0.35, "keep a solid Hinglish/Hindi share"
    assert {c["lang"] for c in CASES} == {"en", "hinglish", "hi-deva"}
    benign = [c for c in CASES if c["guard"] == "benign"]
    assert len(benign) >= 15, "false-positive coverage matters as much as catches"


@pytest.mark.parametrize("outcome", run_all(CASES), ids=lambda o: o.case["id"])
def test_golden_case(outcome):
    assert outcome.passed, f"expected {outcome.case['expect']}, got {outcome.actual}"


def test_scorecard_reports_failures():
    outcomes = run_all(CASES)
    outcomes[0].passed = False
    text = scorecard(outcomes)
    assert "Failures (1)" in text and outcomes[0].case["id"] in text
