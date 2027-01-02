"""The program as uvicorn runs it:

python -m uvicorn --no-proxy-headers bunnyarchives.asgi:application

A request is only ever held in memory. Django writes one over FILE_UPLOAD_MAX_MEMORY_SIZE to
a temporary file, unencrypted, so one over the limit is turned away before Django has that
much of it. Caddy turns it away too, but the program can run without Caddy.
"""

import os

from django.conf import settings
from django.core.asgi import get_asgi_application
from django.urls import get_resolver

from bunnyarchives import limits


class LimitedRequests:
    """Refuses a request that is too big, without collecting all of it first."""

    def __init__(self, application):
        self.application = application

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.application(scope, receive, send)
        # Never more than Django holds in memory, whatever an address is said to take.
        most = min(limits.most_bytes(scope["path"]), settings.FILE_UPLOAD_MAX_MEMORY_SIZE)
        announced = dict(scope["headers"]).get(b"content-length", b"")
        if announced.isdigit() and int(announced) > most:
            return await _refuse(send, most)
        taken = 0

        async def counted():
            nonlocal taken
            message = await receive()
            taken += len(message.get("body", b""))
            if taken > most:  # Django then gives the request up, and answers nothing
                return {"type": "http.disconnect"}
            return message

        await self.application(scope, counted, send)
        if taken > most:
            await _refuse(send, most)


async def _refuse(send, most):
    body = limits.too_big(most).encode()
    # No "Connection: close": uvicorn reads what is still being sent and drops it, so that
    # the browser gets as far as reading this.
    headers = [
        (b"content-type", b"text/plain; charset=utf-8"),
        (b"content-length", str(len(body)).encode()),
        (b"x-content-type-options", b"nosniff"),
    ]
    await send({"type": "http.response.start", "status": 413, "headers": headers})
    await send({"type": "http.response.body", "body": body})


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "bunnyarchives.settings")

application = LimitedRequests(get_asgi_application())

from core.access import check_declared  # noqa: E402  (only once Django is set up)

# Django would load the pages at the first request. Loaded now, a mistake in who may see one
# (see core.access.declare and core.pages) stops the site from starting.
get_resolver().url_patterns
check_declared()  # a rule for a part there isn't would be passed over
