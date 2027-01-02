"""Finish a restore: end every sign-in and every link sent by email, hold back the email that
was waiting, and repeat what was removed since the backup.

"sudo bunny restore" runs it. With --skip, after a restore, one entry that can't be repeated is
set aside for good: "sudo bunny manage repeat_removals --skip <its id>".
"""

import os
import uuid
from datetime import UTC, datetime

from django.contrib.sessions.models import Session
from django.core.management import BaseCommand, CommandError

from mail import queue
from operations import backup, closed, removals
from people import links

# What staff are shown of an email that a restore held back.
NOT_SENT = (
    "The site was restored from a backup, so this was not sent. It may have been sent before."
)
# How "bunny restore" knows that the restore is done, and that something is left to see to.
SOME_REFUSED = 3
# How many of the waiting entries go on the screen, when all of them also go into a file.
SHOWN = 20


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


def add_list_arguments(parser):
    """For "bunny", which opens a file that only root can read and hands it on, so that what
    is waiting to be removed can be read later, however long it is.
    """
    parser.add_argument("--list-fd", type=int, help="write every waiting entry to this too")
    parser.add_argument("--list-path", help="the file that --list-fd is open on")


def describe_waiting(command, entries, lost=0, list_fd=None, list_path=None) -> int:
    """Say what is waiting to be removed: how many of each kind, and each entry. Returns the
    number to type.
    """
    counts = removals.summary(entries)
    total = sum(count for _, count in counts)
    for label, count in counts:
        command.stdout.write(f"  {label}: {count}")
    lines = [entry.described() for entry in entries]
    written = list_fd is not None and _write_list(list_fd, lines)
    shown = lines[:SHOWN] if written else lines
    for line in shown:
        command.stdout.write(f"  {line}")
    if len(lines) > len(shown):
        command.stdout.write(f"  ... and {len(lines) - len(shown)} more.")
    if written:
        command.stdout.write(f"All of these are also in a file: sudo cat {list_path}")
    elif list_fd is not None:
        command.stdout.write("They couldn't be written to a file, so they are all above.")
    if lost:
        command.stdout.write(
            f"Also, the list lacks {lost} that should be on it: tell whoever writes the program."
        )
    command.stdout.write(
        "If that is far more than you expect, stop, and ask the other volunteer and whoever "
        "wrote the program."
    )
    return total


def _write_list(list_fd, lines) -> bool:
    """Add the lines, under the time, to the file open as `list_fd`. False if that fails."""
    head = f"== {datetime.now(UTC):%Y-%m-%d %H:%M} UTC, waiting to be removed"
    data = "".join(f"{line}\n" for line in (head, *lines)).encode(errors="backslashreplace")
    try:
        while data:
            data = data[os.write(list_fd, data) :]
    except OSError:
        return False
    return True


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
        # Here, not as the backup is put in place: only now are the database's tables up to
        # date. What waited when the backup was made may have been sent since.
        # So too the links sent by email: one used since the backup would work again.
        if closed.restore_unfinished():
            if links.end_all():
                self.stdout.write(
                    "Links sent by email before now no longer work: people can ask for new ones."
                )
            if held := queue.hold_all(NOT_SENT):
                them = "email that was" if held == 1 else "emails that were"
                self.stdout.write(f"{held} {them} waiting won't be sent, as they may have been.")
        # Never asked here: what this prints goes to a file. restore_backup has asked.
        try:
            found = removals.repeat_missing(agreed=closed.agreed())
        except removals.NotAgreed as why:
            again = "restore" if closed.restore_unfinished() else "open"
            raise CommandError(f"{why} Run: sudo bunny {again}") from None
        except removals.ListUnreadable as why:
            raise CommandError(
                "The removal list couldn't be read, so the restore isn't finished and the "
                f"site stays closed. {why}"
            ) from None
        report(self, found)
        if closed.restore_unfinished():
            # This server has restored from the backups, so it backs up there once opened.
            # Before the restore's note goes: cut off here, the restore is run again.
            try:
                backup.claim()
            except (backup.BackupFailed, OSError) as failed:
                why = getattr(failed, "strerror", None) or failed
                raise CommandError(
                    "The restore isn't finished, and the site stays closed: it couldn't be "
                    f"noted that this server may back up from now on ({why}). Put that right, "
                    'such as a full disk ("If the disk is full" in docs/running/server.md), '
                    "then run: sudo bunny restore"
                ) from None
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
