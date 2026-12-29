from django.urls import path

from first_run import views

urlpatterns = [
    path("setup/", views.code, name="setup"),
    path("setup/site/", views.site, name="setup_site"),
    path("setup/root-limits/", views.limits, name="setup_limits"),
    path("setup/rulebook/", views.edition, name="setup_edition"),
    path("setup/waivers/", views.waivers, name="setup_waivers"),
    path("setup/root-holders/", views.root_holders, name="setup_root_holders"),
    path(
        "setup/root-holders/<uuid:person_id>/password/",
        views.temporary_password,
        name="setup_temporary_password",
    ),
    path("setup/done/", views.done, name="setup_done"),
    path("setup/close/", views.close, name="setup_close"),
]
