"""The structured output we ask the LLM for, and the checks we run on it.

Two layers of validation:
  1. Pydantic: is it well-formed JSON of the right shape and types?
  2. problems(): does it make sense for its intent (an expense needs an
     amount and participants, percentages must add to 100, ...)?
Output that fails either layer is never trusted: we escalate to the stronger
model, and if that fails too we ask the user to rephrase.
"""

from enum import StrEnum

from pydantic import BaseModel, Field

ME = "me"  # the message's sender, whatever their name
EVERYONE = "everyone"  # all known members of the group


class Intent(StrEnum):
    add_expense = "add_expense"
    query_balance = "query_balance"
    settle_up = "settle_up"
    undo = "undo"
    other = "other"


class SplitType(StrEnum):
    equal = "equal"
    exact = "exact"
    percent = "percent"
    shares = "shares"


class Share(BaseModel):
    name: str
    value: float = Field(description="Rupees for exact, percent for percent, weight for shares")


class Item(BaseModel):
    name: str
    amount: float


class Extraction(BaseModel):
    intent: Intent
    amount: float | None = Field(
        default=None, description="Total amount in currency units, e.g. 450 for ₹450"
    )
    currency: str = Field(default="INR", description="ISO 4217 code")
    payer: str | None = Field(
        default=None, description=f'Who paid. "{ME}" means the sender of the message'
    )
    participants: list[str] = Field(
        default_factory=list,
        description=f'Who shares the cost. "{ME}" = sender, "{EVERYONE}" = whole group. '
        "For settle_up: the person who received the money.",
    )
    split_type: SplitType = SplitType.equal
    shares: list[Share] = Field(
        default_factory=list, description="Only for exact/percent/shares splits"
    )
    description: str | None = Field(default=None, description="What it was for, e.g. 'pizza'")
    items: list[Item] = Field(default_factory=list, description="Line items, for bill photos")
    confidence: float = Field(ge=0, le=1, description="How sure you are, 0 to 1")


def problems(e: Extraction) -> list[str]:
    """Business-rule checks the JSON schema cannot express. Empty list = OK."""
    issues = []
    if e.intent in (Intent.add_expense, Intent.settle_up):
        if e.amount is None or e.amount <= 0:
            issues.append("missing or non-positive amount")
        if not e.payer:
            issues.append("missing payer")
        if not e.participants and not e.shares:
            issues.append("no participants")
    if e.intent == Intent.settle_up and len(e.participants) != 1:
        issues.append("settle_up needs exactly one receiver")
    if e.intent == Intent.add_expense and e.shares:
        if e.split_type == SplitType.equal:
            issues.append("shares given for an equal split")
        total = sum(s.value for s in e.shares)
        if e.split_type == SplitType.percent and total > 100.5:
            issues.append(f"percentages add up to {total:g}")
        if e.split_type == SplitType.exact and e.amount and total > e.amount + 1:
            issues.append("exact shares exceed the amount")
    return issues
