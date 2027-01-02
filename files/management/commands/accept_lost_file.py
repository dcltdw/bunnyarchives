"""`manage.py accept_lost_file <id>`, run on a server by "sudo bunny manage".

One file that is damaged or missing keeps every backup from counting as good, and would hide
whatever went wrong after it. Someone at the server can give it up: see "A damaged or missing
file" in docs/running/server.md.
"""

import datetime
import uuid

from django.core.management import BaseCommand, CommandError

from files import store


class Command(BaseCommand):
    help = "Give up on one uploaded file that is damaged or missing. It can't be undone."

    def add_arguments(self, parser):
        parser.add_argument("file_id", help="its id, as the backup that found it says")

    def handle(self, *args, file_id, **options):
        try:
            file_id = uuid.UUID(file_id)
        except ValueError:
            raise CommandError(f"{file_id} is not the id of a file.") from None
        try:
            self.stdout.write(self._what_it_is(file_id))
        except store.NoDatabase:
            raise CommandError(
                "There is no database of uploaded files, so there is no one file to give up. "
                "Tell whoever writes the program: a restore puts it back (docs/running/restore.md)."
            ) from None
        self.stdout.write(
            "Accepting it as lost gives it up for good: what is left of it is deleted, and "
            "backups count as good again without it. If the file matters, stop: whoever writes "
            "the program may be able to get it from an older backup, restored somewhere else."
        )
        try:
            typed = input('Type "yes" to accept it as lost, or anything else to stop: ')
        except EOFError:
            typed = ""
        if typed.strip() != "yes":
            raise CommandError("Stopped. Nothing was changed.")
        store.give_up(file_id)
        self.stdout.write(f"The file {file_id} is accepted as lost.")

    def _what_it_is(self, file_id) -> str:
        """Which file it is and what is known of it. Raises CommandError if it isn't one to
        give up.
        """
        row = store.row_of(file_id)
        if row is None:
            used = store.in_use()
            if used is not None and file_id not in used:
                raise CommandError(
                    f"There is no file {file_id}, and nothing on the site uses one by that id. "
                    "Nothing was changed."
                )
            return f"The file {file_id} is not in the database of uploaded files."
        if row.lost_at:
            raise CommandError(
                f"The file {file_id} was accepted as lost already. Nothing was changed."
            )
        if store.is_sound(file_id):
            raise CommandError(
                f"The file {file_id} is sound: it is as it was kept. Nothing was changed."
            )
        kept = row.stored_at.astimezone(datetime.UTC)
        return (
            f"The file {file_id}, of {row.size} bytes, kept {kept:%Y-%m-%d %H:%M} UTC, is "
            "damaged or its contents are missing."
        )
