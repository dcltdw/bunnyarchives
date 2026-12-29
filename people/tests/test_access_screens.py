"""The screens for Roles and for people's access, and the warning every change goes through."""

import re
import threading
import time
import uuid
from html.parser import HTMLParser
from unittest import mock

from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection
from django.test import Client

import core.views.warning
from core.grants import give, tags_of, take_away
from core.models import AwaitingMerge, Change, Grant, Role, RootLogEntry
from core.roles import DEFAULT_ROLES, install_default_roles
from core.save import SYSTEM, Actor, Create, Delete, Update, save, versions
from core.tags import TAGS
from core.testing import BunnyTestCase, BunnyTransactionTestCase
from people.tests.helpers import RIGHT, make_person, same_browser
from people.tests.test_second_step import CodeClock

ADA, BEA, CAT, DAN = "ada@example.org", "bea@example.org", "cat@example.org", "dan@example.org"
ROLES, NEW, ACCESS = "/roles/", "/roles/new/", "/access/"
CHANGED_SINCE = "Someone else changed something after you were shown the warning"
NOTHING = "Nothing was changed"
IN_PLACE_OF = "since you filled in the form. Saving puts what you chose in place of theirs."
SAVED = "The change was saved."
ALREADY = "This change was already saved"
NO_LONGER = "These screens are no longer available to you."
ROOT_ONLY = "Root can only be given or taken away from root mode."


def role_at(role, what=""):
    return f"{ROLES}{role.pk}/{what}"


def person_at(person, what=""):
    return f"{ACCESS}{person.pk}/{what}"


def make_role(name, *tags, by=SYSTEM):
    role = Role(name=name, tags=sorted(tags))
    save(Create(role), by=by)
    return role


def change_role(role, by=SYSTEM, **values):
    """Someone else's edit, made meanwhile."""
    fresh = Role.all_objects.get(pk=role.pk)
    save(Update(fresh, values, versions(fresh)), by=by)


def stored(role):
    return Role.all_objects.get(pk=role.pk)


def as_stored(role):
    """A Role's name and tags."""
    found = stored(role)
    return found.name, found.tags


def held(person):
    """The Roles and single tags a person has been given and still has."""
    grants = Grant.objects.filter(person_id=person.pk, removed_at=None).select_related("role")
    return sorted(grant.role.name if grant.role else grant.tag for grant in grants)


def grant_of(person, **what):
    return Grant.objects.get(person_id=person.pk, removed_at=None, **what)


def names(tags):
    return [tag.name for tag in tags]


def labelled(name, email):
    return f"<bdi>{name}</bdi> (<bdi>{email}</bdi>)"


def affected(response):
    """person ID -> (tags gained, tags lost), as the warning lists them."""
    return {
        row["id"]: (names(row["gained"]), names(row["lost"]))
        for row in response.context["people"]
    }


def everything():
    """All that a screen could change."""
    return (
        list(Role.all_objects.order_by("pk").values()),
        list(Grant.all_objects.order_by("pk").values()),
        list(AwaitingMerge.all_objects.order_by("pk").values()),
        Change.objects.count(),
        RootLogEntry.objects.filter(what="change").count(),
    )


class _Forms(HTMLParser):
    """The forms on a page, with what a browser would send of each."""

    def __init__(self):
        super().__init__()
        self.forms, self.form, self.select = [], None, None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.form = {"action": attrs.get("action"), "method": attrs.get("method", "get")}
            self.form |= {"data": {}, "options": {}}
            self.forms.append(self.form)
        elif self.form is None:
            return
        elif tag == "input":
            kind, name = attrs.get("type", "text"), attrs.get("name")
            if name and (kind not in ("checkbox", "radio") or "checked" in attrs):
                self.form["data"].setdefault(name, []).append(attrs.get("value") or "")
        elif tag == "select":
            self.select = attrs["name"]
            self.form["options"][self.select] = []
        elif tag == "option" and self.select:
            self.form["options"][self.select].append(attrs.get("value"))

    def handle_endtag(self, tag):
        if tag == "form":
            self.form = None
        elif tag == "select":
            self.select = None


def forms_on(response):
    parser = _Forms()
    parser.feed(response.content.decode())
    return parser.forms


def form_on(response, action):
    """The one form on the page that sends to `action`."""
    found = [form for form in forms_on(response) if form["action"] == action]
    assert len(found) == 1, f"{len(found)} forms send to {action}"
    assert found[0]["method"] == "post", found[0]["method"]
    assert "csrfmiddlewaretoken" in found[0]["data"], "no CSRF token"
    return found[0]


def filled(response, action):
    """What the form sends if nothing on it is touched."""
    data = dict(form_on(response, action)["data"])
    del data["csrfmiddlewaretoken"]
    return data


class Screens(CodeClock):
    """Ada holds TagAdmin and is signed in, with a code entered."""

    def setUp(self):
        self.start_clock()
        self.ada = make_person(ADA, name="Ada")
        self.bea = make_person(BEA, name="Bea")
        self.cat = make_person(CAT, name="Cat")
        self.admin_grant = give(self.ada.pk, tag="TagAdmin", by=SYSTEM)
        self.secrets = {}
        self.browser = self.with_code(ADA)

    def with_code(self, email):
        """A new browser, signed in as someone whose tags need a code."""
        if email not in self.secrets:
            self.secrets[email] = self.enrol(email)
        self.clock += 30
        client = self.device(email)
        response = self.send(client, self.code(self.secrets[email]))
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        return client

    def get(self, address, client=None):
        response = (client or self.browser).get(address)
        self.assertEqual(response.status_code, 200, address)
        return response

    def token(self, response):
        """The confirmation on a warning page, checked to be one."""
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "change_warning.html")
        return filled(response, response.wsgi_request.path)["confirmation"][0]

    def confirm(self, response, client=None, address=None, token=None):
        """Press the button of this warning page."""
        address = address or response.wsgi_request.path
        data = {"confirmation": token or self.token(response)}
        return (client or self.browser).post(address, data)

    def assert_done(self, response, address):
        self.assertRedirects(response, address, fetch_redirect_response=False)

    def edit_form(self, role, **changed):
        """What the Role's form sends, with these boxes changed."""
        data = filled(self.get(role_at(role)), role_at(role))
        return data | changed

    def edit(self, role, **changed):
        return self.browser.post(role_at(role), self.edit_form(role, **changed))


class ScreenTestCase(Screens, BunnyTestCase):
    pass


class RoleScreenTests(ScreenTestCase):
    def setUp(self):
        super().setUp()
        self.writers = make_role("Writers", "Committer", "LetterReader")
        for person in (self.bea, self.cat):
            give(person.pk, role=self.writers, by=SYSTEM)

    def test_the_list_shows_each_role_with_what_its_tags_allow(self):
        response = self.get(ROLES)
        self.assertContains(response, f'href="{role_at(self.writers)}"')
        self.assertContains(response, "<strong>Committer</strong>")
        self.assertContains(response, TAGS["LetterReader"].gates)
        self.assertContains(response, f'href="{NEW}"')

    def test_the_form_offers_every_tag_but_root_with_what_it_allows(self):
        response = self.get(role_at(self.writers))
        html = response.content.decode()
        offered = re.findall(r'<input type="checkbox" name="tags" value="(\w+)"', html)
        self.assertEqual(offered, [name for name in TAGS if name != "root"])
        for name in ("CheckIn", "TagAdmin"):
            self.assertContains(response, TAGS[name].gates)
        chosen = filled(response, role_at(self.writers))["tags"]
        self.assertEqual(chosen, ["Committer", "LetterReader"])

    def test_creating_a_role_warns_then_creates(self):
        data = filled(self.get(NEW), NEW) | {"name": "Door", "tags": ["CheckIn", "BanViewer"]}
        before = everything()
        warning = self.browser.post(NEW, data)
        self.assertContains(warning, "Add the Role “Door”")
        self.assertContains(warning, "No one gains or loses a tag.")
        self.assertEqual(everything(), before)

        self.assert_done(self.confirm(warning), ROLES)
        role = Role.objects.get(name="Door")
        self.assertEqual((role.tags, role.created_by), (["BanViewer", "CheckIn"], self.ada.pk))

    def test_only_a_warnings_form_is_marked_to_be_read_first(self):
        warning = self.edit(self.writers, tags=["CheckIn"])
        marked = re.findall(r"<form[^>]*\bdata-read-first\b[^>]*>", warning.content.decode())
        address = warning.wsgi_request.path
        self.assertEqual(marked, [f'<form method="post" action="{address}" data-read-first>'])
        for address in (ROLES, NEW, role_at(self.writers), ACCESS, person_at(self.bea)):
            self.assertNotContains(self.get(address), "data-read-first")

    def test_nothing_is_saved_until_confirmed(self):
        before = everything()
        warning = self.edit(self.writers, tags=["CheckIn"])
        self.assertContains(warning, "Nothing has been saved yet.")
        self.assertEqual(everything(), before)

        self.assert_done(self.confirm(warning), ROLES)
        self.assertEqual(stored(self.writers).tags, ["CheckIn"])
        lines = Change.objects.filter(record_id=self.writers.pk, op="update", part="tags")
        self.assertEqual([line.actor_id for line in lines], [self.ada.pk])

    def test_role_edit_lists_every_holder_affected(self):
        warning = self.edit(self.writers, tags=["CheckIn", "LetterReader"])
        self.assertEqual(
            affected(warning),
            {person.pk: (["CheckIn"], ["Committer"]) for person in (self.bea, self.cat)},
        )
        for email in (BEA, CAT):
            self.assertContains(warning, email)
        self.assertContains(warning, "2 people would lose access.")
        self.assertContains(warning, TAGS["Committer"].gates)

    def test_a_tag_still_held_another_way_is_not_shown_as_lost(self):
        give(self.bea.pk, tag="Committer", by=SYSTEM)
        warning = self.edit(self.writers, tags=["LetterReader"])
        self.assertEqual(affected(warning), {self.cat.pk: ([], ["Committer"])})
        self.assertContains(warning, "1 person would lose access.")

    def test_losses_say_loses_in_words(self):
        warning = self.edit(self.writers, tags=["CheckIn", "LetterReader"])
        html = warning.content.decode()
        self.assertEqual(html.count("<strong>Loses:</strong>"), 2)
        self.assertEqual(html.count("<strong>Gains:</strong>"), 2)
        self.assertInHTML(
            f"<li><strong>Committer</strong>: {TAGS['Committer'].gates}</li>",
            re.search(r'<div class="loses">.*?</div>', html, re.DOTALL).group(),
        )

    def test_the_warning_marks_the_person_looking(self):
        give(self.ada.pk, role=self.writers, by=SYSTEM)
        warning = self.edit(self.writers, tags=["LetterReader"])
        self.assertEqual(
            {row["id"] for row in warning.context["people"] if row["you"]}, {self.ada.pk}
        )
        self.assertContains(warning, "(you)")

    def test_confirming_after_someone_else_changed_it_warns_again(self):  # Review Focus 5
        warning = self.edit(self.writers, tags=["Committer"])
        self.assertNotContains(warning, IN_PLACE_OF)
        change_role(self.writers, tags=["EventHost"], by=Actor(self.bea.pk))
        before = everything()

        again = self.confirm(warning)
        self.assertContains(again, CHANGED_SINCE)
        self.assertEqual(everything(), before)  # nothing applied, nothing kept
        # Saving now would undo theirs, which the list of tags alone might not make plain.
        self.assertContains(again, "Someone else changed this Role's tags " + IN_PLACE_OF)
        # The Role as it is now, and what confirming would do to it now.
        self.assertContains(again, "The Role as it is now")
        self.assertEqual(names(again.context["role_now"]["tags"]), ["EventHost"])
        self.assertEqual(
            affected(again),
            {person.pk: (["Committer"], ["EventHost"]) for person in (self.bea, self.cat)},
        )
        self.assertNotEqual(self.token(again), self.token(warning))

        self.assert_done(self.confirm(again), ROLES)
        self.assertEqual(stored(self.writers).tags, ["Committer"])

    def test_the_old_confirmation_stays_no_use(self):
        warning = self.edit(self.writers, tags=["Committer"])
        change_role(self.writers, tags=["EventHost"])
        self.confirm(warning)
        before = everything()
        self.assertContains(self.confirm(warning), CHANGED_SINCE)
        self.assertEqual(everything(), before)

    def test_a_rename_meanwhile_warns_again_and_is_not_undone(self):
        warning = self.edit(self.writers, tags=["Committer"])
        change_role(self.writers, name="Scribes")
        again = self.confirm(warning)
        self.assertContains(again, CHANGED_SINCE)
        self.assertContains(again, "Change the Role “Scribes”")
        self.assertNotContains(again, IN_PLACE_OF)  # their rename stays
        self.assert_done(self.confirm(again), ROLES)
        self.assertEqual(as_stored(self.writers), ("Scribes", ["Committer"]))

    def test_a_new_holder_since_the_warning_warns_again(self):
        warning = self.edit(self.writers, tags=["Committer"])
        dan = make_person(DAN, name="Dan")
        give(dan.pk, role=self.writers, by=SYSTEM)
        again = self.confirm(warning)
        self.assertContains(again, CHANGED_SINCE)
        self.assertIn(dan.pk, affected(again))
        self.assertEqual(stored(self.writers).tags, ["Committer", "LetterReader"])

    def test_an_account_deleted_since_the_warning_warns_again(self):
        warning = self.edit(self.writers, tags=["Committer"])
        save(Delete(self.cat), by=SYSTEM)
        again = self.confirm(warning)
        self.assertContains(again, CHANGED_SINCE)
        self.assertEqual(list(affected(again)), [self.bea.pk])
        self.assertEqual(stored(self.writers).tags, ["Committer", "LetterReader"])

    def test_the_same_change_made_by_someone_else_leaves_nothing_to_do(self):
        warning = self.edit(self.writers, tags=["Committer"])
        change_role(self.writers, tags=["Committer"])
        before = everything()
        response = self.confirm(warning)
        self.assertContains(response, NOTHING)
        self.assertContains(response, CHANGED_SINCE)
        self.assertContains(response, "already like that")
        self.assertEqual(everything(), before)

    def test_the_form_sent_again_after_saving_is_not_a_conflict(self):  # Review Focus 1
        data = self.edit_form(self.writers, tags=["Committer"])
        self.confirm(self.browser.post(role_at(self.writers), data))
        before = everything()
        self.assertContains(self.browser.post(role_at(self.writers), data), "already like that")
        self.assertEqual(everything(), before)

    def test_saving_the_form_untouched_changes_nothing(self):
        before = everything()
        response = self.edit(self.writers)
        self.assertContains(response, "You didn&#x27;t change anything.")
        self.assertTemplateNotUsed(response, "change_warning.html")
        self.assertEqual(everything(), before)

    def test_an_out_of_date_form_is_kept_as_awaiting_merge(self):
        data = self.edit_form(self.writers, tags=["CheckIn"], name="Door")
        change_role(self.writers, tags=["EventHost"], by=Actor(self.bea.pk))
        response = self.browser.post(role_at(self.writers), data)
        self.assertTemplateUsed(response, "change_kept.html")
        self.assertContains(response, NOTHING)
        self.assertEqual(as_stored(self.writers), ("Writers", ["EventHost"]))

        kept = {item.part: item for item in AwaitingMerge.objects.filter(owner_id=self.ada.pk)}
        self.assertEqual(kept.keys(), {"name", "tags"})
        self.assertEqual(kept["tags"].submitted, ["CheckIn"])
        self.assertTrue(kept["tags"].was_stale)
        for item in kept.values():
            self.assertContains(response, f'href="/awaiting-merge/{item.pk}/"')
        self.assertContains(response, 'href="/awaiting-merge/"')
        # The Role as it is now, and the comparison, which role.read allows.
        self.assertContains(response, TAGS["EventHost"].gates)
        compare = self.get(f"/awaiting-merge/{kept['tags'].pk}/")
        self.assertIsNone(compare.context["refused"])
        lines = [(line.kind, line.text.strip(' ",')) for line in compare.context["lines"]]
        self.assertIn(("current", "EventHost"), lines)
        self.assertIn(("yours", "CheckIn"), lines)

    def test_only_what_was_changed_is_sent(self):
        data = self.edit_form(self.writers, tags=["Committer"])
        change_role(self.writers, name="Scribes")  # a box this form's sender didn't touch
        warning = self.browser.post(role_at(self.writers), data)
        self.assertEqual(warning.templates[0].name, "change_warning.html")
        self.assert_done(self.confirm(warning), ROLES)
        self.assertEqual(as_stored(self.writers), ("Scribes", ["Committer"]))
        self.assertFalse(AwaitingMerge.objects.exists())

    def test_an_edit_to_a_role_deleted_meanwhile_is_kept(self):
        data = self.edit_form(self.writers, tags=["Committer"])
        save(Delete(stored(self.writers)), by=SYSTEM)
        response = self.browser.post(role_at(self.writers), data)
        self.assertTemplateUsed(response, "change_kept.html")
        self.assertContains(response, "has been deleted")
        self.assertEqual(AwaitingMerge.objects.get().submitted, ["Committer"])

    def test_a_role_deleted_after_the_warning_keeps_the_edit(self):
        warning = self.edit(self.writers, tags=["Committer"])
        save(Delete(stored(self.writers)), by=SYSTEM)
        response = self.confirm(warning)
        self.assertTemplateUsed(response, "change_kept.html")
        self.assertEqual(AwaitingMerge.objects.get().submitted, ["Committer"])
        self.assertEqual(stored(self.writers).tags, ["Committer", "LetterReader"])

    def test_the_warning_says_what_changes_in_the_role(self):
        warning = self.edit(self.writers, name="Scribes", tags=["CheckIn", "LetterReader"])
        self.assertContains(warning, "Change the Role “Writers”")
        self.assertContains(warning, "Its name becomes “Scribes”.")
        self.assertEqual(names(warning.context["added"]), ["CheckIn"])
        self.assertEqual(names(warning.context["removed"]), ["Committer"])
        self.assertContains(warning, "Name: Writers")  # as it is now

    def test_an_edit_that_matches_a_role_deleted_meanwhile_is_not_called_saved(self):
        warning = self.edit(self.writers, tags=["Committer"])
        change_role(self.writers, tags=["Committer"])
        save(Delete(stored(self.writers)), by=SYSTEM)
        before = everything()
        response = self.confirm(warning)
        self.assertContains(response, "This Role has been deleted.")
        self.assertEqual(response.context["back"], ROLES)
        self.assertEqual(everything(), before)

    def test_deleting_warns_then_deletes(self):
        address = role_at(self.writers, "delete/")
        before = everything()
        warning = self.browser.post(address, filled(self.get(role_at(self.writers)), address))
        self.assertContains(warning, "Delete the Role “Writers”")
        self.assertEqual(
            affected(warning)[self.bea.pk], ([], ["Committer", "LetterReader"])
        )
        self.assertEqual(everything(), before)
        self.assert_done(self.confirm(warning), ROLES)
        self.assertTrue(stored(self.writers).deleted)
        self.assertEqual(tags_of(self.bea.pk), frozenset())
        self.assertEqual(self.browser.get(role_at(self.writers)).status_code, 404)
        response = self.browser.post(address)
        self.assertContains(response, "already been deleted")
        self.assertEqual(response.context["back"], ROLES)  # its own page is gone

    def test_a_link_to_delete_changes_nothing(self):
        before = everything()
        for what in ("delete/", "put-back/"):
            self.assertEqual(self.browser.get(role_at(self.writers, what)).status_code, 302)
        self.assertEqual(everything(), before)

    def test_an_unknown_role_is_not_found(self):
        nobody = f"{ROLES}{uuid.uuid4()}/"
        for address in (nobody, nobody + "delete/", nobody + "put-back/"):
            self.assertEqual(self.browser.post(address).status_code, 404, address)


class PutBackTests(ScreenTestCase):
    def setUp(self):
        super().setUp()
        install_default_roles(SYSTEM)
        self.plot = Role.objects.get(default_key="Plot")
        give(self.bea.pk, role=self.plot, by=SYSTEM)

    def test_put_back_a_default_role(self):
        change_role(self.plot, name="Writers", tags=["Committer", "EventHost"])
        address = role_at(self.plot, "put-back/")
        before = everything()
        warning = self.browser.post(address, filled(self.get(role_at(self.plot)), address))
        self.assertContains(warning, "Put the Role “Writers” back as it shipped")
        gained, lost = affected(warning)[self.bea.pk]
        self.assertEqual(lost, ["EventHost"])
        self.assertIn("LetterReader", gained)
        self.assertEqual(everything(), before)

        self.assert_done(self.confirm(warning), ROLES)
        role = stored(self.plot)
        self.assertEqual((role.name, set(role.tags)), ("Plot", DEFAULT_ROLES["Plot"]))
        self.assertContains(self.browser.post(address), "already as it shipped")

    def test_a_deleted_one_is_put_back_from_the_list_with_a_warning(self):
        save(Delete(stored(self.plot)), by=SYSTEM)
        address = role_at(self.plot, "put-back/")
        warning = self.browser.post(address, filled(self.get(ROLES), address))
        gained, lost = affected(warning)[self.bea.pk]
        self.assertEqual((set(gained), lost), (set(DEFAULT_ROLES["Plot"]), []))
        self.assertTrue(stored(self.plot).deleted)
        self.assert_done(self.confirm(warning), ROLES)
        self.assertFalse(stored(self.plot).deleted)

    def test_a_role_of_ones_own_has_no_way_to_be_put_back(self):
        own = make_role("Door", "CheckIn")
        self.assertNotContains(self.get(role_at(own)), role_at(own, "put-back/"))
        before = everything()
        response = self.browser.post(role_at(own, "put-back/"))
        self.assertContains(response, "didn&#x27;t come with bunnyarchives")
        self.assertEqual(everything(), before)

    def test_a_name_taken_meanwhile_is_explained(self):
        save(Delete(stored(self.plot)), by=SYSTEM)
        make_role("Plot", "CheckIn")
        before = everything()
        response = self.browser.post(role_at(self.plot, "put-back/"))
        self.assertContains(response, "Another Role already has this name.")
        self.assertEqual(everything(), before)


class RoleRefusalTests(ScreenTestCase):
    def setUp(self):
        super().setUp()
        self.writers = make_role("Writers", "Committer")
        make_role("Door", "CheckIn")

    def test_refusals_are_shown_in_plain_words(self):
        cases = {
            "Another Role already has this name.": {"name": "door"},
            "A Role needs a name.": {"name": "   "},
            "A Role&#x27;s name can&#x27;t start or end with a space.": {"name": " Scribes"},
            "Ensure this value has at most 100 characters": {"name": "x" * 101},
            "A Role can never include root.": {"tags": ["root"]},
            "Select a valid choice.": {"tags": ["Wizard"]},
        }
        for told, typed in cases.items():
            for address, data in (
                (role_at(self.writers), self.edit_form(self.writers, **typed)),
                (NEW, {"name": "Scribes", "tags": ["CheckIn"]} | typed),
            ):
                with self.subTest(told=told, address=address):
                    before = everything()
                    response = self.browser.post(address, data)
                    self.assertContains(response, told)
                    self.assertTemplateNotUsed(response, "change_warning.html")
                    self.assertEqual(everything(), before)

    def test_the_form_keeps_what_was_typed(self):
        response = self.edit(self.writers, name="door", tags=["EventHost"])
        data = filled(response, role_at(self.writers))
        self.assertEqual((data["name"], data["tags"]), (["door"], ["EventHost"]))
        # And still knows what was there when it was loaded, so the next try is judged by that.
        change_role(self.writers, tags=["LetterReader"])
        again = self.browser.post(role_at(self.writers), data | {"name": ["Scribes"]})
        self.assertTemplateUsed(again, "change_kept.html")

    def test_a_tag_sent_twice_is_kept_once(self):
        self.confirm(self.edit(self.writers, tags=["EventHost", "EventHost"]))
        self.assertEqual(stored(self.writers).tags, ["EventHost"])

    def test_the_boxes_cut_nothing_short(self):
        self.assertNotContains(self.get(NEW), "maxlength")

    def test_a_name_taken_after_the_warning_is_explained_with_the_form_kept(self):
        warning = self.edit(self.writers, name="Scribes")
        make_role("Scribes")
        before = everything()
        response = self.confirm(warning)
        self.assertContains(response, CHANGED_SINCE)
        self.assertContains(response, "Another Role already has this name.")
        self.assertEqual(filled(response, role_at(self.writers))["name"], ["Scribes"])
        self.assertEqual(everything(), before)

    def test_a_form_that_has_been_meddled_with_changes_nothing(self):
        data = self.edit_form(self.writers, tags=["EventHost"])
        other = self.edit_form(Role.objects.get(name="Door"))["state"]
        for state in ("", "nonsense", other):
            with self.subTest(state=state[:10]):
                before = everything()
                response = self.browser.post(role_at(self.writers), data | {"state": state})
                self.assertContains(response, "This form couldn&#x27;t be read")
                self.assertEqual(everything(), before)


class RefusedConfirmationTests(ScreenTestCase):
    """A confirm that a rule refuses leaves the form as out of date as it was."""

    def setUp(self):
        super().setUp()
        self.writers = make_role("Writers", "Committer")
        give(self.cat.pk, role=self.writers, by=SYSTEM)

    def refused_for_the_name(self, meanwhile=lambda: None):
        warning = self.edit(self.writers, name="Scribes", tags=["CheckIn"])
        meanwhile()
        make_role("Scribes")
        response = self.confirm(warning)
        self.assertContains(response, "Another Role already has this name.")
        data = filled(response, role_at(self.writers))
        self.assertEqual((data["name"], data["tags"]), (["Scribes"], ["CheckIn"]))
        return data | {"name": ["Scribes2"]}

    def test_the_next_send_keeps_what_someone_else_changed_meanwhile(self):
        data = self.refused_for_the_name(
            lambda: change_role(self.writers, tags=["EventHost"], by=Actor(self.bea.pk))
        )
        response = self.browser.post(role_at(self.writers), data)
        self.assertTemplateUsed(response, "change_kept.html")
        self.assertEqual(as_stored(self.writers), ("Writers", ["EventHost"]))
        kept = {item.part: item.submitted for item in AwaitingMerge.objects.all()}
        self.assertEqual(kept, {"name": "Scribes2", "tags": ["CheckIn"]})

    def test_with_nothing_else_changed_the_next_send_is_warned_as_usual(self):
        data = self.refused_for_the_name()
        warning = self.browser.post(role_at(self.writers), data)
        self.assertNotContains(warning, IN_PLACE_OF)
        self.assert_done(self.confirm(warning), ROLES)
        self.assertEqual(as_stored(self.writers), ("Scribes2", ["CheckIn"]))


class DeletedRoleTests(ScreenTestCase):
    """What a deleted Role held is not shown, however its address is asked."""

    def setUp(self):
        super().setUp()
        self.secret = make_role("Ambush planners", "BanViewer")
        self.sent = self.edit_form(self.secret)
        save(Delete(stored(self.secret)), by=SYSTEM)

    def assert_only_says_deleted(self, data):
        before = everything()
        response = self.browser.post(role_at(self.secret), data)
        self.assertContains(response, "This Role has been deleted.")
        self.assertContains(response, f'href="{ROLES}"')
        self.assertNotContains(response, "Ambush planners")
        self.assertNotContains(response, TAGS["BanViewer"].gates)
        self.assertNotContains(response, "<form method=\"post\" action=\"/roles/")
        self.assertEqual(everything(), before)

    def test_a_post_with_no_state(self):
        self.assert_only_says_deleted({})
        self.assert_only_says_deleted(self.sent | {"state": "nonsense"})

    def test_an_unchanged_form(self):
        self.assert_only_says_deleted(self.sent)

    def test_an_over_long_name(self):
        self.assert_only_says_deleted(self.sent | {"name": "x" * 101})


class AlreadySavedTests(ScreenTestCase):
    """The same button pressed again, as without JavaScript, or after Back."""

    def setUp(self):
        super().setUp()
        self.writers = make_role("Writers", "Committer")

    def pressed_twice(self, warning, done):
        token = self.token(warning)
        self.assert_done(self.confirm(warning, token=token), done)
        before = everything()
        again = self.confirm(warning, token=token)
        self.assertContains(again, ALREADY)
        self.assertNotContains(again, "Someone else")
        self.assertNotContains(again, "already has this name")
        self.assertContains(again, f'href="{done}"')
        self.assertEqual(everything(), before)
        # Said here, so it is not said again by whatever is looked at next.
        self.assertNotContains(self.get(done), SAVED)
        return token

    def test_an_edit(self):
        self.pressed_twice(self.edit(self.writers, tags=["CheckIn"]), ROLES)

    def test_a_new_role(self):
        self.pressed_twice(self.browser.post(NEW, {"name": "Door", "tags": ["CheckIn"]}), ROLES)

    def test_a_gift(self):
        warning = self.browser.post(person_at(self.bea, "give/"), {"tag": "CheckIn"})
        self.pressed_twice(warning, person_at(self.bea))

    def test_it_is_still_known_after_later_changes_and_is_not_made_again(self):
        warning = self.edit(self.writers, tags=["CheckIn"])
        token = self.pressed_twice(warning, ROLES)
        self.assert_done(self.confirm(self.edit(self.writers, tags=["Committer"])), ROLES)
        before = everything()
        self.assertContains(self.confirm(warning, token=token), ALREADY)
        self.assertEqual(everything(), before)

    def test_it_is_noted_with_the_change_and_not_only_as_the_request_ends(self):
        # A second press may be let in between the two.
        warning = self.edit(self.writers, tags=["CheckIn"])
        token = self.token(warning)
        with mock.patch.object(
            SessionMiddleware, "process_response", lambda self, request, response: response
        ):
            self.confirm(warning, token=token)
        self.assertContains(self.confirm(warning, token=token), ALREADY)

    def test_one_that_was_not_applied_is_not_called_saved(self):
        warning = self.edit(self.writers, tags=["CheckIn"])
        change_role(self.writers, tags=["EventHost"])
        self.confirm(warning)
        again = self.confirm(warning)
        self.assertNotContains(again, ALREADY)
        self.assertContains(again, CHANGED_SINCE)


class OwnAccessTests(ScreenTestCase):
    """A change that takes these screens away from whoever makes it."""

    def assert_saved_and_gone(self, warning):
        response = self.confirm(warning)
        self.assertContains(response, SAVED)
        self.assertContains(response, NO_LONGER)
        for address in (ROLES, ACCESS):
            self.assertNotContains(response, f'href="{address}')
        # Nothing is left over to be said later.
        give(self.ada.pk, tag="TagAdmin", by=SYSTEM)
        self.assertNotContains(self.get(ROLES), SAVED)
        self.assertNotContains(self.get(person_at(self.ada)), SAVED)

    def test_taking_away_ones_own_tagadmin(self):
        address = person_at(self.ada, f"take-away/{self.admin_grant.pk}/")
        self.assert_saved_and_gone(self.browser.post(address))

    def test_removing_all_of_ones_own_access(self):
        self.assert_saved_and_gone(self.browser.post(person_at(self.ada, "remove-all/")))

    def test_changing_the_role_that_gave_it(self):
        admins = make_role("Admins", "TagAdmin")
        give(self.ada.pk, role=admins, by=SYSTEM)
        take_away(self.admin_grant, by=SYSTEM)
        self.assert_saved_and_gone(self.edit(admins, tags=["CheckIn"]))

    def test_one_who_keeps_the_screens_is_sent_on_as_usual(self):
        give(self.ada.pk, role=make_role("Admins", "TagAdmin"), by=SYSTEM)
        address = person_at(self.ada, f"take-away/{self.admin_grant.pk}/")
        self.assert_done(self.confirm(self.browser.post(address)), person_at(self.ada))
        self.assertContains(self.get(person_at(self.ada)), SAVED)


class NamesTests(ScreenTestCase):
    """A name written right to left must not move what is beside it."""

    def setUp(self):
        super().setUp()
        self.writers = make_role("Writers", "Committer")
        self.sams = [make_person("", name="Sam <b>") for _ in range(2)]
        for person in (self.bea, *self.sams):
            give(person.pk, role=self.writers, by=SYSTEM)

    def labels(self):
        ends = [person.pk.hex[-6:] for person in self.sams]
        self.assertNotEqual(*ends)
        sams = [f"<bdi>Sam &lt;b&gt;</bdi> (no email, account ending {end})" for end in ends]
        return [labelled("Bea", BEA), *sams]

    def test_the_access_list_sets_each_apart(self):
        response = self.get(ACCESS)
        for label in self.labels():
            self.assertContains(response, label)

    def test_the_warning_sets_each_apart(self):
        warning = self.edit(self.writers, tags=["CheckIn"])
        for label in self.labels():
            self.assertContains(warning, f"<h3>{label}</h3>", html=False)

    def test_a_headline_and_a_persons_page(self):
        label = self.labels()[1]
        warning = self.browser.post(person_at(self.sams[0], "remove-all/"))
        self.assertContains(warning, f"Remove all staff access from {label}")
        response = self.get(person_at(self.sams[0]))
        self.assertContains(response, "<h1>Access for <bdi>Sam &lt;b&gt;</bdi></h1>")
        self.assertContains(response, f"account ending {self.sams[0].pk.hex[-6:]}")
        response = self.get(person_at(self.bea))
        self.assertContains(response, f"<bdi>{BEA}</bdi>")


class ConfirmationTests(ScreenTestCase):
    def setUp(self):
        super().setUp()
        self.writers = make_role("Writers", "Committer")
        self.door = make_role("Door", "CheckIn")
        give(self.cat.pk, role=self.writers, by=SYSTEM)

    def assert_unusable(self, response, before):
        self.assertContains(response, "That confirmation can&#x27;t be used", status_code=400)
        self.assertEqual(everything(), before)

    def test_a_confirmation_cannot_be_altered_or_used_by_someone_else(self):
        give(self.bea.pk, tag="TagAdmin", by=SYSTEM)
        other = self.with_code(BEA)
        warning = self.edit(self.writers, tags=["EventHost"])
        token = self.token(warning)
        before = everything()
        self.assert_unusable(self.confirm(warning, client=other), before)
        for altered in (token[:-2], token + "x", "nonsense", ""):
            with self.subTest(altered=altered[:10]):
                self.assert_unusable(
                    self.browser.post(role_at(self.writers), {"confirmation": altered}), before
                )

    def test_a_confirmation_cannot_be_moved_to_another_screen_or_record(self):
        token = self.token(self.edit(self.writers, tags=["EventHost"]))
        before = everything()
        for address in (
            role_at(self.door),
            role_at(self.writers, "delete/"),
            role_at(self.writers, "put-back/"),
            NEW,
            person_at(self.cat, "give/"),
            person_at(self.cat, "remove-all/"),
            person_at(self.cat, f"take-away/{grant_of(self.cat, role=self.writers).pk}/"),
        ):
            with self.subTest(address):
                self.assert_unusable(
                    self.browser.post(address, {"confirmation": token}), before
                )

    def test_permission_is_asked_again_when_confirming(self):
        warning = self.edit(self.writers, tags=["EventHost"])
        take_away(self.admin_grant, by=SYSTEM)
        before = everything()
        response = self.confirm(warning)
        self.assertContains(response, "You don&#x27;t hold TagAdmin.", status_code=403)
        self.assertEqual(everything(), before)

    def test_an_old_confirmation_only_shows_the_warning_again(self):
        warning = self.edit(self.writers, tags=["EventHost"])
        before = everything()
        later = time.time() + 11 * 60
        with mock.patch("django.core.signing.time.time", return_value=later):
            again = self.confirm(warning)
            self.assertContains(again, "was shown more than 10 minutes ago")
            self.assertNotContains(again, CHANGED_SINCE)
            self.assertEqual(everything(), before)
            self.assert_done(self.confirm(again), ROLES)
        self.assertEqual(stored(self.writers).tags, ["EventHost"])

    def test_someone_signed_out_is_sent_to_sign_in(self):
        warning = self.edit(self.writers, tags=["EventHost"])
        before = everything()
        response = self.confirm(warning, client=Client())
        self.assertEqual(response["Location"].split("?")[0], "/sign-in/")
        self.assertEqual(everything(), before)


class AccessScreenTests(ScreenTestCase):
    def setUp(self):
        super().setUp()
        self.writers = make_role("Writers", "Committer", "LetterReader")
        self.door = make_role("Door", "CheckIn", "LetterReader")

    def give_form(self, person, field):
        """The person's page, and the form on it that gives a Role or a tag."""
        address = person_at(person, "give/")
        page = self.get(person_at(person))
        found = [f for f in forms_on(page) if f["action"] == address and field in f["options"]]
        self.assertEqual(len(found), 1)
        return found[0]

    def give_it(self, person, **what):
        return self.browser.post(person_at(person, "give/"), what)

    def test_the_list_shows_name_and_email_and_no_deleted_account(self):
        dan = make_person(DAN, name="Dan")
        save(Delete(dan), by=SYSTEM)
        nameless = make_person("eve@example.org")
        response = self.get(ACCESS)
        for shown in ("Ada", ADA, "Bea", BEA, "eve@example.org", "No name"):
            self.assertContains(response, shown)
        self.assertContains(response, f'href="{person_at(nameless)}"')
        self.assertNotContains(response, DAN)
        self.assertNotContains(response, person_at(dan))
        self.assertEqual(self.browser.get(person_at(dan)).status_code, 404)
        self.assertEqual(self.browser.get(f"{ACCESS}{uuid.uuid4()}/").status_code, 404)
        before = everything()
        self.assertContains(self.give_it(dan, tag="CheckIn"), "has been deleted")
        self.assertEqual(everything(), before)

    def test_a_persons_page_shows_what_they_hold_and_what_it_allows(self):
        give(self.bea.pk, role=self.writers, by=SYSTEM)
        give(self.bea.pk, tag="KitchenReader", by=SYSTEM)
        response = self.get(person_at(self.bea))
        self.assertContains(response, BEA)
        self.assertContains(response, "Writers")
        for name in ("Committer", "LetterReader", "KitchenReader"):
            self.assertContains(response, TAGS[name].gates)
        # What can be given is what they don't have.
        roles = self.give_form(self.bea, "role")["options"]["role"]
        self.assertEqual(roles, ["", str(self.door.pk)])
        tags = self.give_form(self.bea, "tag")["options"]["tag"]
        self.assertNotIn("KitchenReader", tags)
        self.assertIn("Committer", tags)  # held through a Role, so it can still be given singly

    def test_giving_a_role_warns_then_gives(self):
        before = everything()
        warning = self.give_it(self.bea, role=str(self.writers.pk))
        self.assertContains(warning, f"Give {labelled('Bea', BEA)} the Role “Writers”")
        self.assertEqual(affected(warning), {self.bea.pk: (["Committer", "LetterReader"], [])})
        self.assertEqual(everything(), before)
        self.assert_done(self.confirm(warning), person_at(self.bea))
        self.assertEqual(held(self.bea), ["Writers"])
        self.assertEqual(grant_of(self.bea, role=self.writers).created_by, self.ada.pk)
        self.assertContains(self.get(person_at(self.bea)), "The change was saved.")
        self.assertNotContains(self.get(person_at(self.bea)), "The change was saved.")

    def test_giving_and_taking_away_a_single_tag(self):
        self.assert_done(self.confirm(self.give_it(self.bea, tag="CheckIn")), person_at(self.bea))
        self.assertEqual(held(self.bea), ["CheckIn"])
        address = person_at(self.bea, f"take-away/{grant_of(self.bea, tag='CheckIn').pk}/")
        data = filled(self.get(person_at(self.bea)), address)
        before = everything()
        warning = self.browser.post(address, data)
        self.assertContains(warning, f"Take the tag CheckIn away from {labelled('Bea', BEA)}")
        self.assertEqual(affected(warning), {self.bea.pk: ([], ["CheckIn"])})
        self.assertContains(warning, "<strong>Loses:</strong>")
        self.assertEqual(everything(), before)
        self.assert_done(self.confirm(warning), person_at(self.bea))
        self.assertEqual(held(self.bea), [])
        self.assertContains(self.browser.post(address), "already been taken away")

    def test_taking_a_role_away_keeps_what_is_held_another_way(self):
        give(self.bea.pk, role=self.writers, by=SYSTEM)
        give(self.bea.pk, role=self.door, by=SYSTEM)
        address = person_at(self.bea, f"take-away/{grant_of(self.bea, role=self.writers).pk}/")
        warning = self.browser.post(address)
        self.assertEqual(affected(warning), {self.bea.pk: ([], ["Committer"])})
        self.assertEqual(warning.context["role_now"]["name"], "Writers")

    def test_someone_who_has_it_already_is_not_given_it_twice(self):
        give(self.bea.pk, tag="CheckIn", by=SYSTEM)
        before = everything()
        self.assertContains(self.give_it(self.bea, tag="CheckIn"), "already have it")
        self.assertEqual(everything(), before)

    def test_given_meanwhile_leaves_nothing_to_do(self):
        warning = self.give_it(self.bea, tag="CheckIn")
        give(self.bea.pk, tag="CheckIn", by=SYSTEM)
        before = everything()
        response = self.confirm(warning)
        self.assertContains(response, CHANGED_SINCE)
        self.assertContains(response, "already have it")
        self.assertEqual(everything(), before)

    def test_a_role_changed_after_the_warning_warns_again(self):
        warning = self.give_it(self.bea, role=str(self.writers.pk))
        change_role(self.writers, tags=["EventHost"])
        again = self.confirm(warning)
        self.assertContains(again, CHANGED_SINCE)
        self.assertEqual(names(again.context["role_now"]["tags"]), ["EventHost"])
        self.assertEqual(held(self.bea), [])
        self.assert_done(self.confirm(again), person_at(self.bea))
        self.assertEqual(tags_of(self.bea.pk), {"EventHost"})

    def test_a_role_deleted_after_the_warning_is_explained(self):
        warning = self.give_it(self.bea, role=str(self.writers.pk))
        save(Delete(stored(self.writers)), by=SYSTEM)
        response = self.confirm(warning)
        self.assertContains(response, "There is no such Role, or it has been deleted.")
        self.assertEqual(held(self.bea), [])

    def test_a_grant_of_a_deleted_role_can_still_be_taken_away(self):
        give(self.bea.pk, role=self.writers, by=SYSTEM)
        save(Delete(stored(self.writers)), by=SYSTEM)
        response = self.get(person_at(self.bea))
        self.assertContains(response, "A deleted Role")
        self.assertNotContains(response, "Writers")
        address = person_at(self.bea, f"take-away/{grant_of(self.bea, role=self.writers).pk}/")
        warning = self.browser.post(address, filled(response, address))
        self.assertContains(warning, "No one gains or loses a tag.")
        self.assertNotContains(warning, "Writers")
        self.assert_done(self.confirm(warning), person_at(self.bea))
        self.assertEqual(held(self.bea), [])

    def test_remove_all_staff_access_warns_then_removes(self):
        give(self.bea.pk, role=self.writers, by=SYSTEM)
        give(self.bea.pk, tag="Staff", by=SYSTEM)
        give(self.bea.pk, tag="root", by=SYSTEM)
        address = person_at(self.bea, "remove-all/")
        data = filled(self.get(person_at(self.bea)), address)
        before = everything()
        warning = self.browser.post(address, data)
        self.assertEqual(
            affected(warning), {self.bea.pk: ([], ["Staff", "Committer", "LetterReader"])}
        )
        self.assertEqual(everything(), before)
        self.assert_done(self.confirm(warning), person_at(self.bea))
        self.assertEqual(held(self.bea), ["root"])
        actions = Change.objects.filter(record_kind="grant", part="removed_at", op="update")
        self.assertEqual(len({line.action_id for line in actions}), 1)
        self.assertContains(self.browser.post(address), "nothing this would take away")

    def test_one_more_to_remove_since_the_warning_warns_again(self):
        give(self.bea.pk, tag="Staff", by=SYSTEM)
        warning = self.browser.post(person_at(self.bea, "remove-all/"))
        give(self.bea.pk, tag="CheckIn", by=SYSTEM)
        again = self.confirm(warning)
        self.assertContains(again, CHANGED_SINCE)
        self.assertEqual(affected(again), {self.bea.pk: ([], ["Staff", "CheckIn"])})
        self.assertEqual(held(self.bea), ["CheckIn", "Staff"])

    def test_an_account_deleted_after_the_warning_is_explained(self):
        give(self.bea.pk, tag="Staff", by=SYSTEM)
        warning = self.browser.post(person_at(self.bea, "remove-all/"))
        save(Delete(self.bea), by=SYSTEM)
        before = everything()
        response = self.confirm(warning)
        self.assertContains(response, "has been deleted")
        self.assertEqual(everything(), before)

    def test_refusals_of_a_form_made_by_hand_are_in_plain_words(self):
        cases = (
            ({}, "Choose a Role or a tag to give."),
            ({"role": ""}, "Choose a Role or a tag to give."),
            ({"tag": "CheckIn", "role": str(self.writers.pk)}, "Choose one thing to give"),
            ({"tag": "Wizard"}, "Select a valid choice."),
            ({"role": "Writers"}, "Enter a valid UUID."),
            ({"role": str(uuid.uuid4())}, "There is no such Role, or it has been deleted."),
        )
        for data, told in cases:
            with self.subTest(data=data):
                before = everything()
                response = self.browser.post(person_at(self.bea, "give/"), data)
                self.assertContains(response, told)
                self.assertEqual(everything(), before)

    def test_another_persons_grant_is_not_found_under_this_one(self):
        other = give(self.cat.pk, tag="CheckIn", by=SYSTEM)
        before = everything()
        for grant_id in (other.pk, uuid.uuid4()):
            address = person_at(self.bea, f"take-away/{grant_id}/")
            self.assertEqual(self.browser.post(address).status_code, 404)
        self.assertEqual(everything(), before)

    def test_a_link_changes_nothing(self):
        grant = give(self.bea.pk, tag="CheckIn", by=SYSTEM)
        before = everything()
        for what in ("give/", "remove-all/", f"take-away/{grant.pk}/"):
            address = person_at(self.bea, what)
            self.assert_done(self.browser.get(address), person_at(self.bea))
        self.assertEqual(everything(), before)

    def test_taking_away_ones_own_tagadmin_is_shown_as_a_loss(self):
        address = person_at(self.ada, f"take-away/{self.admin_grant.pk}/")
        warning = self.browser.post(address)
        self.assertEqual(affected(warning), {self.ada.pk: ([], ["TagAdmin"])})
        self.assertContains(warning, "(you)")
        self.assertContains(self.confirm(warning), NO_LONGER)
        self.assertEqual(self.browser.get(person_at(self.ada)).status_code, 403)


class RootTests(ScreenTestCase):
    def setUp(self):
        super().setUp()
        for person in (self.ada, self.bea):
            give(person.pk, tag="root", by=SYSTEM)

    def switch_to_root_mode(self):
        response = self.browser.post("/root-mode/", {"password": RIGHT})
        self.assert_done(response, "/")

    def root_offered(self, person):
        forms = forms_on(self.get(person_at(person)))
        return any("root" in form["options"].get("tag", []) for form in forms)

    def test_giving_root_needs_root_mode(self):
        self.assertFalse(self.root_offered(self.cat))
        self.assertContains(self.get(person_at(self.cat)), "switch to root mode")
        # Nor is taking it away offered.
        theirs = person_at(self.bea, f"take-away/{grant_of(self.bea, tag='root').pk}/")
        self.assertNotContains(self.get(person_at(self.bea)), theirs)
        for address, data in ((person_at(self.cat, "give/"), {"tag": "root"}), (theirs, {})):
            with self.subTest(address):
                before = everything()
                response = self.browser.post(address, data)
                self.assertContains(response, ROOT_ONLY)
                self.assertTemplateNotUsed(response, "change_warning.html")
                self.assertEqual(everything(), before)

        self.switch_to_root_mode()
        self.assertTrue(self.root_offered(self.cat))
        self.assertContains(self.get(person_at(self.bea)), theirs)
        before = everything()
        warning = self.browser.post(person_at(self.cat, "give/"), {"tag": "root"})
        self.assertEqual(affected(warning), {self.cat.pk: (["root"], [])})
        self.assertEqual(everything(), before)  # the root log too
        self.assert_done(self.confirm(warning), person_at(self.cat))
        self.assertEqual(held(self.cat), ["root"])
        entry = RootLogEntry.objects.filter(record_kind="grant", part="tag").latest("seq")
        self.assertEqual((entry.after, entry.actor_id), ("root", self.ada.pk))

    def test_leaving_root_mode_after_the_warning_refuses_the_change(self):
        self.switch_to_root_mode()
        warning = self.browser.post(person_at(self.cat, "give/"), {"tag": "root"})
        self.browser.post("/root-mode/leave/")
        before = everything()
        response = self.confirm(warning)
        self.assertContains(response, ROOT_ONLY)
        self.assertEqual(everything(), before)

    def test_refusals_from_the_rules_are_shown(self):
        self.switch_to_root_mode()
        address = person_at(self.bea, f"take-away/{grant_of(self.bea, tag='root').pk}/")
        before = everything()
        response = self.browser.post(address)
        self.assertContains(response, "This would leave fewer than 2 people with root.")
        self.assertEqual(everything(), before)


class PermissionTests(ScreenTestCase):
    """Dan holds no tags, and then TagAdmin."""

    def setUp(self):
        super().setUp()
        self.writers = make_role("Writers", "Committer")
        self.grant = give(self.bea.pk, role=self.writers, by=SYSTEM)
        self.dan = make_person(DAN, name="Dan")
        install_default_roles(SYSTEM)
        self.plot = Role.objects.get(default_key="Plot")
        change_role(self.plot, tags=["Committer"])
        self.pages = (ROLES, NEW, role_at(self.writers), ACCESS, person_at(self.bea))
        self.posts = (
            (NEW, {"name": "Scribes"}),
            (role_at(self.writers), None),  # as its own form sends it
            (role_at(self.writers, "delete/"), {}),
            (role_at(self.plot, "put-back/"), {}),
            (person_at(self.bea, "give/"), {"tag": "CheckIn"}),
            (person_at(self.bea, f"take-away/{self.grant.pk}/"), {}),
            (person_at(self.bea, "remove-all/"), {}),
        )
        self.edit_data = self.edit_form(self.writers, tags=["CheckIn"])

    def test_each_screen_needs_tagadmin(self):
        client = self.device(DAN)
        before = everything()
        with mock.patch.object(core.views.warning, "preview") as previewed:
            for address in self.pages:
                with self.subTest(address):
                    response = client.get(address)
                    self.assertContains(response, "You don&#x27;t hold TagAdmin.", status_code=403)
                    self.assertNotContains(response, BEA, status_code=403)
            for address, data in self.posts:
                for sent in (self.edit_data if data is None else data, {"confirmation": "x"}):
                    with self.subTest(address, sent=sent):
                        response = client.post(address, sent)
                        self.assertContains(
                            response, "You don&#x27;t hold TagAdmin.", status_code=403
                        )
                        self.assertNotContains(response, "Writers", status_code=403)
        previewed.assert_not_called()
        self.assertEqual(everything(), before)

        give(self.dan.pk, tag="TagAdmin", by=SYSTEM)
        client = self.with_code(DAN)
        for address in self.pages:
            with self.subTest(address):
                self.assertContains(self.get(address, client), "because you hold TagAdmin")
        for address, data in self.posts:
            with self.subTest(address):
                response = client.post(address, self.edit_data if data is None else data)
                self.assertContains(response, "Check before saving")

    def test_a_missing_record_is_answered_the_same_to_those_who_may_not_ask(self):
        client = self.device(DAN)
        nobody = uuid.uuid4()
        for address, post in ((f"{ROLES}{nobody}/", "delete/"), (f"{ACCESS}{nobody}/", "give/")):
            self.assertEqual(client.get(address).status_code, 403)
            self.assertEqual(client.post(address + post).status_code, 403)

    def test_tagadmin_without_a_code_is_not_enough(self):
        give(self.dan.pk, tag="TagAdmin", by=SYSTEM)
        client = self.device(DAN)
        for address in self.pages:
            self.assertEqual(client.get(address)["Location"].split("?")[0], "/code/")

    def test_the_header_links_to_these_screens_only_for_those_who_may_use_them(self):
        for shown, client in ((True, self.browser), (False, self.device(DAN))):
            response = client.get("/")
            for address in (ROLES, ACCESS):
                self.assertEqual(f'href="{address}"' in response.content.decode(), shown, address)


class OneTransactionTests(Screens, BunnyTransactionTestCase):
    """Real commits, so that another connection can try to get in between."""

    def test_nothing_can_slip_between_checking_and_applying(self):
        writers = make_role("Writers", "Committer")
        warning = self.edit(writers, tags=["CheckIn"])
        real = core.views.warning.fingerprint
        done = threading.Event()

        def someone_else():
            try:
                give(self.cat.pk, role=writers, by=SYSTEM)
                done.set()
            finally:
                connection.close()  # each thread opens its own

        thread = threading.Thread(target=someone_else)
        got_in = []

        def then_they_try(changes):
            found = real(changes)
            thread.start()
            got_in.append(done.wait(timeout=1))
            return found

        with mock.patch.object(core.views.warning, "fingerprint", then_they_try):
            self.assert_done(self.confirm(warning), ROLES)
        thread.join(timeout=20)
        self.assertEqual(got_in, [False])
        self.assertTrue(done.is_set())  # and it went through afterwards
        change = Change.objects.filter(record_id=writers.pk, op="update", part="tags").get()
        grant = Change.objects.filter(record_kind="grant", part="role").latest("seq")
        self.assertLess(change.seq, grant.seq)

    def test_a_second_press_that_was_waiting_is_told_it_was_saved(self):
        writers = make_role("Writers", "Committer")
        warning = self.edit(writers, tags=["CheckIn"])
        token = self.token(warning)
        # Another request of the same sign-in, which reads its session before the first
        # one is done.
        second, answers = same_browser(self.browser), []
        real = core.views.warning.fingerprint

        def press_again():
            try:
                answers.append(second.post(role_at(writers), {"confirmation": token}))
            finally:
                connection.close()

        thread = threading.Thread(target=press_again)

        def then_it_is_pressed_again(changes):
            found = real(changes)
            if not thread.ident:
                thread.start()
                thread.join(timeout=1)  # it gets as far as waiting for the write lock
            return found

        with mock.patch.object(core.views.warning, "fingerprint", then_it_is_pressed_again):
            self.assert_done(self.confirm(warning, token=token), ROLES)
        thread.join(timeout=20)
        self.assertEqual([response.status_code for response in answers], [200])
        self.assertContains(answers[0], ALREADY)
        lines = Change.objects.filter(record_id=writers.pk, op="update", part="tags")
        self.assertEqual(lines.count(), 1)
        # What was said to the second request is not said again, and what it wrote of the
        # session didn't undo what the first noted.
        self.assertNotContains(self.get(ROLES), SAVED)
        self.assertContains(self.confirm(warning, token=token), ALREADY)
