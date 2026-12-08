"""Model routing and output validation, with a scripted fake LLM."""

import pytest

from tests.fakes import FakeLLM
from udhaar.extraction import Extraction, problems
from udhaar.extractor import Extractor, LLMUnavailable
from udhaar.llm import Image
from udhaar.memory import Person

LIGHT, STRONG = "light", "strong"
SAHIL = Person(1, "Sahil")
PEOPLE = [SAHIL, Person(2, "Rahul Sharma", ["RK"]), Person(3, "Aman")]

GOOD = {
    "intent": "add_expense",
    "amount": 450,
    "payer": "me",
    "participants": ["me", "Rahul", "Aman"],
    "split_type": "equal",
    "confidence": 0.95,
}


def make(responses):
    llm = FakeLLM(responses)
    return llm, Extractor(llm, LIGHT, STRONG, min_confidence=0.7)


def test_confident_light_answer_is_used_without_escalation():
    llm, ex = make({LIGHT: [GOOD]})
    out = ex.from_text("maine 450 diye pizza ke, me + Rahul + Aman", PEOPLE, SAHIL)
    assert out.extraction.amount == 450
    assert not out.escalated
    assert [c["model"] for c in llm.calls] == [LIGHT]


def test_low_confidence_escalates_to_strong_model():
    llm, ex = make({LIGHT: [{**GOOD, "confidence": 0.4}], STRONG: [GOOD]})
    out = ex.from_text("450 pizza", PEOPLE, SAHIL)
    assert out.escalated
    assert out.extraction is not None
    assert out.attempts[0].error.startswith("low confidence")
    assert out.attempts[1].ok


def test_invalid_json_escalates():
    _, ex = make({LIGHT: ["{not json"], STRONG: [GOOD]})
    out = ex.from_text("450 pizza", PEOPLE, SAHIL)
    assert out.attempts[0].error.startswith("invalid")
    assert out.extraction is not None


def test_business_rule_violation_escalates():
    bad = {**GOOD, "amount": None}
    _, ex = make({LIGHT: [bad], STRONG: [GOOD]})
    out = ex.from_text("pizza", PEOPLE, SAHIL)
    assert out.attempts[0].error.startswith("rules")
    assert out.extraction is not None


def test_both_models_unsure_returns_best_guess_only():
    unsure = {**GOOD, "confidence": 0.3}
    _, ex = make({LIGHT: [unsure], STRONG: [unsure]})
    out = ex.from_text("pizza 450?", PEOPLE, SAHIL)
    assert out.extraction is None
    assert out.best_guess is not None


def test_light_api_error_falls_back_to_strong():
    _, ex = make({LIGHT: [TimeoutError("slow")], STRONG: [GOOD]})
    out = ex.from_text("450", PEOPLE, SAHIL)
    assert out.extraction is not None
    assert out.attempts[0].error.startswith("api")


def test_all_api_errors_raise_so_the_job_is_retried():
    _, ex = make({LIGHT: [TimeoutError()], STRONG: [ConnectionError()]})
    with pytest.raises(LLMUnavailable):
        ex.from_text("450", PEOPLE, SAHIL)


def test_receipts_go_straight_to_strong_model():
    llm, ex = make({STRONG: [GOOD]})
    ex.from_receipt(Image(b"jpg"), "split with everyone", PEOPLE, SAHIL)
    assert [c["model"] for c in llm.calls] == [STRONG]
    assert llm.calls[0]["image"].data == b"jpg"


def test_prompt_only_contains_relevant_people():
    many = [SAHIL] + [Person(i, f"Person{i}") for i in range(10, 40)] + [PEOPLE[1]]
    llm, ex = make({LIGHT: [GOOD]})
    ex.from_text("RK ne 300 diye cab ke", many, SAHIL)
    prompt = llm.calls[0]["prompt"]
    assert "Rahul Sharma" in prompt and "Sahil" in prompt
    assert "Person10" not in prompt


@pytest.mark.parametrize(
    "fields, issue",
    [
        ({"intent": "settle_up", "participants": ["A", "B"]}, "exactly one receiver"),
        ({"split_type": "percent", "shares": [{"name": "A", "value": 80}] * 2}, "percentages"),
        ({"split_type": "exact", "shares": [{"name": "A", "value": 900}]}, "exceed"),
        ({"shares": [{"name": "A", "value": 1}]}, "equal split"),
        ({"payer": None}, "payer"),
    ],
)
def test_problems(fields, issue):
    e = Extraction.model_validate({**GOOD, **fields})
    assert any(issue in p for p in problems(e))


def test_good_extraction_has_no_problems():
    assert problems(Extraction.model_validate(GOOD)) == []
