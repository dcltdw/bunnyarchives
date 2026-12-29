"""The Bootstrap Lock (§15).

A new site is locked: only the pages marked for setup are open (see first_run.middleware). The
lock lifts once enough people hold root and have set up their authenticator app, a required
waiver is defined (P5) and the rulebook edition is set (P19). That is written down once, and the
lock never comes back, whatever happens to any of those afterwards.

Until then the wizard (first_run.views) is opened by a code that `manage.py start_setup` prints.
It works once, for 24 hours: whoever types it in is let in until then, in that browser only.
Five wrong tries lock it. Running start_setup again makes a new code, and shuts out whoever was
let in by an earlier one. Only a keyed hash of the code is stored.

The wizard acts in the program's own name, which may do anything, and nobody need be signed in.
So each thing it writes is written under `wizard_write`, which looks again, with the database
locked, that setup is not finished and that this browser is still the one let in.

`finish_if_ready` runs inside any save that could have been the last thing needed, so it is
also run by the access-change preview, which undoes what it did. It only touches the database.
"""

import datetime
import re
import secrets
from contextlib import contextmanager

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from core import policies
from core.grants import give, root_holder_ids, root_limits
from core.roles import install_default_roles
from core.save import (
    MAX_CLOCK_AHEAD,
    SYSTEM,
    Create,
    Delete,
    Purge,
    Refusal,
    Update,
    after_save,
    now_or_after,
    save,
    versions,
)
from first_run.models import SetupState, WrongSetupCode
from people.models import Person
from people.second_step import has_authenticator
from people.temporary import create_account, set_temporary_password

CODE_LASTS = datetime.timedelta(hours=24)
WRONG_TRIES = 5
# Small letters and digits, without i, l, o, 0 and 1, which look like one another.
_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
_GROUPS, _GROUP_LENGTH = 4, 4  # about 79 bits
# In the session of the browser that was let in: which use of which code let it.
_ENTERED = "setup_entered"


class Finished(Exception):
    """Setup is finished, so there is no wizard any more."""


class NotLetIn(Exception):
    """This browser has not been let into the wizard, or no longer is."""


class NoCode(Exception):
    """There is no code that works: none was made, or it was used, ran out or was locked."""


class WrongCode(Exception):
    """That is not the code. The try has been counted."""


_KNOWN = (
    "There is already an account with that email address, so no new one was made. If they "
    "are in the list of root holders without an authenticator app, you can set them a new "
    "temporary password there."
)
_NOT_A_HOLDER = "The wizard sets passwords only for those who hold root."
_HAS_APP = (
    "They have set up their authenticator app, so their password can't be set from the wizard."
)


def is_locked() -> bool:
    """Whether setup is not finished. A database that says nothing of it is locked."""
    # Deleted ones too: nothing that marks the record deleted may bring the lock back.
    return not SetupState.all_objects.filter(finished_at__isnull=False).exists()


def _ready_holders() -> int:
    """How many hold root and have set up their app. Until then root does nothing."""
    return sum(1 for person_id in root_holder_ids() if has_authenticator(person_id))


def missing() -> tuple[str, ...]:
    """What the lock is still waiting for, in plain words. Empty once it has lifted."""
    if not is_locked():
        return ()
    return _missing()


def _missing() -> tuple[str, ...]:
    needed = []
    if not policies.get("required-waivers"):
        needed.append("At least one required waiver.")
    if policies.get("rulebook-edition") is None:
        needed.append("The current rulebook edition.")
    fewest, _ = root_limits()
    if (ready := _ready_holders()) < fewest:
        needed.append(
            f"At least {fewest} people who hold root and have set up their authenticator app "
            f"({ready} so far)."
        )
    return tuple(needed)


def state_now() -> SetupState | None:
    """The one record of how far setup has got, if there is one."""
    return SetupState.all_objects.first()


def finish_if_ready() -> bool:
    """Lift the lock if nothing is missing. Whether it has lifted, now or before."""
    if not is_locked():
        return True
    # Takes the write lock as it starts, so what is found still holds when it is written.
    with transaction.atomic():
        if not is_locked():
            return True
        if _missing():
            return False
        values = {"finished_at": timezone.now(), "code_hash": ""}
        state = state_now()
        if state is None:
            save(Create(SetupState(**values)), by=SYSTEM)
        else:
            try:
                # Dated after what is stored, or a clock put back since would leave it
                # locked without a word.
                made_at = now_or_after(state, "finished_at", "code_hash")
                save(Update(state, values), by=SYSTEM, made_at=made_at)
            except Refusal:  # this clock is far behind. Stay locked, and save what was asked
                return False
        return not is_locked()


@after_save("grant", "authenticator", "policy_value")
def _finish_after(ops, by):
    """A grant, an authenticator app or a policy may have been the last thing needed."""
    finish_if_ready()


def _finished_before(ops):
    ids = {op.record.pk for op in ops if op.record.kind == "setup_state"}
    return dict(SetupState.all_objects.filter(pk__in=ids).values_list("pk", "finished_at"))


@after_save("setup_state", before=_finished_before)
def _check_state(ops, by, stood):
    """However it is saved: only the program writes it, and a lifted lock stays lifted."""
    if by.person_id is not None:
        raise Refusal("Only the program itself keeps track of setup.")
    if any(isinstance(op, (Delete, Purge)) for op in ops if op.record.kind == "setup_state"):
        raise Refusal("The record of setup can't be deleted or emptied.")
    if SetupState.all_objects.count() > 1:
        raise Refusal("There is already a record of setup.")
    for pk, finished_at in stood.items():
        if finished_at is None:
            continue
        if SetupState.all_objects.get(pk=pk).finished_at != finished_at:
            raise Refusal("Setup is finished, and that can't be undone or changed.")


@sensitive_variables()
def _hashed(code: str) -> str:
    """A code as it is stored and looked for: however it was typed, without its hyphens."""
    tidied = re.sub(r"[\s-]", "", code).lower()
    return salted_hmac("first_run.setup-code", tidied, algorithm="sha256").hexdigest()


def _in_time(state: SetupState) -> bool:
    """Whether its code, and the wizard it opens, still run."""
    if state.code_expires_at is None:
        return False
    left = state.code_expires_at - timezone.now()
    # Not much more than a whole code's life either: a clock put back mustn't lengthen it.
    return datetime.timedelta(0) < left <= CODE_LASTS + MAX_CLOCK_AHEAD


def _write_code(state: SetupState, values: dict) -> None:
    """Change the code, however the clock has moved since it was last written."""
    made_at = now_or_after(state, *values)
    if save(Update(state, values), by=SYSTEM, made_at=made_at).superseded:
        raise Refusal("A later change to setup is already stored. Check the clock.")


@sensitive_variables()
def new_code() -> tuple[str, datetime.datetime]:
    """A new code for the wizard, and when it runs out. Any earlier one stops working.

    Raises Finished on a site that is set up, and Refusal if this machine's clock is far behind
    what is stored.
    """
    code = "-".join(
        "".join(secrets.choice(_ALPHABET) for _ in range(_GROUP_LENGTH)) for _ in range(_GROUPS)
    )
    with transaction.atomic():
        if not is_locked():
            raise Finished
        expires = timezone.now() + CODE_LASTS
        values = {"code_hash": _hashed(code), "code_expires_at": expires}
        state = state_now()
        if state is None:
            save(Create(SetupState(**values)), by=SYSTEM)
        else:
            _write_code(state, values)
        WrongSetupCode.objects.all().delete()  # five tries for each code
    return code, expires


@sensitive_variables()
def _matches(code: str, state: SetupState) -> bool:
    return constant_time_compare(_hashed(code), state.code_hash)


@sensitive_variables()
def enter_code(request, code: str) -> None:
    """Let this browser into the wizard, if this is the code. It is then used up.

    Raises NoCode, WrongCode, Finished and Refusal.
    """
    # Takes the write lock as it starts: of two tries at once, the second sees what the first
    # did, so a code lets one browser in and no more than five tries are made at it.
    with transaction.atomic():
        if not is_locked():
            raise Finished
        state = state_now()
        if (
            state is None
            or not state.code_hash
            or not _in_time(state)
            or WrongSetupCode.objects.count() >= WRONG_TRIES
        ):
            raise NoCode
        right = _matches(code, state)
        if right:
            _write_code(state, {"code_hash": ""})
            install_default_roles(SYSTEM)
            used = str(versions(state)["code_hash"])
        else:
            WrongSetupCode.objects.create()
    if not right:  # only out here, or raising would undo the count
        raise WrongCode
    # A new key, so that a session planted in this browser beforehand is not let in with it.
    request.session.cycle_key()
    request.session[_ENTERED] = used


def is_let_in(request) -> bool:
    """Whether this browser entered the code, and it has neither run out nor been replaced."""
    entered = request.session.get(_ENTERED)
    if entered is None:
        return False
    state = state_now()
    return (
        state is not None
        and not state.code_hash
        and _in_time(state)
        and str(versions(state)["code_hash"]) == entered
    )


@contextmanager
def wizard_write(request):
    """Around everything the wizard writes: all of it happens, or none.

    Raises Finished or NotLetIn if, with the database locked, that is how things now stand.
    """
    with transaction.atomic():
        if not is_locked():
            raise Finished
        if not is_let_in(request):
            raise NotLetIn
        yield


@sensitive_variables()
def add_root_holder(request, name: str, email: str) -> tuple[Person, str]:
    """Make an account that holds root. Returns it and its temporary password.

    `name` and `email` are as AccountForm cleans them. Nothing is made unless both the account
    and its root are. Raises Refusal, saying why, and what wizard_write and Busy raise.
    """
    with wizard_write(request):
        _, most = root_limits()
        if len(root_holder_ids()) >= most:
            raise Refusal(f"No more than {most} people can hold root, so no account was made.")
        # Root is given only to an account made here: nobody else knows how to get into it.
        if Person.all_objects.filter(email=email).exists():
            raise Refusal(_KNOWN)
        person, password = create_account(name, email, by=SYSTEM)
        give(person.pk, tag="root", by=SYSTEM)
    return person, password


@sensitive_variables()
def new_temporary_password(request, person_id, seen: str) -> tuple[Person, str]:
    """A new temporary password for a root holder who has yet to set up their app.

    For one that was lost before it could be passed on: until someone is in, nobody else can
    set it. `seen` is what password_seen gave when this was asked for. Raises as
    add_root_holder does.
    """
    with wizard_write(request):
        person = Person.objects.filter(pk=person_id).first()
        if person is None or person.pk not in root_holder_ids():
            raise Refusal(_NOT_A_HOLDER)
        if has_authenticator(person.pk):
            raise Refusal(_HAS_APP)
        password = set_temporary_password(person, SYSTEM, seen=seen)
    return person, password
