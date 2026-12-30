"""Check that a file is a whole copy of the database. See operations.copy.

deploy/bunny runs this on the copy it is about to put back.
"""

from pathlib import Path

from django.core.management import BaseCommand, CommandError

from operations.copy import BadCopy, check_copy


class Command(BaseCommand):
    help = "Check that a file is a whole copy of the database, made with this server's key."
    # Django's checks open the database in use. This runs when that one may be half changed, or
    # gone, and is about to be replaced: it must be neither needed nor touched.
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("copy", type=Path, help="the file to check")

    def handle(self, *args, copy, **options):
        try:
            check_copy(copy)
        except BadCopy as bad:
            raise CommandError(str(bad)) from None
        self.stdout.write(f"{copy} is a whole copy of the database.")
