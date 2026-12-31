"""Put the newest good backup where the database is. See operations.restore.

"sudo bunny restore" runs it, with the site stopped, and then migrate and repeat_removals. The
site is closed from the start, and stays closed until "sudo bunny open".
"""

import shutil
import signal
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.core.management import BaseCommand, CommandError
from django.db import connection

from bunnyarchives.keys import BadKey, MissingKey
from operations import backup, closed, restore
from operations.copy import CopyFailed

UNCHANGED = "Nothing was replaced."
CONFIRM = "restore"
OLDER = "older"
# A dropped connection, and being told to stop.
STOPPING = (signal.SIGHUP, signal.SIGTERM)


class Command(BaseCommand):
    help = "Restore the newest good backup. The site must be stopped."
    # Django's checks open the database, which may be why it is being restored.
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument(
            "--replace",
            action="store_true",
            help="replace the database that is here, which is moved aside",
        )

    def handle(self, *args, replace, **options):
        database = Path(connection.settings_dict["NAME"])
        data = Path(settings.DATA_DIR)
        try:
            there = database.stat().st_size > 0
        except FileNotFoundError:
            there = False
        if there and not replace and not closed.restore_unfinished():
            raise CommandError(
                f"There is a database here already, and {UNCHANGED.lower()} To replace it, run "
                "it again with --replace. It is moved aside, not deleted."
            )
        with _stopped_by_raising():
            was_closed = closed.is_closed()
            closed.close()
            work = data / restore.FETCHING
            try:
                self._restore(database, there, work, data / restore.ASIDE)
            except restore.NeedsUpdate as newer:
                raise CommandError(f"{newer} {_update_first()} {UNCHANGED}") from None
            except (
                restore.NoBackup, restore.Unreadable, restore.NoRoom, backup.BackupFailed,
                CopyFailed, MissingKey, BadKey, OSError, ValueError,
            ) as failed:
                raise CommandError(f"{failed} {UNCHANGED}") from None
            finally:
                shutil.rmtree(work, ignore_errors=True)
                # Given up before anything was replaced, so the site is as it was.
                if not was_closed and not closed.restore_unfinished():
                    closed.open_site()

    def _restore(self, database, there, work, aside):
        if backup.practice_server():
            self.stdout.write(
                "This is a practice server: it reads the real backups and removal list, and "
                "writes nothing to them."
            )
        current = self._current(database) if there else None
        connection.close()
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(mode=0o700)
        self.stdout.write("Looking for the newest good backup. This can take a few minutes.")
        found = restore.find_backup(work, self._go_older)
        for why in found.skipped:
            self.stdout.write(f"Passed over: {why}")
        made = found.snapshot.made_at
        self.stdout.write(
            f"The backup to be restored was made {made:%Y-%m-%d %H:%M} UTC, "
            f"{backup.how_long_ago(made)}. It holds {found.contents.text}."
        )
        if current:
            self.stdout.write(
                f"The database here now holds {current.text}. It is moved aside, not deleted."
            )
        # Always asked, so that there is a moment to see which backup it is and stop.
        self._confirm()
        (name,) = backup.BACKED_UP
        closed.begin_restore(made)
        restore.put_in_place(found.folder / name, database, aside)
        self.stdout.write("The backup is in place.")

    def _current(self, database):
        waiting = restore.still_to_send()
        if waiting:
            raise CommandError(
                f"{waiting} removals made on this server haven't reached the removal list yet, "
                "so restoring now would bring back what they removed. The list can't be "
                f"reached or written just now. Try again when it can. {UNCHANGED}"
            )
        if waiting is None:
            self.stdout.write(
                "The database here can't be read, so a removal that had not yet reached the "
                "removal list isn't known of."
            )
        return restore.describe(database)

    def _go_older(self, question) -> bool:
        self.stdout.write(question)
        self.stdout.write("It may well be had later: the safe choice is to stop and try again.")
        try:
            typed = input(f'Type "{OLDER}" to go on to an older backup, or anything else to stop: ')
        except EOFError:
            typed = ""
        return typed.strip() == OLDER

    def _confirm(self):
        try:
            typed = input(f'Type "{CONFIRM}" to restore that backup, or anything else to stop: ')
        except EOFError:
            typed = ""
        if typed.strip() != CONFIRM:
            raise CommandError(f"Stopped. {UNCHANGED}")


def _update_first() -> str:
    """What to do about a backup from a newer version. bunny updates no server on which a
    restore is unfinished.
    """
    if closed.restore_unfinished():
        return (
            "A restore on this server isn't finished, so it can't be updated: build a new "
            'server with that version, as "If it stops part way" in docs/running/restore.md '
            "says."
        )
    return "Install that one first: sudo bunny update <its commit id>."


@contextmanager
def _stopped_by_raising():
    """A dropped connection ends the program where it stands, unless it is made to raise: what
    this run set, closing the site, is then undone on the way out.
    """

    def stop(signum, frame):
        for each in STOPPING:
            signal.signal(each, signal.SIG_IGN)  # nothing more gets in the way of tidying
        raise SystemExit(128 + signum)

    before = [(each, signal.signal(each, stop)) for each in STOPPING]
    try:
        yield
    finally:
        for each, handler in before:
            signal.signal(each, handler)
