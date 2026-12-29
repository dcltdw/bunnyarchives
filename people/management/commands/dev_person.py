"""An account to try things with on your own computer."""

import secrets

from django.conf import settings
from django.core.management import BaseCommand, CommandError

from core.save import SYSTEM, Create, save
from people.hashing import hash_password
from people.models import Person, tidy_email


class Command(BaseCommand):
    help = "Make an account for development. Needs BUNNY_DEBUG=1."

    def add_arguments(self, parser):
        parser.add_argument("email")

    def handle(self, *args, email, **options):
        if not settings.DEBUG:
            raise CommandError("This is only for development: it needs BUNNY_DEBUG=1.")
        # No message here quotes the email: what a command prints can end up in a log.
        email = tidy_email(email)
        if not email:
            raise CommandError("Give an email address.")
        if Person.all_objects.filter(email=email).exists():
            raise CommandError("There is already an account with that email.")
        password = secrets.token_urlsafe(16)
        hashed = hash_password(password)
        try:
            save(Create(Person(email=email, password=hashed)), by=SYSTEM)
        except ValueError:
            raise CommandError("That is not an email address.") from None
        self.stdout.write("Made an account.")
        self.stdout.write(f"Password (shown only now): {password}")
