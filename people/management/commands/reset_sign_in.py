"""Reset someone's sign-in from the server, such as when no root holder can get in."""

from django.core.management import BaseCommand, CommandError
from django.views.decorators.debug import sensitive_variables

from core.save import SYSTEM, Refusal
from people.hashing import Busy
from people.models import Person, tidy_email
from people.temporary import reset_sign_in


class Command(BaseCommand):
    help = (
        "Remove someone's authenticator app, sign them out everywhere and set a temporary "
        "password, which is printed once. First make sure it is really them."
    )

    def add_arguments(self, parser):
        parser.add_argument("email")

    @sensitive_variables()
    def handle(self, *args, email, **options):
        # No message here quotes the email: what a command prints can end up in a log.
        email = tidy_email(email)
        if not email:
            raise CommandError("Give an email address.")
        person = Person.all_objects.filter(email=email).first()
        if person is None:
            raise CommandError("There is no account with that email.")
        try:
            password = reset_sign_in(person, SYSTEM)
        except (Refusal, Busy) as refused:
            raise CommandError(str(refused)) from None
        self.stdout.write(
            "Their sign-in has been reset: any authenticator app they had is removed, and "
            "they have been signed out everywhere."
        )
        self.stdout.write(f"Temporary password (shown only now): {password}")
        self.stdout.write("They sign in with it, hyphens included, and then choose their own.")
        if person.email_unconfirmed:
            self.stdout.write(
                "Their email address is still to be confirmed: they can't sign in until they "
                "have opened the link sent to it. Signing in offers to send another."
            )
