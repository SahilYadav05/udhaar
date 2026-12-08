"""Name resolution, relevant-context selection and the pre-LLM router."""

import pytest

from udhaar.memory import Person, relevant_people, resolve
from udhaar.router import parse_command, worth_an_llm_call

SAHIL = Person(1, "Sahil")
RAHUL = Person(2, "Rahul Sharma", ["RK", "rahul bhai"])
AMAN = Person(3, "Aman")
ROHIT = Person(4, "Rohit")
PEOPLE = [SAHIL, RAHUL, AMAN, ROHIT]


@pytest.mark.parametrize(
    "name, expected",
    [
        ("me", SAHIL),
        ("maine", SAHIL),
        ("Rahul Sharma", RAHUL),
        ("rahul", RAHUL),  # unique first name
        ("RK", RAHUL),  # alias
        ("Rahul bhai", RAHUL),
        ("Rahl", RAHUL),  # typo
        ("@aman", AMAN),
        ("Zubin", None),  # unknown
        ("", None),
    ],
)
def test_resolve(name, expected):
    assert resolve(name, PEOPLE, SAHIL) == expected


def test_resolve_refuses_to_guess_between_similar_names():
    people = [Person(1, "Aman"), Person(2, "Amar")]
    assert resolve("Ama", people, None) is None


def test_relevant_people_picks_mentioned_and_sender():
    assert relevant_people("RK ne 300 diye", PEOPLE, SAHIL) == [SAHIL, RAHUL]


def test_relevant_people_everyone_word_includes_all():
    assert relevant_people("sabka 600 ka khana", PEOPLE, SAHIL) == PEOPLE


def test_relevant_people_matches_typos():
    assert AMAN in relevant_people("Amaan ko 50 de", PEOPLE, SAHIL)


@pytest.mark.parametrize(
    "text, name, args",
    [
        ("/balance", "balance", ""),
        ("/balance@UdhaarBot", "balance", ""),
        ("/settle Rahul 200", "settle", "Rahul 200"),
        ("/alias RK = Rahul", "alias", "RK = Rahul"),
        ("/UNDO", "undo", ""),
    ],
)
def test_parse_command(text, name, args):
    cmd = parse_command(text, "UdhaarBot")
    assert (cmd.name, cmd.args) == (name, args)


@pytest.mark.parametrize("text", ["/balance@OtherBot", "/dance", "balance", "hello /balance"])
def test_parse_command_ignores(text):
    assert parse_command(text, "UdhaarBot") is None


@pytest.mark.parametrize(
    "text, expected",
    [
        ("maine 450 diye pizza ke", True),
        ("मैंने ४५० दिए", True),
        ("hisaab batao", True),
        ("paanch sau ka khana", True),
        ("galti ho gayi hata do", True),
        ("kal movie chalein?", False),
        ("lol 😂", False),
    ],
)
def test_worth_an_llm_call(text, expected):
    assert worth_an_llm_call(text) is expected
