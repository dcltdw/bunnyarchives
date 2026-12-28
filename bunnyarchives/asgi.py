"""The program as uvicorn runs it: uvicorn bunnyarchives.asgi:application"""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "bunnyarchives.settings")

application = get_asgi_application()
