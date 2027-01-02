"""The pages of characters: who sees what, approval, and what a player never learns."""

import html
import re
import uuid
from random import Random
from unittest import mock
from urllib.parse import urlencode

from django.core import signing
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from characters import sheets
from characters.models import Character, HeldSkill, StaffNotes
from characters.tests.helpers import (
    SkillTestCase,
    acting,
    approved,
    boxes,
    character,
    committed,
    holding,
    names,
    skill_cap,
    submitted,
)
from core.access import Viewer, refused_reading
from core.merge import save_or_keep
from core.models import AwaitingMerge, RootLogEntry
from core.policies import change
from core.save import SYSTEM, Actor, Delete, Refusal, Restore, Update, save, versions
from core.status import COMMITTED
from mail.models import Email

TOKEN = re.compile(r'name="csrfmiddlewaretoken" value="\w+"')
SIGNED = re.compile(r'name="(state|seen)" value="([^"]*)"')
UNDER = ("", "edit/", "skills/", "staff-notes/", "approval/", "submit/", "delete/")
NOTE = "Secretly the miller's heir."
LIST = "/characters/"


def address(record, then=""):
    return f"/characters/{record.pk}/{then}"


def page_of(response):
    return TOKEN.sub("", response.content.decode())


def words(response):
    """What the page says, its header and footer aside."""
    page = page_of(response)
    main = page[page.find("<main") : page.find("</main>")]
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", main)).split())


def stored(record):
    return Character.all_objects.get(pk=record.pk)


def set_(record, **values):
    record = type(record).all_objects.get(pk=record.pk)
    save(Update(record, values, versions(record)), by=SYSTEM)


def notes_of(made):
    return StaffNotes.all_objects.get(character=made)


def without_signatures(response):
    """The page with what is signed taken out, and what it signed, to compare two by."""
    page = page_of(response)
    signed = [_signed_part(name, value) for name, value in SIGNED.findall(page)]
    return response.status_code, SIGNED.sub(r'name="\1"', page), signed


def _signed_part(name, value):
    """What a signed box holds. Of a new character's, whom it is for: the ID is new each time."""
    if name == "seen":
        return signing.loads(value, salt="core.editing.asked")
    try:
        return signing.loads(value, salt="core.editing")
    except signing.BadSignature:
        person, _ = signing.loads(value, salt="characters.new")
        return person


class SheetPageTestCase(SkillTestCase):
    def setUp(self):
        self.player = self.holding(email="cat@example.org")
        self.other = self.holding(email="dee@example.org")
        self.staff = self.holding("Staff", email="sam@example.org")
        self.giver = self.holding("Staff", "CustomSkillCreator", email="gil@example.org")
        self.approver = self.holding("Staff", "CharacterApprover", email="abe@example.org")
        self.mine = character(self.player.person, "Robin", background="Born by the river.")
        self.swimming = committed("Swimming", description="Float and kick.")
        self.climbing = committed("Climbing")
        self.juggling = committed("Juggling")
        self.fire = committed("Firewalking", custom=True, description="Walk on coals.")

    def pick(self, client, skill, on=None):
        sent = {"action": "add", "skill": str(skill.pk)}
        return client.post(address(on or self.mine, "skills/"), sent)

    def approval_form(self, client=None, on=None):
        """The approver's page, and what its buttons send."""
        shown = (client or self.approver).get(address(on or self.mine, "approval/"))
        self.assertEqual(shown.status_code, 200)
        return shown, {"seen": boxes(shown)["seen"]}

    def submit_form(self, client=None, on=None):
        """What the Submit button on the sheet sends."""
        shown = (client or self.player).get(address(on or self.mine))
        return {"seen": boxes(shown)["seen"]}

    def submit(self, client=None, on=None):
        url = address(on or self.mine, "submit/")
        return (client or self.player).post(url, self.submit_form(client, on))

    def answer(self, answer, client=None, on=None, **more):
        _, form = self.approval_form(client, on)
        sent = form | {"answer": answer} | more
        return (client or self.approver).post(address(on or self.mine, "approval/"), sent)


class WhoMayTests(SheetPageTestCase):
    def test_who_may_do_what(self):
        submitted(self.mine)
        for client, allowed in (
            (self.player, {"", "edit/", "skills/", "delete/"}),
            (self.staff, {"", "edit/", "skills/", "staff-notes/", "delete/"}),
            (self.approver, {"", "edit/", "skills/", "staff-notes/", "approval/", "delete/"}),
        ):
            for then in ("", "edit/", "skills/", "staff-notes/", "approval/", "delete/"):
                with self.subTest(who=client.person.name, then=then):
                    # Nothing is changed: delete/ only asks.
                    response = (client.post if then == "delete/" else client.get)(
                        address(self.mine, then)
                    )
                    if then in allowed:
                        self.assertEqual(response.status_code, 200)
                    elif then == "staff-notes/":
                        self.assertEqual(response.status_code, 404)
                    else:
                        self.assertEqual(response.status_code, 403)
        self.assertFalse(stored(self.mine).deleted)

    def test_another_players_character_is_answered_as_one_that_never_was(self):
        """The same 404 for every address under it, asked or sent. CharacterApprover alone,
        without Staff, sees no more.
        """
        submitted(self.mine)
        tagged = self.holding("CharacterApprover", email="eve@example.org")
        missing = Character(pk=uuid.uuid4())
        sent = {"confirm": "1", "action": "add", "skill": str(self.swimming.pk), "name": "Mine"}
        before = (versions(self.mine), HeldSkill.all_objects.count(), Email.objects.count())
        for client in (self.other, tagged):
            nothing = client.get(address(missing))
            self.assertContains(nothing, "There is nothing at this address.", status_code=404)
            for then in UNDER:
                for method in (client.get, lambda url: client.post(url, sent)):
                    for record in (self.mine, missing):
                        with self.subTest(who=client.person.name, then=then, pk=record.pk):
                            response = method(address(record, then))
                            self.assertEqual(response.status_code, 404)
                            self.assertEqual(page_of(response), page_of(nothing))
            self.assertNotContains(client.get(LIST), "Robin")
        after = (versions(self.mine), HeldSkill.all_objects.count(), Email.objects.count())
        self.assertEqual(after, before)
        self.assertFalse(stored(self.mine).deleted)

    def test_signed_out_is_sent_to_sign_in(self):
        client = Client()
        missing = Character(pk=uuid.uuid4())
        under = [address(r, t) for r in (self.mine, missing) for t in UNDER]
        for url in (LIST, f"{LIST}new/", *under):
            for response in (client.get(url), client.post(url, {"confirm": "1"})):
                with self.subTest(url):
                    self.assertEqual(response.status_code, 302)
                    self.assertTrue(response["Location"].startswith("/sign-in/?next="))

    def test_only_its_player_submits_it(self):
        for client in (self.staff, self.approver):
            self.assertEqual(client.post(address(self.mine, "submit/")).status_code, 403)
            self.assertNotContains(client.get(address(self.mine)), address(self.mine, "submit/"))
        self.assertEqual(stored(self.mine).approval, "not_submitted")
        # Opening the address changes nothing.
        self.assertRedirects(self.player.get(address(self.mine, "submit/")), address(self.mine))
        self.assertEqual(stored(self.mine).approval, "not_submitted")

    def test_only_custom_skill_creator_gives_a_custom_skill(self):
        for client in (self.player, self.staff):
            with self.subTest(client.person.name):
                shown = client.get(address(self.mine, "skills/"))
                self.assertNotContains(shown, "Firewalking")
                self.assertNotContains(shown, str(self.fire.pk))
                refused = self.pick(client, self.fire)
                self.assertContains(
                    refused, "That skill isn&#x27;t on the list, so it wasn&#x27;t added."
                )
                self.assertNotContains(refused, "Firewalking")
        self.assertEqual(names(self.mine), [])
        self.assertContains(self.giver.get(address(self.mine, "skills/")), "Give a custom skill")
        self.assertRedirects(self.pick(self.giver, self.fire), address(self.mine, "skills/"))
        self.assertEqual(names(self.mine), ["Firewalking"])

    def test_an_approver_may_approve_their_own(self):
        """§6 asks for no second approver."""
        own = submitted(character(self.approver.person, "Ash"))
        self.assertRedirects(self.answer("approve", on=own), address(own))
        self.assertEqual(stored(own).approval, "approved")

    def test_the_footer_says_why_a_player_sees_their_sheet(self):
        self.assertContains(self.player.get(address(self.mine)), "because it is yours")
        self.assertContains(self.staff.get(address(self.mine)), "because you hold Staff")


class ApprovalPageTests(SheetPageTestCase):
    def test_approval_from_start_to_finish(self):
        link = f"http://localhost:8000{address(self.mine)}"
        shown = self.player.get(address(self.mine))
        self.assertIn("Approval: Not submitted", words(shown))
        self.assertContains(shown, "Submit for approval")
        self.assertRedirects(self.submit(), address(self.mine))
        shown = self.player.get(address(self.mine))
        self.assertIn("Approval: Awaiting approval", words(shown))
        self.assertNotContains(shown, address(self.mine, "submit/"))
        self.assertContains(
            self.approver.get(address(self.mine)), address(self.mine, "approval/")
        )
        self.assertFalse(Email.objects.exists())

        response = self.answer("changes", wanted="Say which river.")
        self.assertRedirects(response, address(self.mine))
        shown = self.player.get(address(self.mine))
        self.assertIn("Approval: Changes requested", words(shown))
        self.assertIn("Say which river.", words(shown))
        self.assertContains(shown, "Submit again")
        email = Email.objects.get()
        self.assertEqual(
            (email.kind, email.to, email.person_id),
            ("character-changes", "cat@example.org", self.player.person.pk),
        )
        self.assertIn("Robin", email.body)
        self.assertIn(link, email.body)
        self.assertNotIn("river.", email.body + email.subject)

        self.submit()
        self.assertNotIn("Say which river.", words(self.player.get(address(self.mine))))
        Email.objects.all().delete()
        self.assertRedirects(self.answer("approve"), address(self.mine))
        shown = self.player.get(address(self.mine))
        self.assertIn("Approval: Approved", words(shown))
        self.assertNotContains(shown, address(self.mine, "submit/"))
        email = Email.objects.get()
        self.assertEqual((email.kind, email.to), ("character-approved", "cat@example.org"))
        self.assertIn("Robin", email.body)
        self.assertIn(link, email.body)

    def test_the_approver_reads_the_sheet_and_its_skills(self):
        self.pick(self.player, self.swimming)
        self.pick(self.giver, self.fire)
        set_(self.mine, pronouns="they/them", notes="Afraid of dogs.", long_term_goals="A boat.")
        set_(notes_of(self.mine), text=NOTE)
        submitted(self.mine)
        shown, form = self.approval_form()
        for each in (
            "Robin", "Cat", "they/them", "Born by the river.", "Afraid of dogs.", "A boat.",
            "Swimming", "Float and kick.", "Firewalking", "Walk on coals.",
        ):
            self.assertIn(each, words(shown))
        # Of the staff notes it is shown nothing, and signs nothing.
        self.assertNotContains(shown, "heir")
        self.assertNotIn("heir", str(signing.loads(form["seen"], salt="core.editing.asked")))

    def test_what_is_approved_is_what_was_read(self):
        submitted(self.mine)
        _, form = self.approval_form()
        self.pick(self.player, self.juggling)
        set_(self.mine, background="Born on a barge.")
        for answer in ("approve", "changes"):
            with self.subTest(answer):
                response = self.approver.post(
                    address(self.mine, "approval/"),
                    form | {"answer": answer, "wanted": "A year, please."},
                )
                self.assertContains(
                    response,
                    "This character has changed since you were shown it, so nothing was done.",
                )
                self.assertIn("Born on a barge.", words(response))
                self.assertIn("Juggling", words(response))
                self.assertEqual(stored(self.mine).approval, "awaiting")
        self.assertFalse(Email.objects.exists())
        # What was typed is still in its box, and the page now carries what it shows.
        self.assertContains(response, "A year, please.")
        again = {"seen": boxes(response)["seen"], "answer": "approve"}
        response = self.approver.post(address(self.mine, "approval/"), again)
        self.assertRedirects(response, address(self.mine))

    def test_an_altered_page_approves_nothing(self):
        submitted(self.mine)
        _, form = self.approval_form()
        for seen in ("", form["seen"] + "x"):
            response = self.approver.post(
                address(self.mine, "approval/"), {"seen": seen, "answer": "approve"}
            )
            self.assertContains(response, "This page couldn&#x27;t be read, so nothing was done.")
        self.assertEqual(stored(self.mine).approval, "awaiting")

    def test_changes_have_to_be_said_and_not_too_long(self):
        submitted(self.mine)
        for wanted, message in (
            ("", "Say what should be changed."),
            ("n" * 2001, "What should be changed: 2,000 characters at most."),
        ):
            response = self.answer("changes", wanted=wanted)
            self.assertContains(response, message)
        self.assertEqual(stored(self.mine).approval, "awaiting")

    def test_a_page_shown_again_says_that_the_sheet_has_changed_since_it_was_read(self):
        # It is signed as it is now, so the next press would approve it: say so first.
        news = "This character has changed since you were shown it, so nothing was done."
        submitted(self.mine)
        _, form = self.approval_form()
        url = address(self.mine, "approval/")
        too_long = {"answer": "changes", "wanted": "n" * 2001}
        # Nothing has changed yet, so nothing says it has.
        response = self.approver.post(url, form | too_long)
        self.assertNotContains(response, news)
        set_(self.mine, background="Born on a barge.")
        self.pick(self.player, self.juggling)
        response = self.approver.post(url, form | too_long)
        self.assertContains(response, news)
        self.assertContains(response, "2,000 characters at most.")
        self.assertContains(response, "n" * 2001)
        self.assertIn("Born on a barge.", words(response))

    def test_a_refused_answer_to_a_changed_sheet_says_that_it_changed(self):
        submitted(self.mine)
        _, form = self.approval_form()

        def change_then_refuse(*args, **kwargs):
            set_(self.mine, background="Born on a barge.")
            raise Refusal("No, not that.")

        for answer, named in (("approve", "approve"), ("changes", "ask_for_changes")):
            with self.subTest(answer), mock.patch.object(sheets, named, change_then_refuse):
                set_(self.mine, background=f"Before {answer}.")
                _, form = self.approval_form()
                response = self.approver.post(
                    address(self.mine, "approval/"),
                    form | {"answer": answer, "wanted": "A year, please."},
                )
                self.assertContains(response, "No, not that.")
                self.assertContains(
                    response, "This character has changed since you were shown it"
                )

    def test_a_page_that_cannot_be_compared_is_not_passed_off_as_unchanged(self):
        submitted(self.mine)
        _, form = self.approval_form()
        url = address(self.mine, "approval/")
        for seen in (None, "", form["seen"] + "x"):
            sent = {"answer": "changes", "wanted": "n" * 2001}
            if seen is not None:
                sent["seen"] = seen
            with self.subTest(seen):
                response = self.approver.post(url, sent)
                self.assertContains(response, "This page couldn&#x27;t be read")
                self.assertContains(response, "2,000 characters at most.")

    def test_a_submit_from_an_old_tab_does_not_wipe_what_is_asked(self):
        url = address(self.mine, "submit/")
        asked = "An approver has asked for changes since you were shown this page"
        before = self.submit_form()
        self.assertRedirects(self.player.post(url, before), address(self.mine))
        # Pressed twice, which is no mistake.
        self.assertRedirects(self.player.post(url, before), address(self.mine))
        self.answer("changes", wanted="Say which river.")
        # The tab from before it was submitted, and then one from before the second asking.
        self.assertContains(self.player.post(url, before), asked)
        again = self.submit_form()
        self.player.post(url, again)
        self.answer("changes", wanted="And which year.")
        response = self.player.post(url, again)
        self.assertContains(response, asked)
        self.assertContains(response, f'href="{address(self.mine)}"')
        found = stored(self.mine)
        self.assertEqual(
            (found.approval, found.changes_wanted), ("changes_requested", "And which year.")
        )
        self.assertRedirects(self.submit(), address(self.mine))
        self.assertEqual(stored(self.mine).approval, "awaiting")

    def test_a_submit_that_does_not_say_what_was_shown_does_nothing(self):
        form = self.submit_form()
        for sent in ({}, {"seen": ""}, {"seen": form["seen"] + "x"}):
            with self.subTest(sent):
                response = self.player.post(address(self.mine, "submit/"), sent)
                self.assertContains(response, "This page couldn&#x27;t be read")
        self.assertEqual(stored(self.mine).approval, "not_submitted")

    def test_nothing_goes_back_for_approval(self):
        approved(self.mine, self.approver.person)
        Email.objects.all().delete()
        form = boxes(self.player.get(address(self.mine, "edit/")))
        typed = {name: f"New {name}" for name in sheets.SHEET}
        self.assertRedirects(
            self.player.post(address(self.mine, "edit/"), form | typed), address(self.mine)
        )
        self.assertRedirects(self.pick(self.player, self.juggling), address(self.mine, "skills/"))
        found = stored(self.mine)
        self.assertEqual({name: getattr(found, name) for name in sheets.SHEET}, typed)
        self.assertEqual(found.approval, "approved")
        shown = self.player.get(address(self.mine))
        self.assertIn("Approval: Approved", words(shown))
        self.assertNotContains(shown, address(self.mine, "submit/"))
        self.assertFalse(Email.objects.exists())

    def test_approval_cannot_be_undone_or_repeated(self):
        submitted(self.mine)
        _, form = self.approval_form()
        self.answer("approve")
        at = stored(self.mine).approved_at
        already = "This character has been approved already."
        for response in (
            self.approver.post(address(self.mine, "approval/"), form | {"answer": "approve"}),
            self.approver.post(
                address(self.mine, "approval/"),
                form | {"answer": "changes", "wanted": "More."},
            ),
            self.approver.get(address(self.mine, "approval/")),
            self.player.post(address(self.mine, "submit/")),
        ):
            self.assertContains(response, already)
        found = stored(self.mine)
        self.assertEqual((found.approval, found.approved_at), ("approved", at))
        self.assertEqual(Email.objects.count(), 1)

    def test_one_not_submitted_has_nothing_to_answer(self):
        self.assertContains(
            self.approver.get(address(self.mine, "approval/")),
            "This character isn&#x27;t waiting for approval.",
        )
        shown = self.approver.get(address(self.mine))
        self.assertNotContains(shown, address(self.mine, "approval/"))

    def test_the_largest_sheet_can_be_saved_and_approved(self):
        """Every box full of characters that take the most room and don't pack small, sent as a
        browser sends a form: none is refused for its size.
        """
        random = Random(1)

        def full(length):
            return "".join(chr(random.randrange(0x1F400, 0x1F600)) for _ in range(length))

        def send(client, url, form):
            kind = "application/x-www-form-urlencoded"
            return client.post(url, urlencode(form), content_type=kind)

        edit = address(self.mine, "edit/")
        typed = {
            "name": full(200),
            "pronouns": full(100),
            "background": full(20_000),
            "long_term_goals": full(5000),
            "short_term_goals": full(5000),
            "notes": full(20_000),
        }
        form = boxes(self.player.get(edit)) | typed
        self.assertRedirects(send(self.player, edit, form), address(self.mine))
        # Again, with the state now holding a full sheet too.
        form = boxes(self.player.get(edit)) | {name: full(len(typed[name])) for name in typed}
        self.assertRedirects(send(self.player, edit, form), address(self.mine))
        submitted(self.mine)
        _, signed = self.approval_form()
        sent = signed | {"answer": "approve"}
        self.assertRedirects(
            send(self.approver, address(self.mine, "approval/"), sent), address(self.mine)
        )


class StaffNotesTests(SheetPageTestCase):
    def write(self, client, text, form=None):
        form = form or boxes(client.get(address(self.mine, "staff-notes/")))
        return client.post(address(self.mine, "staff-notes/"), form | {"text": text})

    def test_staff_write_them(self):
        shown = self.staff.get(address(self.mine, "staff-notes/"))
        self.assertContains(shown, "Only staff see these.")
        self.assertRedirects(self.write(self.staff, NOTE), address(self.mine, "staff-notes/"))
        self.assertEqual(notes_of(self.mine).text, NOTE)
        self.assertContains(self.approver.get(address(self.mine, "staff-notes/")), "heir")
        self.assertContains(self.write(self.staff, NOTE), "You didn&#x27;t change anything.")
        self.assertRedirects(self.write(self.staff, ""), address(self.mine, "staff-notes/"))
        self.assertEqual(notes_of(self.mine).text, "")
        self.assertContains(self.write(self.staff, "n" * 20_001), "20,000 characters at most.")

    def test_staff_read_them_on_a_character_of_their_own(self):
        own = character(self.staff.person, "Ash")
        set_(notes_of(own), text=NOTE)
        self.assertContains(self.staff.get(address(own, "staff-notes/")), "heir")

    def test_the_sheet_does_not_show_them_even_to_staff(self):
        set_(notes_of(self.mine), text=NOTE)
        for then in ("", "edit/", "skills/"):
            shown = self.staff.get(address(self.mine, then))
            self.assertNotContains(shown, "heir")
        self.assertContains(self.staff.get(address(self.mine)), address(self.mine, "staff-notes/"))

    def test_two_staff_writing_at_once_keeps_the_second_as_awaiting_merge(self):
        form = boxes(self.giver.get(address(self.mine, "staff-notes/")))
        self.write(self.staff, "First in.")
        response = self.write(self.giver, "Second in.", form)
        self.assertContains(response, "none of your change was applied")
        item = AwaitingMerge.objects.get()
        self.assertEqual((item.owner_id, item.submitted), (self.giver.person.pk, "Second in."))
        self.assertEqual(notes_of(self.mine).text, "First in.")
        # Only whoever wrote it is told: the player learns nothing.
        self.assertEqual([email.to for email in Email.objects.all()], ["gil@example.org"])
        shown = self.giver.get(f"/awaiting-merge/{item.pk}/")
        self.assertContains(shown, "First in.")
        for client in (self.player, self.other):
            self.assertEqual(client.get(f"/awaiting-merge/{item.pk}/").status_code, 403)
            self.assertNotContains(client.get("/awaiting-merge/"), str(item.pk))

    def test_the_root_log_names_them_without_a_word_of_them(self):
        """Its lines are never deleted, and its reading tag may be a player's own (§15)."""
        root = Actor(self.staff.person.pk, root_mode=True)
        made = Character(owner=self.player.person, name="Ash")
        sheets.create(made, by=root)
        notes = notes_of(made)
        for text in (NOTE, "Owes the miller money."):
            save(Update(notes, {"text": text}, versions(notes)), by=root)
        # An edit that lost to another, made in root mode, is kept and logged too.
        stale = versions(notes)
        save(Update(notes, {"text": "Ran away."}, stale), by=root)
        save_or_keep(Update(notes, {"text": "Came back."}, stale), by=root)
        delete_and_restore = (Delete(made), Restore(made))
        for each in delete_and_restore:
            save(each, by=root)
        lines = RootLogEntry.objects.filter(record_kind="staff_notes")
        self.assertTrue(lines.filter(part="text").exists())
        for line in lines.filter(part__in=("text", "character")):
            self.assertEqual((line.before, line.after), (None, None), line.part)
        reader = self.holding("RootLogReader", email="ros@example.org")
        shown = reader.get("/root-log/")
        # That a record of staff notes changed may be seen, with no value naming the character.
        text = words(shown)
        self.assertIn(f"staff notes {notes.pk}, text", text)
        for secret in ("Secretly", "miller", "Ran away", "Came back"):  # "heir" is in "their"
            self.assertNotIn(secret, text)
        entries = re.findall(r"<li>.*?</li>", page_of(shown), re.S)
        of_notes = [each for each in entries if "staff notes" in each]
        self.assertTrue(of_notes)
        for each in of_notes:
            self.assertNotIn(str(made.pk), each)
        self.assertIn("confidential notes", text)  # which the page says it keeps no values of

    def test_who_reads_the_audit_trail_without_staff_may_not_read_them(self):
        set_(notes_of(self.mine), text=NOTE)
        auditor = self.holding("AuditReader", email="ros@example.org")
        viewer = Viewer(
            auditor.person.pk, frozenset({"AuditReader"}), frozenset({"AuditReader"}), False
        )
        notes = notes_of(self.mine)
        for part in ("text", "character"):
            self.assertIsNotNone(refused_reading(viewer, "staff_notes", part, notes), part)
        self.assertEqual(auditor.get(address(self.mine, "staff-notes/")).status_code, 404)
        self.assertEqual(auditor.get("/root-log/").status_code, 403)

    def test_a_player_never_learns_of_staff_notes(self):
        """Nothing a player is shown or sent differs between a character with notes and one
        without, nor mentions them.
        """
        self.pick(self.player, self.swimming)
        self.player.get(address(self.mine))  # which says, once, that the change was saved
        missing = Character(pk=uuid.uuid4())

        def everything():
            shown = [
                self.player.get(address(self.mine)),
                self.player.get(address(self.mine, "edit/")),
                self.player.get(address(self.mine, "skills/")),
                self.player.post(address(self.mine, "delete/")),
                self.player.get(LIST),
                self.player.get(f"{LIST}new/"),
                self.player.get("/awaiting-merge/"),
                self.player.get(address(self.mine, "staff-notes/")),
                self.player.post(address(self.mine, "staff-notes/"), {"text": "x", "state": "x"}),
                self.player.head(address(self.mine, "staff-notes/")),
            ]
            for response in shown:
                page = response.content.decode().lower()
                self.assertNotIn("staff note", page)
                self.assertNotIn("staff-note", page)
                self.assertNotIn("heir", page)
            # Nor does their address say more than one with nothing at it.
            for response in shown[-3:]:
                self.assertEqual(response.status_code, 404)
            self.assertEqual(
                page_of(shown[-3]), page_of(self.player.get(address(missing, "staff-notes/")))
            )
            return [without_signatures(response) for response in shown]

        without = everything()
        self.assertContains(self.player.get(address(self.mine)), "Robin")
        self.write(self.staff, NOTE)
        self.assertEqual(notes_of(self.mine).text, NOTE)
        self.assertEqual(everything(), without)

    def test_notes_are_in_no_email_or_edit_awaiting_merge_of_the_players(self):
        set_(notes_of(self.mine), text=NOTE)
        form = boxes(self.player.get(address(self.mine, "edit/")))
        # Staff change the notes and the sheet while the player has the form open.
        staff_form = boxes(self.staff.get(address(self.mine, "edit/")))
        self.staff.post(address(self.mine, "edit/"), staff_form | {"background": "Changed."})
        self.write(self.staff, NOTE + " Twice.")
        response = self.player.post(address(self.mine, "edit/"), form | {"background": "Mine."})
        self.assertContains(response, "none of your change was applied")
        item = AwaitingMerge.objects.get()
        shown = self.player.get(f"/awaiting-merge/{item.pk}/")
        self.assertContains(shown, "Changed.")
        for page in (response, shown, self.player.get("/awaiting-merge/")):
            self.assertNotContains(page, "heir")
            self.assertNotIn("staff note", page.content.decode().lower())
        submitted(self.mine)
        self.answer("changes", wanted="More.")
        submitted(self.mine)
        self.answer("approve")
        self.assertEqual(Email.objects.count(), 3)
        for email in Email.objects.all():
            self.assertNotIn("heir", email.subject + email.body)
            self.assertNotIn("note", (email.subject + email.body).lower())

    def test_a_change_to_the_notes_alone_is_no_conflict_for_the_player(self):
        form = boxes(self.player.get(address(self.mine, "edit/")))
        self.write(self.staff, NOTE)
        self.assertRedirects(
            self.player.post(address(self.mine, "edit/"), form | {"background": "Mine."}),
            address(self.mine),
        )


class NewAndEditTests(SheetPageTestCase):
    def new_form(self, client):
        return boxes(client.get(f"{LIST}new/"))

    def new_character(self, client, typed, form=None):
        """Fill in the form to make a character, or one loaded before, and send it."""
        return client.post(f"{LIST}new/", (form or self.new_form(client)) | typed)

    def mine_are(self, client):
        found = Character.all_objects.filter(owner=client.person)
        return sorted(found.values_list("name", flat=True))

    def test_the_form_sent_twice_makes_one_character(self):
        self.new_character(self.player, {"name": "Two"})
        form = self.new_form(self.player)
        typed = {"name": " Three ", "background": "A long\r\nstory."}  # the last the cap allows
        first = self.new_character(self.player, typed, form)
        second = self.new_character(self.player, typed, form)
        made = Character.objects.get(name="Three")
        for response in (first, second):
            self.assertRedirects(response, address(made), fetch_redirect_response=False)
        self.assertEqual(self.mine_are(self.player), ["Robin", "Three", "Two"])
        self.assertEqual(StaffNotes.all_objects.filter(character=made).count(), 1)

    def test_the_form_sent_again_with_other_things_typed_keeps_them(self):
        """As after the Back button. Nothing is lost, and nothing of the first is changed."""
        form = self.new_form(self.other)
        self.new_character(self.other, {"name": "Wren", "background": "First."}, form)
        response = self.new_character(
            self.other, {"name": "Ash", "background": "Second."}, form
        )
        self.assertContains(response, "A character has been made from this form already")
        self.assertEqual(boxes(response)["background"], "Second.")
        self.assertEqual(self.mine_are(self.other), ["Wren"])
        self.assertEqual(Character.objects.get(name="Wren").background, "First.")
        # Sent once more, from the page that said so, it is a second character.
        self.new_character(self.other, {}, boxes(response))
        self.assertEqual(self.mine_are(self.other), ["Ash", "Wren"])

    def test_the_form_sent_again_after_the_character_is_deleted_makes_nothing(self):
        form = self.new_form(self.other)
        self.new_character(self.other, {"name": "Wren"}, form)
        sheets.delete(Character.objects.get(name="Wren"), by=acting(self.other.person))
        response = self.new_character(self.other, {"name": "Wren"}, form)
        self.assertContains(response, "This character has been deleted.")
        self.assertEqual(Character.objects.filter(owner=self.other.person).count(), 0)

    def test_what_was_typed_is_kept_when_the_character_made_has_been_deleted(self):
        form = self.new_form(self.other)
        self.new_character(self.other, {"name": "Wren"}, form)
        sheets.delete(Character.objects.get(name="Wren"), by=acting(self.other.person))
        typed = {"name": "Ash", "background": "Typed after going back."}
        response = self.new_character(self.other, typed, form)
        self.assertContains(response, "The character made from this form has been deleted")
        self.assertEqual(boxes(response)["background"], "Typed after going back.")
        self.assertFalse(Character.objects.filter(owner=self.other.person).exists())
        # Sent once more, from the page that said so, it is made.
        self.new_character(self.other, {}, boxes(response))
        self.assertEqual(Character.objects.get(owner=self.other.person).name, "Ash")

    def test_another_persons_form_opens_and_changes_nothing(self):
        theirs = self.new_form(self.other)
        # Before they have sent it, and after.
        for when in ("before", "after"):
            with self.subTest(when):
                response = self.new_character(self.player, {"name": "Taken"}, theirs)
                self.assertContains(response, "This form couldn&#x27;t be read")
                self.assertEqual(boxes(response)["name"], "Taken")
                self.assertEqual(self.mine_are(self.player), ["Robin"])
                if when == "before":
                    self.new_character(self.other, {"name": "Wren"}, theirs)
        self.assertEqual(self.mine_are(self.other), ["Wren"])

    def test_a_form_without_what_it_was_given_makes_nothing(self):
        form = self.new_form(self.other)
        # The last is an ID alone, as someone would put in who hadn't been given one.
        altered = form["state"] + "x"
        for sent in ({}, {"state": ""}, {"state": altered}, {"state": str(self.mine.pk)}):
            with self.subTest(sent):
                response = self.other.post(f"{LIST}new/", {"name": "Wren"} | sent)
                self.assertContains(response, "This form couldn&#x27;t be read")
        self.assertEqual(self.mine_are(self.other), [])
        self.assertEqual(stored(self.mine).name, "Robin")

    def test_making_a_character(self):
        form = boxes(self.other.get(f"{LIST}new/"))
        typed = {"name": "  Wren  ", "pronouns": "she/her", "background": "One\r\nTwo"}
        response = self.other.post(f"{LIST}new/", form | typed)
        made = Character.objects.get(name="Wren")
        self.assertRedirects(response, address(made), fetch_redirect_response=False)
        self.assertEqual(
            (made.owner_id, made.npc, made.approval, made.standing, made.background),
            (self.other.person.pk, False, "not_submitted", "speculative", "One\nTwo"),
        )
        self.assertEqual(notes_of(made).text, "")
        shown = self.other.get(address(made))
        self.assertContains(shown, "The change was saved.")
        self.assertIn("Player: Dee", words(shown))
        self.assertIn("Pronouns: she/her", words(shown))

    def test_what_is_wrong_is_said_and_what_was_typed_is_kept(self):
        for typed, message in (
            ({"name": ""}, "The character needs a name."),
            ({"name": "n" * 201}, "Name: 200 characters at most."),
            ({"background": "b" * 20_001}, "Background: 20,000 characters at most."),
            ({"long_term_goals": "g" * 5001}, "Long-term goals: 5,000 characters at most."),
            ({"notes": "n" * 20_001}, "Open notes: 20,000 characters at most."),
            ({"name": "Wr\u202een"}, "turn the direction of writing round."),
        ):
            with self.subTest(list(typed)):
                sent = {"name": "Wren", "short_term_goals": "Find a boat."} | typed
                response = self.new_character(self.other, sent)
                self.assertContains(response, message)
                self.assertContains(response, "Find a boat.")
        self.assertFalse(Character.objects.filter(owner=self.other.person).exists())

    def test_an_edit_with_no_name_says_that_the_sheet_has_changed_meanwhile(self):
        theirs = boxes(self.staff.get(address(self.mine, "edit/")))
        self.staff.post(address(self.mine, "edit/"), theirs | {"background": "One.\nTwo."})
        form = boxes(self.player.get(address(self.mine, "edit/")))
        theirs = boxes(self.staff.get(address(self.mine, "edit/")))
        self.staff.post(address(self.mine, "edit/"), theirs | {"background": "Staff's."})
        # As a browser sends an untouched box of two lines.
        sent = form | {"name": "", "background": "One.\r\nTwo."}
        response = self.player.post(address(self.mine, "edit/"), sent)
        self.assertContains(response, "The character needs a name.")
        self.assertContains(response, "This sheet has changed since you opened this form")
        again = boxes(response)
        self.assertEqual((again["name"], again["background"]), ("", "Staff's."))
        self.player.post(address(self.mine, "edit/"), again | {"name": "Wren"})
        found = stored(self.mine)
        self.assertEqual((found.name, found.background), ("Wren", "Staff's."))
        self.assertFalse(AwaitingMerge.objects.exists())

    def test_what_was_typed_there_is_still_kept_as_awaiting_merge_when_sent_late(self):
        form = boxes(self.player.get(address(self.mine, "edit/")))
        theirs = boxes(self.staff.get(address(self.mine, "edit/")))
        self.staff.post(address(self.mine, "edit/"), theirs | {"background": "Staff's."})
        sent = form | {"name": "", "background": "Mine."}
        again = boxes(self.player.post(address(self.mine, "edit/"), sent))
        self.assertEqual(again["background"], "Mine.")
        self.player.post(address(self.mine, "edit/"), again | {"name": "Wren"})
        self.assertEqual(stored(self.mine).background, "Staff's.")
        self.assertEqual(AwaitingMerge.objects.get(part="background").submitted, "Mine.")

    def test_an_edit_with_no_name_of_an_unchanged_sheet_says_no_more(self):
        form = boxes(self.player.get(address(self.mine, "edit/")))
        response = self.player.post(address(self.mine, "edit/"), form | {"name": ""})
        self.assertNotContains(response, "since you opened this form")

    def test_no_more_speculative_characters_than_the_policy_allows(self):
        for name in ("Two", "Three"):
            self.new_character(self.player, {"name": name})
        response = self.new_character(self.player, {"name": "Four", "background": "Kept."})
        self.assertContains(
            response, "A player can have 3 speculative characters at most, so no new one was made."
        )
        self.assertContains(response, "Kept.")
        self.assertEqual(Character.objects.filter(owner=self.player.person).count(), 3)

    def test_two_people_editing_one_box(self):
        form = boxes(self.player.get(address(self.mine, "edit/")))
        theirs = boxes(self.staff.get(address(self.mine, "edit/")))
        self.staff.post(address(self.mine, "edit/"), theirs | {"background": "Staff's."})
        response = self.player.post(address(self.mine, "edit/"), form | {"background": "Mine."})
        self.assertContains(response, "none of your change was applied")
        self.assertContains(response, "Staff&#x27;s.")
        self.assertNotContains(response, "Sam")  # nor is it said who
        item = AwaitingMerge.objects.get()
        self.assertEqual((item.owner_id, item.part), (self.player.person.pk, "background"))
        self.assertContains(self.player.get(f"/awaiting-merge/{item.pk}/"), "Mine.")
        # An untouched box undoes nobody's change.
        self.player.post(address(self.mine, "edit/"), form | {"pronouns": "they/them"})
        found = stored(self.mine)
        self.assertEqual((found.background, found.pronouns), ("Staff's.", "they/them"))

    def test_the_page_that_keeps_an_edit_works_out_no_skills(self):
        """It shows what was written, and none of the skills or the flag over them."""
        form = boxes(self.staff.get(address(self.mine, "edit/")))
        set_(self.mine, background="Theirs.")
        unused = mock.Mock(side_effect=AssertionError("worked out, and not shown"))
        with mock.patch.multiple(
            "characters.views.characters", skill_rows=unused, over_cap=unused
        ):
            response = self.staff.post(
                address(self.mine, "edit/"), form | {"background": "Mine."}
            )
        self.assertContains(response, "none of your change was applied")
        self.assertIn("Theirs.", words(response))

    def test_the_form_says_what_is_wrong(self):
        form = boxes(self.player.get(address(self.mine, "edit/")))
        for sent, message in (
            (form, "You didn&#x27;t change anything."),
            (form | {"state": "x", "name": "Wren"}, "This form couldn&#x27;t be read"),
            (form | {"name": "   "}, "The character needs a name."),
            (form | {"name": "Wr\u202een"}, "turn the direction of writing round."),
        ):
            with self.subTest(message):
                self.assertContains(self.player.post(address(self.mine, "edit/"), sent), message)
        self.assertEqual(stored(self.mine).name, "Robin")

    def test_an_edit_of_a_character_deleted_meanwhile_is_kept(self):
        form = boxes(self.player.get(address(self.mine, "edit/")))
        sheets.delete(self.mine, by=acting(self.player.person))
        response = self.player.post(address(self.mine, "edit/"), form | {"background": "Mine."})
        self.assertContains(response, "none of your change was applied")
        self.assertNotContains(response, "Born by the river.")
        self.assertEqual(AwaitingMerge.objects.get().submitted, "Mine.")
        unchanged = self.player.post(address(self.mine, "edit/"), form)
        self.assertContains(unchanged, "This character has been deleted.")
        self.assertNotContains(unchanged, "Born by the river.")
        for then in ("", "edit/", "skills/", "staff-notes/"):
            self.assertEqual(self.staff.get(address(self.mine, then)).status_code, 404)


class SkillPageTests(SheetPageTestCase):
    def test_picking_swapping_and_taking_off(self):
        skills = address(self.mine, "skills/")
        shown = self.player.get(skills)
        self.assertIn("0 of 2 skills.", words(shown))
        self.assertContains(shown, f'<option value="{self.swimming.pk}">Swimming</option>')
        self.assertRedirects(self.pick(self.player, self.swimming), skills)
        shown = self.player.get(skills)
        self.assertIn("1 of 2 skills.", words(shown))
        self.assertIn("You can change this until this character is approved.", words(shown))
        self.assertContains(shown, f'href="/skills/{self.swimming.pk}/"')
        held = holding(self.mine, self.swimming)
        # One that is held isn't offered again.
        self.assertNotContains(shown, f'<option value="{self.swimming.pk}">')
        sent = {"action": "swap", "held": str(held.pk), "skill": str(self.climbing.pk)}
        self.assertRedirects(self.player.post(skills, sent), skills)
        self.assertEqual(names(self.mine), ["Climbing"])
        held = holding(self.mine, self.climbing)
        sent = {"action": "drop", "held": str(held.pk)}
        self.assertRedirects(self.player.post(skills, sent), skills)
        self.assertEqual(names(self.mine), [])
        again = self.player.post(skills, sent)
        self.assertContains(again, "That skill isn&#x27;t on this sheet any more.")

    def test_what_is_wrong_with_what_was_sent(self):
        theirs = character(self.other.person, "Wren")
        self.pick(self.other, self.swimming, on=theirs)
        held = holding(theirs, self.swimming)
        gone = "That skill isn&#x27;t on this sheet any more."
        choose = "Choose a skill first."
        for sent, message in (
            ({"action": "drop", "held": str(held.pk)}, gone),
            ({"action": "swap", "held": str(held.pk), "skill": str(self.climbing.pk)}, gone),
            ({"action": "drop", "held": "not-an-id"}, gone),
            ({"action": "drop"}, gone),
            ({"action": "add", "skill": ""}, choose),
            ({"action": "add", "skill": "not-an-id"}, choose),
            ({}, choose),
            # One that isn't there is said of as a hidden one is, so neither tells of the other.
            (
                {"action": "add", "skill": str(uuid.uuid4())},
                "That skill isn&#x27;t on the list, so it wasn&#x27;t added.",
            ),
        ):
            with self.subTest(sent):
                response = self.player.post(address(self.mine, "skills/"), sent)
                self.assertContains(response, message)
        self.assertEqual((names(self.mine), names(theirs)), ([], ["Swimming"]))

    def test_the_cap_is_said_and_no_more_is_offered(self):
        skill_cap(1)
        self.pick(self.player, self.swimming)
        shown = self.player.get(address(self.mine, "skills/"))
        self.assertIn("This character can't have another skill: the cap is 1.", words(shown))
        self.assertNotContains(shown, "Add a skill")
        # Sent all the same, as from another tab.
        response = self.pick(self.player, self.climbing)
        self.assertContains(response, "The skill cap is 1, so that skill wasn&#x27;t added.")
        self.assertEqual(names(self.mine), ["Swimming"])

    def test_each_skill_says_whether_it_is_locked(self):
        checked_in = []
        self.enterContext(
            mock.patch("characters.sheet_rules.checked_in_since", lambda *_: bool(checked_in))
        )
        skill_cap(4)
        self.pick(self.player, self.swimming)
        approved(self.mine, self.approver.person)
        self.pick(self.player, self.climbing)
        for then in ("", "skills/"):
            with self.subTest(then):
                shown = words(self.player.get(address(self.mine, then)))
                self.assertIn("Locked: only staff can change it.", shown)
                self.assertIn("You can change this until you are checked in at an event.", shown)
                staff = words(self.staff.get(address(self.mine, then)))
                self.assertIn("Locked for the player. As staff, you can still change it.", staff)
                self.assertIn(
                    "The player can change this until they are checked in at an event.", staff
                )
        # A locked one has no button for its player, and has one for staff.
        locked = holding(self.mine, self.swimming)
        unlocked = holding(self.mine, self.climbing)
        shown = self.player.get(address(self.mine, "skills/"))
        self.assertNotContains(shown, str(locked.pk))
        self.assertContains(shown, str(unlocked.pk))
        self.assertContains(self.staff.get(address(self.mine, "skills/")), str(locked.pk))
        checked_in.append(True)
        shown = self.player.get(address(self.mine, "skills/"))
        self.assertNotContains(shown, str(unlocked.pk))
        self.assertNotIn("until you are checked in", words(shown))
        response = self.player.post(
            address(self.mine, "skills/"), {"action": "drop", "held": str(unlocked.pk)}
        )
        self.assertContains(response, "That skill is locked, so only staff can change it.")
        change("players-change-skills", True, by=SYSTEM)
        shown = words(self.player.get(address(self.mine)))
        self.assertIn("You can change this.", shown)
        self.assertNotIn("Locked", shown)

    def test_a_custom_skill_is_shown_on_the_sheet_without_a_link(self):
        self.pick(self.giver, self.fire)
        for then in ("", "skills/"):
            shown = self.player.get(address(self.mine, then))
            self.assertIn("Firewalking", words(shown))
            self.assertIn("Walk on coals.", words(shown))
            self.assertIn("Custom skill.", words(shown))
            self.assertNotContains(shown, f"/skills/{self.fire.pk}/")
            shown = self.staff.get(address(self.mine, then))
            self.assertContains(shown, f"/skills/{self.fire.pk}/")
        self.assertEqual(self.player.get(f"/skills/{self.fire.pk}/").status_code, 404)

    def test_a_deleted_skill_is_left_out(self):
        self.pick(self.player, self.swimming)
        save(Delete(self.swimming), by=SYSTEM)
        for then in ("", "skills/"):
            self.assertNotContains(self.player.get(address(self.mine, then)), "Swimming")

    def test_staff_who_are_over_the_cap_see_a_flag(self):
        self.pick(self.player, self.swimming)
        self.pick(self.player, self.climbing)
        flag = "Over the skill cap: 2 skills count, and the cap is 1."
        self.assertNotIn("Over the skill cap", words(self.staff.get(address(self.mine))))
        skill_cap(1)
        for url in (address(self.mine), address(self.mine, "skills/"), LIST):
            self.assertIn(flag, words(self.staff.get(url)), url)
            self.assertNotIn("Over the skill cap", words(self.player.get(url)), url)
        self.assertEqual(names(self.mine), ["Climbing", "Swimming"])
        # Never "2 of 1": the player is told the two numbers, and no flag.
        shown = words(self.player.get(address(self.mine, "skills/")))
        self.assertIn("The cap is 1, and this character has more: 2.", shown)
        self.assertNotIn("2 of 1", shown)
        # One, and no more, is one skill.
        skill_cap(0)
        sheets.drop(holding(self.mine, self.climbing), by=acting(self.staff.person))
        self.assertIn(
            "Over the skill cap: 1 skill counts, and the cap is 0.",
            words(self.staff.get(address(self.mine))),
        )


class QueryTests(SheetPageTestCase):
    """What a page costs mustn't grow with what it lists."""

    def queries(self, client, url):
        client.get(url)  # so that what only a first visit does isn't counted
        with CaptureQueriesContext(connection) as ran:
            self.assertEqual(client.get(url).status_code, 200)
        return len(ran)

    def another(self, name, owner):
        made = character(owner, name)
        for skill in (self.swimming, self.climbing):
            sheets.pick(made, skill, by=SYSTEM)
        return made

    def test_the_list_takes_no_more_queries_for_more_characters(self):
        change("speculative-cap", 100, by=SYSTEM)
        self.another("Ash", self.player.person)
        skill_cap(1)
        before = {who: self.queries(who, LIST) for who in (self.staff, self.player)}
        skill_cap(2)
        for number in range(3):
            self.another(f"Mine {number}", self.player.person)
            self.another(f"Theirs {number}", self.other.person)
        skill_cap(1)
        for who, queries in before.items():
            with self.subTest(who.person.name):
                self.assertEqual(self.queries(who, LIST), queries)
        flag = "Over the skill cap: 2 skills count, and the cap is 1."
        self.assertEqual(words(self.staff.get(LIST)).count(flag), 7)  # Robin has none

    def test_the_list_counts_what_counts_for_each(self):
        self.pick(self.player, self.swimming)
        self.pick(self.giver, self.fire)
        self.another("Ash", self.player.person)
        change("custom-skills-count", False, by=SYSTEM)
        skill_cap(0)
        seen = words(self.staff.get(LIST))
        seen = seen[seen.index("Everyone") :]
        self.assertIn("Ash . Player: Cat . Speculative. Approval: Not submitted. "
                      "Over the skill cap: 2 skills count", seen)
        self.assertIn("Robin . Player: Cat . Speculative. Approval: Not submitted. "
                      "Over the skill cap: 1 skill counts", seen)

    def test_a_sheet_takes_no_more_queries_for_more_skills(self):
        skill_cap(9)
        self.pick(self.player, self.swimming)
        approved(self.mine, self.approver.person)
        pages = [
            (who, address(self.mine, then))
            for who in (self.staff, self.player)
            for then in ("", "skills/")
        ]
        before = [self.queries(*each) for each in pages]
        for skill in (self.climbing, self.juggling):
            self.pick(self.player, skill)
        for each, queries in zip(pages, before):
            with self.subTest(who=each[0].person.name, url=each[1]):
                self.assertEqual(self.queries(*each), queries)


class ListAndDeleteTests(SheetPageTestCase):
    def test_the_list(self):
        theirs = character(self.other.person, "Wren")
        waiting = submitted(character(self.other.person, "Yarrow"))
        npc = character(self.staff.person, "The Miller", npc=True)
        mine = words(self.player.get(LIST))
        self.assertIn("Your characters Robin", mine)
        self.assertNotIn("Everyone", mine)
        for name in ("Wren", "Yarrow", "Miller"):
            self.assertNotIn(name, mine)
        page = self.staff.get(LIST)
        seen = words(page)
        everyones = seen[seen.index("Everyone") :]
        # Those awaiting approval first, then by name.
        self.assertLess(everyones.index("Yarrow"), everyones.index("Robin"))
        self.assertLess(everyones.index("Robin"), everyones.index("Wren"))
        self.assertIn("Player: Dee", everyones)
        self.assertNotIn("Miller", seen)  # NPCs' pages are a later piece
        for made in (self.mine, theirs, waiting):
            self.assertContains(page, f'href="{address(made)}"')
        self.assertNotContains(page, address(npc))

    def test_deleting_asks_first(self):
        set_(notes_of(self.mine), text=NOTE)
        asked = self.player.post(address(self.mine, "delete/"))
        self.assertContains(asked, "Delete “<bdi>Robin</bdi>”?")
        self.assertNotIn("note", words(asked).lower())
        self.assertFalse(stored(self.mine).deleted)
        self.assertRedirects(self.player.get(address(self.mine, "delete/")), address(self.mine))
        self.assertFalse(stored(self.mine).deleted)
        response = self.player.post(address(self.mine, "delete/"), {"confirm": "1"})
        self.assertRedirects(response, LIST)
        self.assertTrue(stored(self.mine).deleted)
        self.assertTrue(notes_of(self.mine).deleted)

    def test_only_a_speculative_one_is_offered_and_deleted(self):
        approved(self.mine, self.approver.person)
        set_(self.mine, standing="active")
        shown = self.player.get(address(self.mine))
        self.assertNotContains(shown, address(self.mine, "delete/"))
        self.assertIn("Standing: Active", words(shown))
        for client in (self.player, self.staff):
            response = client.post(address(self.mine, "delete/"), {"confirm": "1"})
            self.assertContains(response, "Only a speculative character can be deleted.")
        self.assertFalse(stored(self.mine).deleted)
        fresh = character(self.player.person, "Ash")
        self.assertRedirects(
            self.staff.post(address(fresh, "delete/"), {"confirm": "1"}), LIST
        )
