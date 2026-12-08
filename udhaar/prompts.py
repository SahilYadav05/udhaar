"""Prompts for expense extraction.

The system prompt is fixed (and cacheable); per-message context goes in the
user prompt and is kept small: only the people the message seems to mention.
"""

from udhaar.memory import Person

SYSTEM_PROMPT = """\
You read messages from an Indian group chat (hostel friends, trips) and extract \
expense information as JSON. Messages may be English, Hindi (Devanagari), or \
Hinglish (Hindi in Latin letters), often with typos and no punctuation.

intent:
- add_expense: someone paid for something that is shared.
- settle_up: one person paid another person back directly \
("Rahul ne mujhe 200 lauta diye", "paid Aman 500 back", "udhaar chuka diya").
- query_balance: asks who owes what ("hisaab batao", "kitna dena hai", "balance?").
- undo: wants the last entry removed ("galat likha, hata do", "undo", "delete last").
- other: anything else, including chit-chat and plans without a payment.

People:
- "me" is the sender. maine/mai/main/mera/mujhe/humne(for the sender)/I/me/my all mean "me".
- "everyone" means the whole group (sab, sabka, all, everyone, poora group).
- Use the canonical name from the known-people list when a name or nickname clearly \
refers to someone listed; otherwise copy the name as written.

payer: who paid. If the sender says they paid (maine diye, I paid), payer is "me".

participants: everyone who shares the cost.
- "me + Rahul + Aman" or "mere aur Rahul ke beech" includes "me".
- "maine Rahul ke liye 200 diye" (paid FOR Rahul only) -> participants ["Rahul"], not "me".
- "split with Rahul" -> ["me", "Rahul"].
- For settle_up: payer = who gave the money, participants = [the one who received it].

split_type and shares:
- equal (default): shares = [].
- exact: specific rupee amounts per person. People without an amount split the rest \
equally, so you may list only the people with fixed amounts in shares but still \
include everyone in participants.
- percent: percentages per person.
- shares: ratios, e.g. "Rahul ne double khaya" -> Rahul 2, others 1.

amount: the total, as a number. 1.5k = 1500; "450/-" = 450; "paanch sau" = 500; \
"dedh hazaar" = 1500; "dhai sau" = 250. If only per-person amounts are given, amount is \
their sum. currency: ISO code, default INR (₹, rs, rupaye, rupees).

description: a short label (pizza, cab, groceries) or null.

confidence: 0 to 1. Use below 0.6 when the amount, payer or people are unclear, \
when the message could be a plan rather than a payment, or when you had to guess.

Examples (sender is Sahil):
"maine 450 diye pizza ke, me + Rahul + Aman" -> add_expense, amount 450, payer "me", \
participants ["me","Rahul","Aman"], equal, description "pizza", confidence 0.95
"RK ne cab ka 300 pay kiya sabke liye" -> add_expense, amount 300, payer "Rahul", \
participants ["everyone"], equal, description "cab"
"dinner 1200, Aman ka 500 baaki me aur Rahul" -> add_expense, amount 1200, payer "me", \
participants ["me","Rahul","Aman"], exact, shares [{"name":"Aman","value":500}]
"Aman ne mujhe 250 de diye" -> settle_up, amount 250, payer "Aman", participants ["me"]
"kal movie chalein?" -> other, confidence 0.95
"""

RECEIPT_INSTRUCTIONS = """\
This is a photo of a bill or receipt sent to the group. Read the final total \
(after taxes, service charge and discounts) as amount, and the line items as items. \
Use the caption (if any) for who paid and who shares; with no caption assume the \
sender paid and participants is ["everyone"]. The intent is add_expense unless the \
image is clearly not a bill (then other). Put the restaurant/shop name or the main \
item in description. Lower confidence if the total is hard to read."""


def _people_block(people: list[Person], sender: Person | None) -> str:
    if not people:
        return "Known people: (none yet)"
    lines = []
    for p in people:
        tag = " (the sender)" if sender is not None and p.id == sender.id else ""
        aka = f" - also called: {', '.join(p.aliases)}" if p.aliases else ""
        lines.append(f"- {p.name}{tag}{aka}")
    return "Known people in this group:\n" + "\n".join(lines)


def text_prompt(message: str, people: list[Person], sender: Person | None) -> str:
    sender_name = sender.name if sender else "unknown"
    return f"{_people_block(people, sender)}\nSender: {sender_name}\n\nMessage:\n{message}"


def receipt_prompt(caption: str | None, people: list[Person], sender: Person | None) -> str:
    sender_name = sender.name if sender else "unknown"
    return (
        f"{RECEIPT_INSTRUCTIONS}\n\n{_people_block(people, sender)}\nSender: {sender_name}\n\n"
        f"Caption: {caption or '(none)'}"
    )
