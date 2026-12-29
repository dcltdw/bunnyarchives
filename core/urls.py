from django.urls import path

from core.views.awaiting import awaiting_item, awaiting_list, settle_item

urlpatterns = [
    path("awaiting-merge/", awaiting_list, name="awaiting_list"),
    path("awaiting-merge/<uuid:item_id>/", awaiting_item, name="awaiting_item"),
    path("awaiting-merge/<uuid:item_id>/settle/", settle_item, name="settle_item"),
]
