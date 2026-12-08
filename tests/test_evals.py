"""The eval harness itself: labels are consistent and scoring does what it says."""

from evals.run import group_for, load_cases, score, summarize
from udhaar.extraction import Extraction

CASES = {c["id"]: c for c in load_cases(None, None)}


def ext(**fields):
    return Extraction.model_validate({"confidence": 0.9, **fields})


def test_case_file_is_well_formed():
    assert len(CASES) >= 50
    for case in CASES.values():
        assert ("text" in case) != ("image" in case), case["id"]
        if case.get("expect_unsure"):
            continue
        expected = case["expected"]
        if "split" in expected:
            assert abs(sum(expected["split"].values()) - expected["amount"]) < 0.02, case["id"]
            people, _ = group_for(case)
            known = {p.name for p in people}
            assert set(expected["split"]) | {expected["payer"]} <= known, case["id"]


def test_perfect_uneven_answer_scores_full_marks():
    case = CASES["hi-03"]  # dinner 1200, Aman ka 500 baaki me aur Rahul
    e = ext(intent="add_expense", amount=1200, payer="me", participants=["me", "Rahul", "Aman"],
            split_type="exact", shares=[{"name": "Aman", "value": 500}])  # fmt: skip
    assert score(case, e, *group_for(case)) == {
        "intent_accuracy": True, "amount_accuracy": True, "split_accuracy": True,
    }  # fmt: skip


def test_alias_and_everyone_resolve_like_the_bot():
    case = CASES["hi-02"]  # RK ne cab ka 300 pay kiya sabke liye
    e = ext(intent="add_expense", amount=300, payer="RK", participants=["everyone"])
    assert score(case, e, *group_for(case))["split_accuracy"] is True


def test_wrong_payer_fails_split_but_not_amount():
    case = CASES["hi-01"]
    e = ext(intent="add_expense", amount=450, payer="Rahul", participants=["me", "Rahul", "Aman"])
    s = score(case, e, *group_for(case))
    assert s["amount_accuracy"] and not s["split_accuracy"]


def test_no_answer_is_wrong():
    case = CASES["hi-01"]
    assert not any(score(case, None, *group_for(case)).values())


def test_ambiguous_case_passes_only_if_nothing_saved():
    case = CASES["am-01"]
    guess = ext(intent="add_expense", amount=450, payer="me", participants=["me"])
    assert score(case, None, *group_for(case)) == {"ambiguous_not_saved": True}
    assert score(case, guess, *group_for(case)) == {"ambiguous_not_saved": False}


def test_summarize_counts_usage_and_escalations():
    attempt = {"model": "light", "ok": True, "input_tokens": 10, "output_tokens": 5,
               "latency_ms": 100}  # fmt: skip
    results = [
        {"tags": [], "scores": {"intent_accuracy": True}, "attempts": [attempt],
         "escalated": False},
        {"tags": [], "scores": {"intent_accuracy": False},
         "attempts": [{**attempt, "ok": False}, {**attempt, "model": "strong"}],
         "escalated": True},
    ]  # fmt: skip
    summary = summarize(results)
    assert summary["metrics"]["intent_accuracy"] == 0.5
    assert summary["escalation_rate"] == 0.5
    assert summary["usage_by_model"]["light"]["calls"] == 2
