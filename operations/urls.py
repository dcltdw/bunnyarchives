from django.urls import path

from operations.views import up

urlpatterns = [path("up/", up, name="up")]
