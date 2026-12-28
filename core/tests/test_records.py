import uuid
from unittest import mock

from django.core.exceptions import ImproperlyConfigured
from django.db import connection, models
from django.test.utils import isolate_apps

from core import records, testing
from core import save as saving
from core.models import Change
from core.records import Part, PartKind, Record, all_kinds
from core.save import Actor, Create, save
from core.testing import BunnyTestCase
from core.tests.models import Note, Sample

ada = Actor(uuid.uuid4())


class RecordTypeTests(BunnyTestCase):
    def test_all_kinds_finds_record_types_by_name(self):
        kinds = all_kinds()
        self.assertEqual((kinds["note"], kinds["sample"]), (Note, Sample))

    def test_two_types_cannot_share_a_name(self):
        with mock.patch.object(Sample, "kind", "note"):
            self.assertRaises(ImproperlyConfigured, all_kinds)

    def test_no_record_type_has_a_manager_that_writes_freely(self):
        for model in (*all_kinds().values(), Change):
            for manager in (*model._meta.managers, model._base_manager):
                with self.subTest(model.__name__, manager=manager.name):
                    self.assertIsInstance(manager.all(), records.GuardedQuerySet)

    @isolate_apps("core")
    def test_a_type_with_its_own_meta_stays_guarded(self):
        class Ordered(Record):
            kind = "ordered"
            parts = {}

            class Meta:
                ordering = ["created_at"]

        self.assertEqual(Ordered._base_manager.name, "all_objects")
        self.assertIsInstance(Ordered._base_manager.all(), records.GuardedQuerySet)

    def test_deleted_records_are_left_out_unless_asked_for(self):
        kept, gone = Note(title="kept"), Note(title="gone")
        save(Create(kept), Create(gone), by=ada)
        sample = Sample(note=gone)
        save(Create(sample), by=ada)
        with testing.unwatched(), connection.cursor() as cursor:
            cursor.execute("UPDATE core_tests_note SET deleted = 1 WHERE id = %s", [gone.pk.hex])
        self.assertEqual(list(Note.objects.all()), [kept])
        self.assertEqual(set(Note.all_objects.all()), {kept, gone})
        # Django's own way of following a link still finds it.
        self.assertEqual(Sample.objects.get(pk=sample.pk).note, gone)
        gone.refresh_from_db()
        self.assertTrue(gone.deleted)

    def test_every_record_type_can_be_logged(self):
        for name, record_type in all_kinds().items():
            with self.subTest(name):
                saving._check_type(record_type)

    @isolate_apps("core")
    def test_field_types_the_log_does_not_support_are_refused(self):
        class Shouting(models.CharField):  # a type of our own could alter what it is given
            def get_prep_value(self, value):
                return value.upper()

        fields = {
            "decimal": models.DecimalField(max_digits=6, decimal_places=2, null=True),
            "float": models.FloatField(null=True),
            "time": models.TimeField(null=True),
            "duration": models.DurationField(null=True),
            "binary": models.BinaryField(null=True),
            "file": models.FileField(null=True),
            "address": models.GenericIPAddressField(null=True),
            "shouting": Shouting(max_length=10, null=True),
            "auto_now": models.DateTimeField(auto_now=True),
            "auto_now_add": models.DateField(auto_now_add=True),
            "db_default": models.IntegerField(db_default=5),
        }
        for name, model_field in fields.items():
            record_type = type(
                f"Unsupported_{name}",
                (Record,),
                {
                    "__module__": __name__,
                    name: model_field,
                    "kind": name,
                    "parts": {name: Part(PartKind.STATE)},
                },
            )
            with self.subTest(name), self.assertRaisesMessage(ValueError, name):
                save(Create(record_type()), by=ada)
        self.assertEqual(Change.objects.count(), 0)

    @isolate_apps("core")
    def test_a_many_to_many_link_is_refused(self):
        class Linked(Record):
            others = models.ManyToManyField("self")

            kind = "linked"
            parts = {"others": Part(PartKind.STATE)}

        with self.assertRaisesMessage(ValueError, "many-to-many"):
            save(Create(Linked()), by=ada)

    @isolate_apps("core")
    def test_a_link_the_database_would_change_by_itself_is_refused(self):
        class Target(Record):
            kind = "target"
            parts = {}

        class Cascading(Record):
            target = models.ForeignKey(Target, models.CASCADE, null=True, related_name="+")

            kind = "cascading"
            parts = {"target": Part(PartKind.STATE)}

        class Nulling(Record):
            target = models.ForeignKey(Target, models.SET_NULL, null=True, related_name="+")

            kind = "nulling"
            parts = {"target": Part(PartKind.STATE)}

        for child in (Cascading, Nulling):
            with self.subTest(child.__name__):
                with self.assertRaisesMessage(ValueError, "on_delete=PROTECT"):
                    save(Create(child()), by=ada)
