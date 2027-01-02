"""Send what waits in the email queue. See mail.sending. The server runs it each minute."""

from django.core.management import BaseCommand

from mail.sending import is_set_up, send_due


class Command(BaseCommand):
    help = "Send the emails that are due. The server runs it each minute."

    def handle(self, *args, **options):
        sent, waiting = send_due()
        # Until it is set up they all wait, which isn't worth a line in the log each minute.
        if sent or (waiting and is_set_up()):
            self.stdout.write(f"Sent {sent}. {waiting} still waiting.")
