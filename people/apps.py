from django.apps import AppConfig


class PeopleConfig(AppConfig):
    """Accounts and signing in."""

    name = "people"

    def ready(self):
        # It holds the rule on who may change an authenticator app, which must stand however
        # the program was started, not only once a page has been asked for.
        from core import access_change, tidy
        from people import asking, failures, links, private_paths, second_step

        # links holds the rule on what ends a link sent by email, which must stand likewise.
        private_paths.keep_out_of_logs()

        # core can't import this app, so it is told how to ask who has an authenticator app.
        access_change.set_app_check(second_step.has_authenticator)

        # So too what `manage.py tidy` clears of ours.
        tidy.add_job("Old wrong sign-in tries", failures.forget_old)
        tidy.add_job("Old used codes", second_step.forget_old_codes)
        tidy.add_job("Old links sent by email", links.forget_old)
        tidy.add_job("Old counts of requests for email", asking.forget_old)
