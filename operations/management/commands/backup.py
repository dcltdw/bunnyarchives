"""Back the database up now, or say when the last good backup was. See operations.backup.

On the server, "sudo bunny backup" runs it, and so does the hourly timer.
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


def _how_long_ago(when):
    minutes = int((datetime.now(UTC) - when).total_seconds() // 60)
    if minutes < 120:
        return f"{minutes} minute{'' if minutes == 1 else 's'} ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} hours ago"
    return f"{minutes // (24 * 60)} days ago"


def _last():
    when = backup.last_good()
    if when is None:
        return "Last good backup: none yet."
    made = f"Last good backup: {when:%Y-%m-%d %H:%M} UTC"
    if when > datetime.now(UTC):
        return f"{made}, which is in the future by this server's clock. Check the clock."
    return f"{made}, {_how_long_ago(when)}."


class Command(BaseCommand):
    help = "Back up the database, the settings and the Caddyfile now. The site may be running."
    # Django's checks open the database. "--last" must work when that one can't be opened.
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument(
            "--last", action="store_true", help="only say when the last good backup was"
        )
        parser.add_argument(
            "--within", type=int, default=backup.TAKES_AT_MOST, metavar="SECONDS",
            help="give up after this long",
        )
        parser.add_argument(
            "--lock-fd", type=int, help="bunny's: a lock to let go of once the database is copied"
        )

    def handle(self, *args, last, within, lock_fd, **options):
        try:
            if backup.practice_server():
                self.stdout.write(PRACTICE)
            elif backup.destination() is None:
                self.stdout.write(NOT_SET_UP)
            elif last:
                self.stdout.write(_last())
            else:
                self._back_up(within, lock_fd)
        except backup.NotSetUp as why:
            self.stdout.write(str(why))
        except backup.AlreadyRunning:
            self.stdout.write("A backup is already running, so this one was left to it.")
        except (
            backup.BackupFailed, CopyFailed, MissingKey, BadKey, DatabaseError, OSError,
        ) as failed:
            raise CommandError(str(failed)) from None

    def _back_up(self, within, lock_fd):
        def let_go():
            if lock_fd is not None:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)

        backup.back_up(datetime.now(UTC), copied=let_go, within=within)
        self.stdout.write("Backed up.")
