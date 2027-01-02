"""Which address shows which page."""

from django.urls import include, path

from core.views.home import home

urlpatterns = [
    path("", home, name="home"),
    path("", include("core.urls")),
    path("", include("mail.urls")),
    path("", include("people.urls")),
    path("", include("events.urls")),
    path("", include("characters.urls")),
    path("", include("writing.urls")),
    path("", include("first_run.urls")),
    path("", include("operations.urls")),
]
