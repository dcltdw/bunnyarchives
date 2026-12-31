"""Put the newest good backup where the database is. See operations.restore.

"sudo bunny restore" runs it, with the site stopped, and then migrate and repeat_removals. The
site is closed from the start, and stays closed until "sudo bunny open".
"""

import shutil
from pathlib import Path

from django.conf import settings
from django.core.management import BaseCommand, CommandError
from django.db import connection

from bunnyarchives.keys import BadKey, MissingKey
from operations import backup, closed, restore
from operations.copy import CopyFailed

UNCHANGED = "Nothing was replaced."
CONFIRM = "restore"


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
        if there and not replace and closed.restore_unfinished() is None:
            raise CommandError(
                f"There is a database here already, and {UNCHANGED.lower()} To replace it, run "
                "it again with --replace. It is moved aside, not deleted."
            )
        was_closed = closed.is_closed()
        closed.close()
        work = data / "restoring"
        try:
            self._restore(database, there, work, data / "before-restore")
        except (
            restore.NoBackup, restore.NeedsUpdate, backup.BackupFailed, CopyFailed,
            MissingKey, BadKey, OSError, ValueError,
        ) as failed:
            raise CommandError(f"{failed} {UNCHANGED}") from None
        finally:
            shutil.rmtree(work, ignore_errors=True)
            # Given up before anything was replaced, so the site is as it was.
            if not was_closed and closed.restore_unfinished() is None:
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
        found = restore.find_backup(work)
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

    def _confirm(self):
        try:
            typed = input(f'Type "{CONFIRM}" to restore that backup, or anything else to stop: ')
        except EOFError:
            typed = ""
        if typed.strip() != CONFIRM:
            raise CommandError(f"Stopped. {UNCHANGED}")
