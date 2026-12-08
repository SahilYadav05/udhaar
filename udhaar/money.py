"""All money logic, as pure functions (no database, no LLM) so it is easy to test.

Amounts are integers in paise (₹1 = 100 paise). Floats are never used for
money: 0.1 + 0.2 != 0.3 in floating point, and that kind of error adds up in
a ledger. People are any hashable key (member ids in the app, names in tests).
"""

from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from fractions import Fraction
from typing import TypeVar

P = TypeVar("P", bound=Hashable)


class SplitError(ValueError):
    """The requested split does not add up (e.g. exact shares exceed the total)."""


def to_paise(amount: float | int | str | Decimal) -> int:
    """₹ amount -> integer paise, rounding half up. to_paise(12.345) == 1235."""
    try:
        d = Decimal(str(amount))
    except InvalidOperation as exc:
        raise ValueError(f"not an amount: {amount!r}") from exc
    return int((d * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def format_inr(paise: int) -> str:
    """Indian-style grouping: 12345678 paise -> '₹1,23,456.78'; whole rupees drop '.00'."""
    sign = "-" if paise < 0 else ""
    rupees, rem = divmod(abs(paise), 100)
    digits = str(rupees)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        digits = ",".join(groups) + "," + tail
    frac = f".{rem:02d}" if rem else ""
    return f"{sign}₹{digits}{frac}"


# --- splitting one expense -----------------------------------------------------


def _unique(people: Iterable[P]) -> list[P]:
    return list(dict.fromkeys(people))  # dedupe, keep order


def split_by_weights(total: int, weights: Mapping[P, float | int | Fraction]) -> dict[P, int]:
    """Split `total` paise in proportion to weights, using the largest-remainder method.

    Everyone first gets the rounded-down exact share; the few leftover paise go
    to whoever lost the most to rounding (ties: earlier person first). The
    result always sums exactly to `total`.
    """
    if total < 0:
        raise SplitError("total must not be negative")
    exact = {p: Fraction(str(w)) for p, w in weights.items()}
    if not exact or any(w < 0 for w in exact.values()) or sum(exact.values()) == 0:
        raise SplitError("need at least one positive weight")
    weight_sum = sum(exact.values())
    raw = {p: total * w / weight_sum for p, w in exact.items()}
    shares = {p: int(r) for p, r in raw.items()}  # floor (all values are >= 0)
    leftover = total - sum(shares.values())
    order = list(raw)
    by_remainder = sorted(order, key=lambda p: (-(raw[p] - shares[p]), order.index(p)))
    for p in by_remainder[:leftover]:
        shares[p] += 1
    return shares


def split_equal(total: int, people: Sequence[P]) -> dict[P, int]:
    """₹100 among 3 people -> 3334, 3333, 3333 paise."""
    return split_by_weights(total, {p: 1 for p in _unique(people)})


def compute_shares(
    total: int,
    split_type: str,
    participants: Sequence[P],
    shares: Mapping[P, float] | None = None,
) -> dict[P, int]:
    """How much of `total` paise each participant owes.

    split_type:
      equal   - everyone pays the same
      exact   - `shares` are ₹ amounts; participants without one split the rest equally
      percent - `shares` are percentages; participants without one split the remaining %
      shares  - `shares` are ratios (2:1:1); participants without one count as 1
    """
    shares = dict(shares or {})
    people = _unique(list(participants) + list(shares))
    if not people:
        raise SplitError("no participants")
    if total <= 0:
        raise SplitError("amount must be positive")

    if split_type == "equal":
        return split_equal(total, people)

    if split_type == "exact":
        fixed = {p: to_paise(v) for p, v in shares.items()}
        if any(v < 0 for v in fixed.values()):
            raise SplitError("negative share")
        others = [p for p in people if p not in fixed]
        leftover = total - sum(fixed.values())
        if others:
            if leftover < 0:
                raise SplitError("exact shares add up to more than the total")
            if leftover == 0:
                raise SplitError("nothing left for: " + ", ".join(map(str, others)))
            return {**fixed, **split_equal(leftover, others)}
        # Allow a tiny rounding gap (e.g. 3 x 33.33 for ₹100): fix up the largest share.
        if abs(leftover) > len(fixed):
            raise SplitError(
                f"exact shares add up to {format_inr(sum(fixed.values()))}, not {format_inr(total)}"
            )
        biggest = max(fixed, key=lambda p: fixed[p])
        fixed[biggest] += leftover
        return {p: fixed[p] for p in people}

    if split_type == "percent":
        pct = {p: Fraction(str(v)) for p, v in shares.items()}
        others = [p for p in people if p not in pct]
        rest = 100 - sum(pct.values())
        if others:
            if rest <= 0:
                raise SplitError("percentages leave nothing for the others")
            pct.update({p: rest / len(others) for p in others})
        elif abs(rest) > Fraction(1, 2):
            raise SplitError(f"percentages add up to {float(100 - rest):g}, not 100")
        return split_by_weights(total, {p: pct[p] for p in people})

    if split_type == "shares":
        return split_by_weights(total, {p: shares.get(p, 1) for p in people})

    raise SplitError(f"unknown split type {split_type!r}")


# --- balances and settling up --------------------------------------------------


def net_balances(entries: Iterable[tuple[P, int, Mapping[P, int]]]) -> dict[P, int]:
    """Net position per person from (payer, amount, {person: share}) entries.

    Positive = the group owes you; negative = you owe the group.
    The values always sum to zero.
    """
    balance: dict[P, int] = {}
    for payer, amount, splits in entries:
        balance[payer] = balance.get(payer, 0) + amount
        for person, share in splits.items():
            balance[person] = balance.get(person, 0) - share
    return balance


@dataclass(frozen=True)
class Transfer:
    debtor: Hashable
    creditor: Hashable
    amount: int  # paise


def settle(balances: Mapping[P, int]) -> list[Transfer]:
    """A short list of payments that brings every balance to zero.

    Greedy: line up debtors and creditors, largest first; the first debtor pays
    the first creditor as much as possible, and whoever reaches zero drops out.
    Each payment zeroes at least one person, so there are at most n-1 payments.
    (Finding the true minimum is NP-hard; greedy is optimal or close to it for
    group-sized inputs.)
    """
    if sum(balances.values()) != 0:
        raise ValueError("balances must sum to zero")
    order = list(balances)
    creditors = sorted(
        ([p, b] for p, b in balances.items() if b > 0),
        key=lambda x: (-x[1], order.index(x[0])),
    )
    debtors = sorted(
        ([p, -b] for p, b in balances.items() if b < 0),
        key=lambda x: (-x[1], order.index(x[0])),
    )
    transfers = []
    i = j = 0
    while i < len(debtors) and j < len(creditors):
        pay = min(debtors[i][1], creditors[j][1])
        transfers.append(Transfer(debtors[i][0], creditors[j][0], pay))
        debtors[i][1] -= pay
        creditors[j][1] -= pay
        if debtors[i][1] == 0:
            i += 1
        if creditors[j][1] == 0:
            j += 1
    return transfers
