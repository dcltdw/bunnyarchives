"""Measure the figures that AWS watches, show them, and send them. See operations.health.

On the server, bunnyarchives-health.timer runs it every 5 minutes, and "sudo bunny manage
report_health" does the same by hand.
"""

from datetime import UTC, datetime

from botocore.exceptions import ClientError
from django.core.management import BaseCommand, CommandError

from operations import backup, health

PRACTICE = "This is a practice server, so it sends nothing."
NOT_IN_AWS = "Nothing was sent: this isn't a server in AWS (BUNNY_REGION isn't set)."


class Command(BaseCommand):
    help = "Measure the server's health figures and send them to AWS, where the alerts are."
    # Django's checks open the database. This must report when that one can't be opened.
    requires_system_checks = []

    def handle(self, *args, **options):
        try:
            if backup.practice_server():
                self.stdout.write(PRACTICE)
                return
        except backup.BackupFailed as why:  # BUNNY_PRACTICE makes no sense
            raise CommandError(str(why)) from None
        now = datetime.now(UTC)
        figures = health.measure(now)
        for name, value in figures.items():
            self.stdout.write(f"{name}: {value:.1f}")
        if not health.sends():
            self.stdout.write(NOT_IN_AWS)
            return
        try:
            health.send(figures, now)
        except Exception as error:
            # By its name, and never its message: AWS puts the account's number in some.
            if isinstance(error, ClientError):
                what = error.response.get("Error", {}).get("Code") or "ClientError"
            else:
                what = type(error).__name__
            raise CommandError(f"The figures couldn't be sent to AWS ({what}).") from None
        self.stdout.write("Sent.")
