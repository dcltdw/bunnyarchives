from django.apps import AppConfig


class CharactersConfig(AppConfig):
    """Characters and the skills they pick from. It may import events and mail."""

    name = "characters"

    def ready(self):
        # Importing the rules registers the after_save checks of what a skill and a sheet
        # may be, however they are saved. Importing sheets names the kinds of its emails.
        from characters import policies, rules, sheet_rules, sheets  # noqa: F401

        policies.add()
