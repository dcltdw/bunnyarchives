"""The program as uvicorn runs it:

python -m uvicorn --no-proxy-headers bunnyarchives.asgi:application

A request is only ever held in memory. Django writes one over FILE_UPLOAD_MAX_MEMORY_SIZE to
a temporary file, unencrypted, so one over the limit is turned away before Django has that
much of it. Caddy turns it away too, but the program can run without Caddy. The server has
little memory, so only limits.LARGE_AT_ONCE large ones are dealt with at a time.

Caddy collects a form before it tells the program of it, but where a file is sent it collects
only the start (limits.COLLECTED). The rest of that is only read from someone who is signed in
and may send one: anyone else is answered at once.
"""

import os

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.asgi import get_asgi_application
from django.urls import get_resolver

from bunnyarchives import limits


class LimitedRequests:
    """Refuses a request that is too big, without collecting all of it first, and holds the
    large ones to a few at a time.
    """

    def __init__(self, application, may_send_large=None):
        """`may_send_large(headers)`, if given, is asked before a file is read of which Caddy
        has not collected all.
        """
        self.application = application
        self.may_send_large = may_send_large
        self.large = 0  # requests over the usual size that are being dealt with now

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.application(scope, receive, send)
        path = scope["path"]
        said = limits.too_big(limits.most_file_bytes(path))
        # Never more than Django holds in memory, whatever an address is said to take.
        most = min(limits.most_bytes(path), settings.FILE_UPLOAD_MAX_MEMORY_SIZE)
        announced = dict(scope["headers"]).get(b"content-length", b"")
        size = int(announced) if announced.isdigit() else None
        if size is not None and size > most:
            return await _refuse(send, 413, said)
        # Nobody else's file is waited for, where one is taken: Caddy hands it on as it comes,
        # and gives up that connection once it is answered, so it is no longer one of those
        # uvicorn takes at once (serve.sh).
        takes_files = limits.most_file_bytes(path) != limits.USUAL
        if self.may_send_large and takes_files and scope["method"] not in ("GET", "HEAD"):
            if size is None or size > limits.COLLECTED:
                if not await self.may_send_large(scope["headers"]):
                    return await _refuse(send, 403, limits.NOT_A_SENDER)
        taken, placed, no_place = 0, False, False

        def take_a_place():
            nonlocal placed, no_place
            if self.large < limits.LARGE_AT_ONCE:
                self.large += 1
                placed = True
            else:
                no_place = True

        # One that says it is large takes its place before any of it is read.
        if size is not None and size > limits.USUAL:
            take_a_place()
            if no_place:
                return await _refuse_for_now(send)

        async def counted():
            nonlocal taken
            message = await receive()
            taken += len(message.get("body", b""))
            if taken > most:  # Django then gives the request up, and answers nothing
                return {"type": "http.disconnect"}
            # One that didn't say, once it turns out large. Most of those have no body at all.
            if taken > limits.USUAL and not placed:
                take_a_place()
                if no_place:
                    return {"type": "http.disconnect"}  # given up in the same way
            return message

        try:
            await self.application(scope, counted, send)
        finally:
            if placed:
                self.large -= 1
        if taken > most:
            await _refuse(send, 413, said)
        elif no_place:
            await _refuse_for_now(send)


async def _refuse_for_now(send):
    """Every place for a large request is taken."""
    await _refuse(send, 503, limits.BUSY, [(b"retry-after", b"60")])


async def _refuse(send, status, words, more=()):
    body = words.encode()
    # No "Connection: close": uvicorn reads what is still being sent and drops it, so that
    # the browser gets as far as reading this.
    headers = [
        (b"content-type", b"text/plain; charset=utf-8"),
        (b"content-length", str(len(body)).encode()),
        (b"x-content-type-options", b"nosniff"),
        *more,
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "bunnyarchives.settings")

application = LimitedRequests(get_asgi_application())

# Only once Django is set up.
from core.access import check_declared  # noqa: E402
from writing.uploading import may_send  # noqa: E402

application.may_send_large = sync_to_async(may_send)

# Django would load the pages at the first request. Loaded now, a mistake in who may see one
# (see core.access.declare and core.pages) stops the site from starting.
get_resolver().url_patterns
check_declared()  # a rule for a part there isn't would be passed over
