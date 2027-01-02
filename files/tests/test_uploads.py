"""What is taken of a file sent to the site, and how much of it at a time (files.uploads)."""

import asyncio
import hashlib
import json
from unittest import mock

from asgiref.sync import async_to_sync
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart

from bunnyarchives import limits
from bunnyarchives.asgi import LimitedRequests, application
from bunnyarchives.tests.test_bodies import in_pieces, watching
from core.testing import BunnyTransactionTestCase
from files import uploads

UPLOAD = "/documents/01234567-89ab-cdef-0123-456789abcdef/file/"
OTHER = "/documents/other/"
BIG = 20_000_000
SMALL = 2_000_000


def form(size: int) -> bytes:
    """A form's body holding one file of `size` bytes."""
    return encode_multipart(BOUNDARY, {"file": SimpleUploadedFile("made-up.pdf", b"x" * size)})


async def _ask(app, path, body, announced=True, method="POST", cookie=""):
    waiting, sent = in_pieces(body) or [b""], []
    answered = asyncio.Event()

    async def receive():
        if waiting:
            piece = waiting.pop(0)
            return {"type": "http.request", "body": piece, "more_body": bool(waiting)}
        await answered.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)
        if message["type"] == "http.response.body" and not message.get("more_body"):
            answered.set()

    headers = [(b"host", b"localhost"), (b"content-type", MULTIPART_CONTENT.encode())]
    if announced:
        headers.append((b"content-length", str(len(body)).encode()))
    if cookie:
        headers.append((b"cookie", cookie.encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "query_string": b"",
        "headers": headers,
    }
    await asyncio.wait_for(app(scope, receive, send), 30)
    start, *rest = sent
    return start["status"], b"".join(message.get("body", b"") for message in rest)


def ask(path, body, **how):
    return async_to_sync(_ask)(application, path, body, **how)


class LimitTests(SimpleTestCase):
    def test_only_the_upload_address_takes_more(self):
        self.assertEqual(limits.most_file_bytes(UPLOAD), BIG)
        self.assertEqual(limits.most_bytes(UPLOAD), 21_000_000)
        self.assertEqual(limits.LARGEST, 21_000_000)
        self.assertEqual(settings.FILE_UPLOAD_MAX_MEMORY_SIZE, limits.LARGEST)
        self.assertEqual(uploads.LIMITS, limits.LIMITS)
        for path in (
            OTHER,
            "/server-settings/logo/",
            "/",
            "/documents/01234567-89ab-cdef-0123-456789abcdef/",
            f"{UPLOAD}more/",
            f"/elsewhere{UPLOAD}",
            "/documents/not-a-document/file/",
            # Caddy tidies this one into the upload address (deploy/Caddyfile); the program
            # doesn't, and no page is there.
            UPLOAD.replace("/documents/", "/documents//"),
        ):
            with self.subTest(path):
                self.assertEqual(limits.most_file_bytes(path), SMALL)
                self.assertEqual(limits.most_bytes(path), SMALL)

    def test_the_words_are_right_for_both(self):
        for path, said in ((OTHER, "2 MB"), (UPLOAD, "20 MB")):
            with self.subTest(path):
                status, body = ask(path, b"a" * (limits.most_bytes(path) + 1))
                self.assertEqual(status, 413)
                self.assertEqual(
                    body.decode(),
                    f"That was too big to send. The most is {said}. "
                    "Go back and choose a smaller file.",
                )

    def test_the_only_upload_handler_is_ours(self):
        self.assertEqual(settings.FILE_UPLOAD_HANDLERS, ["files.uploads.InMemory"])


def anyone_may_send():
    """The program as it is, but without asking who is sending: that is for
    writing/tests/test_pdf.py.
    """
    return mock.patch.object(application, "may_send_large", None)


@override_settings(ROOT_URLCONF="files.tests.pages")
class UploadTests(BunnyTransactionTestCase):
    def setUp(self):
        self.enterContext(anyone_may_send())

    def sent(self, path, size, **how):
        with watching() as written:
            status, body = ask(path, form(size), **how)
        self.assertEqual(written, [])
        self.assertEqual(status, 200, body[:200])
        return json.loads(body)

    def test_a_file_of_just_the_most_is_taken_whole_and_kept_in_memory(self):
        answer = self.sent(UPLOAD, BIG)
        digest = hashlib.sha256(b"x" * BIG).hexdigest()
        self.assertEqual(answer, {"files": {"file": [BIG, digest]}, "dropped": []})

    def test_a_file_over_the_limit_is_dropped_and_nothing_touches_the_disk(self):
        self.assertEqual(self.sent(UPLOAD, BIG + 1), {"files": {}, "dropped": ["file"]})

    def test_elsewhere_a_file_over_2_mb_is_dropped_however_the_request_got_in(self):
        # Through Django's test client, which asgi.py's limit on the whole request is not in.
        for size, answer in (
            (SMALL, {"files": ["file"], "dropped": []}),
            (SMALL + 1, {"files": [], "dropped": ["file"]}),
        ):
            with self.subTest(size), watching() as written:
                response = self.client.post(
                    OTHER, {"file": SimpleUploadedFile("made-up.pdf", b"x" * size)}
                )
                said = response.json()
                self.assertEqual(
                    {"files": list(said["files"]), "dropped": said["dropped"]}, answer
                )
                self.assertEqual(written, [])

    def test_the_rest_of_the_form_is_still_read_after_one_file_is_dropped(self):
        response = self.client.post(
            OTHER,
            {
                "too_big": SimpleUploadedFile("made-up.pdf", b"x" * (SMALL + 1)),
                "fine": SimpleUploadedFile("other.pdf", b"y" * 100),
            },
        )
        said = response.json()
        self.assertEqual((list(said["files"]), said["dropped"]), (["fine"], ["too_big"]))


class FewAtATimeTests(SimpleTestCase):
    """The server is small, and each large upload is held in memory while it is dealt with."""

    def run_them(self, steps):
        return async_to_sync(steps)()

    def held_app(self):
        """A program that answers each request only once it is let go."""
        release, arrived = asyncio.Event(), []

        async def program(scope, receive, send):
            arrived.append(scope["path"])
            await release.wait()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"done"})

        return LimitedRequests(program), release, arrived

    async def started(self, app, arrived, how_many, path=UPLOAD, size=3_000_000):
        tasks = [
            asyncio.ensure_future(_ask(app, path, b"a" * size)) for _ in range(how_many)
        ]
        async with asyncio.timeout(5):
            while len(arrived) < how_many:
                await asyncio.sleep(0.001)
        return tasks

    def test_one_more_than_that_is_told_to_wait_and_it_is_not_read(self):
        async def steps():
            app, release, arrived = self.held_app()
            holding = await self.started(app, arrived, limits.LARGE_AT_ONCE)
            taken = []

            async def receive():
                taken.append(1)
                return {"type": "http.request", "body": b"", "more_body": False}

            sent = []

            async def send(message):
                sent.append(message)

            # One that says it is large. One that doesn't say is looked at as it comes (below).
            headers = [(b"content-length", b"3000000")]
            scope = {"type": "http", "path": UPLOAD, "headers": headers}
            async with asyncio.timeout(5):
                await app(scope, receive, send)
            self.assertEqual(sent[0]["status"], 503)
            self.assertEqual(sent[1]["body"].decode(), limits.BUSY)
            self.assertIn((b"retry-after", b"60"), sent[0]["headers"])
            self.assertEqual(taken, [])
            # Small ones, and other addresses, are answered as ever.
            small = await _ask_in_background(app, arrived, UPLOAD, 1000)
            elsewhere = await _ask_in_background(app, arrived, OTHER, 1000)
            release.set()
            for task in [*holding, small, elsewhere]:
                self.assertEqual(await task, (200, b"done"))
            # And once they are done there is room again.
            self.assertEqual(await _ask(app, UPLOAD, b"a" * 3_000_000), (200, b"done"))

        async def _ask_in_background(app, arrived, path, size):
            before = len(arrived)
            task = asyncio.ensure_future(_ask(app, path, b"a" * size))
            async with asyncio.timeout(5):
                while len(arrived) == before:
                    await asyncio.sleep(0.001)
            return task

        self.run_them(steps)

    def test_room_is_made_again_when_one_goes_wrong(self):
        async def steps():
            async def program(scope, receive, send):
                raise RuntimeError("made up")

            app = LimitedRequests(program)
            for _ in range(limits.LARGE_AT_ONCE + 2):
                with self.assertRaisesMessage(RuntimeError, "made up"):
                    await _ask(app, UPLOAD, b"a" * 3_000_000)

        self.run_them(steps)

    def reading_app(self):
        """A program that takes in a whole body, as Django does, and then waits to be let go."""
        release, held = asyncio.Event(), []

        async def program(scope, receive, send):
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return  # with no answer, as Django
                if not message.get("more_body"):
                    break
            held.append(scope["path"])
            await release.wait()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"done"})

        return LimitedRequests(program), release, held

    async def until(self, true):
        async with asyncio.timeout(5):
            while not true():
                await asyncio.sleep(0.001)

    def test_a_request_with_no_body_holds_no_place(self):
        # A GET states no size, and there may be any number of them at once.
        async def steps():
            app, release, arrived = self.held_app()
            tasks = [
                asyncio.ensure_future(_ask(app, UPLOAD, b"", announced=False, method="GET"))
                for _ in range(limits.LARGE_AT_ONCE + 2)
            ]
            await self.until(lambda: len(arrived) == len(tasks))
            release.set()
            for task in tasks:
                self.assertEqual(await task, (200, b"done"))

        self.run_them(steps)

    def test_one_of_no_stated_size_takes_a_place_only_once_it_is_large(self):
        async def steps():
            app, release, held = self.reading_app()

            def send_one(size):
                return asyncio.ensure_future(_ask(app, UPLOAD, b"a" * size, announced=False))

            small = [send_one(1000) for _ in range(limits.LARGE_AT_ONCE + 2)]
            await self.until(lambda: len(held) == len(small))  # none took a place
            large = [send_one(3_000_000) for _ in range(limits.LARGE_AT_ONCE)]
            await self.until(lambda: len(held) == len(small) + len(large))
            status, body = await send_one(3_000_000)  # no place by the time it is large
            self.assertEqual((status, body.decode()), (503, limits.BUSY))
            one_more = send_one(1000)
            await self.until(lambda: len(held) == len(small) + len(large) + 1)
            release.set()
            for task in [*small, *large, one_more]:
                self.assertEqual(await task, (200, b"done"))
            self.assertEqual(app.large, 0)

        self.run_them(steps)

    def test_django_is_told_no_more_of_one_that_has_no_place(self):
        with anyone_may_send(), mock.patch.object(application, "large", limits.LARGE_AT_ONCE):
            status, body = ask(UPLOAD, b"a" * 3_000_000, announced=False)
            self.assertEqual((status, body.decode()), (503, limits.BUSY))
            self.assertEqual(application.large, limits.LARGE_AT_ONCE)  # none given up twice
