from django.apps import AppConfig


class PeopleConfig(AppConfig):
    """Accounts and signing in."""

    name = "people"

    def ready(self):
        # It holds the rule on who may change an authenticator app, which must stand however
        # the program was started, not only once a page has been asked for.
        from core import tidy
        from people import failures, second_step

        # core can't import this app, so what `manage.py tidy` clears of ours is told to it.
        tidy.add_job("Old wrong sign-in tries", failures.forget_old)
        tidy.add_job("Old used codes", second_step.forget_old_codes)
