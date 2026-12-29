from django.urls import path

from core.views.awaiting import awaiting_item, awaiting_list, settle_item
from core.views.root_log import read_root_log

urlpatterns = [
    path("root-log/", read_root_log, name="root_log"),
    path("awaiting-merge/", awaiting_list, name="awaiting_list"),
    path("awaiting-merge/<uuid:item_id>/", awaiting_item, name="awaiting_item"),
    path("awaiting-merge/<uuid:item_id>/settle/", settle_item, name="settle_item"),
]
