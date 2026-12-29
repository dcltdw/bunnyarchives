from django.apps import AppConfig


class FirstRunConfig(AppConfig):
    """Setting a new site up: the wizard and the Bootstrap Lock."""

    name = "first_run"

    def ready(self):
        # Importing setup also registers its after_save checks, so they hold however the
        # program was started. core can't import this app, so it is told how to ask.
        from core import policies
        from first_run.setup import is_locked

        policies.set_setup_check(lambda: not is_locked())
