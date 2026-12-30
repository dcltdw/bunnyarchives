"""Write a checked, still encrypted copy of the database. See operations.copy."""

from pathlib import Path

from django.core.management import BaseCommand, CommandError
from django.db import DatabaseError

from operations.copy import CopyFailed, copy_database


class Command(BaseCommand):
    help = "Write a checked copy of the database, still encrypted. The site may be running."

    def add_arguments(self, parser):
        parser.add_argument("target", type=Path, help="the file to write")

    def handle(self, *args, target, **options):
        try:
            copy_database(target)
        except (CopyFailed, DatabaseError, OSError) as failed:
            raise CommandError(str(failed)) from None
        self.stdout.write(f"Copied the database to {target}")
