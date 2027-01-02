"""The skill list: who may do what to it, and what may be in it."""

import re
import uuid

from characters import catalog
from characters.models import Skill
from characters.rules import TEXT
from characters.tests.helpers import (
    COMMITTER,
    CREATOR,
    EDITOR,
    SkillTestCase,
    address,
    boxes,
    committed,
    confirmed,
    skill,
    stored,
)
from core.editing import Unreadable, asked_about
from core.save import SYSTEM, Actor, Create, Delete, Refusal, Restore, Update, save, versions
from core.status import COMMITTED, DRAFT, ISSUED, WORKING

TAKEN = "Another skill has this name, or one that differs only in capitals or spacing."
NOT_DIRECTLY = "A committed skill isn't changed directly. Revise it instead."
STATUS_KEPT = "A deleted skill's status isn't changed. Put it back first."
NOT_WRITTEN = "A working copy is committed only by writing its text onto its skill."
by = Actor(uuid.uuid4())


def change(record, **values):
    return Update(record, values, versions(record))


class CatalogTests(SkillTestCase):
    def assert_refused(self, message, *ops):
        with self.assertRaises(Refusal) as refused:
            save(*ops, by=SYSTEM)
        self.assertEqual(str(refused.exception), message)

    def test_who_may_do_what(self):
        # create, edit, delete: CatalogEditor, and CustomSkillCreator for custom ones, never
        # the other. Commit: Committer. Staff read all but other people's Drafts. No page
        # lists custom skills to players.
        player = self.holding(email="cat@example.org")
        staff = self.holding("Staff", email="sam@example.org")
        editor = self.holding(*EDITOR)
        creator = self.holding(*CREATOR, email="bea@example.org")
        committer = self.holding(*COMMITTER, email="col@example.org")

        ordinary, custom = skill("Swimming"), skill("Firewalking", custom=True)
        everyone = (player, staff, editor, creator, committer)

        def codes(send):
            return [send(client).status_code for client in everyone]

        # Create
        new = {"name": "Juggling", "offered": "ordinary"}
        self.assertEqual(codes(lambda c: c.get("/skills/new/")), [403, 403, 200, 200, 403])
        self.assertEqual(editor.post("/skills/new/", new | {"custom": "1"}).status_code, 403)
        self.assertEqual(codes(lambda c: c.post("/skills/new/", new))[:2], [403, 403])
        # Each makes their own kind, without being asked which.
        made = Skill.objects.get(name="Juggling")
        self.assertEqual(
            (made.custom, made.status, made.owner_id), (False, DRAFT, editor.person.pk)
        )
        creator.post("/skills/new/", {"name": "Glassblowing", "offered": "custom"})
        made = Skill.objects.get(name="Glassblowing")
        self.assertEqual((made.custom, made.owner_id), (True, creator.person.pk))
        # Edit
        for record, expected in (
            (ordinary, [403, 403, 200, 403, 403]),
            (custom, [403, 403, 403, 200, 403]),
        ):
            with self.subTest(record.name):
                self.assertEqual(codes(lambda c: c.get(address(record, "edit/"))), expected)
                refused = [403 if code == 403 else None for code in expected]
                for client, no in zip(everyone, refused):
                    if no:
                        for what in ("edit/", "delete/"):
                            posted = client.post(address(record, what), {"confirm": "1"})
                            self.assertEqual(posted.status_code, 403)
                self.assertFalse(stored(record).deleted)
        # Commit
        for client in (player, staff, editor, creator):
            posted = client.post(address(ordinary, "commit/"), {"confirm": "1"})
            self.assertEqual(posted.status_code, 403)
            posted = client.post("/skills/commit/", {"skill": str(custom.pk), "confirm": "1"})
            self.assertEqual(posted.status_code, 403)
        self.assertEqual((stored(ordinary).status, stored(custom).status), (WORKING, WORKING))
        for record in (ordinary, custom):
            confirmed(committer, address(record, "commit/"))
            self.assertEqual(stored(record).status, COMMITTED)
        # Delete
        confirmed(creator, address(custom, "delete/"))
        confirmed(editor, address(ordinary, "delete/"))
        self.assertTrue(stored(custom).deleted and stored(ordinary).deleted)
        # Reading
        draft = skill("Half Written", status=DRAFT, owner_id=editor.person.pk)
        shared = skill("Rope Making")
        secret = committed("Waterwalking", custom=True)
        self.assertEqual(codes(lambda c: c.get(address(draft))), [404, 404, 200, 404, 404])
        self.assertEqual(codes(lambda c: c.get(address(shared))), [404, 200, 200, 200, 200])
        self.assertEqual(codes(lambda c: c.get(address(secret))), [404, 200, 200, 200, 200])
        for client, sees in zip(everyone, (False, True, True, True, True)):
            page = client.get("/skills/").content.decode()
            self.assertEqual("Waterwalking" in page, sees)
            self.assertEqual("Rope Making" in page, sees)
            self.assertEqual("Half Written" in page, client is editor)

    def test_two_skills_cannot_share_a_name(self):
        """By core.names.folded, custom ones too. A deleted skill and a working copy's own
        original don't count."""
        first = committed("Rope Making")
        skill("Firewalking", custom=True)
        skill("Half Written", status=DRAFT)
        for name in ("rope making", "ROPE  MAKING", "Rope\u200b Making", "firewalking",
                     "half written"):
            with self.subTest(name):
                self.assert_refused(TAKEN, Create(Skill(name=name)))
        other = skill("Juggling")
        self.assert_refused(TAKEN, change(other, name="rope making"))
        self.assert_refused(TAKEN, Create(Skill(name="Twin")), Create(Skill(name="twin")))
        copy = catalog.revise(first, by)  # which has its original's name
        save(change(copy, name="Knots"), by=SYSTEM)
        for name in ("Rope Making", "knots"):  # both of the pair hold theirs
            with self.subTest(name):
                self.assert_refused(TAKEN, change(other, name=name))
        save(Delete(other), by=SYSTEM)
        skill("juggling")

    def test_renaming_keeps_the_same_skill(self):
        editor = self.holding(*EDITOR)
        made = skill("Deception")
        form = boxes(editor.get(address(made, "edit/")))
        response = editor.post(address(made, "edit/"), form | {"name": "Subterfuge"})
        self.assertRedirects(response, address(made), fetch_redirect_response=False)
        self.assertEqual(stored(made).name, "Subterfuge")
        self.assertEqual(Skill.all_objects.count(), 1)

    def test_a_committed_skill_stays_in_use_while_it_is_revised(self):
        """Revise; pickable() is unchanged; commit; the original has the new text and the
        same ID."""
        original = committed("Deception", description="Lie well.")
        custom = committed("Firewalking", custom=True)
        copy = catalog.revise(original, by)
        self.assertEqual(
            (copy.revises_id, copy.status, copy.name, copy.description, copy.owner_id),
            (original.pk, WORKING, "Deception", "Lie well.", by.person_id),
        )
        save(change(copy, name="Subterfuge", description="Lie better.", needs_prep=True), by=by)

        def in_use():
            return [(s.pk, s.name, s.description, s.needs_prep) for s in catalog.pickable()]

        self.assertEqual(in_use(), [(original.pk, "Deception", "Lie well.", False)])
        self.assertEqual(stored(original).status, COMMITTED)
        catalog.commit([copy], by)
        self.assertEqual(in_use(), [(original.pk, "Subterfuge", "Lie better.", True)])
        self.assertEqual(stored(original).status, COMMITTED)
        self.assertTrue(stored(copy).deleted)
        self.assertEqual(Skill.objects.count(), 2)
        self.assertEqual(list(catalog.grantable_custom()), [custom])
        self.assertEqual(catalog.commit([copy], by).changes, ())  # pressed again
        # A custom one's copy is custom, and committing it keeps the ID too.
        copy = catalog.revise(custom, by)
        self.assertTrue(copy.custom)
        save(change(copy, description="Hot."), by=by)
        self.assertEqual(catalog.grantable_custom().get().description, "")
        catalog.commit([copy], by)
        self.assertEqual(catalog.grantable_custom().get().description, "Hot.")
        self.assertEqual(catalog.grantable_custom().get().pk, custom.pk)

    def test_there_is_one_working_copy_at_a_time(self):
        original = committed("Deception")
        copy = catalog.revise(original, by)
        self.assertEqual(catalog.revise(original, Actor(uuid.uuid4())).pk, copy.pk)
        self.assertEqual(Skill.objects.count(), 2)
        second = Skill(name="Again", status=WORKING, revises=original)
        self.assert_refused("There is a working copy of this skill already.", Create(second))
        # Discarded, another can be made, and then the first can't come back beside it.
        save(Delete(copy), by=by)
        newer = catalog.revise(original, by)
        self.assertNotEqual(newer.pk, copy.pk)
        self.assert_refused("There is a working copy of this skill already.", Restore(copy))

    def test_only_a_committed_skill_has_a_working_copy(self):
        working = skill("Juggling")
        with self.assertRaises(Refusal):
            catalog.revise(working, by)
        copy = catalog.revise(committed("Deception"), by)
        with self.assertRaises(Refusal):
            catalog.revise(copy, by)
        for wrong, message in (
            ({"revises": working}, "Only a committed skill has a working copy."),
            ({"revises": copy}, "Only a committed skill has a working copy."),
        ):
            with self.subTest(wrong):
                self.assert_refused(message, Create(Skill(name="X1", status=WORKING, **wrong)))
        other = committed("Archery")
        self.assert_refused(
            "A working copy stays Working until it is committed.",
            Create(Skill(name="X2", revises=other)),
        )
        self.assert_refused(
            "A working copy is custom only if its skill is.",
            Create(Skill(name="X3", status=WORKING, custom=True, revises=other)),
        )
        self.assert_refused(
            "A working copy stays Working until it is committed.",
            change(copy, status=COMMITTED),
        )
        self.assert_refused("A working copy stays with its skill.", change(copy, revises=other))

    def test_a_committed_skill_is_not_edited_directly(self):
        made = committed("Deception")
        for values in ({"name": "Lies"}, {"description": "Lie."}, {"needs_prep": True}):
            with self.subTest(values):
                self.assert_refused(NOT_DIRECTLY, change(made, **values))
        for status, message in (
            (WORKING, "A committed skill stays committed. Revise it instead."),
            (DRAFT, "A committed skill stays committed. Revise it instead."),
            (ISSUED, "A skill is never Issued."),
        ):
            with self.subTest(status):
                self.assert_refused(message, change(made, status=status))
        # Deleting its working copy along with a change is not committing it.
        copy = catalog.revise(made, by)
        self.assert_refused(NOT_DIRECTLY, change(made, name="Lies"), Delete(copy))
        # Nor is discarding one that has the same text,
        save(change(copy, name="Lies"), by=SYSTEM)
        self.assert_refused(NOT_DIRECTLY, change(made, name="Lies"), Delete(copy))
        # or committing one whose text is only partly what is written.
        self.assert_refused(
            NOT_DIRECTLY,
            change(made, name="Fibs"),
            change(copy, status=COMMITTED),
            Delete(copy),
        )
        self.assertEqual(stored(made).name, "Deception")
        # Nor is a Draft committed without being shared, or a shared one made a Draft again.
        draft, shared = skill("Juggling", status=DRAFT), skill("Archery")
        self.assert_refused("A Draft is shared before it is committed.",
                            change(draft, status=COMMITTED))
        self.assert_refused("A shared skill can't be made a Draft again.",
                            change(shared, status=DRAFT))

    def test_deleting_in_the_same_save_does_not_let_a_committed_skill_be_changed(self):
        for number, values in enumerate(
            ({"name": "D9"}, {"description": "Lie."}, {"needs_prep": True})
        ):
            with self.subTest(values):
                made = committed(f"Deception {number}")
                self.assert_refused(NOT_DIRECTLY, change(made, **values), Delete(made))
                now = stored(made)
                self.assertEqual(
                    (now.name, now.description, now.needs_prep, now.deleted),
                    (made.name, "", False, False),
                )

    def test_a_deleted_committed_skill_is_not_changed_either(self):
        made = committed("Deception")
        save(Delete(made), by=SYSTEM)
        self.assert_refused(NOT_DIRECTLY, Restore(made), change(made, name="D9"), Delete(made))
        self.assertEqual(stored(made).name, "Deception")

    def test_a_deleted_skills_status_stays_as_it_was(self):
        """Or it would be in use, unasked, once put back."""
        for status, to in ((WORKING, COMMITTED), (DRAFT, WORKING)):
            with self.subTest(status):
                made = skill(f"Juggling {status}", status=status)
                save(Delete(made), by=SYSTEM)
                self.assert_refused(STATUS_KEPT, change(made, status=to))
                self.assert_refused(
                    STATUS_KEPT, Restore(made), change(made, status=to), Delete(made)
                )
                self.assertEqual(stored(made).status, status)
        self.assertEqual(list(catalog.pickable()), [])

    def test_a_copy_is_committed_only_by_writing_its_text(self):
        original = committed("Deception")
        copy = catalog.revise(original, by)
        save(change(copy, description="Lie better."), by=by)
        # In the same save as it goes,
        self.assert_refused(NOT_WRITTEN, change(copy, status=COMMITTED), Delete(copy))
        # or after it was discarded.
        save(Delete(copy), by=by)
        self.assert_refused(STATUS_KEPT, change(copy, status=COMMITTED))
        self.assertEqual((stored(copy).status, stored(original).description), (WORKING, ""))

    def test_committing_takes_what_was_read(self):
        one, two = skill("Juggling"), skill("Archery")

        def read():
            return asked_about((stored(each), TEXT) for each in (one, two))

        seen = read()
        save(change(two, description="Bows."), by=SYSTEM)
        with self.assertRaises(catalog.Changed) as refused:
            catalog.commit([one, two], by, seen=seen)
        self.assertEqual(refused.exception.skills, [two])
        with self.assertRaises(Unreadable):
            catalog.commit([one, two], by, seen="")
        self.assertEqual((stored(one).status, stored(two).status), (WORKING, WORKING))
        catalog.commit([one, two], by, seen=read())
        self.assertEqual((stored(one).status, stored(two).status), (COMMITTED, COMMITTED))

    def test_a_copy_edited_after_it_was_read_is_not_committed(self):
        original = committed("Deception")
        copy = catalog.revise(original, by)
        seen = asked_about([(stored(copy), TEXT)])
        save(change(copy, needs_prep=True), by=by)
        with self.assertRaises(catalog.Changed):
            catalog.commit([copy], by, seen=seen)
        self.assertEqual((stored(original).needs_prep, stored(copy).deleted), (False, False))

    def test_deleting_takes_what_was_read_too(self):
        made = skill("Juggling")

        def read():
            return asked_about([(stored(made), catalog.ASKED_TO_DELETE)])

        seen = read()
        save(change(made, status=COMMITTED), by=SYSTEM)
        with self.assertRaises(catalog.Changed):
            catalog.delete(made, by, seen=seen)
        self.assertFalse(stored(made).deleted)
        seen = read()
        catalog.delete(made, by, seen=seen)
        self.assertTrue(stored(made).deleted)
        with self.assertRaises(Refusal) as refused:  # pressed again, by someone else
            catalog.delete(made, by, seen=seen)
        self.assertEqual(str(refused.exception), "This skill has been deleted.")

    def test_custom_never_changes(self):
        for made, to in ((skill("Juggling"), True), (skill("Firewalking", custom=True), False)):
            with self.subTest(to=to):
                self.assert_refused(
                    "A skill can't be changed to or from a custom one.", change(made, custom=to)
                )
                self.assertIs(stored(made).custom, not to)

    def test_what_a_skill_may_be(self):
        for values, message in (
            ({"name": ""}, "The skill needs a name."),
            ({"name": "  "}, "The skill needs a name."),
            ({"name": " Juggling"}, "The skill's name can't start or end with a space."),
            (
                {"name": "Jugg\nling"},
                "A name can't have tabs, line breaks or other control characters in it.",
            ),
        ):
            with self.subTest(values):
                self.assert_refused(message, Create(Skill(**values)))
        for values in ({"name": "n" * 101}, {"name": "Long", "description": "d" * 2001}):
            with self.subTest(values=list(values)), self.assertRaises(ValueError):
                save(Create(Skill(**values)), by=SYSTEM)
        save(Create(Skill(name="n" * 100, description="d" * 2000)), by=SYSTEM)

    def test_adding_a_list(self):
        """One name a line, blank lines skipped, added as Working. One bad or repeated line:
        nothing is added, and the message says which lines."""
        catalog.add_many("Juggling\r\n\r\n  Rope Making  \n   \nArchery\n", by)
        added = Skill.objects.order_by("name")
        self.assertEqual(
            [(s.name, s.status, s.custom, s.owner_id, s.needs_prep) for s in added],
            [
                (name, WORKING, False, by.person_id, False)
                for name in ("Archery", "Juggling", "Rope Making")
            ],
        )
        committed("Waterwalking", custom=True)
        skill("Half Written", status=DRAFT)
        long = "n" * 101
        for text, message in (
            ("Swimming\njuggling", "Nothing was added. Already a skill's name: line 2."),
            (
                "waterwalking\n\nHalf  written\nSwimming",
                "Nothing was added. Already a skill's name: lines 1 and 3.",
            ),
            (
                "Swimming\nDiving\nswimming\nDIVING\nSwimming ",
                "Nothing was added. Lines 1, 3 and 5 have the same name. "
                "Lines 2 and 4 have the same name.",
            ),
            (f"Swimming\n{long}", "Nothing was added. More than 100 characters: line 2."),
            (
                "Swimming\nDi\tving",
                "Nothing was added. A name can't have tabs, line breaks or other control "
                "characters in it: line 2.",
            ),
            (
                f"{long}\n\nJuggling",
                "Nothing was added. More than 100 characters: line 1. "
                "Already a skill's name: line 3.",
            ),
            (" \n\n", "Nothing was added. Type at least one name, one on each line."),
        ):
            with self.subTest(text=text[:30]):
                with self.assertRaises(Refusal) as refused:
                    catalog.add_many(text, by)
                self.assertEqual(str(refused.exception), message)
        self.assertEqual(Skill.objects.count(), 5)
        saved = catalog.add_many("x" * 100, by)
        self.assertEqual(Skill.objects.count(), 6)
        self.assertTrue(saved.changes)

    def test_a_list_is_200_names_at_most(self):
        """Saving more would hold up everyone else who is saving."""
        names = [f"Skill {number}" for number in range(201)]
        with self.assertRaises(Refusal) as refused:
            catalog.add_many("\n".join(names), by)
        self.assertEqual(
            str(refused.exception),
            "Nothing was added. Add at most 200 names at once: this list has 201.",
        )
        self.assertFalse(Skill.objects.exists())
        catalog.add_many("\n\n".join(names[:200]), by)  # blank lines don't count
        self.assertEqual(Skill.objects.count(), 200)

    def test_several_are_committed_at_once(self):
        one, two = skill("Juggling"), skill("Firewalking", custom=True)
        original = committed("Deception")
        copy = catalog.revise(original, by)
        save(change(copy, name="Subterfuge"), by=by)
        draft = skill("Half Written", status=DRAFT, owner_id=by.person_id)
        with self.assertRaises(Refusal) as refused:
            catalog.commit([one, two, copy, draft], by)
        self.assertEqual(str(refused.exception), "A Draft is shared before it is committed.")
        self.assertEqual((stored(one).status, stored(original).name), (WORKING, "Deception"))
        saved = catalog.commit([one, two, copy, one], by)
        self.assertEqual({change.action_id for change in saved.changes}, {saved.action_id})
        self.assertEqual(
            [s.name for s in catalog.pickable()], ["Juggling", "Subterfuge"]
        )
        self.assertEqual([s.name for s in catalog.grantable_custom()], ["Firewalking"])

    def test_committing_a_copy_of_a_deleted_skill_is_refused(self):
        original = committed("Deception")
        copy = catalog.revise(original, by)
        save(change(copy, description="Lie better."), by=by)
        save(Delete(original), by=by)
        self.assertTrue(stored(copy).deleted)  # it goes with its skill
        with self.assertRaises(Refusal) as refused:
            catalog.commit([copy], by)
        self.assertEqual(
            str(refused.exception), "The skill this is a working copy of has been deleted."
        )
        self.assertEqual(stored(original).description, "")
        save(Restore(original), by=by)  # and comes back with it
        self.assertFalse(stored(copy).deleted)
        catalog.commit([copy], by)
        self.assertEqual(stored(original).description, "Lie better.")

    def test_committing_a_copy_of_a_skill_changed_meanwhile_is_refused(self):
        """A discarded copy that is put back after another was committed would undo that."""
        original = committed("Deception")
        first = catalog.revise(original, by)
        save(change(first, description="The first try."), by=by)
        save(Delete(first), by=by)
        second = catalog.revise(original, by)
        save(change(second, needs_prep=True), by=by)
        catalog.commit([second], by)
        save(Restore(first), by=by)
        with self.assertRaises(Refusal) as refused:
            catalog.commit([first], by)
        self.assertEqual(
            str(refused.exception),
            "The skill has changed since this working copy was made, so committing it would "
            "undo that. Delete this working copy and revise the skill again.",
        )
        now = stored(original)
        self.assertEqual((now.description, now.needs_prep), ("", True))

    def test_a_copy_put_back_with_nothing_committed_since_can_be_committed(self):
        original = committed("Deception")
        first = catalog.revise(original, by)
        save(change(first, description="The first try."), by=by)
        save(Delete(first), by=by)
        save(Restore(first), by=by)
        catalog.commit([first], by)
        self.assertEqual(stored(original).description, "The first try.")

    def test_deleting_and_putting_back(self):
        """Only DeletedContentReader sees deleted ones, with a box that isn't remembered."""
        director = self.holding(*EDITOR, "DeletedContentReader")
        editor = self.holding(*EDITOR, email="bea@example.org")
        made = committed("Deception")
        confirmed(editor, address(made, "delete/"))
        self.assertTrue(stored(made).deleted)
        self.assertEqual(list(catalog.pickable()), [])
        for client in (director, editor):
            self.assertNotContains(client.get("/skills/"), "Deception")
            self.assertEqual(client.get(address(made)).status_code, 404)
        self.assertNotContains(editor.get("/skills/"), "include deleted")
        self.assertNotContains(editor.get("/skills/?deleted=1"), "Deception")
        self.assertEqual(editor.get(address(made) + "?deleted=1").status_code, 404)
        self.assertEqual(editor.post(address(made, "put-back/")).status_code, 403)
        # Seeing it takes one tag and putting it back another: neither is enough alone.
        reader = self.holding("Staff", "DeletedContentReader", email="col@example.org")
        custom_only = self.holding(*CREATOR, "DeletedContentReader", email="dee@example.org")
        for client in (reader, custom_only):
            shown = client.get(address(made) + "?deleted=1")
            self.assertNotContains(shown, address(made, "put-back/"))
            self.assertEqual(client.post(address(made, "put-back/")).status_code, 403)
        box = '<input type="checkbox" name="deleted" value="1">'
        self.assertContains(director.get("/skills/"), box, html=True)
        self.assertContains(director.get("/skills/?deleted=1"), "Deception")
        self.assertNotContains(director.get("/skills/"), "Deception")  # not remembered
        shown = director.get(address(made) + "?deleted=1")
        self.assertContains(shown, address(made, "put-back/"))
        taken = skill("DECEPTION")
        refused = director.post(address(made, "put-back/"))
        self.assertContains(
            refused,
            "Another skill has this name now, so this one can&#x27;t be put back until that "
            "one is renamed.",
        )
        self.assertTrue(stored(made).deleted)
        save(change(taken, name="Lies"), by=SYSTEM)
        response = director.post(address(made, "put-back/"))
        self.assertRedirects(response, address(made), fetch_redirect_response=False)
        self.assertFalse(stored(made).deleted)
        self.assertEqual(list(catalog.pickable()), [made])

    def test_a_committed_copy_cannot_be_put_back_or_seen(self):
        director = self.holding(*EDITOR, "DeletedContentReader")
        copy = catalog.revise(committed("Deception"), by)
        save(change(copy, name="Subterfuge"), by=by)
        catalog.commit([copy], by)
        self.assert_refused(
            "This working copy has been committed, so there is nothing to put back.",
            Restore(copy),
        )
        self.assertEqual(director.get(address(copy) + "?deleted=1").status_code, 404)
        page = director.get("/skills/?deleted=1").content.decode()
        self.assertEqual(len(re.findall(re.escape(f'href="/skills/{copy.pk}/'), page)), 0)

    def test_putting_back_is_refused_if_the_copys_name_is_taken(self):
        original = committed("Deception")
        copy = catalog.revise(original, by)
        save(change(copy, name="Subterfuge"), by=by)
        save(Delete(original), by=by)
        skill("subterfuge")
        self.assert_refused(
            "Another skill has the name of this one's working copy now, so this one can't be "
            "put back until that one is renamed.",
            Restore(original),
        )
