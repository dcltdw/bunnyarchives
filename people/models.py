"""people's tables: accounts, and the recent wrong tries at signing in."""

import logging
import secrets
import unicodedata
import uuid

from asgiref.sync import sync_to_async
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.hashers import check_password
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.views.decorators.debug import sensitive_variables

from core.records import Part, PartKind, Record
from core.save import Actor, Update, save
from people.hashing import hash_password, tidy_password, turn

logger = logging.getLogger(__name__)

MAX_EMAIL_LENGTH = 254


def tidy_email(text: str) -> str:
    """The one form an email address is stored and looked up in."""
    return unicodedata.normalize("NFC", text.strip().lower())


def check_tidy_email(value):
    """Refuse an address that signing in would never find."""
    if value != tidy_email(value):
        raise ValidationError("Write the email address in small letters, with no spaces around it.")


# These turn the direction of writing round, so that a name can be made to read as another.
_TURN_WRITING_ROUND = frozenset(map(chr, (*range(0x202A, 0x202F), *range(0x2066, 0x206A))))
# Letters and a symbol that show as a blank.
_SHOW_AS_BLANK = frozenset("\u115f\u1160\u2800\u3164\uffa0")


def check_name(value):
    """Refuse a name that would be altered, would mislead or can't be seen.

    Other hidden characters are left alone, as some names are spelled with them. No message
    here quotes the name.
    """
    if any(unicodedata.category(character) == "Cc" for character in value):
        raise ValidationError(
            "A name can't have tabs, line breaks or other control characters in it."
        )
    if _TURN_WRITING_ROUND.intersection(value):
        raise ValidationError(
            "A name can't have characters that turn the direction of writing round."
        )
    # Letters, numbers, punctuation and symbols can be seen.
    if not any(
        unicodedata.category(character)[0] in "LNPS" and character not in _SHOW_AS_BLANK
        for character in value
    ):
        raise ValidationError(
            "A name needs at least one letter, number or symbol that can be seen."
        )


def new_stamp() -> str:
    """A value that no sign-in has seen, for Person.sign_in_stamp."""
    return secrets.token_hex(16)


class Person(Record, AbstractBaseUser):
    """An account. `objects` leaves out deleted ones, and Django's sign-in code uses it."""

    name = models.CharField(max_length=200, blank=True, validators=[check_name])
    email = models.EmailField(
        max_length=MAX_EMAIL_LENGTH, blank=True, validators=[check_tidy_email]
    )
    password = models.CharField(max_length=128, blank=True)  # an Argon2id hash
    last_login = None  # Django would save it at each sign-in, behind the change log's back
    must_change_password = models.BooleanField(default=False)
    # Each sign-in remembers this, so changing it ends them all.
    sign_in_stamp = models.CharField(max_length=32, blank=True, default=new_stamp)

    kind = "person"
    parts = {
        "name": Part(PartKind.CONTENT),
        "email": Part(PartKind.CONTENT, contact=True),
        "password": Part(PartKind.CREDENTIAL),
        "must_change_password": Part(PartKind.STATE),
        "sign_in_stamp": Part(PartKind.CREDENTIAL),
    }

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"

    class Meta(Record.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["email"], condition=~models.Q(email=""), name="one_account_per_email"
            )
        ]

    @sensitive_variables()
    def set_password(self, raw_password):
        """Put a hash of this password on the object, without saving it.

        To change a stored password, use people.sign_in.set_password. Raises as hash_password does.
        """
        self.password = hash_password(raw_password)

    # Django's own two check methods save an upgraded hash directly, which would skip the log.
    @sensitive_variables()
    def check_password(self, raw_password):
        """Whether this is the password. A hash older than our settings is then made again.

        Raises people.hashing.Busy. This takes no account of the lock: to check what someone
        typed to sign in, use people.sign_in.try_password.
        """
        try:
            raw_password = tidy_password(raw_password)
        except (TypeError, ValueError):  # nothing, or too long to be anyone's
            return False
        outdated = []  # gets the password if the hash should be made again
        with turn():
            right = check_password(raw_password, self.password, outdated.append)
        if outdated:  # after the turn is given back, as this takes one of its own
            self._upgrade_hash(raw_password)
        return right

    async def acheck_password(self, raw_password):
        return await sync_to_async(self.check_password)(raw_password)

    @sensitive_variables()
    def _upgrade_hash(self, raw_password):
        """Make the hash again. If that fails, the next sign-in has another go."""
        checked = self.password
        try:
            upgraded = hash_password(raw_password)  # before the database is locked
            with transaction.atomic():
                # Not if the password was changed meanwhile: this would bring the old one back.
                if Person.all_objects.get(pk=self.pk).password == checked:
                    save(Update(self, {"password": upgraded}), by=Actor(self.pk))
        except Exception as error:  # the password was right, so this mustn't stop the sign-in
            self.password = checked  # as the database still has it
            # Only the kind of error: its message could quote a value.
            logger.warning("A password hash was not upgraded: %s", type(error).__name__)


class FailedSignIn(models.Model):
    """One wrong try, or one still being checked. See people/failures.py."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email_hash = models.CharField(max_length=64)  # keyed, so the email can't be read back
    address = models.CharField(max_length=50)
    at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=["email_hash", "address", "at"], name="failed_sign_in")]
