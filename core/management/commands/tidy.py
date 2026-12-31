"""Clear away what is past its time. The server runs this daily: see core/tidy.py."""

from django.core.management import BaseCommand

from core import tidy


class Command(BaseCommand):
    help = "Clear old change log lines, run-out sign-ins and whatever else is past its time."
    # Django's own checks open the database, so a damaged one would stop this with a traceback
    # before tidy could say what it keeps, and who to tell. An update runs the checks itself.
    requires_system_checks = []

    def handle(self, *args, **options):
        # Counts only: what a command prints can end up in a log.
        for what, number in tidy.run(say=self.stdout.write):
            self.stdout.write(f"{what} cleared: {number}")
