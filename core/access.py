"""Who may do what. `may` is the only place that decides.

An action is named "<kind>.<verb>", such as "role.edit", and has one rule, given once with
`declare` as the program starts. No rule means no access, and someone who isn't signed in
is allowed nothing by any rule. Explanations name actions and tags, never a record.
"""

import re
import uuid
from dataclasses import dataclass
from enum import Enum, auto

from core.records import all_kinds
from core.save import Actor
from core.status import STATUSES
from core.tags import TAGS

_ACTION = re.compile(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*")


@dataclass(frozen=True)
class Viewer:
    """Whoever is asking."""

    person_id: uuid.UUID | None  # None: not signed in
    held: frozenset[str]  # the tags they have been given
    active: frozenset[str]  # those that count now: see core/middleware.py
    root_mode: bool = False

    def actor(self) -> Actor:
        """Who to tell core.save.save is saving."""
        if self.person_id is None:  # Actor(None) is the program itself
            raise ValueError("Nobody is signed in, so there is no one to save as.")
        return Actor(self.person_id, root_mode=self.root_mode)


class Because(Enum):
    ROOT_MODE = auto()
    TAGS = auto()
    OWNER = auto()
    SIGNED_IN = auto()
    STATUS = auto()
    WRONG_STATUS = auto()
    KIND = auto()  # what sort of record it is
    WRONG_KIND = auto()
    MISSING_TAGS = auto()  # also when only root mode would do
    NOT_OWNER = auto()
    NOT_SIGNED_IN = auto()
    NO_RULE = auto()


@dataclass(frozen=True)
class Decision:
    action: str
    allowed: bool
    because: Because
    needed: tuple[str, ...]  # the tags the rule names
    contributions: tuple[tuple[str, bool], ...]  # each of those, and whether it is active
    explanation: str  # in plain words, to show to the viewer


def _listed(names):
    """ "A", "A and B" or "A, B and C"."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


class Rule:
    """Who may do one action. The kinds of rule are below."""

    def tags(self) -> tuple[str, ...]:
        return ()

    def check(self):
        """Refuse a rule that was written wrongly. `declare` calls this."""

    def judge(self, viewer, record) -> tuple[bool, Because, str]:
        """Whether it allows a signed-in viewer who isn't in root mode, and why.

        The last is how to say why it does, and is "" if it doesn't.
        """
        raise NotImplementedError

    def takes(self) -> str:
        """What it takes, in words."""
        raise NotImplementedError


class NeedsTags(Rule):
    """Every one of these tags."""

    def __init__(self, *tags):
        self.names = tags

    def tags(self):
        return self.names

    def check(self):
        if not self.names:
            raise ValueError("NeedsTags needs at least one tag.")
        if "root" in self.names:
            raise ValueError("No rule may need the root tag: use RootMode() instead.")
        if unknown := [name for name in self.names if name not in TAGS]:
            raise ValueError(f"Not in the list of tags: {unknown}")

    def judge(self, viewer, record):
        if viewer.active.issuperset(self.names):
            return True, Because.TAGS, f"you hold {_listed(self.names)}"
        return False, Because.MISSING_TAGS, ""

    def takes(self):
        return f"the tag{'s' if len(self.names) > 1 else ''} {_listed(self.names)}"


class Owner(Rule):
    """The record is the viewer's own: this field of it holds their ID."""

    def __init__(self, field="owner_id"):
        self.field = field

    def check(self):
        if not isinstance(self.field, str) or not self.field:
            raise ValueError("Owner needs the name of the field that holds the owner's ID.")

    def judge(self, viewer, record):
        if record is not None and getattr(record, self.field, None) == viewer.person_id:
            return True, Because.OWNER, "it is yours"
        return False, Because.NOT_OWNER, ""

    def takes(self):
        return "being its owner"


class SignedIn(Rule):
    """Anyone who is signed in."""

    def judge(self, viewer, record):
        return True, Because.SIGNED_IN, "you are signed in"

    def takes(self):
        return "being signed in"


class InStatus(Rule):
    """The record's status is one of these (§23). Of a rule with no record, never."""

    def __init__(self, *statuses):
        self.statuses = statuses

    def check(self):
        if not self.statuses or not set(self.statuses) <= STATUSES.keys():
            raise ValueError(f"InStatus needs one or more statuses, not {self.statuses!r}.")

    def judge(self, viewer, record):
        status = getattr(record, "status", None)
        if status in self.statuses:
            return True, Because.STATUS, f"its status is {STATUSES[status]}"
        return False, Because.WRONG_STATUS, ""

    def takes(self):
        return f"its status being {' or '.join(STATUSES[each] for each in self.statuses)}"


class OrNone(Rule):
    """`rule` of a record. Of none at all, `without`: an edit awaiting merge may be about one
    that is deleted.
    """

    def __init__(self, rule, without):
        self.rule, self.without = rule, without

    def tags(self):
        return self.rule.tags()

    def check(self):
        self.rule.check()
        self.without.check()

    def judge(self, viewer, record):
        return (self.without if record is None else self.rule).judge(viewer, record)

    def takes(self):
        return self.rule.takes()


class RootMode(Rule):
    """Root mode only, which `may` allows before it looks at any rule."""

    def judge(self, viewer, record):
        return False, Because.MISSING_TAGS, ""

    def takes(self):
        return "root mode"


class HoldsRoot(Rule):
    """Holding a root tag that counts now. For switching root mode on, and nothing else.

    Holding root allows nothing by itself: see RootMode for what takes root mode.
    """

    def tags(self):
        return ("root",)

    def judge(self, viewer, record):
        if "root" in viewer.active:
            return True, Because.TAGS, "you hold root"
        return False, Because.MISSING_TAGS, ""

    def takes(self):
        return "the tag root"


class AnyOf(Rule):
    """Any one of these rules."""

    def __init__(self, *rules):
        self.rules = rules

    def tags(self):
        return tuple(dict.fromkeys(tag for rule in self.rules for tag in rule.tags()))

    def check(self):
        if not self.rules:
            raise ValueError("AnyOf needs at least one rule.")
        for rule in self.rules:
            _check_rule(rule)

    def judge(self, viewer, record):
        verdicts = [rule.judge(viewer, record) for rule in self.rules]
        return next((verdict for verdict in verdicts if verdict[0]), verdicts[0])

    def takes(self):
        return ", or ".join(rule.takes() for rule in self.rules)


class AllOf(Rule):
    """Every one of these rules."""

    def __init__(self, *rules):
        self.rules = rules

    def tags(self):
        return tuple(dict.fromkeys(tag for rule in self.rules for tag in rule.tags()))

    def check(self):
        if not self.rules:
            raise ValueError("AllOf needs at least one rule.")
        for rule in self.rules:
            _check_rule(rule)

    def judge(self, viewer, record):
        verdicts = [rule.judge(viewer, record) for rule in self.rules]
        if refused := next((verdict for verdict in verdicts if not verdict[0]), None):
            return refused
        return True, verdicts[0][1], " and ".join(why for _, _, why in verdicts)

    def takes(self):
        return " and ".join(rule.takes() for rule in self.rules)


def _check_rule(rule):
    if not isinstance(rule, Rule):
        raise TypeError(f"Not a rule: {rule!r}")
    rule.check()


_declared: dict[str, tuple[Rule, str]] = {}


def declare(action: str, rule: Rule, what: str) -> None:
    """Say who may do `action`. `what` says what it is in plain words: "change a Role".

    Raises ValueError or TypeError for a mistake, so that the program doesn't start with one.
    """
    if not isinstance(action, str) or not _ACTION.fullmatch(action):
        raise ValueError(f"An action is named <kind>.<verb>, not {action!r}.")
    if action in _declared:
        raise ValueError(f"{action} is declared twice.")
    _check_rule(rule)
    if not isinstance(what, str) or not what.strip():
        raise ValueError(f"Say in plain words what {action} is.")
    _declared[action] = (rule, what)


def check_declared():
    """Refuse a rule for reading one part that there isn't.

    `refused_reading` would never ask it, so a misspelt one would let the part through. To be
    called once every rule is declared: see bunnyarchives/asgi.py.
    """
    kinds = all_kinds()
    for action in _declared:
        kind, verb = action.split(".")
        part = verb.removeprefix("read_")
        if part == verb:
            continue
        if kind not in kinds or part not in {"medical", "contact", *kinds[kind].parts}:
            raise ValueError(f"{action} is a rule for reading a part, but there is no such part.")


def may(viewer: Viewer, action: str, record=None) -> Decision:
    """Whether `viewer` may do `action`, to `record` if it is about one, and why."""
    rule, what = _declared.get(action, (None, None))
    needed = rule.tags() if rule else ()
    contributions = tuple((tag, tag in viewer.active) for tag in needed)

    def decision(allowed, because, explanation):
        return Decision(action, allowed, because, needed, contributions, explanation)

    # First, so that no rule can match "nobody" with a record that has no owner.
    if viewer.person_id is None:
        explanation = f"You need to sign in to {what}." if rule else "You need to sign in."
        return decision(False, Because.NOT_SIGNED_IN, explanation)
    if rule is None:
        explanation = "Not allowed: no rule allows this, so nobody may."
        return decision(False, Because.NO_RULE, explanation)
    if viewer.root_mode:
        return decision(True, Because.ROOT_MODE, f"You may {what}, because you are in root mode.")
    allowed, because, why = rule.judge(viewer, record)
    if allowed:
        return decision(True, because, f"You may {what}, because {why}.")
    explanation = f"You may not {what}. It takes {rule.takes()}."
    missing = [tag for tag, has in contributions if not has]
    if unheld := [tag for tag in missing if tag not in viewer.held]:
        explanation += f" You don't hold {_listed(unheld)}."
    if waiting := [tag for tag in missing if tag in viewer.held]:
        them = "them" if len(waiting) > 1 else "it"
        explanation += f" You hold {_listed(waiting)}, but can't use {them} now."
    return decision(False, because, explanation)


def refused_reading(viewer: Viewer, kind: str, part_name: str, record=None) -> Decision | None:
    """Why `viewer` may not read one part of a record of this kind. None if they may.

    That takes "<kind>.read", and also "<kind>.read_medical" for a medical part and
    "<kind>.read_contact" for a contact one. Without a rule, nobody may. A part that has a
    rule of its own, "<kind>.read_<part>", takes that too.
    """
    record_type = all_kinds().get(kind)
    part = record_type.parts.get(part_name) if record_type else None
    verbs = ["read"]
    if part and part.medical:
        verbs.append("read_medical")
    if part and part.contact:
        verbs.append("read_contact")
    if part and f"{kind}.read_{part_name}" in _declared:
        verbs.append(f"read_{part_name}")
    decisions = (may(viewer, f"{kind}.{verb}", record) for verb in verbs)
    return next((decision for decision in decisions if not decision.allowed), None)
