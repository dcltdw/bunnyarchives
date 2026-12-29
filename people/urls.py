from django.urls import path

from people.views.password import change_password
from people.views.sign_in import sign_in, sign_out
from people.views.sign_up import sign_up

urlpatterns = [
    path("sign-in/", sign_in, name="sign_in"),
    path("sign-out/", sign_out, name="sign_out"),
    path("sign-up/", sign_up, name="sign_up"),
    path("change-password/", change_password, name="change_password"),
]
