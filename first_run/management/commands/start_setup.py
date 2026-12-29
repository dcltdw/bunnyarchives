"""Print the one-time code that opens the setup wizard. See first_run.setup."""

from django.conf import settings
from django.core.management import BaseCommand, CommandError
from django.urls import reverse
from django.views.decorators.debug import sensitive_variables

from first_run.setup import Finished, end_code, finish_if_ready, new_code
from first_run.setup_file import BadSetupFile, load_setup_file

_DONE = "This site has already been set up, so there is no wizard and no code."


class Command(BaseCommand):
    help = "Print a one-time code for the setup wizard. It lasts 24 hours."

    @sensitive_variables("code")
    def handle(self, *args, **options):
        # Said before anything else, as a wrong BUNNY_DATA_DIR would quietly be another, empty
        # site, or a folder with no tables in it.
        self.stdout.write(f"Database folder: {settings.DATA_DIR}")
        # Before the file: on a site that is set up, the file is not read at all.
        if finish_if_ready():
            raise CommandError(_DONE)
        # Before the file again, so that running this shuts out whoever was let in earlier
        # even if no new code can be made.
        end_code()
        try:
            load_setup_file()  # so that a mistake in it is found now, not part way through
            code, expires = new_code()
        except BadSetupFile as problem:
            raise CommandError(
                f"{problem} No new code was made, and any earlier one has stopped working."
            ) from None
        except Finished:
            raise CommandError(_DONE) from None
        self.stdout.write(f"Setup code (shown only now): {code}")
        self.stdout.write(
            f"It works once, for 24 hours (until {expires:%Y-%m-%d %H:%M} UTC). Start the "
            f"site, open {reverse('setup')} on it, and type the code there."
        )
