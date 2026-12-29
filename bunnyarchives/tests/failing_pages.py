"""Pages that fail, for the logging tests. Only those tests use this as the URLconf."""

from django.db import connection
from django.urls import path

from bunnyarchives.urls import urlpatterns as the_site
from core.pages import public_page


@public_page("it is for the logging tests")
def database(request):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    raise RuntimeError("the page broke after reading the database")


# With the site's own, as the pages for what went wrong link to them.
urlpatterns = [path("database/", database), *the_site]
