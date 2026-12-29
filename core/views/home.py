"""The front page."""

from django.shortcuts import render

from core.pages import public_page


@public_page("it is the front page")
def home(request):
    return render(request, "home.html")
