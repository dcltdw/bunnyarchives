"""/up/, which says whether the site is running and can read its database."""

from django.db import OperationalError, connection
from django.test.utils import CaptureQueriesContext

from core.testing import BunnyTestCase


class UpTests(BunnyTestCase):
    def test_it_answers_ok_to_anyone_and_is_never_stored(self):
        response = self.client.get("/up/")
        self.assertEqual((response.status_code, response.content), (200, b"ok"))
        self.assertEqual(response["Content-Type"], "text/plain; charset=utf-8")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response.cookies, {})

    def test_it_reads_one_row_from_the_database(self):
        with CaptureQueriesContext(connection) as queries:
            self.client.get("/up/")
        reads = [q["sql"] for q in queries if "django_migrations" in q["sql"]]
        self.assertEqual(len(reads), 1, queries.captured_queries)
        self.assertIn("LIMIT 1", reads[0])

    def test_it_is_an_error_when_the_database_cannot_be_read(self):
        def broken(execute, sql, params, many, context):
            if "django_migrations" in sql:
                raise OperationalError("disk I/O error")
            return execute(sql, params, many, context)

        self.client.raise_request_exception = False
        with connection.execute_wrapper(broken), self.assertLogs("django.request", "ERROR"):
            response = self.client.get("/up/")
        self.assertEqual(response.status_code, 500)


class NewSiteUpTests(BunnyTestCase):
    set_up_site = False

    def test_a_new_site_is_up_too(self):
        self.assertEqual(self.client.get("/up/").content, b"ok")
