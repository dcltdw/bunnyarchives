"""Let everyone back in, once a restore has been checked: "sudo bunny open" runs it.

The removal list is read once more first, as more may be on it by now, and the site stays
closed while anything on it can't be done.
"""

from django.core.management import BaseCommand, CommandError

from operations import closed, removals
from operations.management.commands.repeat_removals import SOME_REFUSED, report


class Command(BaseCommand):
    help = "Open the site to everyone again after a restore."
    requires_system_checks = []

    def handle(self, *args, **options):
        if not closed.is_closed():
            self.stdout.write("The site is already open.")
            return
        if closed.restore_unfinished():
            raise CommandError("A restore isn't finished. Run: sudo bunny restore")
        try:
            found = removals.repeat_missing()
        except removals.ListUnreadable as why:
            raise CommandError(
                f"The removal list couldn't be read, so the site stays closed. {why}"
            ) from None
        if found.done or found.refused or found.lost:
            report(self, found)
        if found.refused:
            raise CommandError("The site stays closed.", returncode=SOME_REFUSED)
        closed.open_site()
        self.stdout.write(
            "The site is open. Backups begin again within the hour: check with sudo bunny status."
        )
