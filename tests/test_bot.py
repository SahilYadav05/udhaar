"""End-to-end bot behaviour: real SQL, fake LLM and fake Telegram."""

import pytest

from tests.fakes import FakeLLM, FakeTelegram
from udhaar.bot import Bot
from udhaar.extractor import Extractor

GROUP = -1001
SAHIL = {"id": 11, "first_name": "Sahil", "username": "sahil_y"}
RAHUL = {"id": 22, "first_name": "Rahul"}
AMAN = {"id": 33, "first_name": "Aman"}


class Harness:
    def __init__(self, conn):
        self.conn = conn
        self.llm = FakeLLM({"light": [], "strong": []})
        self.telegram = FakeTelegram()
        self.bot = Bot(self.telegram, Extractor(self.llm, "light", "strong", 0.7))
        self.next_id = 1

    def say(self, user, text=None, llm=None, photo=None, caption=None, chat_type="group"):
        """Send a message as `user`; `llm` is what the fake light model answers."""
        if llm is not None:
            self.llm.responses["light"].append(llm)
        msg = {
            "message_id": self.next_id,
            "from": user,
            "chat": {"id": GROUP, "type": chat_type, "title": "Hostel"},
        }
        if text is not None:
            msg["text"] = text
        if photo is not None:
            msg["photo"] = [{"file_id": "small"}, {"file_id": photo}]
            msg["caption"] = caption
        update = {"update_id": self.next_id, "message": msg}
        self.conn.execute(
            "INSERT INTO updates (update_id, chat_id, payload) VALUES (%s, %s, '{}')",
            (self.next_id, GROUP),
        )
        self.next_id += 1
        sent_before = len(self.telegram.sent)
        self.bot.handle(self.conn, update)
        new = self.telegram.sent[sent_before:]
        return new[-1]["text"] if new else None


@pytest.fixture
def h(conn):
    harness = Harness(conn)
    # everyone says hi once so they are known members (no LLM: not money-related)
    for user in (SAHIL, RAHUL, AMAN):
        assert harness.say(user, "hello") is None
    return harness


def expense(amount, payer, participants, **extra):
    return {
        "intent": "add_expense",
        "amount": amount,
        "payer": payer,
        "participants": participants,
        "confidence": 0.9,
        **extra,
    }


def test_add_expense_and_balance(h):
    reply = h.say(
        SAHIL,
        "maine 450 diye pizza ke, me + Rahul + Aman",
        llm=expense(450, "me", ["me", "Rahul", "Aman"], description="pizza"),
    )
    assert "✅ Added: pizza — ₹450 paid by Sahil" in reply
    assert "Rahul ₹150" in reply

    balance = h.say(RAHUL, "/balance")
    assert "Sahil: gets back ₹300" in balance
    assert "Rahul: owes ₹150" in balance
    assert len(h.llm.calls) == 1  # /balance did not touch the LLM


def test_everyone_and_alias(h):
    assert "RK = Rahul" in h.say(SAHIL, "/alias RK = Rahul")
    h.say(SAHIL, "RK ne cab ka 300 diya sabke liye", llm=expense(300, "RK", ["everyone"]))
    plan = h.say(AMAN, "/settle")
    assert "Sahil → Rahul: ₹100" in plan
    assert "Aman → Rahul: ₹100" in plan


def test_uneven_split(h):
    reply = h.say(
        SAHIL,
        "dinner 1200, Aman ka 500 baaki me aur Rahul",
        llm=expense(
            1200, "me", ["me", "Rahul", "Aman"], split_type="exact",
            shares=[{"name": "Aman", "value": 500}],
        ),
    )  # fmt: skip
    assert "Aman ₹500" in reply and "Sahil ₹350" in reply and "Rahul ₹350" in reply


def test_settle_up_from_text_and_command(h):
    h.say(SAHIL, "400 lunch me + Aman", llm=expense(400, "me", ["me", "Aman"]))
    h.say(
        SAHIL,
        "Aman ne mujhe 100 de diye",
        llm={"intent": "settle_up", "amount": 100, "payer": "Aman",
             "participants": ["me"], "confidence": 0.9},
    )  # fmt: skip
    assert "Aman: owes ₹100" in h.say(SAHIL, "/balance")
    assert "Aman paid Sahil ₹100" in h.say(AMAN, "/settle Sahil 100")
    assert "All settled" in h.say(SAHIL, "/balance")


def test_undo_removes_only_my_last_entry(h):
    h.say(SAHIL, "100 chai me + Rahul", llm=expense(100, "me", ["me", "Rahul"], description="chai"))
    assert "nothing to undo" in h.say(RAHUL, "/undo")
    assert "Removed: chai" in h.say(SAHIL, "/undo")
    assert "All settled" in h.say(SAHIL, "/balance")


def test_unknown_person_becomes_new_member(h):
    reply = h.say(SAHIL, "300 me + Zubin", llm=expense(300, "me", ["me", "zubin"]))
    assert "New here: Zubin" in reply
    assert "Zubin" in h.say(SAHIL, "/people")


def test_placeholder_is_claimed_when_person_joins(h):
    h.say(SAHIL, "300 me + Zubin", llm=expense(300, "me", ["me", "Zubin"]))
    h.say({"id": 44, "first_name": "Zubin"}, "hi")
    people = h.say(SAHIL, "/people")
    assert people.count("Zubin") == 1


def test_chit_chat_costs_nothing(h):
    assert h.say(SAHIL, "kal movie chalein?") is None
    assert h.llm.calls == []


def test_unsure_model_asks_to_rephrase_and_saves_nothing(h):
    unsure = expense(450, "me", ["me", "Rahul"], confidence=0.3)
    h.llm.responses["strong"].append(unsure)
    assert "rephrase" in h.say(SAHIL, "450 pizza??", llm=unsure)
    assert "All settled" in h.say(SAHIL, "/balance")
    assert "light: 1 calls (0 accepted)" in h.say(SAHIL, "/stats")


def test_bad_split_is_explained_not_crashed(h):
    # Valid JSON and rules, but 100% for me leaves nothing for Rahul.
    reply = h.say(
        SAHIL,
        "200 ka khana, mera 100 percent, Rahul bhi",
        llm=expense(
            200, "me", ["me", "Rahul"], split_type="percent",
            shares=[{"name": "me", "value": 100}],
        ),
    )  # fmt: skip
    assert reply.startswith("⚠️ That split doesn't add up")
    assert "All settled" in h.say(SAHIL, "/balance")


def test_receipt_photo_uses_strong_model(h):
    h.telegram.files["big"] = b"jpeg-bytes"
    h.llm.responses["strong"].append(
        expense(960, "me", ["everyone"], description="Dominos", items=[
            {"name": "Farmhouse pizza", "amount": 600}, {"name": "Coke", "amount": 360}])
    )  # fmt: skip
    reply = h.say(SAHIL, photo="big", caption=None)
    assert "₹960 paid by Sahil" in reply
    assert h.llm.calls[0]["model"] == "strong"
    assert h.llm.calls[0]["image"].data == b"jpeg-bytes"


def test_other_bots_are_ignored(h):
    assert h.say({"id": 99, "first_name": "Bot", "is_bot": True}, "/balance") is None
