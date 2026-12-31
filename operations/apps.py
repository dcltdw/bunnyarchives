from django.apps import AppConfig


class OperationsConfig(AppConfig):
    """Running the site on a server. core imports nothing from here."""

    name = "operations"

    def ready(self):
        from core import tidy
        from core.save import on_saved
        from operations import removals, restore

        on_saved(removals.note)
        tidy.add_job("Old databases that restores set aside", restore.clear_aside)
