from django.core.management import BaseCommand, CommandError

from operations.backup import BackupFailed
from operations.removals import send_waiting


class Command(BaseCommand):
    help = "Send what is still waiting of the removal list. The server runs it each minute."

    def handle(self, *args, **options):
        try:
            sent, waiting = send_waiting()
        except (ValueError, BackupFailed) as error:  # a setting nobody can act on as it is
            raise CommandError(str(error)) from None
        if sent or waiting:
            self.stdout.write(f"Sent {sent}. {waiting} still waiting.")
