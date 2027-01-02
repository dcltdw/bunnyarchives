from django.apps import AppConfig


class MailConfig(AppConfig):
    """The email queue, and sending what waits in it. It imports core only."""

    name = "mail"

    def ready(self):
        # Importing these registers what must hold however the program was started: what the
        # queue holds about someone goes with them, and a refused edit is emailed about.
        from core import tidy
        from core.save import on_saved
        from mail import queue, refused

        on_saved(refused.email_owners)
        tidy.add_job("Emails past their use", queue.give_up_useless)
        tidy.add_job("Old emails", queue.forget_old)
