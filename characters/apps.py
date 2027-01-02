from django.apps import AppConfig


class CharactersConfig(AppConfig):
    """Characters, and so far only the skills they pick from. It may import events and mail."""

    name = "characters"

    def ready(self):
        # Registers the after_save check of what a skill may be, however it is saved.
        from characters import rules  # noqa: F401
