"""The site as the server runs it: deploy/serve.sh behind the real Caddy with deploy/Caddyfile.

These need Caddy on PATH. Without it they are skipped, unless BUNNY_NEED_TOOLS=1, when they
fail. Caddy makes its own certificate here, listens only on this computer, keeps everything in a
temporary folder, and is told by the Caddyfile never to add that certificate to the computer's
trust store.

The test database is not used: the servers run in their own processes, on a database of their
own in the same temporary folder.
"""

import errno
import http.client
import json
import os
import re
import resource
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.cookies import SimpleCookie
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart

from deploy.tests.browser import RIGHT, SIGNED_IN_ONLY, WRONG, Browser, check_signing_in

CADDYFILE = settings.BASE_DIR / "deploy" / "Caddyfile"
SERVE = settings.BASE_DIR / "deploy" / "serve.sh"
VERSIONS = settings.BASE_DIR / "deploy" / "versions.env"

NO_MATCH = b"That email and password don&#x27;t match."
LOCKED = b"Too many wrong tries."
# One account for each test that counts wrong tries, so no test can lock out another.
SIGNS_IN = "signs-in@example.org"
LOCKS = "locks@example.org"
FORGES = "forges@example.org"
STRIPS = "strips@example.org"
COOKIES = "cookies@example.org"
LOGGED = "logged@example.org"
STAFF = "staff@example.org"  # given the Staff tag, and so may send a file

# A body one byte over the 2 MB the Caddyfile allows, to be sent without saying how long it is.
# Only one byte over, so that nothing is left to send when it is refused.
OVER_THE_LIMIT = [b"a" * 100_000] * 20 + [b"a"]
TOO_BIG = b"That was too big to send. The most is 2 MB. Go back and choose a smaller file."
# The one address that takes more (bunnyarchives/limits.py), and what it says over that.
DOCUMENT = "/documents/01234567-89ab-cdef-0123-456789abcdef/"
UPLOAD = f"{DOCUMENT}file/"
NOT_A_SENDER = b"You aren't signed in as someone who can send a file here."
TOO_BIG_TO_UPLOAD = (
    b"That was too big to send. The most is 20 MB. Go back and choose a smaller file."
)

# Run on the servers' own database once it is migrated.
PREPARE = """
import sys
import uuid
import django
django.setup()
from django.contrib.auth.hashers import make_password
from core.save import SYSTEM, Create, save
from core.grants import give
from core.status import WORKING
from first_run.testing import set_up_site
from people.models import Person
from writing.models import Document
set_up_site()
for email in sys.argv[2:]:
    person = Person(email=email, password=make_password(sys.argv[1]))
    save(Create(person), by=SYSTEM)
    if email.startswith("staff@"):
        give(person.pk, tag="Staff", by=SYSTEM)
        its_id = uuid.UUID("01234567-89ab-cdef-0123-456789abcdef")
        made = Document(pk=its_id, title="Made up", status=WORKING)
        save(Create(made), by=SYSTEM)
"""


def need(tool):
    """Where `tool` is. Without it the test is skipped, or fails if BUNNY_NEED_TOOLS=1."""
    found = shutil.which(tool)
    if found:
        return found
    if os.environ.get("BUNNY_NEED_TOOLS") == "1":
        raise AssertionError(f"BUNNY_NEED_TOOLS=1, but {tool} isn't on PATH.")
    raise unittest.SkipTest(f"{tool} isn't installed")


def clean_environment(**values):
    """This computer's environment without any of our settings but the key file."""
    env = {
        name: value
        for name, value in os.environ.items()
        if name == "BUNNY_KEYS_FILE" or not name.startswith(("BUNNY_", "UVICORN_"))
    }
    env["DJANGO_SETTINGS_MODULE"] = "bunnyarchives.settings"
    env.update(values)
    return env


def free_ports(count):
    """Ports that nothing is using just now, on 127.0.0.1 or on ::1."""
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
    except OSError as error:
        raise RuntimeError("This computer has no ::1, which these tests need.") from error
    held, ports = [], []
    try:
        while len(ports) < count:
            four = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            six = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            held += [four, six]
            four.bind(("127.0.0.1", 0))
            port = four.getsockname()[1]
            try:
                six.bind(("::1", port))
            except OSError:
                continue
            ports.append(port)
        return ports
    finally:
        for each in held:
            each.close()


def allow_open_files(test, wanted):
    """Let this process hold `wanted` files open while `test` runs. A Mac allows 256."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft != resource.RLIM_INFINITY and soft < wanted:
        resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))
        test.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, (soft, hard))


def interim_answer(sock):
    """What the server says before it has been sent the body."""
    answer = b""
    while b"\r\n\r\n" not in answer:
        more = sock.recv(1)
        if not more:
            break
        answer += more
    return answer


def answer_half(listener):
    """Start each answer and never finish it, until `listener` is closed."""
    while True:
        try:
            connection, _ = listener.accept()
        except OSError:
            return
        with connection:
            connection.recv(65536)
            connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\nhalf")


class Site:
    """deploy/serve.sh and Caddy, running on spare ports."""

    def __init__(self, caddy, folder, program=True):
        self.caddy = caddy
        self.program = program  # without it, Caddy is alone and answers 502
        self.folder = Path(folder)
        self.uvicorn_log = self.folder / "uvicorn.log"
        self.caddy_log = self.folder / "caddy.log"
        self.processes = []

    def prepare(self, emails):
        env = self.server_environment()
        for command in (
            [sys.executable, "manage.py", "migrate", "--verbosity", "0"],
            [sys.executable, "-c", PREPARE, RIGHT, *emails],
        ):
            done = subprocess.run(
                command, cwd=settings.BASE_DIR, env=env, capture_output=True, text=True, timeout=300
            )
            if done.returncode:
                raise RuntimeError(f"The site's database wasn't made ready.\n{done.stderr}")

    def server_environment(self, **values):
        return clean_environment(
            BUNNY_DATA_DIR=str(self.folder / "data"), BUNNY_HOSTS="localhost", **values
        )

    def start(self):
        # Another program can take a port between choosing it and using it, so try again.
        for attempt in range(3):
            self.port, self.http_port, self.https_port = free_ports(3)
            try:
                self.launch()
                return
            except RuntimeError as error:
                self.stop()
                if attempt == 2 or "address already in use" not in str(error):
                    raise

    def launch(self):
        # Only the tests have this file. `bind` keeps the test's site on this computer.
        tls = self.folder / "bunny-tls.conf"
        tls.write_text("tls internal\nbind 127.0.0.1 ::1\n")
        server = self.server_environment(
            BUNNY_PORT=str(self.port),
            BUNNY_PYTHON=sys.executable,
            BUNNY_DATABASE_MUST_EXIST="1",  # as on a server, once its database is made
            # None of these may change how the server is run.
            UVICORN_HOST="0.0.0.0",
            UVICORN_UDS=str(self.folder / "not-used.sock"),
            FORWARDED_ALLOW_IPS="*",
            WEB_CONCURRENCY="4",
        )
        home = self.folder / "caddy"
        home.mkdir(exist_ok=True)
        proxy = clean_environment(
            HOME=str(home),
            XDG_DATA_HOME=str(home / "data"),
            XDG_CONFIG_HOME=str(home / "config"),
            BUNNY_SITE_ADDRESS="localhost",
            BUNNY_PORT=str(self.port),
            BUNNY_HTTP_PORT=str(self.http_port),
            BUNNY_HTTPS_PORT=str(self.https_port),
            BUNNY_CADDY_TLS=str(tls),
        )
        if self.program:
            self.run([str(SERVE)], server, self.uvicorn_log)
        self.run(
            [self.caddy, "run", "--config", str(CADDYFILE), "--adapter", "caddyfile"],
            proxy,
            self.caddy_log,
        )
        root = home / "data" / "caddy" / "pki" / "authorities" / "local" / "root.crt"
        self.wait_until(root.is_file)
        self.context = None

        def answers():
            try:
                if self.context is None:
                    self.context = ssl.create_default_context(cafile=root)
                answer = Browser(self).request("GET", "/up/")
                return answer.status == (200 if self.program else 502)
            except (OSError, http.client.HTTPException):
                return False

        self.wait_until(answers)

    def run(self, command, env, log):
        with log.open("wb") as output:
            self.processes.append(
                subprocess.Popen(
                    command, cwd=settings.BASE_DIR, env=env, stdout=output, stderr=output
                )
            )

    def wait_until(self, ready, seconds=60):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if any(process.poll() is not None for process in self.processes):
                break
            if ready():
                return
            time.sleep(0.05)
        raise RuntimeError(f"The site didn't start.\n{self.logs()}")

    def logs(self):
        return "".join(
            f"--- {log.name}\n{log.read_text(errors='replace')}"
            for log in (self.uvicorn_log, self.caddy_log)
            if log.exists()
        )

    def stop(self):
        for process in self.processes:
            process.terminate()
        for process in self.processes:
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        self.processes = []


class ProxyTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        caddy = need("caddy")
        folder = tempfile.TemporaryDirectory(prefix="bunnyarchives-proxy-")
        cls.addClassCleanup(folder.cleanup)
        cls.site = Site(caddy, folder.name)
        cls.site.prepare([SIGNS_IN, LOCKS, FORGES, STRIPS, COOKIES, LOGGED, STAFF])
        cls.addClassCleanup(cls.site.stop)
        cls.site.start()

    def browser(self, ip="127.0.0.1"):
        return Browser(self.site, ip)

    def assert_signed_in(self, response):
        self.assertEqual((response.status, response.headers["Location"]), (302, "/"), response.body)

    def assert_locked(self, browser, email):
        response = browser.sign_in(email)
        self.assertEqual(response.status, 200)
        self.assertIn(LOCKED, response.body)

    def five_wrong_tries(self, browser, email, headers=lambda number: {}):
        for number in range(5):
            response = browser.sign_in(email, WRONG, headers(number))
            self.assertEqual(response.status, 200)
            self.assertIn(NO_MATCH, response.body)

    def test_the_server_listens_only_to_this_computer_with_one_process(self):
        log = self.site.uvicorn_log.read_text()
        self.assertIn(f"Uvicorn running on http://127.0.0.1:{self.site.port}", log)
        self.assertEqual(log.count("Started server process"), 1)

    def test_the_health_address_answers(self):
        response = self.browser().request("GET", "/up/")
        self.assertEqual((response.status, response.body), (200, b"ok"))

    def test_signing_in_works_through_the_proxy(self):
        # The server test runs the same check against a real server.
        check_signing_in(self.browser(), SIGNS_IN)

    def test_the_lock_counts_the_visitor_not_the_proxy(self):
        here = self.browser("127.0.0.1")
        self.five_wrong_tries(here, LOCKS)
        self.assert_locked(here, LOCKS)
        self.assert_signed_in(self.browser("::1").sign_in(LOCKS))

    def test_a_false_forwarded_address_is_ignored(self):
        # Five wrong tries, each claiming to be someone else. They count as one visitor.
        liar = self.browser("127.0.0.1")
        self.five_wrong_tries(
            liar, FORGES, lambda number: {"X-Forwarded-For": f"203.0.113.{number + 9}"}
        )
        self.assert_locked(liar, FORGES)
        response = liar.sign_in(FORGES, headers={"X-Forwarded-For": "203.0.113.200"})
        self.assertIn(LOCKED, response.body)
        # And claiming to be the locked-out address doesn't lock out someone who isn't.
        self.assert_signed_in(
            self.browser("::1").sign_in(FORGES, headers={"X-Forwarded-For": "127.0.0.1"})
        )

    def test_a_visitor_cannot_have_their_own_address_left_off(self):
        # A header named in Connection is one a proxy drops. Dropping what Caddy says about the
        # visitor would leave every such visitor looking like the proxy.
        sly = self.browser("::1")
        self.five_wrong_tries(
            sly,
            STRIPS,
            lambda number: {"Connection": "X-Forwarded-For, X-Forwarded-Proto"},
        )
        self.assert_locked(sly, STRIPS)
        self.assert_signed_in(self.browser("127.0.0.1").sign_in(STRIPS))

    def test_cookies_are_secure_and_hsts_is_sent(self):
        browser = self.browser()
        self.assert_signed_in(browser.sign_in(COOKIES, headers={"X-Forwarded-Proto": "http"}))
        cookies = {name: line for line in browser.set_cookies for name in SimpleCookie(line)}
        self.assertEqual(set(cookies), {"csrftoken", "sessionid"})
        for name, line in cookies.items():
            with self.subTest(name):
                self.assertTrue(SimpleCookie(line)[name]["secure"], line)
                self.assertTrue(SimpleCookie(line)[name]["httponly"], line)
        response = browser.request("GET", "/sign-in/")
        # Thirty days, and nothing about subdomains or preloading.
        self.assertEqual(response.headers.get_all("Strict-Transport-Security"), ["max-age=2592000"])

    def test_plain_http_goes_to_https(self):
        before = self.site.uvicorn_log.read_text()
        response = self.browser().request("GET", "/plain-http/?x=1", scheme="http")
        self.assertEqual(response.status, 308)
        # Caddy takes https_port to be the one visitors use, as 443 is on a server, so
        # leaves it out.
        self.assertEqual(response.headers["Location"], "https://localhost/plain-http/?x=1")
        self.assertEqual(self.site.uvicorn_log.read_text(), before)

    def test_other_host_names_never_reach_the_program(self):
        before = self.site.uvicorn_log.read_text()
        for scheme in ("https", "http"):
            for host in ("other.example", "127.0.0.1", "localhost.other.example"):
                with self.subTest(scheme=scheme, host=host):
                    response = self.browser().request(
                        "GET", "/other-host/", headers={"Host": host}, scheme=scheme
                    )
                    self.assertNotIn(b"<html", response.body)
                    self.assertNotIn("Set-Cookie", response.headers)
        with self.assertRaises(ssl.SSLError):  # no certificate for any other name
            self.browser().connection(sni="other.example")
        self.assertEqual(self.site.uvicorn_log.read_text(), before)
        # The log does show what reaches the program.
        self.browser().request("GET", "/our-host/")
        self.assertIn("GET /our-host/", self.site.uvicorn_log.read_text())

    def test_a_form_over_2_mb_is_refused_by_caddy(self):
        before = self.site.uvicorn_log.read_text()
        # A browser says how long a form is before sending it, and that is enough.
        connection = self.browser().connection()
        self.addCleanup(connection.close)
        connection.putrequest("POST", "/sign-in/?size=too-big")
        connection.putheader("Content-Type", "application/x-www-form-urlencoded")
        connection.putheader("Content-Length", "2100000")
        connection.endheaders()
        answer = connection.getresponse()
        self.assertEqual((answer.status, answer.read()), (413, TOO_BIG))
        # One that doesn't say is cut off at the limit, and no page sees it.
        response = self.browser().request(
            "POST",
            "/sign-in/?size=unannounced",
            iter(OVER_THE_LIMIT),
            {"Content-Type": "application/x-www-form-urlencoded"},
            encode_chunked=True,
        )
        self.assertEqual((response.status, response.body), (413, TOO_BIG))
        # A smaller one does reach the program, which refuses it for having no CSRF token.
        response = self.browser().request(
            "POST",
            "/sign-in/?size=nearly",
            b"a" * 1_900_000,
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(response.status, 403)
        added = self.site.uvicorn_log.read_text().removeprefix(before)
        self.assertIn("size=nearly", added)
        self.assertNotIn("size=too-big", added)
        self.assertNotIn("size=unannounced", added)

    def test_where_a_file_is_uploaded_caddy_takes_21_mb_and_no_more(self):
        before = self.site.uvicorn_log.read_text()
        form = {"Content-Type": "application/x-www-form-urlencoded"}
        connection = self.browser().connection()
        self.addCleanup(connection.close)
        connection.putrequest("POST", f"{UPLOAD}?size=too-big")
        connection.putheader("Content-Type", "application/x-www-form-urlencoded")
        connection.putheader("Content-Length", "21000001")
        connection.endheaders()
        answer = connection.getresponse()
        self.assertEqual((answer.status, answer.read()), (413, TOO_BIG_TO_UPLOAD))
        # From staff: from anyone else the program says no while Caddy is still taking it in.
        staff = self.browser()
        self.assert_signed_in(staff.sign_in(STAFF))
        response = staff.request(
            "POST",
            f"{UPLOAD}?size=unannounced",
            iter([b"a" * 1_000_000] * 21 + [b"a"]),
            form,
            encode_chunked=True,
        )
        self.assertEqual((response.status, response.body), (413, TOO_BIG_TO_UPLOAD))
        added = self.site.uvicorn_log.read_text().removeprefix(before)
        self.assertNotIn("size=too-big", added)
        self.assertNotIn("size=unannounced", added)
        # An address that only looks like it takes no more than any other.
        other = self.browser().connection()
        self.addCleanup(other.close)
        other.putrequest("POST", f"{UPLOAD}more/")
        other.putheader("Content-Type", "application/x-www-form-urlencoded")
        other.putheader("Content-Length", "2100000")
        other.endheaders()
        answer = other.getresponse()
        self.assertEqual((answer.status, answer.read()), (413, TOO_BIG))

    def test_staff_send_a_file_of_20_mb_through_both_and_get_it_back(self):
        browser = self.browser()
        self.assert_signed_in(browser.sign_in(STAFF))
        page = browser.request("GET", f"{DOCUMENT}edit/").body.decode()
        pdf = (b"%PDF-1.4\n" + b" " * 20_000_000)[:20_000_000]
        fields = {
            name: re.search(f'name="{name}" value="([^"]*)"', page).group(1)
            for name in ("csrfmiddlewaretoken", "file_state")
        }
        body = encode_multipart(BOUNDARY, fields | {"pdf": SimpleUploadedFile("x.pdf", pdf)})
        port = self.site.https_port
        headers = {"Content-Type": MULTIPART_CONTENT, "Origin": f"https://localhost:{port}"}
        response = browser.request("POST", UPLOAD, body, headers)
        self.assertEqual((response.status, response.headers["Location"]), (302, DOCUMENT))
        got = browser.request("GET", UPLOAD)
        self.assertEqual((got.status, got.headers["Content-Type"]), (200, "application/pdf"))
        self.assertTrue(got.body == pdf, f"{len(got.body):,} bytes came back")

    def half_sent(self, path, length, sent, method="POST"):
        """A form on its way to `path`: `length` bytes are announced and `sent` of them sent."""
        connection = self.browser().connection()
        self.addCleanup(connection.close)
        connection.putrequest(method, path)
        connection.putheader("Content-Type", "application/x-www-form-urlencoded")
        connection.putheader("Content-Length", str(length))
        connection.endheaders()
        try:
            connection.send(b"a" * sent)
        except (BrokenPipeError, ConnectionResetError):
            pass  # refused already: the answer says why
        connection.sock.settimeout(15)
        return connection

    def test_a_file_from_someone_signed_out_is_refused_before_it_has_all_come(self):
        # Over HTTP/2, as a browser sends it, and at a speed at which 20 MB takes 200 seconds.
        curl = need("curl")
        with tempfile.NamedTemporaryFile() as file:
            file.write(b"a" * 20_000_000)
            file.flush()
            done = subprocess.run(
                [
                    curl, "--silent", "--insecure", "--http2", "--limit-rate", "100k",
                    "--max-time", "30", "--header", "Content-Type: application/pdf",
                    "--data-binary", f"@{file.name}",
                    "--write-out", "\n%{http_version} %{http_code} %{size_upload}",
                    f"https://localhost:{self.site.https_port}{UPLOAD}?from=nobody",
                ],
                capture_output=True,
            )
        body, _, said = done.stdout.rpartition(b"\n")
        version, status, sent = said.split()
        self.assertEqual((version, status), (b"2", b"403"), done.stderr)
        self.assertIn(NOT_A_SENDER, body)
        self.assertLess(int(sent), 1_000_000)
        self.assertIn("from=nobody", self.site.uvicorn_log.read_text())

    def test_unfinished_uploads_do_not_shut_others_out(self):
        # What Caddy has collected of an upload is little, so it hands some on unfinished.
        # Each that is refused has to be let go of, or 200 of them would be all uvicorn takes.
        allow_open_files(self, 1024)
        for length, sent in ((1000, 1), (200_000, 70_000), (20_000_000, 100_000)):
            with self.subTest(length=length):
                before = self.site.uvicorn_log.read_text()
                held = [self.half_sent(UPLOAD, length, sent) for _ in range(210)]
                time.sleep(1)
                self.assertEqual(self.browser().request("GET", "/up/").status, 200)
                # And uvicorn never had 200 at once, which it says as it turns one away.
                added = self.site.uvicorn_log.read_text().removeprefix(before)
                self.assertNotIn("Exceeded concurrency limit", added)
                for connection in held:
                    connection.close()
                time.sleep(1)

    def test_an_address_written_oddly_takes_no_more_than_any_other(self):
        for path in (
            f"/{UPLOAD}",
            UPLOAD.replace("/documents/", "/documents//"),
            UPLOAD.replace("file/", "x/../file/"),
        ):
            with self.subTest(path):
                answer = self.half_sent(path, 2_100_000, 1).getresponse()
                self.assertEqual((answer.status, answer.read()), (413, TOO_BIG))

    def test_only_a_post_to_the_upload_address_takes_more(self):
        answer = self.half_sent(UPLOAD, 2_100_000, 1, method="GET").getresponse()
        self.assertEqual((answer.status, answer.read()), (413, TOO_BIG))

    def test_unfinished_forms_do_not_shut_others_out(self):
        # uvicorn takes 200 at once (serve.sh). A form still on its way must not be one of
        # them, or one computer sending forms slowly shuts everyone else out.
        allow_open_files(self, 1024)
        held = []
        self.addCleanup(lambda: [connection.close() for connection in held])
        for number in range(210):
            connection = self.browser().connection()
            held.append(connection)
            connection.putrequest("POST", "/sign-in/?size=unfinished")
            connection.putheader("Content-Type", "application/x-www-form-urlencoded")
            connection.putheader("Content-Length", "1000")
            connection.putheader("Expect", "100-continue")
            connection.endheaders()
            # Caddy says this once it starts to read the form.
            answer = interim_answer(connection.sock)
            self.assertEqual(answer.split(b"\r\n")[0], b"HTTP/1.1 100 Continue", f"form {number}")
            connection.send(b"a")
        self.assertEqual(self.browser().request("GET", "/up/").status, 200)
        # And each is still there to be finished.
        for connection in held:
            connection.send(b"a" * 999)
            self.assertEqual(connection.getresponse().status, 403)  # it has no CSRF token

    def test_neither_log_holds_a_password_or_a_sign_in(self):
        browser = self.browser()
        browser.sign_in(LOGGED, WRONG)
        self.assert_signed_in(browser.sign_in(LOGGED))
        # An error that Caddy writes down, on a request that carries the sign-in.
        self.assertEqual(
            browser.request(
                "POST", "/too-big-signed-in/", iter(OVER_THE_LIMIT), encode_chunked=True
            ).status,
            413,
        )
        logs = self.site.logs()
        for secret in (RIGHT, WRONG, browser.cookies["sessionid"], browser.cookies["csrftoken"]):
            self.assertNotIn(secret, logs)


class BrokenAnswerTests(SimpleTestCase):
    """What Caddy writes down when an answer of the program's breaks off part way.

    Of the requests it answers itself, such as one that is too big, or one it can't pass on, it
    writes nothing, since the site has no access log. Of this it writes the whole address.
    """

    def test_no_log_holds_the_secret_of_a_link_sent_by_email(self):
        caddy = need("caddy")
        folder = tempfile.TemporaryDirectory(prefix="bunnyarchives-proxy-")
        self.addCleanup(folder.cleanup)
        # Caddy alone, and in the program's place something that gives up halfway.
        site = Site(caddy, folder.name, program=False)
        self.addCleanup(site.stop)
        site.start()
        listener = socket.create_server(("127.0.0.1", site.port))
        self.addCleanup(listener.close)
        threading.Thread(target=answer_half, args=[listener], daemon=True).start()
        secret = "not-a-real-secret-" + "x" * 30
        # The pages such links open, one of them written oddly, as a mail program might.
        for path in ("/confirm/", "/sign-up/", "/new-password/", "/Confirm//"):
            # As when a page at this address is left, by a link or by its own form, should it
            # have told the browser to send the whole address.
            referer = f"https://localhost{path}{secret}/"
            with self.assertRaises((OSError, http.client.HTTPException)):
                Browser(site).request("GET", f"{path}{secret}/", headers={"Referer": referer})
            with self.assertRaises((OSError, http.client.HTTPException)):
                Browser(site).request("GET", "/sign-in/", headers={"Referer": referer})
        site.stop()  # so that all it has to say is written
        log = site.caddy_log.read_text()
        self.assertNotIn(secret, log)
        # What is left still says which page it was.
        for path in ("/confirm/", "/sign-up/", "/new-password/", "/Confirm//"):
            self.assertIn(f'"uri":"{path}hidden/"', log)


class CaddyfileTests(SimpleTestCase):
    """What the Caddyfile says when the tests change nothing about it, as on the server."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.caddy = need("caddy")

    def adapt(self, **values):
        with tempfile.TemporaryDirectory() as home:
            env = clean_environment(
                HOME=home, XDG_DATA_HOME=home, XDG_CONFIG_HOME=home, **values
            )
            return subprocess.run(
                [self.caddy, "adapt", "--config", str(CADDYFILE), "--adapter", "caddyfile"],
                env=env,
                capture_output=True,
                text=True,
            )

    def test_the_defaults_are_the_servers(self):
        done = self.adapt(BUNNY_SITE_ADDRESS="larp.example.org")
        self.assertEqual(done.returncode, 0, done.stderr)
        # The optional file is looked for where the server would have it.
        self.assertIn("/etc/caddy/bunny-tls.con?", done.stderr)
        config = json.loads(done.stdout)
        self.assertEqual(config["admin"], {"disabled": True})
        http_app = config["apps"]["http"]
        self.assertEqual((http_app["http_port"], http_app["https_port"]), (80, 443))
        (server,) = http_app["servers"].values()
        self.assertEqual(server["listen"], [":443"])
        self.assertEqual(server["protocols"], ["h1", "h2"])
        text = json.dumps(config)
        self.assertIn('"host": ["larp.example.org"]', text)
        self.assertIn('"max_size": 2000000', text)
        # A whole form is collected before uvicorn hears of it, and it has 2 minutes to come.
        self.assertIn('"request_buffers": 2000000', text)
        # And the one address that takes a file, which is matched by its path as it was sent.
        # Only the start of a file is collected: asgi.py asks who sends it before the rest.
        self.assertIn('"max_size": 21000000', text)
        self.assertIn('"request_buffers": 64000', text)
        self.assertNotIn('"request_buffers": 21000000', text)
        self.assertIn('"vars_regexp"', text)
        self.assertEqual(server["read_timeout"], 120 * 10**9)
        self.assertIn('"dial": "127.0.0.1:8000"', text)
        self.assertNotIn('"internal"', text)  # a certificate every browser accepts
        self.assertIs(config["apps"]["pki"]["certificate_authorities"]["local"]["install_trust"], False)

    def test_it_is_refused_without_a_site_address(self):
        done = self.adapt()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("BUNNY_SITE_ADDRESS://is-not-set", done.stderr)

    def test_the_caddy_tested_is_the_one_pinned(self):
        if os.environ.get("BUNNY_NEED_TOOLS") != "1":
            self.skipTest("any Caddy will do on a developer's computer")
        version = subprocess.run(
            [self.caddy, "version"], capture_output=True, text=True, check=True
        ).stdout.split()[0]
        self.assertEqual(version, f"v{pinned()['CADDY_VERSION']}")


def pinned():
    """deploy/versions.env, as the shell reads it."""
    done = subprocess.run(
        ["bash", "-c", 'set -euo pipefail; set -a; source "$1"; env -0', "bash", str(VERSIONS)],
        env={},
        capture_output=True,
        text=True,
        check=True,
    )
    found = dict(entry.split("=", 1) for entry in done.stdout.split("\0") if entry)
    return {name: value for name, value in found.items() if name.endswith(("_VERSION", "_SHA256"))}


class FreePortTests(SimpleTestCase):
    def test_a_computer_with_no_ipv6_of_its_own_is_said_to_have_none(self):
        real, asked = socket.socket.bind, []

        def bind(sock, address):
            if sock.family != socket.AF_INET6:
                return real(sock, address)
            asked.append(address)
            # Or it goes on until the computer has no ports left.
            assert len(asked) < 50, "it kept trying"
            raise OSError(errno.EADDRNOTAVAIL, "Can't assign requested address")

        with mock.patch.object(socket.socket, "bind", bind):
            with self.assertRaisesMessage(RuntimeError, "no ::1"):
                free_ports(3)


class VersionsTests(SimpleTestCase):
    def test_each_line_is_a_comment_or_one_plain_value(self):
        # Plain enough that a shell, a workflow or a program can each read it the same way.
        for line in VERSIONS.read_text().splitlines():
            if line and not line.startswith("#"):
                with self.subTest(line):
                    self.assertRegex(line, r"\A[A-Z][A-Z0-9_]*=[A-Za-z0-9._-]+\Z")

    def test_each_program_has_a_version_and_a_checksum(self):
        values = pinned()
        programs = {name.removesuffix("_VERSION") for name in values if name.endswith("_VERSION")}
        self.assertIn("CADDY", programs)
        for program in programs:
            with self.subTest(program):
                sums = [v for k, v in values.items() if k.startswith(program) and k.endswith("_SHA256")]
                self.assertTrue(sums)
                for each in sums:
                    self.assertRegex(each, r"\A[0-9a-f]{64}\Z")


class ServeScriptTests(SimpleTestCase):
    def serve(self, **values):
        """Run serve.sh with `echo` in Python's place, to see what it would run."""
        return subprocess.run(
            [str(SERVE)],
            env=clean_environment(BUNNY_PYTHON=shutil.which("echo"), **values),
            capture_output=True,
            text=True,
        )

    def test_it_starts_uvicorn_as_planned(self):
        done = self.serve()
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(
            done.stdout.strip(),
            "-m uvicorn --host 127.0.0.1 --port 8000 --workers 1 --proxy-headers "
            "--forwarded-allow-ips 127.0.0.1 --limit-concurrency 200 "
            "bunnyarchives.asgi:application",
        )

    def test_a_port_that_is_no_port_is_refused(self):
        for port in ("0", "65536", "http", "80 --host 0.0.0.0", "-1", "08000"):
            with self.subTest(port):
                done = self.serve(BUNNY_PORT=port)
                self.assertNotEqual(done.returncode, 0)
                self.assertEqual(done.stdout, "")
                self.assertIn("BUNNY_PORT", done.stderr)
