"""The program as uvicorn runs it:

python -m uvicorn --no-proxy-headers bunnyarchives.asgi:application
"""

import os

from django.core.asgi import get_asgi_application
from django.urls import get_resolver

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "bunnyarchives.settings")

application = get_asgi_application()

# Django would load the pages at the first request. Loaded now, a mistake in who may see one
# (see core.access.declare and core.pages) stops the site from starting.
get_resolver().url_patterns
