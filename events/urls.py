from django.urls import path

from events.views import (
    delete_event,
    edit_event,
    event_list,
    new_event,
    publish_event,
    show_event,
)

urlpatterns = [
    path("events/", event_list, name="event_list"),
    path("events/new/", new_event, name="new_event"),
    path("events/<uuid:event_id>/", show_event, name="show_event"),
    path("events/<uuid:event_id>/edit/", edit_event, name="edit_event"),
    path("events/<uuid:event_id>/publish/", publish_event, name="publish_event"),
    path("events/<uuid:event_id>/delete/", delete_event, name="delete_event"),
]
