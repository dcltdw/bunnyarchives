"""Pages that fail, for the logging tests. Only those tests use this as the URLconf."""

from django.db import connection
from django.urls import path

from bunnyarchives.urls import urlpatterns as the_site
from core.pages import public_page


# during_setup: these tests use a database with no tables, so it mustn't ask whether setup
# is finished before the page runs.
@public_page("it is for the logging tests", during_setup=True)
def database(request):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    raise RuntimeError("the page broke after reading the database")


# With the site's own, as the pages for what went wrong link to them.
urlpatterns = [path("database/", database), *the_site]
