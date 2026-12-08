"""Group memory: who is in the group, what they are called, and name resolution.

Two jobs:
  * relevant_people(): pick only the members a message seems to be about, so
    the prompt carries a few lines of context instead of the whole roster.
  * resolve(): turn a name the LLM returned ("RK", "rahul bhai", "Rahl") into
    a member. This runs on our side, deterministically, so a wrong guess by the
    model about *who* someone is can be caught and corrected with /alias.
"""

import difflib
import re
from dataclasses import dataclass, field

from udhaar.extraction import EVERYONE, ME

FUZZY_CUTOFF = 0.8  # difflib similarity needed to accept a typo ("Rahl" -> "Rahul")
MAX_CONTEXT_PEOPLE = 15

# Words that mean "the whole group": then everyone is relevant.
GROUP_WORDS = {
    "everyone", "everybody", "all", "sab", "sabka", "sabke", "sabne", "sabhi", "saare",
    "sare", "group", "सब", "सबका", "सबके", "सभी",
}  # fmt: skip

_WORD = re.compile(r"[@\w]+")


@dataclass
class Person:
    id: int
    name: str
    aliases: list[str] = field(default_factory=list)

    def labels(self) -> list[str]:
        """Every lower-case way to refer to this person."""
        labels = [self.name.lower(), *(a.lower() for a in self.aliases)]
        first = self.name.split()[0].lower()
        if first not in labels:
            labels.append(first)
        return labels


def _words(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text)]


def _mentions(text: str, label: str) -> bool:
    """Is `label` (maybe several words, e.g. 'rahul bhai') in text as whole words?"""
    return re.search(rf"(?<![\w@]){re.escape(label)}(?!\w)", text.lower()) is not None


def relevant_people(text: str, people: list[Person], sender: Person | None) -> list[Person]:
    """The members a message is probably about (always including the sender)."""
    words = _words(text)
    if GROUP_WORDS & set(words):
        chosen = list(people)
    else:
        chosen = []
        for person in people:
            labels = person.labels()
            exact = any(_mentions(text, label) for label in labels)
            typo = any(
                difflib.get_close_matches(w, labels, n=1, cutoff=FUZZY_CUTOFF)
                for w in words
                if len(w) >= 3
            )
            if exact or typo:
                chosen.append(person)
    if sender is not None and sender not in chosen:
        chosen.insert(0, sender)
    return chosen[:MAX_CONTEXT_PEOPLE]


def resolve(name: str, people: list[Person], sender: Person | None) -> Person | None:
    """Map one name to a member, or None if we cannot tell who it is.

    Order: "me" -> exact name/alias -> unique first-name match -> unique close
    typo match. Ambiguous matches return None rather than guessing.
    """
    key = name.strip().lower().lstrip("@")
    if not key:
        return None
    if key in {ME, "i", "myself", "mai", "main", "maine", "mujhe", "मैं", "मैंने", "मुझे"}:
        return sender
    for person in people:
        if key == person.name.lower() or key in (a.lower().lstrip("@") for a in person.aliases):
            return person
    by_first = [p for p in people if p.name.split()[0].lower() == key.split()[0]]
    if len(by_first) == 1:
        return by_first[0]
    label_owner = {}
    for person in people:
        for label in person.labels():
            label_owner.setdefault(label.lstrip("@"), set()).add(person.id)
    close = difflib.get_close_matches(key, list(label_owner), n=3, cutoff=FUZZY_CUTOFF)
    owners = {pid for label in close for pid in label_owner[label]}
    if len(owners) == 1:
        (pid,) = owners
        return next(p for p in people if p.id == pid)
    return None


def is_everyone(name: str) -> bool:
    return name.strip().lower() in GROUP_WORDS or name.strip().lower() == EVERYONE
