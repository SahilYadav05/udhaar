"""What the bot does with one Telegram update.

handle() runs inside the job's database transaction (see jobs.run_one_job), so
everything it writes is committed together, or not at all.

    update -> slash command?  -> answer with plain code (no LLM)
           -> photo/image?    -> strong multimodal model reads the bill
           -> text worth it?  -> light model, escalate if needed
           -> otherwise       -> ignore (chit-chat)
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from psycopg import Connection

from udhaar import money, repo
from udhaar.extraction import Extraction, Intent
from udhaar.extractor import Extractor, Outcome
from udhaar.llm import Image
from udhaar.memory import Person, is_everyone, resolve
from udhaar.router import Command, parse_command, worth_an_llm_call

log = logging.getLogger(__name__)

HELP = """\
Hi! I keep track of who owes whom in this group.

Just write what happened, in English, Hindi or Hinglish:
• maine 450 diye pizza ke, me + Rahul + Aman
• RK ne cab ka 300 pay kiya sabke liye
• dinner 1200, Aman ka 500 baaki me aur Rahul
• Aman ne mujhe 250 de diye
Or send a photo of the bill (caption: who shares it).

Commands:
/balance - who owes what
/settle - the fewest payments to settle up
/settle Rahul 200 - record that you paid Rahul ₹200
/undo - remove your last entry
/alias RK = Rahul - teach me a nickname
/people - members and nicknames
/stats - LLM usage in this group"""

NOT_SURE = (
    "I'm not sure I got that right, so I haven't saved anything.\n"
    'Could you rephrase? e.g. "maine 450 diye pizza ke, me + Rahul + Aman"'
)


class Telegram(Protocol):
    bot_username: str

    def send_message(self, chat_id: int, text: str, reply_to: int | None = None) -> None: ...

    def download_file(self, file_id: str) -> bytes: ...


class UserFacingError(Exception):
    """Something to tell the user (bad split, unknown person...), not a crash."""


@dataclass
class Context:
    """Everything about the message being handled."""

    conn: Connection
    update_id: int
    group_id: int
    message_id: int
    sender: Person
    people: list[Person]
    is_private: bool
    new_people: list[str] = field(default_factory=list)


class Bot:
    def __init__(self, telegram: Telegram, extractor: Extractor):
        self.telegram = telegram
        self.extractor = extractor

    # --- entry point ---------------------------------------------------------------

    def handle(self, conn: Connection, update: dict[str, Any]) -> None:
        msg = update.get("message")
        if not msg or "from" not in msg or msg["from"].get("is_bot"):
            return  # edits, channel posts, other bots: ignore
        chat = msg["chat"]
        group_id = repo.upsert_group(conn, chat["id"], chat.get("title") or "private chat")
        sender_id = repo.upsert_sender(conn, group_id, msg["from"])
        people = repo.list_people(conn, group_id)
        ctx = Context(
            conn=conn,
            update_id=update["update_id"],
            group_id=group_id,
            message_id=msg["message_id"],
            sender=next(p for p in people if p.id == sender_id),
            people=people,
            is_private=chat.get("type") == "private",
        )
        text = (msg.get("text") or "").strip()
        try:
            reply = self._route(ctx, msg, text)
        except UserFacingError as exc:
            reply = f"⚠️ {exc}"
        if reply:
            self.telegram.send_message(group_id, reply, reply_to=ctx.message_id)

    def _route(self, ctx: Context, msg: dict, text: str) -> str | None:
        if text.startswith("/"):
            command = parse_command(text, self.telegram.bot_username)
            return self._command(ctx, command) if command else None

        image_file = _image_file_id(msg)
        if image_file:
            image = Image(self.telegram.download_file(image_file), _image_mime(msg))
            outcome = self.extractor.from_receipt(image, msg.get("caption"), ctx.people, ctx.sender)
            return self._apply_outcome(ctx, outcome, explicit=True)

        if text and (ctx.is_private or worth_an_llm_call(text)):
            outcome = self.extractor.from_text(text, ctx.people, ctx.sender)
            return self._apply_outcome(ctx, outcome, explicit=ctx.is_private)
        return None

    # --- slash commands: no LLM ---------------------------------------------------------

    def _command(self, ctx: Context, cmd: Command) -> str | None:
        if cmd.name in ("start", "help"):
            return HELP
        if cmd.name == "balance":
            return self._balance_text(ctx)
        if cmd.name == "settle":
            if not cmd.args:
                return self._settle_plan_text(ctx)
            match = re.fullmatch(r"(.+?)\s+₹?\s*([\d.,]+)", cmd.args)
            if not match:
                return "Usage: /settle Rahul 200  (records that you paid Rahul ₹200)"
            amount = float(match.group(2).replace(",", ""))
            return self._record_settlement(ctx, "me", match.group(1), amount)
        if cmd.name == "undo":
            return self._undo(ctx)
        if cmd.name == "alias":
            return self._alias(ctx, cmd.args)
        if cmd.name == "people":
            return _people_text(ctx.people)
        if cmd.name == "stats":
            return self._stats_text(ctx)
        return None

    def _alias(self, ctx: Context, args: str) -> str:
        match = re.fullmatch(r"(.+?)\s*(?:=|->|is)\s*(.+)", args)
        if not match:
            return "Usage: /alias RK = Rahul"
        alias, name = match.group(1).strip(), match.group(2).strip()
        person = resolve(name, ctx.people, ctx.sender)
        if person is None:
            return f"I don't know anyone called {name!r} yet. /people shows who I know."
        repo.add_alias(ctx.conn, ctx.group_id, alias, person.id)
        repo.audit(ctx.conn, ctx.group_id, ctx.sender.id, "alias_added",
                   alias=alias, member=person.name)  # fmt: skip
        return f"👍 Got it: {alias} = {person.name}"

    def _undo(self, ctx: Context) -> str:
        undone = repo.undo_last(ctx.conn, ctx.group_id, ctx.sender.id)
        if undone is None:
            return "You have nothing to undo."
        repo.audit(ctx.conn, ctx.group_id, ctx.sender.id, "undo", expense_id=undone["id"])
        what = undone["description"] or undone["kind"]
        return f"↩️ Removed: {what} ({money.format_inr(undone['amount_paise'])})"

    # --- applying an LLM extraction ---------------------------------------------------

    def _apply_outcome(self, ctx: Context, outcome: Outcome, explicit: bool) -> str | None:
        repo.log_llm_attempts(ctx.conn, ctx.group_id, ctx.update_id, outcome.attempts)
        e = outcome.extraction
        if e is None:
            guess = outcome.best_guess
            # In a group, stay quiet unless it really looked like a money message.
            if explicit or (guess is not None and guess.intent != Intent.other):
                return NOT_SURE
            return None

        if e.intent == Intent.add_expense:
            return self._add_expense(ctx, e)
        if e.intent == Intent.settle_up:
            return self._record_settlement(ctx, e.payer, e.participants[0], e.amount)
        if e.intent == Intent.query_balance:
            return self._balance_text(ctx)
        if e.intent == Intent.undo:
            return self._undo(ctx)
        return HELP if ctx.is_private else None

    def _person(self, ctx: Context, name: str) -> Person:
        """Resolve a name; unknown names become new (placeholder) members."""
        if is_everyone(name):
            raise UserFacingError("I need one person there, not the whole group.")
        person = resolve(name, ctx.people, ctx.sender)
        if person is not None:
            return person
        clean = name.strip().lstrip("@")
        looks_like_a_name = (
            0 < len(clean) <= 30
            and any(ch.isalpha() for ch in clean)
            and not any(ch.isdigit() for ch in clean)
        )
        if not looks_like_a_name:
            raise UserFacingError(f"I couldn't tell who {name!r} is.")
        member_id = repo.add_placeholder_member(ctx.conn, ctx.group_id, clean.title())
        person = Person(member_id, clean.title())
        ctx.people.append(person)
        ctx.new_people.append(person.name)
        return person

    def _add_expense(self, ctx: Context, e: Extraction) -> str:
        if e.currency.upper() != "INR":
            raise UserFacingError(f"Sorry, I only handle ₹ for now (got {e.currency}).")
        payer = self._person(ctx, e.payer)
        participants: list[Person] = []
        for name in e.participants:
            if is_everyone(name):
                participants.extend(ctx.people)
            else:
                participants.append(self._person(ctx, name))
        shares = {self._person(ctx, s.name).id: s.value for s in e.shares}
        total = money.to_paise(e.amount)
        try:
            split = money.compute_shares(
                total, e.split_type.value, [p.id for p in participants], shares
            )
        except money.SplitError as exc:
            raise UserFacingError(f"That split doesn't add up: {exc}") from exc

        expense_id = repo.insert_expense(
            ctx.conn,
            group_id=ctx.group_id,
            payer_id=payer.id,
            amount_paise=total,
            splits=split,
            description=e.description,
            split_type=e.split_type.value,
            created_by=ctx.sender.id,
            update_id=ctx.update_id,
        )
        repo.audit(ctx.conn, ctx.group_id, ctx.sender.id, "expense_added",
                   expense_id=expense_id, amount_paise=total)  # fmt: skip

        names = {p.id: p.name for p in ctx.people}
        what = f"{e.description} — " if e.description else ""
        how = "equally" if e.split_type.value == "equal" else f"by {e.split_type.value}"
        lines = [
            f"✅ Added: {what}{money.format_inr(total)} paid by {payer.name}",
            f"Split {how}: "
            + " · ".join(f"{names[m]} {money.format_inr(v)}" for m, v in split.items() if v),
        ]
        lines += self._footer(ctx)
        return "\n".join(lines)

    def _record_settlement(self, ctx: Context, payer_name: str, receiver_name: str, amount) -> str:
        payer = self._person(ctx, payer_name)
        receiver = self._person(ctx, receiver_name)
        if payer.id == receiver.id:
            raise UserFacingError("Someone can't pay themselves back 🙂")
        total = money.to_paise(amount)
        if total <= 0:
            raise UserFacingError("The amount must be more than zero.")
        # A repayment is an "expense" paid by the payer, owed entirely by the receiver:
        # the payer's balance goes up, the receiver's goes down.
        expense_id = repo.insert_expense(
            ctx.conn,
            group_id=ctx.group_id,
            payer_id=payer.id,
            amount_paise=total,
            splits={receiver.id: total},
            description=f"{payer.name} paid {receiver.name}",
            kind="settlement",
            split_type="exact",
            created_by=ctx.sender.id,
            update_id=ctx.update_id,
        )
        repo.audit(ctx.conn, ctx.group_id, ctx.sender.id, "settlement",
                   expense_id=expense_id, amount_paise=total)  # fmt: skip
        lines = [f"✅ Recorded: {payer.name} paid {receiver.name} {money.format_inr(total)}"]
        return "\n".join(lines + self._footer(ctx))

    def _footer(self, ctx: Context) -> list[str]:
        lines = []
        if ctx.new_people:
            lines.append(
                f"(New here: {', '.join(ctx.new_people)}. If that's someone I already know, "
                "/undo and teach me with /alias)"
            )
        lines.append("Wrong? /undo")
        return lines

    # --- reports -------------------------------------------------------------------------

    def _balances(self, ctx: Context) -> dict[int, int]:
        return money.net_balances(repo.balance_entries(ctx.conn, ctx.group_id))

    def _balance_text(self, ctx: Context) -> str:
        balances = {m: b for m, b in self._balances(ctx).items() if b != 0}
        if not balances:
            return "🎉 All settled — nobody owes anything."
        names = {p.id: p.name for p in ctx.people}
        lines = ["📊 Balances"]
        for member, bal in sorted(balances.items(), key=lambda kv: -kv[1]):
            if bal > 0:
                lines.append(f"{names[member]}: gets back {money.format_inr(bal)}")
            else:
                lines.append(f"{names[member]}: owes {money.format_inr(-bal)}")
        lines.append("\n/settle shows who should pay whom.")
        return "\n".join(lines)

    def _settle_plan_text(self, ctx: Context) -> str:
        transfers = money.settle(self._balances(ctx))
        if not transfers:
            return "🎉 All settled — nobody owes anything."
        names = {p.id: p.name for p in ctx.people}
        lines = [f"💸 {len(transfers)} payment(s) settle everything:"]
        lines += [
            f"{names[t.debtor]} → {names[t.creditor]}: {money.format_inr(t.amount)}"
            for t in transfers
        ]
        lines.append("\nAfter paying, record it: /settle Rahul 200")
        return "\n".join(lines)

    def _stats_text(self, ctx: Context) -> str:
        rows = repo.llm_stats(ctx.conn, ctx.group_id)
        if not rows:
            return "No LLM calls yet in this group."
        lines = ["🤖 LLM usage in this group"]
        for r in rows:
            lines.append(
                f"{r['model']}: {r['calls']} calls ({r['ok_calls']} accepted), "
                f"{r['input_tokens']}+{r['output_tokens']} tokens, "
                f"avg {int(r['avg_latency_ms'])} ms"
            )
        return "\n".join(lines)


def _people_text(people: list[Person]) -> str:
    if not people:
        return "I don't know anyone here yet."
    lines = ["👥 People I know"]
    for p in people:
        aka = f" (aka {', '.join(p.aliases)})" if p.aliases else ""
        lines.append(f"• {p.name}{aka}")
    return "\n".join(lines)


def _image_file_id(msg: dict) -> str | None:
    if msg.get("photo"):
        return msg["photo"][-1]["file_id"]  # sizes are ascending; take the largest
    doc = msg.get("document") or {}
    if str(doc.get("mime_type", "")).startswith("image/"):
        return doc["file_id"]
    return None


def _image_mime(msg: dict) -> str:
    if msg.get("photo"):
        return "image/jpeg"  # Telegram re-encodes photos as JPEG
    return msg["document"]["mime_type"]
