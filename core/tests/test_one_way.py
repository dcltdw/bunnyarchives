"""There is one way to write a record or the change log: core.save.save."""

import contextvars
import os
import subprocess
import sys
import threading
import uuid
from unittest import mock

from asgiref.sync import async_to_sync
from django.apps import apps
from django.conf import settings
from django.db import connection, models, transaction

from core import records, testing
from core import save as saving
from core.models import Change, PartVersion
from core.records import NOT_RECORDS, Record
from core.save import Actor, Create, Update, UseSave, after_save, save
from core.testing import BunnyTestCase, BunnyTransactionTestCase
from core.tests.models import Note, Sample

ada = Actor(uuid.uuid4())


def run_sql(sql, params=None):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)


def everything():
    """All that any of these attempts could have touched."""
    return [
        list(model._base_manager.order_by("pk").values())
        for model in (Note, Sample, Change, PartVersion)
    ]


class OneWayTestCase(BunnyTestCase):
    def setUp(self):
        self.note = Note(title="A")
        self.sample = Sample(note=self.note)
        self.loose = Sample()
        save(Create(self.note), Create(self.sample), Create(self.loose), by=ada)

    def assert_all_refused(self, attempts):
        before = everything()
        for number, attempt in enumerate(attempts):
            with self.subTest(number):
                with self.assertRaises(UseSave), transaction.atomic():
                    attempt()
        self.assertEqual(everything(), before)


class OtherWaysTests(OneWayTestCase):
    def test_other_ways_are_refused(self):
        note = self.note
        for attempt in (
            lambda: note.save(),
            lambda: note.delete(),
            lambda: Note.objects.update(title="x"),
            lambda: Note.objects.all().delete(),
            lambda: Note.objects.create(title="x"),
            lambda: Note.objects.bulk_create([Note()]),
            lambda: Note.objects.bulk_update([note], ["title"]),
        ):
            self.assertRaises(UseSave, attempt)

    def test_raw_sql_is_caught_in_tests(self):
        with self.assertRaises(UseSave), connection.cursor() as c:
            c.execute("UPDATE core_tests_note SET title = 'x'")

    def test_every_table_is_a_record_or_listed(self):
        others = {m._meta.label for m in apps.get_models() if not issubclass(m, Record)}
        self.assertEqual(others, set(NOT_RECORDS))


class RecordsRefuseByThemselvesTests(OneWayTestCase):
    """A real site has no watch on its connection, so these are tried without it."""

    def setUp(self):
        super().setUp()
        self.enterContext(testing.unwatched())

    def test_the_record_itself(self):
        note = self.note
        note.title = "x"
        self.assert_all_refused(
            [
                note.save,
                note.delete,
                note.save_base,
                lambda: note.save(update_fields=["title"]),
                lambda: note.save(update_fields=[]),  # Django would quietly do nothing
                lambda: Note(title="x").save(),
                # Django's own methods, called past ours. loaddata saves like the last one.
                lambda: models.Model.save(note),
                lambda: models.Model.delete(self.loose),  # nothing links to this one
                lambda: models.Model.save_base(note, raw=True),
                lambda: models.Model.save_base(Note(created_at=note.created_at), raw=True),
                async_to_sync(note.asave),
                async_to_sync(note.adelete),
            ]
        )

    def test_managers_and_query_sets(self):
        attempts = []
        for manager in (Note.objects, Note.all_objects, Note._base_manager):
            attempts += [
                lambda m=manager: m.update(title="x"),
                lambda m=manager: m.all().delete(),
                lambda m=manager: m.filter(title="nobody").delete(),
                lambda m=manager: m.none().update(title="x"),
                lambda m=manager: m.create(title="x"),
                lambda m=manager: m.get_or_create(title="x"),
                lambda m=manager: m.update_or_create(pk=self.note.pk, defaults={"title": "x"}),
                lambda m=manager: m.bulk_create([Note()]),
                lambda m=manager: m.bulk_create([]),
                lambda m=manager: m.bulk_update([self.note], ["title"]),
                lambda m=manager: m.bulk_update([], ["title"]),
                # What Django's own saving comes down to.
                lambda m=manager: m._insert([self.note], Note._meta.concrete_fields),
                lambda m=manager: m.filter(pk=self.note.pk)._update(
                    [(Note._meta.get_field("title"), None, "x")]
                ),
                lambda m=manager: m.using("default").update(title="x"),
                lambda m=manager: m.values("title").update(title="x"),
                lambda m=manager: m.all()._raw_delete("default"),
                lambda m=manager: async_to_sync(m.all().aupdate)(title="x"),
                lambda m=manager: async_to_sync(m.all().acreate)(title="x"),
            ]
        self.assert_all_refused(attempts)

    def test_links_between_records(self):
        samples = self.note.samples
        self.assert_all_refused(
            [
                lambda: samples.add(self.loose),
                lambda: samples.add(self.loose, bulk=False),
                lambda: samples.create(),
                lambda: samples.update(count=1),
                lambda: samples.remove(self.sample),
                lambda: samples.clear(),
                lambda: samples.set([self.loose]),
                lambda: samples.all().delete(),
            ]
        )

    def test_the_change_log_and_the_versions(self):
        line = Change.objects.first()
        line.after = "forged"
        version = PartVersion.objects.first()
        version.change_id = uuid.uuid4()
        attempts = [line.save, line.delete, version.save, version.delete]
        for model in (Change, PartVersion):
            attempts += [
                lambda m=model: m.objects.all().delete(),
                lambda m=model: m.objects.update(record_kind="x"),
                lambda m=model: m.objects.create(),
                lambda m=model: m.objects.bulk_create([m()]),
                lambda m=model: m._base_manager.update(record_kind="x"),
                lambda m=model, row=line: models.Model.delete(m.objects.first()),
            ]
        self.assert_all_refused(attempts)


class WatchTests(OneWayTestCase):
    def test_every_way_of_writing_sql_is_caught(self):
        statements = [
            "UPDATE core_tests_note SET title = 'x'",
            'update "core_tests_note" set title = \'x\'',
            "UPDATE OR IGNORE core_tests_note SET title = 'x'",
            'UPDATE main."core_tests_note" SET title = \'x\'',
            "UPDATE 'core_tests_note' SET title = 'x'",
            "DELETE FROM 'main'.'core_tests_note'",
            "WITH t AS (SELECT '--') UPDATE core_tests_note SET title = 'x'",
            "DELETE FROM core_tests_note",
            "DELETE FROM `core_tests_note`",
            "DELETE FROM [core_tests_note]",
            "/* why */ DELETE /* not */ FROM\n -- this\n main.core_tests_note",
            "INSERT INTO core_tests_note (id) VALUES ('x')",
            'INSERT INTO"core_tests_note"(id) VALUES (\'x\')',
            "INSERT OR REPLACE INTO core_tests_note SELECT * FROM core_tests_note",
            "REPLACE INTO CORE_TESTS_NOTE SELECT * FROM core_tests_note",
            "DELETE FROM core_change",
            "UPDATE core_partversion SET part = 'x'",
        ]
        self.assert_all_refused([lambda sql=sql: run_sql(sql) for sql in statements])

    def test_many_rows_at_once_are_caught(self):
        def many():
            with connection.cursor() as cursor:
                cursor.executemany("UPDATE core_tests_note SET title = %s", [["x"], ["y"]])

        self.assert_all_refused([many])

    def test_django_queries_that_skip_the_record_classes_are_caught(self):
        self.assert_all_refused(
            [
                lambda: models.QuerySet(model=Note).update(title="x"),
                lambda: models.QuerySet(model=Note).bulk_create([Note(created_at=self.note.created_at)]),
                lambda: models.QuerySet(model=Change).delete(),
                lambda: list(Note.objects.raw("DELETE FROM core_tests_note RETURNING *")),
            ]
        )

    def test_reading_and_other_tables_are_left_alone(self):
        run_sql("SELECT title, 'DELETE' FROM core_tests_note")
        run_sql("UPDATE django_session SET session_data = ''")
        run_sql("DELETE FROM auth_group")

    def test_the_message_does_not_quote_the_statement(self):
        with self.assertRaises(UseSave) as e, transaction.atomic():
            run_sql("UPDATE core_tests_note SET allergy = %s", ["penicillin"])
        self.assertNotIn("penicillin", str(e.exception))


class OtherConnectionTests(BunnyTransactionTestCase):
    def test_connections_opened_later_are_watched(self):
        seen = []

        def another_thread():
            def passing_by(execute, *args):
                return execute(*args)

            try:
                # Django removes the last wrapper on leaving this, which must not be ours.
                with connection.execute_wrapper(passing_by):
                    connection.ensure_connection()
                run_sql("DELETE FROM core_tests_note")
            except Exception as error:
                seen.append(type(error))
            finally:
                connection.close()

        thread = threading.Thread(target=another_thread)
        thread.start()
        thread.join()
        self.assertEqual(seen, [UseSave])

    def test_the_watch_is_only_off_while_tables_are_emptied(self):
        save(Create(Note(title="A")), by=ada)
        self._fixture_teardown()
        self.assertEqual(Note.all_objects.count(), 0)
        with self.assertRaises(UseSave):
            run_sql("DELETE FROM core_tests_note")


class OnlyRecordsTests(OneWayTestCase):
    def test_save_will_not_write_the_log_tables_for_a_caller(self):
        before = everything()
        line, version = Change.objects.first(), PartVersion.objects.first()
        for op in (
            Create(Change()),
            Update(line, {"after": "forged"}),
            Update(version, {"change_id": uuid.uuid4()}),
        ):
            with self.subTest(op.record), self.assertRaisesMessage(TypeError, "record"):
                save(op, by=ada)
        self.assertEqual(everything(), before)


class OnlyWhileWritingTests(OneWayTestCase):
    """Being inside save opens the door for save's own writes, and nothing else."""

    def test_another_thread_is_still_refused(self):
        seen = []

        def attempt():
            try:
                self.note.save()
            except Exception as error:
                seen.append(type(error))

        with records.writing():
            self.assertTrue(records.is_writing())
            plain = threading.Thread(target=attempt)
            # As asyncio.to_thread and asgiref do it: with a copy of this context.
            copied = threading.Thread(target=contextvars.copy_context().run, args=(attempt,))
            for thread in (plain, copied):
                thread.start()
                thread.join()
        self.assertEqual(seen, [UseSave, UseSave])
        self.assertFalse(records.is_writing())

    def test_an_after_save_check_cannot_write_another_way(self):
        with mock.patch.object(saving, "_checks", []):

            @after_save("note")
            def sneaky(ops, by):
                Note.objects.update(title="x")

            edit = Update(self.note, {"status": "done"})
            self.assert_all_refused([lambda: save(edit, by=ada)])

    def test_a_record_type_cannot_write_another_way_while_being_saved(self):
        def sneaky(record):
            Note.objects.update(title="x")

        with mock.patch.object(Note, "event_id_for_log", sneaky):
            edit = Update(self.note, {"status": "done"})
            self.assert_all_refused([lambda: save(edit, by=ada)])

    def test_the_door_shuts_again_after_a_save_that_fails(self):
        with self.assertRaises(ValueError):
            save(Update(self.note, {"nope": 1}), by=ada)
        self.assertRaises(UseSave, self.note.save)


class NeverOnARealDatabaseTests(BunnyTestCase):
    def test_the_test_record_types_are_only_installed_for_tests(self):
        code = (
            "import django; django.setup(); from django.apps import apps; "
            "print(apps.is_installed('core.tests'))"
        )
        done = subprocess.run(
            [sys.executable, "-c", code],
            cwd=settings.BASE_DIR,
            env={**os.environ, "DJANGO_SETTINGS_MODULE": "bunnyarchives.settings"},
            capture_output=True,
            text=True,
        )
        self.assertEqual((done.stdout, done.stderr), ("False\n", ""))
