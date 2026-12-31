"""Finish a restore: end every sign-in, and repeat what was removed since the backup.

"sudo bunny restore" runs it. With --skip, after a restore, one entry that can't be repeated is
set aside for good: "sudo bunny manage repeat_removals --skip <its id>".
"""

import uuid

from django.contrib.sessions.models import Session
from django.core.management import BaseCommand, CommandError

from operations import backup, closed, removals

# How "bunny restore" knows that the restore is done, and that something is left to see to.
SOME_REFUSED = 3


def report(command, found):
    """Say what repeating did, and what it couldn't do."""
    done = f"{found.done} removal{'' if found.done == 1 else 's'}"
    command.stdout.write(f"Repeated {done} made since the backup.")
    for line in found.repeated:
        command.stdout.write(f"  {line}")
    if found.repeated:
        command.stdout.write(
            "Among them may be things that had been put back after they were removed: look for "
            "those. To see who a person is, deleted or not: sudo bunny manage who_is <their id>"
        )
    if found.lost:
        those = "removal that this database says is on the list isn't"
        if found.lost > 1:
            those = "removals that this database says are on the list aren't"
        command.stdout.write(
            f"{found.lost} {those} there. That should never happen, and what is gone can't be "
            "repeated: tell whoever writes the program."
        )
    if found.absent:
        command.stdout.write(
            f"{found.absent} more removed something newer than the backup, which isn't in it."
        )
    if found.refused:
        command.stdout.write("These could not be repeated:")
        for line in found.refused:
            command.stdout.write(f"  {line}")
        command.stdout.write(
            "Put right what stops each one, or skip it: sudo bunny manage repeat_removals "
            "--skip <the id or name after 'entry'>. Then: sudo bunny open"
        )


class Command(BaseCommand):
    help = "End every sign-in and repeat the removals made since the database's backup."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument(
            "--skip", metavar="ID", help="never repeat this one entry, after a restore"
        )

    def handle(self, *args, skip, **options):
        if skip is not None:
            self._skip(skip)
            return
        Session.objects.all().delete()
        self.stdout.write("Everyone is signed out.")
        try:
            found = removals.repeat_missing()
        except removals.ListUnreadable as why:
            raise CommandError(
                "The removal list couldn't be read, so the restore isn't finished and the "
                f"site stays closed. {why}"
            ) from None
        report(self, found)
        if closed.restore_unfinished():
            made = closed.end_restore()
            when = "when that backup was made,"
            if made:
                when = f"{made:%Y-%m-%d %H:%M} UTC, {backup.how_long_ago(made)},"
            self.stdout.write(
                f"The database is as it was {when} apart from the removals. Anything else "
                "done since then has to be done again."
            )
        if found.refused:
            raise CommandError(
                "Some removals could not be repeated: see above. The site can't be opened "
                "until each is done or skipped.",
                returncode=SOME_REFUSED,
            )

    def _skip(self, given):
        if not closed.is_closed() or closed.restore_unfinished():
            raise CommandError(
                "An entry can only be skipped after a restore has finished, while the site is "
                "still closed."
            )
        handle = given.strip()
        try:
            handle = str(uuid.UUID(handle))
        except ValueError:
            pass  # the name of an entry that shares its id
        try:
            entry = removals.unrepeated(handle)
        except removals.ListUnreadable as why:
            raise CommandError(f"The removal list couldn't be read. {why}") from None
        if entry is None:
            raise CommandError(
                "No entry called that is on the list and still to be done. Give it as it was "
                "printed, after 'entry'."
            )
        self.stdout.write(entry.described())
        self.stdout.write(
            "If it is skipped it is never done, though it stays on the list. Whatever it "
            "removes stays on the site."
        )
        words = f"skip {str(entry.id)[:8]}"
        try:
            typed = input(f'Type "{words}" to skip it: ')
        except EOFError:
            typed = ""
        if typed.strip() != words:
            raise CommandError("Nothing was skipped.")
        removals.skip(entry)
        self.stdout.write(f"Skipped entry {entry.handle}.")
