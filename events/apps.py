from django.apps import AppConfig


class EventsConfig(AppConfig):
    """The campaign's events. It imports core only."""

    name = "events"

    def ready(self):
        # Registers the after_save check of what an event may be, however it is saved.
        from events import rules  # noqa: F401
