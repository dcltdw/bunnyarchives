from django.urls import path

from people.views.password import change_password
from people.views.root_mode import enter as enter_root_mode
from people.views.root_mode import leave as leave_root_mode
from people.views.second_step import enter, set_up
from people.views.sign_in import sign_in, sign_out
from people.views.sign_up import sign_up

urlpatterns = [
    path("sign-in/", sign_in, name="sign_in"),
    path("sign-out/", sign_out, name="sign_out"),
    path("sign-up/", sign_up, name="sign_up"),
    path("code/", enter, name="enter_code"),
    path("code/set-up/", set_up, name="set_up_code"),
    path("change-password/", change_password, name="change_password"),
    path("root-mode/", enter_root_mode, name="root_mode"),
    path("root-mode/leave/", leave_root_mode, name="leave_root_mode"),
]
