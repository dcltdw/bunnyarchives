from django.apps import AppConfig


class OperationsConfig(AppConfig):
    """Running the site on a server. core imports nothing from here."""

    name = "operations"

    def ready(self):
        from core.save import on_saved
        from operations import removals

        on_saved(removals.note)
