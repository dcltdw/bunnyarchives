"""Two addresses for the tests of uploads: Task 10's upload, and one that takes 2 MB.

Each says what it was given. Only files.tests.test_uploads uses this as the URLconf.
"""

import hashlib

from django.http import JsonResponse
from django.urls import path
from django.views.decorators.csrf import csrf_exempt

from bunnyarchives.urls import urlpatterns as ours
from core.pages import public_page
from files.uploads import dropped


@csrf_exempt
@public_page("A test's own address, open so that the test need not sign in.", during_setup=True)
def given(request, **kwargs):
    files = {
        name: [each.size, hashlib.sha256(each.read()).hexdigest()]
        for name, each in request.FILES.items()
    }
    return JsonResponse({"files": files, "dropped": dropped(request)})


urlpatterns = [
    path("documents/<uuid:document>/file/", given),
    path("documents/other/", given),
    *ours,
]
