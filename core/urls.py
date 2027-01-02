from django.urls import path

from core.views.awaiting import awaiting_item, awaiting_list, settle_item
from core.views.ops import change_logo, server_settings
from core.views.policies import edit_policy, policy_list
from core.views.roles import delete_role, edit_role, new_role, put_back_role, role_list
from core.views.root_log import read_root_log

urlpatterns = [
    path("roles/", role_list, name="role_list"),
    path("roles/new/", new_role, name="new_role"),
    path("roles/<uuid:role_id>/", edit_role, name="edit_role"),
    path("roles/<uuid:role_id>/delete/", delete_role, name="delete_role"),
    path("roles/<uuid:role_id>/put-back/", put_back_role, name="put_back_role"),
    path("root-log/", read_root_log, name="root_log"),
    path("policies/", policy_list, name="policy_list"),
    path("policies/<slug:key>/", edit_policy, name="edit_policy"),
    path("server-settings/", server_settings, name="server_settings"),
    path("server-settings/logo/", change_logo, name="change_logo"),
    path("awaiting-merge/", awaiting_list, name="awaiting_list"),
    path("awaiting-merge/<uuid:item_id>/", awaiting_item, name="awaiting_item"),
    path("awaiting-merge/<uuid:item_id>/settle/", settle_item, name="settle_item"),
]
