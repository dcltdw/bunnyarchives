import io
import re

from django.core.management import CommandError, call_command
from django.test import override_settings

from core.models import Change
from core.testing import BunnyTestCase
from people.models import Person


def dev_person(email):
    output = io.StringIO()
    call_command("dev_person", email, stdout=output)
    return output.getvalue()


@override_settings(DEBUG=True)
class DevPersonTests(BunnyTestCase):
    def test_makes_an_account_and_shows_its_password_once(self):
        output = dev_person(" Ada@Example.org ")
        password = re.search(r"Password \(shown only now\): (\S+)", output)[1]
        person = Person.objects.get()
        self.assertEqual(person.email, "ada@example.org")
        self.assertTrue(person.check_password(password))
        self.assertGreaterEqual(len(password), 16)
        self.assertNotIn(password, str(list(Change.objects.values())))
        self.assertNotIn(person.password, output)
        self.client.post("/sign-in/", {"email": "ada@example.org", "password": password})
        self.assertEqual(self.client.get("/").wsgi_request.user, person)

    def test_each_password_is_different(self):
        first, second = dev_person("ada@example.org"), dev_person("bea@example.org")
        self.assertNotEqual(first, second)

    def test_an_email_that_has_an_account_is_left_alone(self):
        dev_person("ada@example.org")
        before = Person.objects.values().get()
        with self.assertRaisesMessage(CommandError, "already an account") as raised:
            dev_person("ADA@example.org")
        self.assertNotIn("ada", str(raised.exception).lower())
        self.assertEqual(Person.objects.values().get(), before)

    def test_what_is_not_an_email_is_refused_without_quoting_it(self):
        for bad in ("", "  ", "ada-example.org"):
            with self.subTest(bad), self.assertRaisesMessage(CommandError, "email") as raised:
                dev_person(bad)
            self.assertNotIn("ada", str(raised.exception))
        self.assertFalse(Person.all_objects.exists())


class NotOnARealSiteTests(BunnyTestCase):
    def test_refused_unless_debugging(self):
        with self.assertRaisesMessage(CommandError, "BUNNY_DEBUG"):
            dev_person("ada@example.org")
        self.assertFalse(Person.all_objects.exists())
