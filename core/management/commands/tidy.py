"""Clear away what is past its time. The server runs this daily: see core/tidy.py."""

from django.core.management import BaseCommand

from core import tidy


class Command(BaseCommand):
    help = "Clear old change log lines, run-out sign-ins and whatever else is past its time."

    def handle(self, *args, **options):
        # Counts only: what a command prints can end up in a log.
        for what, number in tidy.run(say=self.stdout.write):
            self.stdout.write(f"{what} cleared: {number}")
