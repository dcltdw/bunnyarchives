"""The document pages, for staff and for players."""

import uuid

from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from characters import standing
from characters.tests.helpers import acting, activated, boxes, character, person
from core.grants import give
from core.models import AwaitingMerge
from core.save import SYSTEM, Delete, Update, save, versions
from core.status import COMMITTED, DRAFT, ISSUED, WORKING
from writing import documents
from writing.models import Document, Issuance
from writing.tests.helpers import (
    COMMITTER,
    DELETER,
    EVERYTHING,
    ISSUER,
    STAFF,
    DocumentTestCase,
    address,
    answered,
    committed,
    document,
    former_staff,
    holds,
    issuance,
    issued,
    replaced,
    sent_by,
    stored,
    words,
)

# Every address of one document, and whether a player who holds it may use it.
ADDRESSES = (
    "",
    "edit/",
    "file/",
    "issue/",
    "replace/",
    "share/",
    "commit/",
    "reopen/",
    "take-back/",
    "delete/",
)


class WhoTests(DocumentTestCase):
    def test_who_may_do_what(self):
        robin, = self.players("Robin")
        made = document()
        plain = self.holding(*STAFF, email="plain@example.org")
        committer = self.holding(*COMMITTER, email="c@example.org")
        issuer = self.holding(*ISSUER, email="i@example.org")
        deleter = self.holding(*DELETER, email="d@example.org")
        for client in (plain, committer, issuer, deleter):
            self.assertEqual(client.get(address(made)).status_code, 200)
            self.assertEqual(client.get(address(made, "edit/")).status_code, 200)
            self.assertEqual(client.get("/documents/new/").status_code, 200)
        for client in (plain, issuer, deleter):
            self.assertEqual(client.post(address(made, "commit/")).status_code, 403)
        self.assertEqual(committer.post(address(made, "commit/")).status_code, 200)
        answered(committer, address(made, "commit/"))
        self.assertEqual(stored(made).status, COMMITTED)
        for client in (plain, issuer, deleter):
            self.assertEqual(client.post(address(made, "reopen/")).status_code, 403)
        for client in (plain, committer, deleter):
            self.assertEqual(client.get(address(made, "issue/")).status_code, 403)
            self.assertEqual(client.post(address(made, "issue/")).status_code, 403)
        picked = sent_by(issuer.get(address(made, "issue/"))) | {"character": [str(robin.pk)]}
        answered(issuer, address(made, "issue/"), picked)
        self.assertEqual(stored(made).status, ISSUED)
        taken = {"issuance": str(issuance(made, robin).pk)}
        new = committed("New")
        for client in (plain, committer, deleter):
            self.assertEqual(client.post(address(made, "take-back/"), taken).status_code, 403)
            self.assertEqual(client.get(address(made, "replace/")).status_code, 403)
            self.assertEqual(
                client.post(address(made, "replace/"), {"new": str(new.pk)}).status_code, 403
            )
        for client in (plain, committer, issuer):
            self.assertEqual(client.post(address(made, "delete/")).status_code, 403)
        self.assertEqual(Issuance.objects.count(), 1)
        taken = sent_by(issuer.get(address(made))) | taken
        answered(issuer, address(made, "take-back/"), taken)
        self.assertEqual(holds(robin), [])
        answered(deleter, address(made, "delete/"))
        self.assertTrue(stored(made).deleted)
        # Only a Committer takes it back to Working.
        other = committed("Other")
        self.assertEqual(committer.post(address(other, "reopen/")).status_code, 302)
        self.assertEqual(stored(other).status, WORKING)

    def test_the_tags_are_not_enough_without_staff(self):
        made = committed()
        robin, = self.players("Robin")
        loose = self.holding("Committer", "DocumentIssuer", "DocumentDeleter")
        for then in ADDRESSES:
            with self.subTest(then):
                self.assertEqual(loose.get(address(made, then)).status_code, 404)
        self.assertEqual(loose.get("/documents/new/").status_code, 403)

    def test_a_draft_is_its_owners_alone(self):
        ada = self.holding(*EVERYTHING)
        made = document("Mine alone", status=DRAFT, owner_id=ada.person.pk)
        bea = self.holding(*EVERYTHING, email="bea@example.org")
        self.assertEqual(ada.get(address(made)).status_code, 200)
        self.assertContains(ada.get("/documents/"), "Mine alone")
        for then in ADDRESSES:
            with self.subTest(then):
                self.assertEqual(bea.get(address(made, then)).status_code, 404)
                self.assertEqual(bea.post(address(made, then)).status_code, 404)
        self.assertNotContains(bea.get("/documents/"), "Mine alone")
        # Nor is it its owner's once they are no longer staff.
        former = self.holding(email="former@example.org")
        theirs = document("Left behind", status=DRAFT, owner_id=former.person.pk)
        self.assertEqual(former.get(address(theirs)).status_code, 404)
        self.assertNotContains(former.get("/documents/"), "Left behind")

    def test_signed_out_there_is_nothing(self):
        made = committed()
        for url in ("/documents/", "/documents/new/", address(made), address(made, "file/")):
            with self.subTest(url):
                response = Client().get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/sign-in/", response["Location"])

    def test_a_link_changes_nothing(self):
        robin, = self.players("Robin")
        ada = self.holding(*EVERYTHING)
        made = document()
        for then in ("share/", "commit/", "reopen/", "take-back/", "delete/"):
            with self.subTest(then):
                response = ada.get(address(made, then))
                self.assertRedirects(response, address(made), fetch_redirect_response=False)
        self.assertEqual((stored(made).status, stored(made).deleted), (WORKING, False))


class PlayerTests(DocumentTestCase):
    def setUp(self):
        self.client_ = self.holding(email="ada@example.org")
        self.robin = character(self.client_.person, "Robin")
        self.rowan = character(self.client_.person, "Rowan", standing="speculative")
        self.sam = character(person("sam@example.org", name="Samantha"), "Sam")
        self.author = person("author@example.org", "Staff", name="Wren Writer")

    def test_what_a_player_sees(self):
        ada = self.client_
        mine = issued("For Robin", to=[self.robin, self.sam])
        both = issued("For both", to=[self.robin, self.rowan])
        theirs = issued("For Sam only", to=[self.sam], text="Sam's own words.")
        retired = character(ada.person, "Ash")
        documents.issue(issued("For Ash"), [retired], by=SYSTEM)
        listed = ada.get("/documents/")
        said = words(listed)
        for title in ("For Robin", "For both", "For Ash"):
            self.assertIn(title, said)
        for name in ("Robin", "Rowan", "Ash"):
            self.assertIn(name, said)
        for hidden in ("For Sam only", "Sam", "Samantha", "Wren"):
            self.assertNotIn(hidden, said)
        self.assertNotContains(listed, str(theirs.pk))
        page = ada.get(address(mine))
        self.assertContains(page, "Meet me at the mill.")
        said = words(page)
        self.assertIn("Robin", said)
        for hidden in ("Sam", "Samantha", "Wren", "Issued", "2 "):
            self.assertNotIn(hidden, said)
        self.assertNotContains(page, str(self.sam.pk))
        self.assertNotContains(page, str(issuance(mine, self.robin).pk))
        nowhere = ada.get(f"/documents/{uuid.uuid4()}/")
        for made in (theirs, document("A Working one"), committed("A Committed one")):
            for then in ADDRESSES:
                with self.subTest(made.title, then=then):
                    for method in (ada.get, ada.post):
                        response = method(address(made, then))
                        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            words(ada.get(address(theirs))), words(nowhere), "not as a missing one is"
        )

    def test_a_player_may_not_change_what_they_hold(self):
        made = issued(to=[self.robin])
        for then in ADDRESSES[1:]:
            if then == "file/":
                continue
            with self.subTest(then):
                response = self.client_.post(address(made, then), {"title": "Forged"})
                self.assertIn(response.status_code, (302, 403))
        self.assertEqual(stored(made).title, "A letter")
        self.assertFalse(stored(made).deleted)

    def test_a_player_never_learns_of_an_npc(self):
        # One who was staff, and still owns the NPC.
        give(self.client_.person.pk, tag="Staff", by=SYSTEM)
        npc = character(self.client_.person, "The miller", npc=True)
        former_staff(self.client_.person)
        made = issued("For the miller", to=[npc])
        self.assertNotContains(self.client_.get("/documents/"), "miller")
        self.assertEqual(self.client_.get(address(made)).status_code, 404)
        shared = issued("For two", to=[npc, self.robin])
        self.assertNotContains(self.client_.get(address(shared)), "miller")

    def test_an_owner_who_is_staff_has_their_npcs_documents_listed(self):
        staff = self.holding(*STAFF, email="zed@example.org")
        npc = character(staff.person, "The miller", npc=True)
        issued("For the miller", to=[npc])
        said = words(staff.get("/documents/"))
        yours = said[said.index("Your documents") : said.index("All documents")]
        self.assertIn("The miller", yours)
        self.assertIn("For the miller", yours)

    def test_a_replaced_one_is_gone_and_a_deleted_one_and_one_taken_back(self):
        old = issued("Old", to=[self.robin])
        new = replaced(old, "New")
        said = words(self.client_.get("/documents/"))
        self.assertIn("New", said)
        self.assertNotIn("Old", said)
        for then in ("", "file/"):
            self.assertEqual(self.client_.get(address(old, then)).status_code, 404)
            self.assertEqual(self.client_.get(address(old, then) + "?old=1").status_code, 404)
        page = words(self.client_.get(address(new)))
        for word in ("replace", "Replace", "older", "SUPERSEDED"):
            self.assertNotIn(word, page)
        save(Delete(new), by=SYSTEM)
        self.assertIn("Old", words(self.client_.get("/documents/")))
        self.assertEqual(self.client_.get(address(old)).status_code, 200)
        self.assertEqual(self.client_.get(address(new)).status_code, 404)
        documents.take_back(issuance(old, self.robin), by=SYSTEM)
        self.assertEqual(self.client_.get(address(old)).status_code, 404)
        self.assertIn("None of your characters", words(self.client_.get("/documents/")))


class WritingTests(DocumentTestCase):
    def setUp(self):
        self.ada = self.holding(*STAFF)

    def test_a_new_one_is_a_draft_made_once(self):
        form = boxes(self.ada.get("/documents/new/"))
        sent = form | {"title": "A rumour", "text": "Wolves.\r\nBy the ford."}
        first = self.ada.post("/documents/new/", sent)
        again = self.ada.post("/documents/new/", sent)
        made = Document.objects.get()
        self.assertEqual((made.status, made.owner_id), (DRAFT, self.ada.person.pk))
        self.assertEqual(made.text, "Wolves.\nBy the ford.")
        for response in (first, again):
            self.assertRedirects(response, address(made), fetch_redirect_response=False)
        # With something else in the boxes, as after the Back button, it isn't lost.
        other = self.ada.post("/documents/new/", sent | {"title": "Another"})
        self.assertContains(other, "has been made from this form already")
        self.assertContains(other, 'value="Another"')

    def test_what_is_wrong_is_said_and_what_was_typed_is_kept(self):
        form = boxes(self.ada.get("/documents/new/"))
        response = self.ada.post("/documents/new/", form | {"title": "", "text": "Kept words."})
        self.assertContains(response, "needs a title")
        self.assertContains(response, "Kept words.")
        self.assertEqual(Document.all_objects.count(), 0)

    def test_an_edit_with_no_title_says_that_the_words_have_changed_meanwhile(self):
        made = document(text="One.\nTwo.")
        form = boxes(self.ada.get(address(made, "edit/")))
        save(Update(stored(made), {"text": "Theirs."}, versions(made)), by=SYSTEM)
        # As a browser sends an untouched box of two lines.
        sent = form | {"title": "", "text": "One.\r\nTwo."}
        response = self.ada.post(address(made, "edit/"), sent)
        self.assertContains(response, "needs a title")
        self.assertIn("This document has changed since you opened this form", words(response))
        again = boxes(response)
        self.assertEqual((again["title"], again["text"]), ("", "Theirs."))
        self.ada.post(address(made, "edit/"), again | {"title": "Mine"})
        self.assertEqual((stored(made).title, stored(made).text), ("Mine", "Theirs."))
        self.assertFalse(AwaitingMerge.objects.exists())

    def test_what_was_typed_stays_in_its_box_and_is_still_kept_when_sent_late(self):
        made = document()
        form = boxes(self.ada.get(address(made, "edit/")))
        save(Update(stored(made), {"text": "Theirs."}, versions(made)), by=SYSTEM)
        response = self.ada.post(address(made, "edit/"), form | {"title": "", "text": "Mine."})
        again = boxes(response)
        self.assertEqual(again["text"], "Mine.")
        self.ada.post(address(made, "edit/"), again | {"title": "Titled"})
        self.assertEqual(stored(made).text, "Theirs.")
        self.assertEqual(AwaitingMerge.objects.get(part="text").submitted, "Mine.")

    def test_an_edit_with_no_title_of_an_unchanged_one_says_no_more(self):
        made = document()
        form = boxes(self.ada.get(address(made, "edit/")))
        response = self.ada.post(address(made, "edit/"), form | {"title": ""})
        self.assertNotIn("since you opened this form", words(response))

    def test_an_edit_awaiting_merge_of_a_deleted_one_is_explained_truly(self):
        made = document()
        form = boxes(self.ada.get(address(made, "edit/")))
        save(Delete(made), by=SYSTEM)
        self.ada.post(address(made, "edit/"), form | {"text": "Mine."})
        page = self.ada.get(f"/awaiting-merge/{AwaitingMerge.objects.get().pk}/")
        self.assertIn("There is nothing stored now to compare with.", words(page))
        self.assertNotIn("What is stored now isn't shown", words(page))

    def test_sharing_asks_first(self):
        made = document(status=DRAFT, owner_id=self.ada.person.pk)
        asked = self.ada.post(address(made, "share/"))
        self.assertContains(asked, "All staff can see it")
        self.assertEqual(stored(made).status, DRAFT)
        self.ada.post(address(made, "share/"), sent_by(asked))
        self.assertEqual(stored(made).status, WORKING)

    def test_an_edit_is_saved_and_a_late_one_is_kept(self):
        made = document()
        form = boxes(self.ada.get(address(made, "edit/")))
        save(Update(stored(made), {"text": "Theirs."}, versions(made)), by=SYSTEM)
        response = self.ada.post(address(made, "edit/"), form | {"text": "Mine."})
        self.assertContains(response, "kept for you")
        self.assertContains(response, "Theirs.")
        self.assertEqual(stored(made).text, "Theirs.")
        self.assertEqual(AwaitingMerge.objects.get().submitted, "Mine.")
        item = AwaitingMerge.objects.get()
        shown = self.ada.get(f"/awaiting-merge/{item.pk}/")
        self.assertContains(shown, "Mine.")
        self.assertContains(shown, "Theirs.")
        # An untouched box undoes nobody's change.
        form = boxes(self.ada.get(address(made, "edit/")))
        save(Update(stored(made), {"text": "Newer."}, versions(made)), by=SYSTEM)
        self.ada.post(address(made, "edit/"), form | {"title": "Retitled"})
        self.assertEqual((stored(made).title, stored(made).text), ("Retitled", "Newer."))

    def test_committed_and_issued_are_not_edited(self):
        made = document()
        form = boxes(self.ada.get(address(made, "edit/")))
        documents.commit(made, by=SYSTEM)
        self.assertContains(self.ada.get(address(made, "edit/")), "move it back to Working")
        response = self.ada.post(address(made, "edit/"), form | {"text": "Late words."})
        self.assertContains(response, "A committed document isn&#x27;t changed")
        self.assertContains(response, "Late words.")
        robin, = self.players("Robin")
        documents.issue(made, [robin], by=SYSTEM)
        self.assertContains(self.ada.get(address(made, "edit/")), "An issued document")
        self.assertEqual(stored(made).text, "Meet me at the mill.")

    def test_a_deleted_one_is_not_shown_again_but_an_edit_of_it_is_kept(self):
        made = document()
        form = boxes(self.ada.get(address(made, "edit/")))
        save(Delete(made), by=SYSTEM)
        self.assertEqual(self.ada.get(address(made)).status_code, 404)
        self.assertEqual(self.ada.get(address(made, "edit/")).status_code, 404)
        response = self.ada.post(address(made, "edit/"), form | {"text": "Mine."})
        self.assertContains(response, "kept for you")
        self.assertNotContains(response, "Meet me at the mill.")


class StepTests(DocumentTestCase):
    def setUp(self):
        self.ada = self.holding(*EVERYTHING)
        self.robin, self.sam = self.players("Robin", "Sam")

    def test_commit_is_of_what_was_read(self):
        made = document()
        asked = self.ada.post(address(made, "commit/"))
        self.assertContains(asked, "Meet me at the mill.")
        save(Update(stored(made), {"text": "Unread."}, versions(made)), by=SYSTEM)
        response = self.ada.post(address(made, "commit/"), sent_by(asked))
        self.assertContains(response, "has changed since you were shown it")
        self.assertContains(response, "Unread.")
        self.assertEqual(stored(made).status, WORKING)
        self.ada.post(address(made, "commit/"), sent_by(response))
        self.assertEqual(stored(made).status, COMMITTED)
        again = self.ada.post(address(made, "commit/"), sent_by(response))
        self.assertContains(again, "committed already")

    def test_commit_says_why_not(self):
        made = document(text="")
        response = answered(self.ada, address(made, "commit/"))
        self.assertContains(response, "neither text nor a PDF")

    def test_issue_picks_asks_and_issues(self):
        made = committed()
        approver = person("boss@example.org", "Staff", "CharacterApprover")
        retired = activated(character(person("r@example.org"), "Old Tom"), approver)
        standing.retire(retired, by=acting(retired.owner))
        active = activated(character(person("a@example.org"), "Zara"), approver)
        npc = character(self.ada.person, "The miller", npc=True)
        gone = character(person("g@example.org"), "Gone Girl")
        save(Delete(gone), by=SYSTEM)
        page = self.ada.get(address(made, "issue/"))
        said = words(page)
        self.assertLess(said.index("Zara"), said.index("Old Tom"))
        self.assertLess(said.index("Zara"), said.index("Robin"))
        self.assertIn("The miller (NPC)", said)
        self.assertNotIn("Gone Girl", said)
        sent = sent_by(page) | {"character": [str(self.robin.pk), str(npc.pk)]}
        asked = self.ada.post(address(made, "issue/"), sent)
        said = words(asked)
        for name in ("Robin", "The miller (NPC)"):
            self.assertIn(name, said)
        self.assertNotIn("Zara", said)
        self.assertEqual(Issuance.objects.count(), 0)
        response = self.ada.post(address(made, "issue/"), sent_by(asked))
        self.assertRedirects(response, address(made), fetch_redirect_response=False)
        self.assertEqual([holds(self.robin), holds(npc)], [["A letter"], ["A letter"]])
        self.assertEqual([holds(self.sam), holds(active), holds(retired)], [[], [], []])
        page = self.ada.get(address(made, "issue/"))
        self.assertIn("Has it already", words(page))
        self.assertNotContains(page, f'value="{self.robin.pk}"')

    def test_issue_with_nobody_ticked_says_so_and_whether_it_has_changed(self):
        made = committed()
        sent = sent_by(self.ada.get(address(made, "issue/")))
        response = self.ada.post(address(made, "issue/"), sent)
        self.assertContains(response, "Choose at least one character")
        self.assertNotContains(response, "has changed since")
        documents.reopen(made, by=SYSTEM)
        save(Update(stored(made), {"text": "Unread."}, versions(made)), by=SYSTEM)
        documents.commit(stored(made), by=SYSTEM)
        response = self.ada.post(address(made, "issue/"), sent)
        self.assertContains(response, "Choose at least one character")
        self.assertContains(response, "has changed since you were shown it")
        response = self.ada.post(
            address(made, "issue/"), sent | {"character": [str(self.robin.pk)]}
        )
        self.assertContains(response, "has changed since you were shown it")
        self.assertEqual(Issuance.objects.count(), 0)
        # And the question itself is to what was read.
        asked = self.ada.post(
            address(made, "issue/"),
            sent_by(response) | {"character": [str(self.robin.pk)]},
        )
        documents.reopen(made, by=SYSTEM)
        save(Update(stored(made), {"text": "Newer."}, versions(made)), by=SYSTEM)
        documents.commit(stored(made), by=SYSTEM)
        response = self.ada.post(address(made, "issue/"), sent_by(asked))
        self.assertContains(response, "has changed since you were shown it")
        self.assertEqual(Issuance.objects.count(), 0)

    def test_more_may_be_ticked_than_django_takes_by_itself(self):
        robin = self.robin
        made = committed()
        form = sent_by(self.ada.get(address(made, "issue/")))
        sent = form | {"character": [str(robin.pk)] * 1100}
        asked = self.ada.post(address(made, "issue/"), sent)
        self.assertContains(asked, "Issue this document?")
        response = self.ada.post(address(made, "issue/"), sent_by(asked) | sent)
        self.assertRedirects(response, address(made), fetch_redirect_response=False)
        self.assertEqual(holds(robin), ["A letter"])

    def test_an_uncommitted_one_is_not_offered_to_be_issued(self):
        made = document()
        self.assertContains(self.ada.get(address(made, "issue/")), "has to be committed")
        self.assertNotContains(self.ada.get(address(made)), address(made, "issue/"))

    def test_taking_back(self):
        made = issued(to=[self.robin, self.sam])
        page = self.ada.get(address(made))
        self.assertContains(page, str(issuance(made, self.robin).pk))
        sent = sent_by(page) | {"issuance": str(issuance(made, self.robin).pk)}
        asked = self.ada.post(address(made, "take-back/"), sent)
        self.assertIn("Robin", words(asked))
        self.assertEqual(Issuance.objects.count(), 2)
        self.ada.post(address(made, "take-back/"), sent_by(asked))
        self.assertEqual([holds(self.robin), holds(self.sam)], [[], ["A letter"]])
        again = self.ada.post(address(made, "take-back/"), sent_by(asked))
        self.assertContains(again, "taken back already")

    def test_an_issuance_of_another_document_is_not_taken_back_from_here(self):
        made, other = issued("One", to=[self.robin]), issued("Two", to=[self.robin])
        sent = {"issuance": str(issuance(other, self.robin).pk)}
        self.assertEqual(self.ada.post(address(made, "take-back/"), sent).status_code, 404)
        self.assertEqual(
            self.ada.post(address(made, "take-back/"), {"issuance": "nonsense"}).status_code, 404
        )

    def test_deleting_says_who_loses_it(self):
        made = issued(to=[self.robin, self.sam])
        asked = self.ada.post(address(made, "delete/"))
        self.assertIn("2 characters", words(asked))
        self.assertFalse(stored(made).deleted)
        self.ada.post(address(made, "delete/"), sent_by(asked))
        self.assertTrue(stored(made).deleted)
        self.assertEqual([holds(self.robin), holds(self.sam)], [[], []])

    def test_deleting_the_new_one_gives_the_old_one_back_and_says_so(self):
        old = issued("Old", to=[self.robin])
        new = replaced(old, "New")
        asked = self.ada.post(address(new, "delete/"))
        self.assertIn("“Old” counts again", words(asked))
        response = self.ada.post(address(new, "delete/"), sent_by(asked), follow=True)
        self.assertEqual(response.redirect_chain[-1][0], address(old))
        said = words(response)
        self.assertIn("counts again", said)
        self.assertIn("Old", said)
        self.assertEqual(holds(self.robin), ["Old"])

    def test_replacing(self):
        old = issued("Old", to=[self.robin, self.sam])
        new = committed("New", "Meet me at the ford.")
        document("Not ready")
        page = self.ada.get(address(old, "replace/"))
        said = words(page)
        self.assertIn("New", said)
        self.assertNotIn("Not ready", said)
        sent = sent_by(page) | {"new": str(new.pk)}
        asked = self.ada.post(address(old, "replace/"), sent)
        said = words(asked)
        for each in ("Old", "New", "Meet me at the ford.", "Robin", "Sam"):
            self.assertIn(each, said)
        self.assertEqual(holds(self.robin), ["Old"])
        response = self.ada.post(address(old, "replace/"), sent_by(asked))
        self.assertRedirects(response, address(new), fetch_redirect_response=False)
        self.assertEqual([holds(self.robin), holds(self.sam)], [["New"], ["New"]])
        again = self.ada.post(address(old, "replace/"), sent_by(asked))
        self.assertEqual(again.status_code, 302)
        self.assertEqual(Issuance.objects.count(), 4)

    def test_replacing_is_of_what_was_read(self):
        old = issued("Old", to=[self.robin])
        new = committed("New")
        sent = sent_by(self.ada.get(address(old, "replace/"))) | {"new": str(new.pk)}
        asked = self.ada.post(address(old, "replace/"), sent)
        documents.reopen(new, by=SYSTEM)
        save(Update(stored(new), {"text": "Unread."}, versions(new)), by=SYSTEM)
        documents.commit(stored(new), by=SYSTEM)
        response = self.ada.post(address(old, "replace/"), sent_by(asked))
        self.assertContains(response, "has changed since you were shown it")
        self.assertContains(response, "Unread.")
        self.assertEqual(holds(self.robin), ["Old"])

    def test_replacing_with_nothing_chosen(self):
        old = issued("Old", to=[self.robin])
        committed("New")
        sent = sent_by(self.ada.get(address(old, "replace/")))
        for value in ("", "nonsense", str(uuid.uuid4()), str(old.pk)):
            with self.subTest(value):
                response = self.ada.post(address(old, "replace/"), sent | {"new": value})
                self.assertContains(response, "Choose a committed document")

    def test_a_superseded_one_is_reached_past_a_warning_and_marked(self):
        old = issued("Old", to=[self.robin], text="The old words.")
        new = replaced(old, "New")
        warned = self.ada.get(address(old))
        self.assertContains(warned, "SUPERSEDED")
        self.assertContains(warned, address(new))
        self.assertContains(warned, "?old=1")
        self.assertNotContains(warned, "The old words.")
        page = self.ada.get(address(old) + "?old=1")
        self.assertContains(page, "The old words.")
        self.assertContains(page, 'class="superseded"')
        self.assertContains(page, "SUPERSEDED")
        for then in ("edit/", "issue/", "replace/"):
            self.assertNotContains(page, address(old, then))
        self.assertNotContains(page, 'name="issuance"')
        listed = self.ada.get("/documents/").content.decode()
        before_fold, fold = listed.split("<summary>Superseded", 1)
        self.assertNotIn(address(old), before_fold[before_fold.index("<main>") :])
        self.assertIn(address(old), fold)
        # The new one says what it took the place of.
        self.assertContains(self.ada.get(address(new)), address(old))

    def test_a_superseded_one_can_still_be_deleted(self):
        old = issued("Old", to=[self.robin])
        new = replaced(old, "New")
        self.assertContains(self.ada.get(address(old) + "?old=1"), address(old, "delete/"))
        asked = self.ada.post(address(old, "delete/"))
        self.assertIn("It has been replaced, so no player sees it now.", words(asked))
        response = self.ada.post(address(old, "delete/"), sent_by(asked))
        self.assertRedirects(response, "/documents/", fetch_redirect_response=False)
        self.assertTrue(stored(old).deleted)
        self.assertEqual(holds(self.robin), ["New"])
        # And stays deleted, whatever happens to the one that replaced it.
        save(Delete(stored(new)), by=SYSTEM)
        self.assertEqual(holds(self.robin), [])

    def test_the_commit_button_is_for_a_working_one(self):
        made = issued(to=[self.robin])
        response = self.ada.post(address(made, "commit/"))
        self.assertContains(response, "An issued document is never changed")
        self.assertNotContains(response, "Commit it")

    def test_the_list_and_the_pickers_ask_no_more_of_the_database_as_they_grow(self):
        def asked(url):
            with CaptureQueriesContext(connection) as found:
                self.assertEqual(self.ada.get(url).status_code, 200)
            return len(found)

        made = issued("First", to=[self.robin])
        ready = committed("Ready")
        old = issued("Old", to=[self.robin])
        replaced(old, "Newer")
        urls = [
            "/documents/",
            address(made),
            address(made, "issue/"),
            address(made, "replace/"),
            address(ready, "issue/"),
        ]
        mine = character(self.ada.person, "Mine")
        issued("Of my own", to=[mine])
        before = [asked(url) for url in urls]
        for n in range(8):
            each = character(person(f"more{n}@example.org"), f"More {n}")
            documents.issue(made, [each], by=SYSTEM)
            issued(f"Letter {n}", to=[mine, each])
            committed(f"Waiting {n}")
        self.assertEqual([asked(url) for url in urls], before)
