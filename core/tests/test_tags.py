from django.test import SimpleTestCase

from core.tags import NEEDS_SECOND_STEP, TAGS
from core.tests.helpers import names_in, requirements_table


class RegistryTests(SimpleTestCase):
    def test_registry_matches_the_requirements(self):
        rows, _ = requirements_table("Tag Registry")
        names = [names_in(row[0])[0] if "`" in row[0] else row[0] for row in rows]
        self.assertEqual(set(TAGS), set(names))
        self.assertEqual((len(TAGS), len(names)), (39, 39))

    def test_each_tag_is_filed_under_its_name_and_says_what_it_gates(self):
        for name, tag in TAGS.items():
            with self.subTest(name):
                self.assertEqual(tag.name, name)
                self.assertTrue(tag.gates)

    def test_the_limits_the_requirements_put_on_a_tag_are_said(self):
        medical, host = TAGS["MedicalReader"].gates, TAGS["EventHost"].gates
        self.assertIn("severe-allergy", medical)
        self.assertIn("also needs OfflineCopy", medical)
        self.assertIn("also needs MedicalReader", host)

    def test_three_tags_need_a_second_step(self):
        self.assertEqual(NEEDS_SECOND_STEP, {"root", "TagAdmin", "MedicalReader"})
        self.assertLessEqual(NEEDS_SECOND_STEP, set(TAGS))
