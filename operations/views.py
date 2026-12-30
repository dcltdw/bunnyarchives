"""Whether the site is up."""

from django.db.migrations.recorder import MigrationRecorder
from django.http import HttpResponse
from django.views.decorators.cache import never_cache

from core.pages import public_page


@never_cache
@public_page("it only says whether the site is running", during_setup=True)
def up(request):
    """For whatever watches the site. It reads one row, so a database that can't be opened
    or read is an error here too. That row, of the list of database changes that have been
    made, is in every database that has been set up.
    """
    MigrationRecorder.Migration.objects.values_list("pk", flat=True).first()
    return HttpResponse("ok", content_type="text/plain; charset=utf-8")
