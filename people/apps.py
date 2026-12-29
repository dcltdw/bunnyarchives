from django.apps import AppConfig


class PeopleConfig(AppConfig):
    """Accounts and signing in."""

    name = "people"

    def ready(self):
        # It holds the rule on who may change an authenticator app, which must stand however
        # the program was started, not only once a page has been asked for.
        from people import second_step  # noqa: F401
