import re
import warnings

from asgiref.testing import ApplicationCommunicator
from django.test import SimpleTestCase

from bunnyarchives.asgi import application
from core.testing import BunnyTestCase


class HomePageTests(BunnyTestCase):
    def test_home_page_loads(self):
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_only_our_own_files_may_load(self):
        self.assertIn("default-src 'self'", self.client.get("/")["Content-Security-Policy"])

    def test_forms_and_addresses_stay_on_our_site(self):
        # default-src does not cover these two.
        policy = self.client.get("/")["Content-Security-Policy"]
        self.assertIn("form-action 'self'", policy)
        self.assertIn("base-uri 'self'", policy)

    def test_page_suits_phones_and_screen_readers(self):
        page = self.client.get("/")
        self.assertContains(page, '<html lang="en">')
        self.assertContains(page, '<meta name="viewport" content="width=device-width, initial-scale=1">')
        self.assertContains(page, "<title>bunnyarchives</title>")
        self.assertContains(page, "<main>")

    def test_everything_the_page_loads_is_ours_and_allowed(self):
        html = self.client.get("/").content.decode()
        links = re.findall(r'(?:src|href)="([^"]*)"', html)
        self.assertIn("/static/site.css", links)
        for link in links:
            self.assertRegex(link, r"^(data:|/(?!/))")
        # The policy above would block these, with an error in the browser's console.
        self.assertNotIn("<script", html)
        self.assertNotIn("<style", html)
        self.assertNotIn("style=", html)


class StylesheetTests(SimpleTestCase):
    """Served by the program itself, with debugging off."""

    def body(self, response):
        return b"".join(response) if response.streaming else response.content

    def test_stylesheet_is_served(self):
        response = self.client.get("/static/site.css")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], 'text/css; charset="utf-8"')
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        body = self.body(response)
        self.assertEqual(int(response["Content-Length"]), len(body))
        self.assertIn(b"body", body)
        for elsewhere in (b"http:", b"https:", b"@import", b"url(//"):
            self.assertNotIn(elsewhere, body)

    def test_browser_that_has_it_is_told_so(self):
        first = self.client.get("/static/site.css")
        again = self.client.get("/static/site.css", headers={"If-None-Match": first["ETag"]})
        self.assertEqual(again.status_code, 304)
        head = self.client.head("/static/site.css")
        self.assertEqual((head.status_code, self.body(head)), (200, b""))

    def test_part_of_the_file_can_be_asked_for(self):
        whole = self.body(self.client.get("/static/site.css"))
        part = self.client.get("/static/site.css", headers={"Range": "bytes=3-9"})
        self.assertEqual((part.status_code, self.body(part)), (206, whole[3:10]))

    async def test_stylesheet_is_sent_without_warnings(self):
        # As uvicorn runs it. Django warns when it has to adapt a file that streams.
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/static/site.css",
            "query_string": b"",
            "headers": [(b"host", b"localhost")],
        }
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            request = ApplicationCommunicator(application, scope)
            await request.send_input({"type": "http.request"})
            start = await request.receive_output(timeout=10)
            body, more = b"", True
            while more:
                message = await request.receive_output(timeout=10)
                body += message.get("body", b"")
                more = message.get("more_body", False)
            await request.wait(timeout=10)
        self.assertEqual(start["status"], 200)
        self.assertIn(b"body", body)
        self.assertEqual([str(warning.message) for warning in caught], [])
