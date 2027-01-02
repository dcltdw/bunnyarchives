from django.urls import path

from people.views.access import (
    access_list,
    give_access,
    person_access,
    remove_access,
    take_away_access,
)
from people.views.confirm import confirm_email
from people.views.password import change_password
from people.views.people import (
    add_account,
    correct_email_page,
    people_list,
    reset_sign_in_page,
    temporary_password,
)
from people.views.root_mode import enter as enter_root_mode
from people.views.root_mode import leave as leave_root_mode
from people.views.second_step import enter, set_up
from people.views.sign_in import sign_in, sign_out
from people.views.sign_up import sign_up, sign_up_link

urlpatterns = [
    path("access/", access_list, name="access_list"),
    path("access/<uuid:person_id>/", person_access, name="person_access"),
    path("access/<uuid:person_id>/give/", give_access, name="give_access"),
    path(
        "access/<uuid:person_id>/take-away/<uuid:grant_id>/",
        take_away_access,
        name="take_away_access",
    ),
    path("access/<uuid:person_id>/remove-all/", remove_access, name="remove_access"),
    path("people/", people_list, name="people_list"),
    path("people/new/", add_account, name="add_account"),
    path(
        "people/<uuid:person_id>/temporary-password/",
        temporary_password,
        name="temporary_password",
    ),
    path(
        "people/<uuid:person_id>/reset-sign-in/", reset_sign_in_page, name="reset_sign_in"
    ),
    path("people/<uuid:person_id>/email/", correct_email_page, name="correct_email"),
    path("sign-in/", sign_in, name="sign_in"),
    path("sign-out/", sign_out, name="sign_out"),
    path("sign-up/", sign_up, name="sign_up"),
    # A new page whose address holds a secret goes in people/private_paths.py too.
    path("sign-up/<str:secret>/", sign_up_link, name="sign_up_link"),
    path("confirm/<str:secret>/", confirm_email, name="confirm_email"),
    path("code/", enter, name="enter_code"),
    path("code/set-up/", set_up, name="set_up_code"),
    path("change-password/", change_password, name="change_password"),
    path("root-mode/", enter_root_mode, name="root_mode"),
    path("root-mode/leave/", leave_root_mode, name="leave_root_mode"),
]
