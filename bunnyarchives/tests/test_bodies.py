"""What is sent to the program is only ever held in memory, and only so much of it is taken."""

import asyncio
import contextlib
import os
import re
import sys
import tempfile
from unittest import mock

from asgiref.sync import async_to_sync
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import SimpleTestCase
from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart

from bunnyarchives import limits
from bunnyarchives.asgi import application
from core import logo
from core.testing import BunnyTransactionTestCase
from core.tests.test_pages import PASSWORD
from core.tests.test_policies import make_user

MOST = 2_000_000
TOO_BIG = b"That was too big to send. The most is 2 MB. Go back and choose a smaller file."
UPLOAD = "/server-settings/logo/"

_written = None  # while a test watches: the files opened to be written
_database = None  # which is written to, and is encrypted


def _notice(event, args):
    """Python says when it opens a file, by whatever route: tempfile's, Django's or any other."""
    if _written is not None and event == "open":
        path, _, flags = args
        if isinstance(path, int):  # already open: whatever opened it told of it, by its name
            return
        writing = flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)
        if writing and "__pycache__" not in str(path) and path != _database:
            _written.append(path)


sys.addaudithook(_notice)  # it can't be taken away again, so it does nothing unless watching


@contextlib.contextmanager
def watching():
    """Lists every file but the database opened to be written, from any thread, until it ends."""
    global _written, _database
    _database = connection.settings_dict["NAME"]
    _written = found = []
    try:
        yield found
    finally:
        _written = None


def in_pieces(data: bytes) -> list[bytes]:
    return [data[at : at + 65536] for at in range(0, len(data), 65536)]


async def _ask(pieces, headers, gone_after):
    waiting, taken, sent = list(pieces), [], []
    answered = asyncio.Event()

    async def receive():
        if gone_after is not None and len(taken) == gone_after:
            return {"type": "http.disconnect"}
        if waiting:
            taken.append(waiting.pop(0))
            return {"type": "http.request", "body": taken[-1], "more_body": bool(waiting)}
        await answered.wait()  # the browser stays until it has its answer
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)
        if message["type"] == "http.response.body" and not message.get("more_body"):
            answered.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": UPLOAD,
        "query_string": b"",
        "headers": [(b"host", b"localhost"), *headers],
    }
    await asyncio.wait_for(application(scope, receive, send), 30)
    return sent, len(taken)


def ask(body: bytes, *, announced=True, headers=(), gone_after=None):
    """A POST to the application, in pieces as uvicorn hands them over.

    Returns (status, headers, body) of the answer, or None if there was none, and how many
    pieces were taken.
    """
    headers = [*headers, (b"content-length", str(len(body)).encode())] if announced else headers
    sent, taken = async_to_sync(_ask)(in_pieces(body), headers, gone_after)
    if not sent:
        return None, taken
    start, *rest = sent
    answer = b"".join(message.get("body", b"") for message in rest)
    return (start["status"], dict(start["headers"]), answer), taken


class RefusingTests(SimpleTestCase):
    """A request that is too big gets no further than the door: no page, and no database."""

    def assert_refused(self, body, **how):
        with watching() as written:
            answer, taken = ask(body, **how)
        self.assertEqual(written, [])
        status, headers, said = answer
        self.assertEqual((status, said), (413, TOO_BIG))
        self.assertEqual(headers[b"content-type"], b"text/plain; charset=utf-8")
        self.assertEqual(headers[b"content-length"], str(len(TOO_BIG)).encode())
        # Closing would cut off a browser that is still sending, before it reads the answer.
        self.assertNotIn(b"connection", headers)
        return taken

    def test_the_watch_sees_a_temporary_file(self):
        with watching() as written:
            with tempfile.SpooledTemporaryFile(max_size=1) as spooled:
                spooled.write(b"more than one byte")
            with tempfile.NamedTemporaryFile():
                pass
        self.assertGreaterEqual(len(written), 2)

    def test_a_body_said_to_be_too_big_is_refused_unread(self):
        for size in (MOST + 1, 3_000_000):
            with self.subTest(size):
                self.assertEqual(self.assert_refused(b"a" * size), 0)

    def test_a_body_that_does_not_say_its_size_is_refused_once_it_is_too_big(self):
        for size, pieces in ((MOST + 1, 31), (3_000_000, 31), (30_000_000, 31)):
            with self.subTest(size):
                # No more of it is taken than it needs to tell.
                self.assertEqual(self.assert_refused(b"a" * size, announced=False), pieces)

    def test_django_is_never_given_more_than_it_holds_in_memory(self):
        # Even if an address were said to take more.
        with (
            mock.patch.object(limits, "most_bytes", return_value=30_000_000),
            mock.patch.object(settings, "FILE_UPLOAD_MAX_MEMORY_SIZE", MOST),
        ):
            self.assert_refused(b"a" * 3_000_000, announced=False)
            self.assert_refused(b"a" * 3_000_000)
        self.assertLessEqual(limits.LARGEST, settings.FILE_UPLOAD_MAX_MEMORY_SIZE)

    def test_caddy_takes_as_much_and_says_the_same(self):
        caddyfile = (settings.BASE_DIR / "deploy" / "Caddyfile").read_text()
        self.assertEqual(limits.most_bytes(UPLOAD), MOST)
        self.assertIn(f'respond "{limits.too_big(MOST)}" 413\n', caddyfile)
        self.assertEqual(limits.too_big(MOST).encode(), TOO_BIG)
        # The size given is what may be sent, and all of it is collected first.
        self.assertEqual(caddyfile.count("max_size {args[0]}\n"), 1)
        self.assertIn(
            f"import program {MOST // 1_000_000}MB {{\n\t\t\trequest_buffers "
            f"{MOST // 1_000_000}MB\n", caddyfile
        )

    def test_caddy_takes_more_at_the_same_address_and_says_so(self):
        caddyfile = (settings.BASE_DIR / "deploy" / "Caddyfile").read_text()
        (most_file,) = limits.LIMITS.values()
        matcher = (
            "@upload {\n\t\tmethod POST\n\t\tvars_regexp {http.request.uri.path} "
            f"^{limits.UPLOAD_ADDRESS}$\n\t}}\n"
        )
        self.assertIn(matcher, caddyfile)
        # Of a file, only the start is collected: asgi.py goes by the same figure.
        self.assertIn(
            f"import program {limits.LARGEST // 1_000_000}MB {{\n\t\t\trequest_buffers "
            f"{limits.COLLECTED // 1000}KB\n", caddyfile
        )
        self.assertIn(f'respond @upload "{limits.too_big(most_file)}" 413\n', caddyfile)
        # And Caddy takes no other size anywhere.
        sizes = set(re.findall(r"\b\d+[kKMG]B\b", caddyfile.partition("(program)")[2]))
        self.assertEqual(sizes, {"21MB", "2MB", "64KB"})

    def test_a_browser_that_goes_away_part_way_gets_no_answer(self):
        self.assertEqual(ask(b"a" * 1_000_000, gone_after=3), (None, 3))


class UploadTests(BunnyTransactionTestCase):
    def setUp(self):
        make_user("bea@example.org", "OpsAdmin")
        self.client.post("/sign-in/", {"email": "bea@example.org", "password": PASSWORD})
        page = self.client.get("/server-settings/").content.decode()
        self.token = re.search(r'name="csrfmiddlewaretoken" value="(\w+)"', page)[1]
        cookies = "; ".join(f"{name}={each.value}" for name, each in self.client.cookies.items())
        self.headers = [
            (b"cookie", cookies.encode()),
            (b"content-type", MULTIPART_CONTENT.encode()),
        ]
        out = os.path.join(settings.BASE_DIR, "static", "logo.webp")
        with open(out, "rb") as file:
            self.picture = file.read()

    def form(self, size: int) -> bytes:
        """The upload form's body, holding a picture padded out to make it `size` bytes."""

        def holding(data):
            picture = SimpleUploadedFile("logo.webp", data)
            fields = {"csrfmiddlewaretoken": self.token, "picture": picture}
            return encode_multipart(BOUNDARY, fields)

        return holding(self.picture.ljust(size - len(holding(b"")), b"\0"))

    def test_a_form_of_just_the_most_is_taken_and_not_written_to_a_file(self):
        body = self.form(MOST)
        self.assertEqual(len(body), MOST)
        with watching() as written:
            answer, _ = ask(body, headers=self.headers)
        self.assertEqual(written, [])
        status, headers, _ = answer
        self.assertEqual((status, headers[b"Location"]), (302, b"/server-settings/"))
        self.assertIsNotNone(logo.version())

    def test_just_the_most_is_let_through_without_its_size_said_too(self):
        # Django reads no form without it, which no browser leaves out, so it goes no further
        # than the check of where the form came from.
        with watching() as written:
            answer, _ = ask(self.form(MOST), announced=False, headers=self.headers)
        self.assertEqual(written, [])
        self.assertEqual(answer[0], 403)
        self.assertIsNone(logo.version())

    def test_a_bigger_upload_is_refused_and_changes_nothing(self):
        for size in (MOST + 1, 2_400_000, 3_000_000):
            for announced in (True, False):
                with self.subTest(size, announced=announced):
                    with watching() as written:
                        answer, _ = ask(
                            self.form(size), announced=announced, headers=self.headers
                        )
                    self.assertEqual(written, [])
                    self.assertEqual((answer[0], answer[2]), (413, TOO_BIG))
                    self.assertIsNone(logo.version())
