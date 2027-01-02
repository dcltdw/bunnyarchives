"""Put the newest good backup where the databases are. See operations.restore.

"sudo bunny restore" runs it, with the site stopped, and then migrate and repeat_removals. The
site is closed from the start, and stays closed until "sudo bunny open".

With --from, the backup is taken from a copy of the backups as they were at a chosen time
(deploy/backups_as_of.py). Everything else is the same, and backups still go to the usual place.
"""

import shutil
import signal
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.core.management import BaseCommand, CommandError
from django.db import connection, connections

from bunnyarchives.keys import BadKey, MissingKey
from cipherdb.base import Database
from operations import backup, closed, removals, restore
from operations.copy import CopyFailed
from operations.management.commands.repeat_removals import (
    add_list_arguments,
    describe_waiting,
)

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
            help="replace the databases that are here, which are moved aside",
        )
        parser.add_argument(
            "--from",
            dest="copy",
            metavar="NAME",
            help="take the backup from this copy of the backups as they were at an earlier time",
        )
        add_list_arguments(parser)

    def handle(self, *args, replace, copy, list_fd, list_path, **options):
        self.list_to = {"list_fd": list_fd, "list_path": list_path}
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
        if copy is None:
            copy = self._copy_of_the_unfinished_restore()
        with _stopped_by_raising():
            was_closed = closed.is_closed()
            closed.close()
            work = data / restore.FETCHING
            try:
                with backup.reading_from(copy):
                    self._restore(database, there, work, data / restore.ASIDE, copy)
            except restore.PartDone as failed:
                raise CommandError(
                    f"The restore stopped part way: {failed}. What was here, if anything, is "
                    "kept in the folder before-restore. Put right what that says, then run sudo "
                    "bunny restore again to finish it."
                ) from None
            except restore.NeedsUpdate as newer:
                raise CommandError(f"{newer} {_update_first()} {UNCHANGED}") from None
            except (
                restore.NoBackup, restore.Unreadable, restore.NoRoom, backup.BackupFailed,
                CopyFailed, MissingKey, BadKey, Database.Error, OSError, ValueError,
            ) as failed:
                raise CommandError(f"{failed} {UNCHANGED}") from None
            finally:
                shutil.rmtree(work, ignore_errors=True)
                # Given up before anything was replaced, so the site is as it was.
                if not was_closed and not closed.restore_unfinished():
                    closed.open_site()

    def _copy_of_the_unfinished_restore(self):
        """A restore that was cut off is run again without --from, as every message says to. It
        is the same restore, so it takes the backup from the same place.
        """
        try:
            copy = closed.restore_copy()
        except closed.UnknownCopy as unknown:
            raise CommandError(f"{unknown} {UNCHANGED}") from None
        if copy:
            self.stdout.write(
                f"The restore that isn't finished was from the copy {copy}, so this one is too."
            )
        return copy

    def _restore(self, database, there, work, aside, copy):
        if backup.practice_server():
            self.stdout.write(
                "This is a practice server: it reads the real backups and removal list, and "
                "writes nothing to them."
            )
        current = self._current(database) if there else None
        for alias in backup.ALIASES.values():
            connections[alias].close()
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(mode=0o700)
        if copy:
            of = backup.copy_is_of(copy)  # no restore from one that stopped part way
            self.stdout.write(
                f"The backup is taken from the copy {copy}, of the backups as they were at "
                f"{of:%Y-%m-%d %H:%M} UTC."
            )
        self.stdout.write("Looking for the newest good backup. This can take a few minutes.")
        files = Path(connections[backup.ALIASES[backup.FILES]].settings_dict["NAME"])
        # Asked with the connections closed, which is how put_in_place will find them.
        aside_needs = restore.room_to_set_aside([database, files])
        found = restore.find_backup(work, self._go_older, aside_needs)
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
        # A backup from before there were files names none, so any here are only kept aside.
        restored = found.folder / backup.FILES if backup.FILES in found.names else None
        if files.exists():
            if restored is None:
                self.stdout.write(
                    "That backup is from before the site kept files, so the uploaded files here "
                    "are moved aside, not deleted, and none are put back."
                )
            else:
                self.stdout.write("The uploaded files here are moved aside too, not deleted.")
        entries = self._removals(found.folder / backup.MAIN)
        # Always asked, so that there is a moment to see which backup it is and stop.
        self._confirm(CONFIRM, "to restore that backup")
        if entries:
            total = sum(count for _, count in removals.summary(entries))
            those = "it" if total == 1 else "those"
            self._confirm(f"remove {total}", f"to go on, and have {those} carried out")
        # repeat_removals does nothing that isn't in this.
        closed.agree(entry.name for entry in entries if entry.doable)
        closed.begin_restore(made, copy)
        restore.put_in_place(
            found.folder / backup.MAIN, database, aside, also=[(restored, files)]
        )
        self.stdout.write("The backup is in place.")

    def _removals(self, database):
        """Say what on the removal list the backup at `database` hasn't got, which is what
        will be removed once it is in place. Returns the entries. Without the list there is
        no restore: it couldn't be finished, and the site would be left stopped.
        """
        try:
            entries, lost = removals.preview(database)
        except removals.ListUnreadable as why:
            raise CommandError(
                "The removal list can't be read just now, so what would be removed can't be "
                f"shown, and a restore couldn't be finished. {why} Try again when it can. "
                f"{UNCHANGED}"
            ) from None
        if not entries:
            self.stdout.write(
                "The backup lacks nothing that is on the removal list, so nothing will be removed."
            )
            return entries
        number = sum(count for _, count in removals.summary(entries))
        if number == 1:
            self.stdout.write(
                "1 removal on the list isn't in that backup. It is carried out once the backup "
                "is in place, unless it says not. It may be about something newer than the backup."
            )
        else:
            self.stdout.write(
                f"{number} removals on the list aren't in that backup. They are carried out once "
                "it is in place, except where it says not. Some may be about things newer than "
                "the backup."
            )
        describe_waiting(self, entries, lost, **self.list_to)
        return entries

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

    def _confirm(self, words, to):
        try:
            typed = input(f'Type "{words}" {to}, or anything else to stop: ')
        except EOFError:
            typed = ""
        if typed.strip() != words:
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
