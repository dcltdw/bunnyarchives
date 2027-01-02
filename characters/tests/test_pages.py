"""The skill pages: what a player can learn, what is asked first, and saving over each other."""

import html
import re
import uuid

from django.test import Client

from characters import catalog
from characters.models import Skill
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
from core.editing import loaded
from core.grants import give, take_away
from core.models import AwaitingMerge, Grant
from core.save import SYSTEM, Actor, Delete, Update, save, versions
from core.status import COMMITTED, DRAFT, WORKING

by = Actor(uuid.uuid4())
TOKEN = re.compile(r'name="csrfmiddlewaretoken" value="\w+"')
CHANGES = ("edit/", "revise/", "commit/", "share/", "delete/", "put-back/")


def page_of(response):
    return TOKEN.sub("", response.content.decode())


def words(response):
    return " ".join(re.sub(r"<[^>]*>", " ", page_of(response)).split())


def change(record, **values):
    save(Update(record, values, versions(record)), by=SYSTEM)


class HiddenTests(SkillTestCase):
    """A player learns nothing of a skill that isn't in use for players."""

    def setUp(self):
        self.seen = committed("Swimming", description="Float.", needs_prep=True)
        copy = catalog.revise(self.seen, by)
        change(copy, name="Diving", description="Sink.")
        discarded = committed("Gone Art")
        save(Delete(discarded), by=SYSTEM)
        self.hidden = [
            skill("Half Written", status=DRAFT, owner_id=by.person_id),
            skill("Rope Making"),
            committed("Waterwalking", custom=True),
            skill("Firewalking", custom=True),
            copy,
            discarded,
        ]
        self.missing = Skill(pk=uuid.uuid4())
        self.player = self.holding(email="cat@example.org")

    def test_the_list_has_only_what_may_be_picked(self):
        listed = self.player.get("/skills/")
        self.assertContains(listed, "Swimming")
        self.assertContains(listed, "Needs preparation")
        for name in ("Diving", "Half Written", "Rope Making", "Waterwalking", "Firewalking",
                     "Gone Art", "Draft", "Working copy", "Custom", "Not committed",
                     "include deleted", "Add a", "Commit"):
            with self.subTest(name):
                self.assertNotContains(listed, name)
        self.assertNotContains(listed, "<form method=\"post\" action=\"/skills")

    def test_a_skill_in_use_says_nothing_of_its_working_copy_and_offers_nothing(self):
        shown = self.player.get(address(self.seen))
        self.assertContains(shown, "Float.")
        self.assertContains(shown, "Needs preparation")
        above = page_of(shown).split("<footer>")[0]  # the footer says why they may see it
        for name in ("Diving", "Sink.", "working copy", "Committed", "Revise", "Delete"):
            with self.subTest(name):
                self.assertNotIn(name, above)
        for what in CHANGES:
            self.assertNotContains(shown, address(self.seen, what))

    def test_a_hidden_skill_is_answered_as_one_that_never_was(self):
        missing = self.player.get(address(self.missing))
        self.assertContains(missing, "There is nothing at this address.", status_code=404)
        for record in self.hidden:
            for query in ("", "?deleted=1"):
                with self.subTest(name=stored(record).name, query=query):
                    response = self.player.get(address(record) + query)
                    self.assertEqual(response.status_code, 404)
                    self.assertEqual(page_of(response), page_of(missing))

    def test_every_change_is_refused_to_a_player_the_same_for_any_address(self):
        answers = set()
        for record in (self.seen, self.missing, *self.hidden):
            statuses = []
            for what in CHANGES:
                response = self.player.post(address(record, what), {"confirm": "1"})
                statuses.append(response.status_code)
                self.assertEqual(
                    self.player.get(address(record, what)).status_code, 403, what
                )
            response = self.player.post(
                "/skills/commit/", {"skill": str(record.pk), "confirm": "1"}
            )
            statuses.append(response.status_code)
            answers.add(tuple(statuses))
        self.assertEqual(answers, {(403,) * 7})
        self.assertEqual(self.player.get("/skills/add-list/").status_code, 403)
        self.assertEqual(self.player.post("/skills/add-list/", {"names": "x"}).status_code, 403)

    def test_signed_out_is_sent_to_sign_in(self):
        client = Client()
        for response in (
            client.get("/skills/"),
            client.get(address(self.seen)),
            client.get("/skills/new/"),
            client.post("/skills/add-list/", {"names": "x"}),
            *(client.post(address(self.seen, what), {"confirm": "1"}) for what in CHANGES),
        ):
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response["Location"].startswith("/sign-in/?next="))

    def test_an_editor_learns_nothing_of_anothers_draft_or_of_custom_skills_they_cannot_see(self):
        """Without Staff, a CatalogEditor has no business with custom skills."""
        editor = self.holding("CatalogEditor")
        draft, custom = self.hidden[0], self.hidden[2]
        for record in (draft, custom, self.missing):
            for what in ("edit/", "share/", "revise/", "delete/"):
                with self.subTest(what, record=record.pk):
                    response = editor.post(address(record, what), {"confirm": "1"})
                    self.assertEqual(response.status_code, 404)
        self.assertNotContains(editor.get("/skills/"), "Waterwalking")
        self.assertFalse(stored(draft).deleted)

    def test_an_edit_awaiting_merge_shows_no_skill_its_owner_may_no_longer_see(self):
        editor = self.holding(*CREATOR)
        custom = skill("Glassblowing", custom=True)
        form = boxes(editor.get(address(custom, "edit/")))
        change(custom, description="The secret method.")
        editor.post(address(custom, "edit/"), form | {"description": "Mine."})
        item = AwaitingMerge.objects.get()
        # Committed, so that only its being custom keeps it from them.
        catalog.commit([custom], by)
        self.assertContains(editor.get(f"/awaiting-merge/{item.pk}/"), "The secret method.")
        for grant in Grant.objects.filter(person_id=editor.person.pk):
            take_away(grant, by=SYSTEM)
        shown = editor.get(f"/awaiting-merge/{item.pk}/")
        self.assertContains(shown, "Mine.")
        self.assertNotContains(shown, "The secret method.")


class OtherKindTests(SkillTestCase):
    """Staff with the tag for one kind of skill change nothing of the other kind."""

    def test_a_custom_skill_creator_changes_no_ordinary_skill(self):
        self.refused_every_change(custom=False, theirs=CREATOR, right=EDITOR)
        # Nor can they add one: whatever they send, theirs is custom.
        wrong = self.holding(*CREATOR, email="dee@example.org")
        wrong.post("/skills/new/", {"name": "New One", "offered": "custom"})
        self.assertTrue(Skill.objects.get(name="New One").custom)

    def test_a_catalog_editor_changes_no_custom_skill(self):
        self.refused_every_change(custom=True, theirs=EDITOR, right=CREATOR)
        wrong = self.holding(*EDITOR, email="dee@example.org")
        sent = {"name": "New One", "offered": "ordinary", "custom": "1"}
        self.assertEqual(wrong.post("/skills/new/", sent).status_code, 403)
        self.assertFalse(Skill.objects.filter(name="New One").exists())

    def refused_every_change(self, *, custom, theirs, right):
        wrong = self.holding(*theirs, "DeletedContentReader")
        tagged = self.holding(*right, "DeletedContentReader", email="bea@example.org")
        draft = skill("Half Written", status=DRAFT, owner_id=wrong.person.pk, custom=custom)
        working = skill("Rope Making", custom=custom)
        in_use = committed("Deception", custom=custom)
        gone = skill("Juggling", custom=custom)
        save(Delete(gone), by=SYSTEM)

        def everything():
            return [
                (each.name, each.status, each.custom, each.deleted, versions(each))
                for each in Skill.all_objects.order_by("pk")
            ]

        before = everything()
        genuine = {"name": "Other", "state": loaded(stored(working), ("name",))}
        changes = (
            ("share/", draft),
            ("edit/", working),
            ("revise/", in_use),
            ("delete/", working),
            ("delete/", in_use),
            ("put-back/", gone),
        )
        for what, record in changes:
            for sent in ({}, {"confirm": "1"}, genuine):
                with self.subTest(what, record=record.name, sent=list(sent)):
                    self.assertEqual(wrong.post(address(record, what), sent).status_code, 403)
        self.assertEqual(wrong.get(address(working, "edit/")).status_code, 403)
        self.assertEqual(everything(), before)
        for what, record in changes:
            with self.subTest("offered", what=what, record=record.name):
                query = "?deleted=1" if what == "put-back/" else ""
                shown = wrong.get(address(record) + query)
                self.assertEqual(shown.status_code, 200)
                self.assertNotContains(shown, address(record, what))
                if what != "share/":  # the Draft is its owner's alone, and they aren't
                    self.assertContains(tagged.get(address(record) + query), address(record, what))


class AddingTests(SkillTestCase):
    def test_adding_a_skill(self):
        editor = self.holding(*EDITOR)
        form = editor.get("/skills/new/")
        self.assertNotContains(form, 'name="custom"')  # only those who may do both are asked
        typed = {"name": "Juggling", "description": "Three\r\nballs.", "needs_prep": "1"}
        response = editor.post("/skills/new/", boxes(form) | typed)
        made = Skill.objects.get()
        self.assertRedirects(response, address(made), fetch_redirect_response=False)
        self.assertEqual(
            (made.name, made.description, made.needs_prep, made.custom, made.status),
            ("Juggling", "Three\nballs.", True, False, DRAFT),
        )
        shown = editor.get(address(made))
        self.assertContains(shown, "The change was saved.")
        self.assertContains(shown, "Draft: only you can see it.")

    def test_someone_who_may_add_both_kinds_is_asked_which(self):
        client = self.holding("Staff", "CatalogEditor", "CustomSkillCreator")
        self.assertContains(client.get("/skills/new/"), 'name="custom"')
        form = boxes(client.get("/skills/new/"))
        client.post("/skills/new/", form | {"name": "Juggling"})
        client.post("/skills/new/", form | {"name": "Firewalking", "custom": "1"})
        self.assertEqual(
            dict(Skill.objects.values_list("name", "custom")),
            {"Juggling": False, "Firewalking": True},
        )

    def test_what_is_wrong_is_said_and_what_was_typed_is_kept(self):
        editor = self.holding(*EDITOR)
        skill("Waterwalking", status=DRAFT)
        form = boxes(editor.get("/skills/new/"))
        for typed, message in (
            ({"name": ""}, "The skill needs a name."),
            ({"name": "n" * 101}, "Name: 100 characters at most."),
            ({"description": "d" * 2001}, "Description: 2,000 characters at most."),
            (
                {"name": "waterwalking"},
                "Another skill has this name, or one that differs only in capitals or spacing.",
            ),
        ):
            with self.subTest(list(typed)):
                sent = form | {"name": "Juggling", "description": "Balls.", "needs_prep": "1"}
                sent |= typed
                response = editor.post("/skills/new/", sent)
                self.assertContains(response, message)
                self.assertEqual(boxes(response), sent)
        self.assertEqual(Skill.objects.count(), 1)

    def test_losing_a_tag_while_the_form_is_open_asks_again(self):
        """Not saved as the other kind, which couldn't be changed afterwards."""
        both = ("Staff", "CatalogEditor", "CustomSkillCreator")
        for lost, custom, note in (
            ("CatalogEditor", True, "It will be a custom skill"),
            ("CustomSkillCreator", False, "It can now only be a skill that isn't custom."),
        ):
            with self.subTest(lost=lost):
                client = self.holding(*both, email=f"{lost.lower()}@example.org")
                form = boxes(client.get("/skills/new/")) | {"name": f"Lost {lost}"}
                for grant in Grant.objects.filter(person_id=client.person.pk, tag=lost):
                    take_away(grant, by=SYSTEM)
                response = client.post("/skills/new/", form)
                self.assertContains(response, "What you may add has changed since you opened")
                self.assertIn(note, html.unescape(words(response)))
                self.assertFalse(Skill.objects.filter(name=f"Lost {lost}").exists())
                response = client.post("/skills/new/", boxes(response))
                self.assertEqual(response.status_code, 302)
                self.assertIs(Skill.objects.get(name=f"Lost {lost}").custom, custom)

    def test_gaining_a_tag_while_the_form_is_open_asks_again(self):
        client = self.holding(*EDITOR)
        form = boxes(client.get("/skills/new/")) | {"name": "Juggling"}
        give(client.person.pk, by=SYSTEM, tag="CustomSkillCreator")
        response = client.post("/skills/new/", form)
        self.assertContains(response, "What you may add has changed since you opened")
        self.assertContains(response, 'name="custom"')
        self.assertFalse(Skill.objects.exists())

    def test_adding_a_list_on_its_page(self):
        editor = self.holding(*EDITOR)
        self.assertContains(editor.get("/skills/"), "/skills/add-list/")
        self.assertContains(editor.get("/skills/add-list/"), "200 at most")
        response = editor.post("/skills/add-list/", {"names": "Juggling\r\njuggling"})
        self.assertContains(response, "Lines 1 and 2 have the same name.")
        self.assertEqual(boxes(response)["names"].split(), ["Juggling", "juggling"])
        self.assertFalse(Skill.objects.exists())
        response = editor.post("/skills/add-list/", {"names": "Juggling\r\nArchery"})
        self.assertRedirects(response, "/skills/", fetch_redirect_response=False)
        self.assertContains(editor.get("/skills/"), "The change was saved.")
        self.assertEqual(
            list(Skill.objects.values_list("owner_id", "status").distinct()),
            [(editor.person.pk, WORKING)],
        )
        creator = self.holding(*CREATOR, email="bea@example.org")
        self.assertEqual(creator.get("/skills/add-list/").status_code, 403)
        self.assertNotContains(creator.get("/skills/"), "/skills/add-list/")


class StepTests(SkillTestCase):
    """Sharing, committing, revising and deleting, and what each asks first."""

    def setUp(self):
        self.client = self.holding(
            "Staff", "CatalogEditor", "Committer", "DeletedContentReader"
        )

    def test_sharing_asks_first(self):
        made = skill("Juggling", status=DRAFT, owner_id=self.client.person.pk)
        self.assertContains(self.client.get(address(made)), address(made, "share/"))
        self.assertNotContains(self.client.get(address(made)), address(made, "commit/"))
        asked = self.client.post(address(made, "share/"))
        self.assertContains(asked, 'name="confirm"')
        self.assertContains(asked, "it can&#x27;t be made a Draft again")
        self.assertEqual(stored(made).status, DRAFT)
        response = self.client.post(address(made, "share/"), {"confirm": "1"})
        self.assertRedirects(response, address(made), fetch_redirect_response=False)
        self.assertEqual(stored(made).status, WORKING)
        again = self.client.post(address(made, "share/"), {"confirm": "1"})
        self.assertContains(again, "This skill is shared already.")

    def test_committing_one_asks_first(self):
        made = skill("Juggling")
        self.assertContains(self.client.get(address(made)), address(made, "commit/"))
        asked = self.client.post(address(made, "commit/"))
        self.assertContains(asked, "Players see it at once")
        self.assertEqual(stored(made).status, WORKING)
        response = self.client.post(address(made, "commit/"), boxes(asked))
        self.assertRedirects(response, address(made), fetch_redirect_response=False)
        self.assertEqual(stored(made).status, COMMITTED)
        again = self.client.post(address(made, "commit/"), {"confirm": "1"})
        self.assertContains(again, "committed already")

    def test_committing_several_from_the_list(self):
        one, two = skill("Juggling"), skill("Archery")
        draft = skill("Half Written", status=DRAFT, owner_id=self.client.person.pk)
        listed = self.client.get("/skills/")
        ticks = re.findall(r'<input type="checkbox" name="skill" value="([^"]+)"', page_of(listed))
        self.assertEqual(sorted(ticks), sorted([str(one.pk), str(two.pk)]))  # not the Draft
        chosen = {"skill": [str(one.pk), str(two.pk)]}
        asked = self.client.post("/skills/commit/", chosen)
        self.assertContains(asked, "Juggling")
        self.assertContains(asked, "Archery")
        self.assertEqual(asked.content.decode().count('<input type="hidden" name="skill"'), 2)
        self.assertEqual(stored(one).status, WORKING)
        refused = confirmed(
            self.client, "/skills/commit/", {"skill": [str(one.pk), str(draft.pk)]}
        )
        self.assertContains(refused, "A Draft is shared before it is committed.")
        self.assertEqual(stored(one).status, WORKING)
        response = self.client.post("/skills/commit/", boxes(asked) | chosen)
        self.assertRedirects(response, "/skills/", fetch_redirect_response=False)
        self.assertEqual((stored(one).status, stored(two).status), (COMMITTED, COMMITTED))
        self.assertContains(self.client.post("/skills/commit/", {}), "No skill was ticked.")
        for wrong in ("not-an-id", str(uuid.uuid4())):
            response = self.client.post("/skills/commit/", {"skill": wrong})
            self.assertEqual(response.status_code, 404)

    def test_revising_and_committing_the_copy(self):
        made = committed("Deception")
        shown = self.client.get(address(made))
        self.assertContains(shown, address(made, "revise/"))
        self.assertNotContains(shown, address(made, "edit/"))
        response = self.client.post(address(made, "revise/"))
        copy = Skill.objects.get(revises=made)
        self.assertRedirects(response, address(copy, "edit/"), fetch_redirect_response=False)
        self.assertEqual(copy.owner_id, self.client.person.pk)
        shown = self.client.get(address(made))
        self.assertContains(shown, address(copy))
        self.assertNotContains(shown, address(made, "revise/"))
        self.assertContains(self.client.get(address(copy)), "Working copy of")
        self.assertContains(self.client.get("/skills/"), "Working copy")
        form = boxes(self.client.get(address(copy, "edit/")))
        self.client.post(address(copy, "edit/"), form | {"name": "Subterfuge"})
        asked = self.client.post(address(copy, "commit/"))
        self.assertContains(asked, "replaces")
        response = self.client.post(address(copy, "commit/"), boxes(asked))
        self.assertRedirects(response, address(made), fetch_redirect_response=False)
        self.assertEqual(stored(made).name, "Subterfuge")
        self.assertEqual(self.client.get(address(copy)).status_code, 404)
        again = self.client.post(address(copy, "commit/"), {"confirm": "1"})
        self.assertContains(again, "committed already")

    def test_deleting_asks_first_and_says_what_goes(self):
        made = committed("Deception")
        copy = catalog.revise(made, by)
        asked = self.client.post(address(copy, "delete/"))
        self.assertContains(asked, "The skill it is a copy of stays as it is.")
        asked = self.client.post(address(made, "delete/"))
        self.assertContains(asked, 'name="confirm"')
        self.assertContains(asked, "Its working copy is deleted with it")
        self.assertFalse(stored(made).deleted)
        live = self.client.post(address(made, "put-back/"))
        self.assertContains(live, "This skill isn&#x27;t deleted.")
        response = self.client.post(address(made, "delete/"), boxes(asked))
        self.assertRedirects(response, "/skills/", fetch_redirect_response=False)
        self.assertContains(self.client.get("/skills/"), "The change was saved.")
        again = self.client.post(address(made, "delete/"), {"confirm": "1"})
        self.assertContains(again, "This skill has been deleted.")
        self.assertNotContains(again, "Deception")
        for what in ("share/", "revise/", "commit/"):
            with self.subTest(what):
                response = self.client.post(address(made, what), {"confirm": "1"})
                self.assertContains(response, "deleted")
        # The copy that went with it is not listed beside it.
        listed = self.client.get("/skills/?deleted=1")
        self.assertContains(listed, f'href="{address(made)}?deleted=1"')
        self.assertNotContains(listed, str(copy.pk))

    def test_a_link_changes_nothing(self):
        made = skill("Juggling")
        for what in ("revise/", "commit/", "share/", "delete/", "put-back/"):
            with self.subTest(what):
                response = self.client.get(address(made, what))
                self.assertRedirects(response, address(made), fetch_redirect_response=False)
        self.assertRedirects(self.client.get("/skills/commit/"), "/skills/")
        self.assertEqual((stored(made).status, stored(made).deleted), (WORKING, False))

    def test_a_committed_copy_leads_back_to_the_list(self):
        """Its own page is answered as one that never was."""
        copy = catalog.revise(committed("Deception"), by)
        catalog.commit([copy], by)
        for what, sent in (("put-back/", {}), ("commit/", {}), ("commit/", {"confirm": "1"})):
            with self.subTest(what, sent=list(sent)):
                response = self.client.post(address(copy, what), sent)
                self.assertNotContains(response, str(copy.pk))
                self.assertNotContains(response, "deleted=1")  # which is nothing, for a copy

    def test_a_skill_there_never_was(self):
        missing = Skill(pk=uuid.uuid4())
        self.assertEqual(self.client.get(address(missing)).status_code, 404)
        self.assertEqual(self.client.get(address(missing, "edit/")).status_code, 404)
        for what in CHANGES:
            with self.subTest(what):
                response = self.client.post(address(missing, what), {"confirm": "1"})
                self.assertEqual(response.status_code, 404)

    def test_the_custom_ones_are_listed_apart_for_staff(self):
        committed("Swimming")
        committed("Waterwalking", custom=True)
        skill("Rope Making")
        listed = words(self.client.get("/skills/"))
        listed = listed[listed.index("Add a list") :]
        order = ["In use", "Swimming", "Custom skills", "Waterwalking", "Not committed yet",
                 "Rope Making"]
        places = [listed.index(each) for each in order]
        self.assertEqual(places, sorted(places))


class AskedTests(SkillTestCase):
    """Saying yes to committing or deleting is saying it to what the question showed."""

    def setUp(self):
        self.client = self.holding("Staff", "CatalogEditor", "Committer")

    def ask(self, record, what, sent=None):
        response = self.client.post(address(record, what), sent or {})
        self.assertContains(response, 'name="confirm"')
        return response

    def test_a_skill_edited_after_it_was_shown_is_not_committed(self):
        made = skill("Juggling", description="Balls.")
        asked = boxes(self.ask(made, "commit/"))
        change(made, description="Knives.")
        again = self.client.post(address(made, "commit/"), asked)
        self.assertContains(
            again, "This skill has changed since you were asked, so nothing was committed."
        )
        self.assertContains(again, "Knives.")
        self.assertNotContains(again, "Balls.")
        self.assertEqual(stored(made).status, WORKING)
        response = self.client.post(address(made, "commit/"), boxes(again))
        self.assertRedirects(response, address(made), fetch_redirect_response=False)
        self.assertEqual(stored(made).status, COMMITTED)

    def test_one_edited_among_several_commits_none(self):
        one, two = skill("Juggling"), skill("Archery")
        chosen = {"skill": [str(one.pk), str(two.pk)]}
        asked = boxes(self.client.post("/skills/commit/", chosen)) | chosen
        change(two, name="Bows")
        again = self.client.post("/skills/commit/", asked)
        self.assertContains(again, "Changed since you were asked, so nothing was committed: Bows.")
        self.assertEqual(page_of(again).count("This one has changed."), 1)
        self.assertEqual((stored(one).status, stored(two).status), (WORKING, WORKING))
        response = self.client.post("/skills/commit/", boxes(again) | chosen)
        self.assertRedirects(response, "/skills/", fetch_redirect_response=False)
        self.assertEqual((stored(one).status, stored(two).status), (COMMITTED, COMMITTED))

    def test_a_yes_without_what_was_shown_asks_again(self):
        made = skill("Juggling")
        questions = (("commit/", "nothing was committed"), ("delete/", "wasn&#x27;t deleted"))
        for what, done in questions:
            for sent in ({"confirm": "1"}, {"confirm": "1", "seen": "altered"}):
                with self.subTest(what, sent=list(sent)):
                    response = self.client.post(address(made, what), sent)
                    self.assertContains(response, "This question couldn&#x27;t be read")
                    self.assertContains(response, done)
                    self.assertContains(response, 'name="seen"')
        self.assertEqual((stored(made).status, stored(made).deleted), (WORKING, False))

    def test_deleting_a_skill_committed_meanwhile_asks_again(self):
        made = skill("Juggling")
        question = self.ask(made, "delete/")
        self.assertNotContains(question, "players will stop seeing it")
        catalog.commit([made], by)
        again = self.client.post(address(made, "delete/"), boxes(question))
        self.assertContains(
            again, "This skill has changed since you were asked, so it wasn&#x27;t deleted."
        )
        self.assertContains(again, "players will stop seeing it")
        self.assertFalse(stored(made).deleted)
        response = self.client.post(address(made, "delete/"), boxes(again))
        self.assertRedirects(response, "/skills/", fetch_redirect_response=False)
        self.assertTrue(stored(made).deleted)

    def test_deleting_a_skill_edited_meanwhile_asks_again(self):
        made = skill("Juggling")
        question = boxes(self.ask(made, "delete/"))
        change(made, description="Clubs.")
        again = self.client.post(address(made, "delete/"), question)
        self.assertContains(again, "This skill has changed since you were asked")
        self.assertContains(again, "Clubs.")
        self.assertFalse(stored(made).deleted)

    def test_the_question_for_a_skill_in_use_says_who_loses_it(self):
        ordinary, custom = committed("Deception"), committed("Firewalking", custom=True)
        self.assertContains(
            self.ask(ordinary, "delete/"), "It is in use: players will stop seeing it."
        )
        creator = self.holding(*CREATOR, email="bea@example.org")
        asked = creator.post(address(custom, "delete/"))
        self.assertContains(asked, "It is in use: staff can&#x27;t give it once it is deleted.")
        self.assertNotContains(asked, "players will stop seeing it")
        copy = catalog.revise(ordinary, by)  # which isn't in use itself
        self.assertNotContains(self.ask(copy, "delete/"), "It is in use")


class EditTogetherTests(SkillTestCase):
    def setUp(self):
        self.ada = self.holding(*EDITOR)
        self.bea = self.holding(*EDITOR, email="bea@example.org")
        self.made = skill("Juggling", description="Balls.")

    def open_form(self, client, record=None):
        response = client.get(address(record or self.made, "edit/"))
        self.assertEqual(response.status_code, 200)
        return boxes(response)

    def send(self, client, form, record=None, **typed):
        return client.post(address(record or self.made, "edit/"), form | typed)

    def test_two_people_editing_different_boxes_both_save(self):
        one, two = self.open_form(self.ada), self.open_form(self.bea)
        self.send(self.ada, one, needs_prep="1")
        self.send(self.bea, two, description="Clubs.")
        now = stored(self.made)
        self.assertEqual((now.needs_prep, now.description), (True, "Clubs."))

    def test_a_tick_can_be_taken_off(self):
        change(self.made, needs_prep=True)
        form = self.open_form(self.ada)
        del form["needs_prep"]  # as a browser sends a box that isn't ticked
        self.send(self.ada, form)
        self.assertFalse(stored(self.made).needs_prep)

    def test_the_same_box_changed_by_another_is_kept_awaiting_merge(self):
        one, two = self.open_form(self.ada), self.open_form(self.bea)
        self.send(self.ada, one, description="Clubs.")
        response = self.send(self.bea, two, description="Rings.")
        self.assertContains(response, "Skill: description")
        self.assertContains(response, "Clubs.")
        self.assertEqual(stored(self.made).description, "Clubs.")
        self.assertEqual(AwaitingMerge.objects.get().submitted, "Rings.")

    def test_a_kept_tick_is_shown_beside_what_is_stored(self):
        form = self.open_form(self.ada)
        change(self.made, needs_prep=True)
        change(self.made, needs_prep=False)
        self.send(self.ada, form, needs_prep="1")
        item = AwaitingMerge.objects.get()
        shown = words(self.ada.get(f"/awaiting-merge/{item.pk}/"))
        self.assertIn("current false yours true", shown)  # as any tick box is

    def test_nothing_changed_and_a_form_that_cannot_be_read(self):
        form = self.open_form(self.ada)
        before = versions(self.made)
        self.assertContains(self.send(self.ada, form), "You didn&#x27;t change anything.")
        self.assertEqual(versions(self.made), before)
        response = self.send(self.ada, form, state="altered", name="Other")
        self.assertContains(response, "This form couldn&#x27;t be read")
        self.assertEqual(boxes(response)["name"], "Juggling")
        form["state"] = loaded(stored(self.made), ("name",))
        response = self.send(self.ada, form, name="Other")
        self.assertContains(response, "This form couldn&#x27;t be read")
        self.assertEqual(stored(self.made).name, "Juggling")

    def test_a_refused_save_keeps_what_was_typed_and_shows_the_rest_as_stored(self):
        skill("Archery")
        form = self.open_form(self.ada)
        change(self.made, description="Clubs.")
        response = self.send(self.ada, form, name="archery")
        self.assertContains(response, "Another skill has this name")
        self.assertContains(response, "This skill has changed since you opened this form")
        shown = boxes(response)
        self.assertEqual((shown["name"], shown["description"]), ("archery", "Clubs."))
        response = self.send(self.ada, shown, name="Juggling Three")
        self.assertRedirects(response, address(self.made), fetch_redirect_response=False)
        now = stored(self.made)
        self.assertEqual((now.name, now.description), ("Juggling Three", "Clubs."))
        self.assertFalse(AwaitingMerge.objects.exists())

    def test_a_skill_committed_while_the_form_was_open(self):
        form = self.open_form(self.ada)
        catalog.commit([self.made], by)
        message = "A committed skill isn&#x27;t changed directly. Revise it instead."
        response = self.send(self.ada, form, description="Clubs.")
        self.assertContains(response, message)
        self.assertEqual(boxes(response)["description"], "Clubs.")  # to copy from
        self.assertEqual(stored(self.made).description, "Balls.")
        for response in (self.send(self.ada, form), self.ada.get(address(self.made, "edit/"))):
            self.assertContains(response, message)
            self.assertNotContains(response, "<textarea")

    def test_a_working_copy_committed_while_the_form_was_open(self):
        original = committed("Deception")
        copy = catalog.revise(original, by)
        form = self.open_form(self.ada, copy)
        change(copy, needs_prep=True)
        catalog.commit([copy], by)
        response = self.send(self.ada, form, copy, description="Lie better.")
        self.assertContains(response, "Skill: description")
        item = AwaitingMerge.objects.get()
        self.assertEqual(item.submitted, "Lie better.")
        shown = self.ada.get(f"/awaiting-merge/{item.pk}/")
        self.assertContains(shown, "There is nothing stored now to compare with.")
        self.assertNotContains(shown, "What is stored now isn")
        self.assertEqual(stored(original).description, "")
        response = self.send(self.ada, form, copy)
        self.assertContains(response, "This skill has been deleted.")

    def test_a_deleted_skills_form_shows_nothing_of_it(self):
        form = self.open_form(self.ada)
        save(Delete(self.made), by=SYSTEM)
        self.assertEqual(self.ada.get(address(self.made, "edit/")).status_code, 404)
        for typed in ({}, {"state": "altered"}):
            response = self.send(self.ada, form, **typed)
            self.assertContains(response, "This skill has been deleted.")
            self.assertNotContains(response, "Balls.")

    def test_a_committer_without_an_editing_tag_changes_nothing(self):
        committer = self.holding(*COMMITTER, email="col@example.org")
        self.assertNotContains(committer.get(address(self.made)), address(self.made, "edit/"))
        self.assertEqual(committer.get(address(self.made, "edit/")).status_code, 403)
