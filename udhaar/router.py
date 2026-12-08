"""Cheap, deterministic routing that runs before any LLM call.

1. Slash commands (/balance, /settle, /undo, ...) are parsed with plain code:
   they cost nothing and always behave the same.
2. Plain text is only sent to the LLM if it could plausibly be about money.
   In a busy group most messages are chit-chat ("kal movie?"); skipping those
   is the biggest cost saving of all, and costs us nothing in accuracy when
   the filter is generous (any digit, or one of a few money words).
"""

import re
from dataclasses import dataclass

COMMANDS = {"start", "help", "balance", "settle", "undo", "alias", "people", "stats"}


@dataclass
class Command:
    name: str
    args: str


def parse_command(text: str, bot_username: str | None = None) -> Command | None:
    """'/balance@UdhaarBot extra' -> Command('balance', 'extra').

    In groups Telegram appends @botname to commands; a command addressed to a
    different bot is ignored.
    """
    match = re.match(r"^/([A-Za-z_]+)(?:@(\w+))?(?:\s+(.*))?$", text.strip(), re.DOTALL)
    if not match:
        return None
    name, target, args = match.group(1).lower(), match.group(2), match.group(3) or ""
    if target and bot_username and target.lower() != bot_username.lower():
        return None
    if name not in COMMANDS:
        return None
    return Command(name, args.strip())


MONEY_WORDS = {
    # English
    "paid", "pay", "payed", "owe", "owes", "owed", "balance", "settle", "settled", "split",
    "undo", "delete", "remove", "bill", "rs", "inr", "rupees", "rupee", "spent", "lent",
    "borrowed", "return", "returned", "back", "expense", "hisab", "hisaab", "udhaar", "udhar",
    # Hinglish
    "diye", "diya", "dia", "de", "dena", "dene", "lena", "lene", "kitna", "kitne",
    "hata", "hatao", "galti", "galat", "lauta", "lautaye", "wapas", "vapas", "kharcha",
    "kharch", "rupaye", "rupay", "rupye", "sau", "hazaar", "hazar", "hajar", "chuka",
    "bharna", "bhara", "bhare", "paise", "paisa",
    # Hindi
    "दिए", "दिया", "दे", "देना", "लेना", "हिसाब", "कितना", "रुपये", "रुपए", "सौ", "हज़ार",
    "हजार", "बिल", "खर्च", "वापस", "उधार", "पैसे", "हटा",
}  # fmt: skip


def worth_an_llm_call(text: str) -> bool:
    """Generous pre-filter: any digit (any script), ₹, or a money word."""
    if re.search(r"\d|₹", text):  # \d also matches Devanagari digits like ४५०
        return True
    words = set(re.findall(r"\w+", text.lower()))
    return bool(words & MONEY_WORDS)
