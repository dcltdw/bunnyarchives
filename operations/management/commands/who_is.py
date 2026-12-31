"""Say who an id is, deleted or not: a restore prints what it did by ids alone, and the site
shows nothing of a deleted account. "sudo bunny manage who_is <id>".
"""

import uuid

from django.core.management import BaseCommand, CommandError

from core.models import Role
from people.models import Person


class Command(BaseCommand):
    help = "Say whose an id is, or which Role's, whether deleted or not."

    def add_arguments(self, parser):
        parser.add_argument("id")

    def handle(self, *args, id, **options):
        try:
            record_id = uuid.UUID(id)
        except ValueError:
            raise CommandError("Give an id, as it was printed.") from None
        if person := Person.all_objects.filter(pk=record_id).first():
            gone = "(removed, or never given)"
            self.stdout.write(f"Name: {_shown(person.name) or gone}")
            self.stdout.write(f"Email address: {_shown(person.email) or gone}")
            if person.deleted:
                self.stdout.write("This account is deleted.")
        elif role := Role.all_objects.filter(pk=record_id).first():
            deleted = ", which is deleted" if role.deleted else ""
            self.stdout.write(f"That is a Role: {_shown(role.name)}{deleted}.")
        else:
            self.stdout.write("Nothing here has that id.")


def _shown(text):
    """What someone typed, with nothing in it that a terminal would act on."""
    return "".join(each if each.isprintable() else "?" for each in text or "")
