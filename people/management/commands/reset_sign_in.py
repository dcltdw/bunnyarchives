"""Reset someone's sign-in from the server, such as when no root holder can get in."""

from django.core.management import BaseCommand, CommandError
from django.views.decorators.debug import sensitive_variables

from core.save import SYSTEM, Refusal
from people import confirming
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
        parser.add_argument(
            "--confirm-email",
            action="store_true",
            help=(
                "Also mark their email address confirmed, so that they can sign in without "
                "opening the link sent to it. Use it when the site can't send them a link, "
                "or they can't receive one, and you know that the address is theirs."
            ),
        )

    @sensitive_variables()
    def handle(self, *args, email, confirm_email, **options):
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
        if not person.email_unconfirmed:
            return
        if confirm_email:
            confirming.mark_confirmed(person, SYSTEM)
            self.stdout.write("Their email address is now marked confirmed.")
        else:
            self.stdout.write(
                "Their email address is still to be confirmed: they can't sign in until they "
                "have opened the link sent to it and typed this password there. Signing in "
                "offers to send another. If the site can't send it, run this again with "
                "--confirm-email."
            )
