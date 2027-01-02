"""people's tables: accounts, authenticator apps, and what signing in has to remember."""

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

from core.names import check_name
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
    # The address has yet to be confirmed by opening a link sent to it, and until it has been
    # this account can't be signed in to (§7a). See people/confirming.py. False for every
    # account made before the site could send email.
    email_unconfirmed = models.BooleanField(default=False)
    # Each sign-in remembers this, so changing it ends them all.
    sign_in_stamp = models.CharField(max_length=32, blank=True, default=new_stamp)

    kind = "person"
    # §15: account deletions and restores are logged whatever P12 says. core.grants.tags_at
    # goes by those lines too.
    always_logged_ops = frozenset({"delete", "restore", "purge"})
    parts = {
        "name": Part(PartKind.CONTENT),
        "email": Part(PartKind.CONTENT, contact=True),
        "password": Part(PartKind.CREDENTIAL),
        "must_change_password": Part(PartKind.STATE),
        "email_unconfirmed": Part(PartKind.STATE),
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

    def always_logs_part(self, op, part, by):
        """A password that someone else set, the program included: they may know it."""
        # A new account with no password was given none.
        return part == "password" and by != self.pk and (op != "create" or self.password != "")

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


class Authenticator(Record):
    """The authenticator app of an account. See people/second_step.py.

    One is saved only once a code from the app has been right. A reset empties it, so
    restoring it brings nothing back.
    """

    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="+")
    secret = models.TextField(blank=True)  # encrypted with the authenticator key
    confirmed_at = models.DateTimeField(null=True, blank=True)

    kind = "authenticator"
    parts = {
        "person": Part(PartKind.CONTENT),
        "secret": Part(PartKind.CREDENTIAL),
        "confirmed_at": Part(PartKind.STATE),
    }
    parent_field = "person"

    class Meta(Record.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["person"],
                condition=models.Q(deleted=False) & ~models.Q(secret=""),
                name="one_authenticator_per_person",
            )
        ]


class UsedCode(models.Model):
    """A half-minute whose code an account has used, so it can't be used again."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    person_id = models.UUIDField()
    step = models.BigIntegerField()  # half-minutes since 1970

    class Meta:
        constraints = [models.UniqueConstraint(fields=["person_id", "step"], name="used_code")]


class SecretLink(models.Model):
    """A link sent by email, which lets whoever opens it do one thing, once. Written by
    people.links. Of its secret only a hash is kept, so the table lets nobody in.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    purpose = models.CharField(max_length=20)
    secret_hash = models.CharField(max_length=64, unique=True)
    # The account it is about. None: there is none yet.
    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="+", null=True)
    email = models.CharField(max_length=MAX_EMAIL_LENGTH)  # where it was sent
    ends_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True)
    # For a sign-up: what was typed, until the link is used or cleared.
    name = models.CharField(max_length=200, blank=True)
    password_hash = models.CharField(max_length=128, blank=True)


class Asked(models.Model):
    """One request that may send email, counted against an internet address or an email
    address. See people/asking.py.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    what = models.CharField(max_length=64)  # keyed, so neither address can be read back
    at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=["what", "at"], name="asked_for_email")]
