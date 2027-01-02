"""core.status: the lifecycle of written content (§23)."""

from core.save import SYSTEM, Create, Delete, Refusal, Update, save, versions
from core.status import COMMITTED, DRAFT, ISSUED, WORKING, move
from core.testing import BunnyTestCase
from core.tests.models import Story

STEPS = {DRAFT: {WORKING}, WORKING: {DRAFT, COMMITTED}}


class StatusTests(BunnyTestCase):
    def setUp(self):
        self.story = Story(title="The Heron")
        save(Create(self.story), by=SYSTEM)

    def stored(self):
        return Story.all_objects.get(pk=self.story.pk)

    def test_a_record_starts_as_a_draft(self):
        self.assertEqual(self.stored().status, DRAFT)
        self.assertEqual(
            [value for value, _ in Story._meta.get_field("status").choices],
            [DRAFT, WORKING, COMMITTED, ISSUED],
        )

    def test_only_the_steps_allowed_are_taken(self):
        for to in (COMMITTED, ISSUED):  # not from Draft
            with self.subTest(to), self.assertRaises(Refusal) as refused:
                move(self.story, to, SYSTEM, allowed=STEPS)
            self.assertIn("Draft", str(refused.exception))
        self.assertEqual(self.stored().status, DRAFT)
        done = move(self.story, WORKING, SYSTEM, allowed=STEPS)
        self.assertEqual([change.part for change in done.changes], ["status"])
        self.assertEqual(self.stored().status, WORKING)
        self.assertEqual(self.story.status, WORKING)

    def test_a_move_to_where_it_is_does_nothing(self):
        before = versions(self.story)
        done = move(self.story, DRAFT, SYSTEM, allowed={})
        self.assertEqual(done.changes, ())
        self.assertEqual(versions(self.story), before)

    def test_a_record_that_is_there_already_is_brought_up_to_date(self):
        stale = self.stored()
        move(self.story, WORKING, SYSTEM, allowed=STEPS)
        move(stale, WORKING, SYSTEM, allowed=STEPS)
        self.assertEqual(stale.status, WORKING)

    def test_the_step_is_taken_from_what_is_stored(self):
        """Not from what the caller read a while ago."""
        old = self.stored()
        move(self.story, WORKING, SYSTEM, allowed=STEPS)
        move(self.story, COMMITTED, SYSTEM, allowed=STEPS)
        with self.assertRaises(Refusal):
            move(old, WORKING, SYSTEM, allowed=STEPS)
        self.assertEqual(self.stored().status, COMMITTED)

    def test_a_deleted_record_is_not_moved(self):
        save(Delete(self.story), by=SYSTEM)
        with self.assertRaises(Refusal):
            move(self.story, WORKING, SYSTEM, allowed=STEPS)
        self.assertEqual(self.stored().status, DRAFT)

    def test_the_status_is_saved_like_any_state(self):
        save(Update(self.story, {"status": WORKING}), by=SYSTEM)  # no version needed
        self.assertEqual(self.stored().status, WORKING)
        with self.assertRaises(ValueError):
            save(Update(self.story, {"status": "published"}), by=SYSTEM)
