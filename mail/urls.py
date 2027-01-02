from django.urls import path

from mail.views import email_list, read_email

urlpatterns = [
    path("email/", email_list, name="email_list"),
    path("email/<uuid:email_id>/", read_email, name="read_email"),
]
