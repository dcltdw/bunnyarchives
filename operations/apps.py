from django.apps import AppConfig


class OperationsConfig(AppConfig):
    """Running the site on a server. core imports nothing from here."""

    name = "operations"

    def ready(self):
        from core import tidy
        from core.save import on_saved
        from mail import sending
        from operations import backup, closed, removals, restore

        on_saved(removals.note)
        # A restored site isn't checked yet, and a practice server holds real people.
        sending.set_send_check(lambda: not closed.is_closed() and not backup.practice_server())
        tidy.add_job(
            "Old databases that restores set aside", restore.clear_aside, files_only=True
        )
        tidy.add_job(
            "Old copies of the database from before updates",
            restore.clear_update_copies,
            files_only=True,
        )
