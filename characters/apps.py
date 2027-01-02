from django.apps import AppConfig


class CharactersConfig(AppConfig):
    """Characters and the skills they pick from. It may import events and mail."""

    name = "characters"

    def ready(self):
        # Importing the rules registers the after_save checks of what a skill and a sheet
        # may be, however they are saved, and access declares who may what, which the checks
        # of a sheet ask where no page is ever loaded. Importing sheets and standing names the
        # kinds of their emails.
        from characters import access, policies, rules, sheet_rules, sheets, standing  # noqa: F401

        policies.add()
