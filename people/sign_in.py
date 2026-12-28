"""Signing in."""

from django.contrib.auth.backends import BaseBackend

from people.models import Person, tidy_email  # noqa: F401  (part of this module's interface)


class SignedInPeople(BaseBackend):
    """How Django finds who a session belongs to.

    It checks no passwords, so Django's `authenticate` can't be used to get round the lock.
    """

    def get_user(self, user_id):
        return Person.objects.filter(pk=user_id).first()  # a deleted account is nobody
