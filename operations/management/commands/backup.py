"""Back the database up now, or say when the last good backup was. See operations.backup.

On the server, "sudo bunny backup" runs it, and so does the hourly timer. Only a person runs it
with --confirm, to back up to storage that holds backups this server neither made nor restored
from: it asks for typed words first.
"""

import fcntl
from datetime import UTC, datetime

from django.core.management import BaseCommand, CommandError
from django.db import DatabaseError

from bunnyarchives.keys import BadKey, MissingKey
from operations import backup
from operations.copy import CopyFailed

NOT_SET_UP = "Backups aren't set up here (BUNNY_BACKUPS isn't set)."
PRACTICE = "This is a practice server, so it makes no backups."
CONFIRM = "back up here"


def _last():
    when = backup.last_good()
    if when is None:
        return "Last good backup: none yet."
    made = f"Last good backup: {when:%Y-%m-%d %H:%M} UTC"
    if when > datetime.now(UTC):
        return f"{made}, which is in the future by this server's clock. Check the clock."
    return f"{made}, {backup.how_long_ago(when)}."


class Command(BaseCommand):
    help = "Back up the database, the settings and the Caddyfile now. The site may be running."
    # Django's checks open the database. "--last" must work when that one can't be opened.
    requires_system_checks = []

    def add_arguments(self, parser):
        only = parser.add_mutually_exclusive_group()
        only.add_argument(
            "--last", action="store_true", help="only say when the last good backup was"
        )
        only.add_argument(
            "--confirm",
            action="store_true",
            help="back up to storage that holds backups this server neither made nor restored from",
        )
        parser.add_argument(
            "--within", type=int, default=backup.TAKES_AT_MOST, metavar="SECONDS",
            help="give up after this long",
        )
        parser.add_argument(
            "--lock-fd", type=int, help="bunny's: a lock to let go of once the database is copied"
        )

    def handle(self, *args, last, confirm, within, lock_fd, **options):
        try:
            if backup.practice_server():
                self.stdout.write(PRACTICE)
            elif backup.destination() is None:
                self.stdout.write(NOT_SET_UP)
            elif last:
                self.stdout.write(_last())
            else:
                if confirm:
                    self._confirm()
                self._back_up(within, lock_fd)
        except (backup.NotSetUp, backup.Closed) as why:
            self.stdout.write(str(why))
        except backup.AlreadyRunning:
            self.stdout.write("A backup is already running, so this one was left to it.")
        except backup.NotOurs as why:
            raise CommandError(str(why)) from None
        except (
            backup.BackupFailed, CopyFailed, MissingKey, BadKey, DatabaseError, OSError,
        ) as failed:
            raise CommandError(str(failed)) from None

    def _confirm(self):
        newest = backup.others_backups()
        if newest is None:
            self.stdout.write("There is nothing to confirm.")
            return
        self.stdout.write(
            "The backups storage holds backups that this server neither made nor restored from: "
            f"the newest was made {backup.when_made(newest)}."
        )
        self.stdout.write(
            "If you confirm, what is on this server now is backed up there, at once and then "
            "every hour. The older backups stay until their 30 days are up, but a restore takes "
            "the newest backup, which will be this server's."
        )
        self.stdout.write(
            "Confirm only if this server's data is what should be kept. If the site should be "
            "as it was in those backups, stop, and read docs/running/restore.md. If another "
            "server still backs up there, stop it first."
        )
        try:
            typed = input(f'Type "{CONFIRM}" to confirm, or anything else to stop: ')
        except EOFError:
            typed = ""
        if typed.strip() != CONFIRM:
            raise CommandError("Nothing was confirmed, and nothing was written to the storage.")
        backup.claim()

    def _back_up(self, within, lock_fd):
        def let_go():
            if lock_fd is not None:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)

        backup.back_up(datetime.now(UTC), copied=let_go, within=within)
        self.stdout.write("Backed up.")
