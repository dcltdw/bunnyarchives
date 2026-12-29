"""For the tests of everything else, which are about a site that has been set up.

The test settings name `set_up_site` (TEST_SET_UP_SITE), and core.testing runs it before each
test, unless the test says it is about a new site.
"""

from django.utils import timezone

from core.records import writing
from first_run.models import SetupState


def set_up_site() -> None:
    """Write that setup is finished, and nothing else.

    It goes past save on purpose: the change log, the versions, the accounts and the settings
    are left as an empty database has them, so that each test still finds only what it did.
    """
    now = timezone.now()
    with writing():
        SetupState.all_objects.bulk_create([SetupState(created_at=now, finished_at=now)])
