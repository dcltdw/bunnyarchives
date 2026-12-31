"""Clear away what is past its time. The server runs this daily: see core/tidy.py."""

import traceback

from django.core.management import BaseCommand, CommandError

from core import tidy


class Command(BaseCommand):
    help = "Clear old change log lines, run-out sign-ins and whatever else is past its time."
    # Django's own checks open the database, so a damaged one would stop this with a traceback
    # before tidy could say what it keeps, and who to tell. An update runs the checks itself.
    requires_system_checks = []

    def handle(self, *args, **options):
        stopped, kept = [], []
        try:
            done = tidy.run(say=self.stdout.write, stopped=stopped.append, kept=kept.append)
        except Exception as failed:
            if not stopped:
                self._say_each(kept)
                raise
            self._trace(failed)
            # Printed last, and with no traceback after it: whoever looks at the end of the
            # server's log must find it there.
            raise CommandError(stopped[0]) from failed
        # Counts only: what a command prints can end up in a log.
        for what, number in done:
            self.stdout.write(f"{what} cleared: {number}")
        # Last, so that it is what is seen at the end of the server's log.
        self._say_each(kept)

    def _say_each(self, messages):
        for message in messages:
            self.stdout.write(message)

    def _trace(self, failed):
        """A few lines on what went wrong, for whoever writes the program."""
        # What was said before goes first: in a log, it could otherwise come out after.
        self.stdout.flush()
        said = (str(failed).splitlines() or [""])[0][:200]
        self.stderr.write(f"The error was {type(failed).__name__}: {said}")
        for frame in traceback.extract_tb(failed.__traceback__)[-3:]:
            self.stderr.write(f"  in {frame.filename}, line {frame.lineno}, {frame.name}")
