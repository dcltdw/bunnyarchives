"""people's tables: accounts, and the recent wrong tries at signing in."""

import secrets
import unicodedata
import uuid

from asgiref.sync import sync_to_async
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.db import models, transaction

from core.records import Part, PartKind, Record
from core.save import Actor, Update, save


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

    name = models.CharField(max_length=200, blank=True)
    email = models.EmailField(blank=True, validators=[check_tidy_email])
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

    # Django's own two check methods save an upgraded hash directly, which would skip the log.
    def check_password(self, raw_password):
        """Whether this is the password. A hash older than our settings is then made again.

        This takes no account of the lock: to check what someone typed, use
        people.sign_in.try_password.
        """
        return check_password(raw_password, self.password, self._upgrade_hash)

    async def acheck_password(self, raw_password):
        return await sync_to_async(self.check_password)(raw_password)

    def _upgrade_hash(self, raw_password):
        checked = self.password
        upgraded = make_password(raw_password)  # before the database is locked
        with transaction.atomic():
            # Not if the password was changed meanwhile: this would bring the old one back.
            if Person.all_objects.get(pk=self.pk).password == checked:
                save(Update(self, {"password": upgraded}), by=Actor(self.pk))


class FailedSignIn(models.Model):
    """One wrong try, or one still being checked. See people/failures.py."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email_hash = models.CharField(max_length=64)  # keyed, so the email can't be read back
    address = models.CharField(max_length=50)
    at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=["email_hash", "address", "at"], name="failed_sign_in")]
