import ast
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, override_settings

from bunnyarchives import settings as our_settings
from core.models import Change
from core.records import LiveManager
from core.save import SYSTEM, Create, Delete, Purge, Update, save, versions
from core.testing import BunnyTestCase
from people.models import Person, tidy_email
from people.tests.helpers import RIGHT, make_person


class PersonTests(BunnyTestCase):
    def test_is_the_user_model_and_a_record(self):
        self.assertIs(get_user_model(), Person)
        self.assertEqual(Person.kind, "person")
        fields = {field.name for field in Person._meta.fields}
        self.assertNotIn("last_login", fields)  # Django would save it behind the log's back

    def test_stored_as_argon2id(self):
        with override_settings(PASSWORD_HASHERS=our_settings.PASSWORD_HASHERS):
            person = make_person("ada@example.org")
        person.refresh_from_db()
        self.assertTrue(person.password.startswith("argon2$argon2id$"))

    def test_the_log_gets_neither_password_nor_stamp(self):
        person = make_person("ada@example.org")
        lines = Change.objects.filter(record_kind="person", part__in=["password", "sign_in_stamp"])
        self.assertEqual({(line.part, line.before, line.after) for line in lines}, {
            ("password", None, None),
            ("sign_in_stamp", None, None),
        })
        logged = str(list(Change.objects.values()))
        self.assertNotIn(RIGHT, logged)
        self.assertNotIn(person.password, logged)
        self.assertNotIn(person.sign_in_stamp, logged)

    def test_each_person_has_a_stamp_of_their_own(self):
        ada, bea = make_person("ada@example.org"), make_person("bea@example.org")
        self.assertEqual(len(ada.sign_in_stamp), 32)
        self.assertNotEqual(ada.sign_in_stamp, bea.sign_in_stamp)

    def test_two_accounts_cannot_share_an_email(self):
        make_person("ada@example.org")
        with self.assertRaises(IntegrityError) as raised, transaction.atomic():
            make_person("ada@example.org")
        self.assertNotIn("ada@", str(raised.exception))

    def test_any_number_of_accounts_may_have_no_email(self):
        make_person("")
        make_person("")
        self.assertEqual(Person.objects.filter(email="").count(), 2)

    def test_a_name_that_would_be_altered_or_cannot_be_read_is_refused_by_save(self):
        ada = make_person("ada@example.org", name="Ada")
        for name in ("a\r\nb", "Ada\u202e", "\u200b"):
            with self.subTest(ascii(name)):
                for op in (Create(Person(name=name)), Update(ada, {"name": name}, {"name": versions(ada)["name"]})):
                    with self.assertRaises(ValueError) as raised:
                        save(op, by=SYSTEM)
                    self.assertNotIn(name, str(raised.exception))
        self.assertEqual(Person.all_objects.count(), 1)
        self.assertEqual(Person.objects.get().name, "Ada")

    def test_an_email_that_is_not_tidy_is_refused(self):
        for email in ("Ada@example.org", " ada@example.org", "ada@example.org "):
            with self.subTest(email), self.assertRaisesMessage(ValueError, "person.email"):
                save(Create(Person(email=email)), by=SYSTEM)
        self.assertFalse(Person.all_objects.exists())

    def test_capitals_and_spaces_are_tidied(self):
        self.assertEqual(tidy_email(" Ada@Example.org "), "ada@example.org")
        self.assertEqual(tidy_email("\u00a0ADA@example.org\t\n"), "ada@example.org")
        self.assertEqual(tidy_email("jose\u0301@example.org"), "jos\u00e9@example.org")

    def test_neither_name_nor_email_shows_in_a_repr_or_message(self):
        person = make_person("ada@example.org", name="Ada")
        # Exactly, so there is room for neither. A search for "ada" would find it in some IDs.
        shown = f"<Person: person {person.pk}>"
        self.assertEqual(str(person), f"person {person.pk}")
        self.assertEqual(repr(person), shown)
        self.assertEqual(repr(Create(person)), f"Create(record={shown})")
        self.assertEqual(repr(Delete(person)), f"Delete(record={shown})")

    def test_a_deleted_account_is_left_out_of_what_django_uses(self):
        person = make_person("ada@example.org")
        save(Delete(person), by=SYSTEM)
        self.assertIsInstance(Person._default_manager, LiveManager)
        self.assertFalse(Person._default_manager.filter(pk=person.pk).exists())
        self.assertTrue(Person.all_objects.filter(pk=person.pk).exists())

    def test_every_personal_field_can_be_purged(self):
        person = make_person("ada@example.org", name="Ada", must_change_password=True)
        stamp = person.sign_in_stamp
        save(Purge(person, tuple(Person.parts)), by=SYSTEM)
        person.refresh_from_db()
        self.assertEqual(
            (person.name, person.email, person.password, person.must_change_password),
            ("", "", "", False),
        )
        # A new stamp rather than none, so an earlier sign-in can't match again.
        self.assertNotIn(person.sign_in_stamp, ("", stamp))

    def test_name_and_email_are_written_content(self):
        person = make_person("ada@example.org", name="Ada")
        save(
            Update(person, {"name": "Ada B"}, based_on={"name": versions(person)["name"]}),
            by=SYSTEM,
        )
        self.assertEqual(Person.objects.get(pk=person.pk).name, "Ada B")
        line = Change.objects.get(record_id=person.pk, op="create", part="email")
        self.assertEqual(line.after, "ada@example.org")


class CoreImportsTests(SimpleTestCase):
    def test_core_imports_nothing_from_people(self):
        imported = set()
        files = list((Path(settings.BASE_DIR) / "core").rglob("*.py"))
        for path in files:
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    imported.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    imported.add(node.module or "")
        self.assertGreater(len(files), 10)
        self.assertIn("core.records", imported)
        self.assertEqual(
            sorted(name for name in imported if name.split(".")[0] in ("people", "first_run")), []
        )
