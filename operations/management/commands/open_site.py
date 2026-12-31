"""Let everyone back in, once a restore has been checked: "sudo bunny open" runs it.

The removal list is read once more first, as more may be on it by now, and the site stays
closed while anything on it can't be done. Anything more to remove is asked about first, by a
run of its own with --ask, which "bunny open" shows on the screen: the other run's output goes
to a file, so it never asks.
"""

from django.core.management import BaseCommand, CommandError

from operations import closed, removals
from operations.management.commands.repeat_removals import (
    SOME_REFUSED,
    add_list_arguments,
    describe_waiting,
    report,
)

STAYS = "The site stays closed."


class Command(BaseCommand):
    help = "Open the site to everyone again after a restore."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument(
            "--ask", action="store_true", help="only ask about what there is still to remove"
        )
        add_list_arguments(parser)

    def handle(self, *args, ask, list_fd, list_path, **options):
        if not closed.is_closed():
            if not ask:
                self.stdout.write("The site is already open.")
            return
        if closed.restore_unfinished():
            raise CommandError("A restore isn't finished. Run: sudo bunny restore")
        try:
            if ask:
                self._ask(list_fd=list_fd, list_path=list_path)
                return
            found = removals.repeat_missing(agreed=closed.agreed())
        except removals.NotAgreed as why:
            raise CommandError(f"{why} {STAYS} Run: sudo bunny open") from None
        except removals.ListUnreadable as why:
            raise CommandError(
                f"The removal list couldn't be read, so the site stays closed. {why}"
            ) from None
        closed.forget_agreed()
        if found.done or found.refused or found.lost:
            report(self, found)
        if found.refused:
            raise CommandError("The site stays closed.", returncode=SOME_REFUSED)
        closed.open_site()
        self.stdout.write(
            "The site is open. Backups begin again within the hour: check with sudo bunny status."
        )

    def _ask(self, **list_to):
        entries = removals.waiting()
        if not any(entry.doable for entry in entries):  # nothing would be removed
            closed.forget_agreed()
            return
        self.stdout.write("There is more on the removal list, to be carried out before opening:")
        total = describe_waiting(self, entries, **list_to)
        self.stdout.write(
            "To leave one out, stop here and skip it: sudo bunny manage repeat_removals --skip "
            "<the id or name after 'entry'>. Then: sudo bunny open"
        )
        words = f"remove {total}"
        them = "it" if total == 1 else "them"
        try:
            typed = input(f'Type "{words}" to carry {them} out, or anything else to stop: ')
        except EOFError:
            typed = ""
        if typed.strip() != words:
            raise CommandError(f"Nothing was removed. {STAYS}")
        closed.agree(entry.name for entry in entries if entry.doable)
