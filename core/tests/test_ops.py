"""Server settings (§22): the site's name, time zone and colours, and the screen for them."""

import datetime
from unittest import mock

from django.db import DatabaseError, connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from bunnyarchives.keys import MissingKey
from core import ops
from core.merge import save_or_keep
from core.models import AwaitingMerge, Change, OpsParameter
from core.ops import change, get, time_zones
from core.save import SYSTEM, Create, Delete, Refusal, Update, save, versions
from core.testing import BunnyTestCase
from core.tests.helpers import ada, clock
from core.tests.models import Note
from core.tests.test_policies import STATE, ScreenTestCase, make_user

PAGE = "/server-settings/"


class ValueTests(BunnyTestCase):
    def assert_refused(self, name, value, message=""):
        with self.subTest(name=name, value=value):
            before = get(name)
            with self.assertRaisesMessage(Refusal, message):
                change(name, value, by=ada)
            self.assertEqual(get(name), before)

    def test_the_defaults_have_no_row(self):
        self.assertEqual((get("site-name"), get("time-zone")), ("bunnyarchives", "UTC"))
        self.assertEqual(change("time-zone", "UTC", by=ada).changes, ())
        self.assertEqual(OpsParameter.all_objects.count(), 0)

    def test_the_value_and_its_version_are_read_in_one_query(self):
        with self.assertNumQueries(1):
            self.assertEqual(ops.stored("site-name"), ("bunnyarchives", None))
        change("site-name", "Winter", by=ada)
        row = OpsParameter.objects.get()
        with self.assertNumQueries(1):
            found = ops.stored("site-name")
        self.assertEqual(found, ("Winter", versions(row)["value"]))

    def test_a_change_is_kept_and_logged(self):
        change("site-name", "The Long Winter", by=ada)
        done = change("time-zone", "America/New_York", by=ada)
        self.assertEqual(
            (get("site-name"), get("time-zone")), ("The Long Winter", "America/New_York")
        )
        self.assertFalse(any(line.always_logged for line in done.changes))
        line = Change.objects.get(action_id=done.action_id, part="value")
        self.assertEqual((line.after, line.actor_id), ("America/New_York", ada.person_id))

    def test_unknown_time_zone_is_refused(self):
        for value in (
            "Mars/Olympus_Mons", "america/new_york", "", " UTC", "localtime", "Factory",
            "posixrules", "../../etc/passwd", "+05:00", None, 5,
        ):
            self.assert_refused("time-zone", value, "isn't a time zone")

    def test_a_bad_site_name_is_refused(self):
        for value, message in (
            ("", "needs a name"),
            ("   ", "needs a name"),
            (" Winter", "start or end with a space"),
            ("Win\nter", "line breaks"),
            ("\u202eretniW", "direction of writing"),
            ("x" * 61, "60 characters"),
            (None, ""),
        ):
            self.assert_refused("site-name", value, message)

    def test_a_set_the_program_does_not_have_is_refused(self):
        for value in ("", "Library", "midnight"):
            self.assert_refused("colours", value, "Choose one of the sets of colours on the list.")

    def test_there_is_no_address_for_email_until_one_is_set(self):
        self.assertEqual((get("email-address"), get("email-name")), ("", ""))
        change("email-address", "post@example.org", by=ada)
        change("email-name", "The Long Game", by=ada)
        self.assertEqual(
            (get("email-address"), get("email-name")), ("post@example.org", "The Long Game")
        )
        for name in ("email-address", "email-name"):
            change(name, "", by=ada)  # and it can be taken away again
            self.assertEqual(get(name), "")

    def test_an_address_for_email_that_would_not_do_is_refused(self):
        for value in (
            "post", "post@", "@example.org", " post@example.org", "post@example.org\n",
            "Post <post@example.org>", "a@example.org,b@example.org", '"a b"@example.org',
            "p\u00f6st@example.org", "post@ex\u00e4mple.org", "x" * 190 + "@example.org", None,
        ):
            self.assert_refused("email-address", value, "isn't an email address")

    def test_a_bad_name_for_email_is_refused(self):
        for value, message in (
            ("   ", "start or end with a space"),
            ("Ada ", "start or end with a space"),
            ("Ada\r\nBcc: x", "line breaks"),
            ("\u202eadA", "direction of writing"),
            ("x" * 61, "60 characters"),
            (None, ""),
        ):
            self.assert_refused("email-name", value, message)

    def test_the_rules_hold_however_a_setting_is_saved(self):
        with self.assertRaises(Refusal):
            save(Create(OpsParameter(name="time-zone", value="Nowhere")), by=ada)
        with self.assertRaises(Refusal):
            save(Create(OpsParameter(name="smtp-password", value="x")), by=ada)
        change("site-name", "Winter", by=ada)
        row = OpsParameter.objects.get()
        for op in (
            Update(row, {"value": ""}, versions(row)),
            Update(row, {"name": "time-zone"}, versions(row)),
            Delete(row),
        ):
            with self.subTest(op), self.assertRaises(Refusal):
                save(op, by=ada)
        self.assertEqual(get("site-name"), "Winter")


class NoZoneDataTests(BunnyTestCase):
    """A machine with no time zone data, so that Python knows no zone by name."""

    def without_zone_data(self):
        time_zones.cache_clear()
        self.addCleanup(time_zones.cache_clear)
        return mock.patch("zoneinfo.available_timezones", return_value=set())

    def test_utc_can_still_be_chosen(self):
        change("time-zone", "America/New_York", by=ada)
        with self.without_zone_data():
            self.assertEqual(time_zones(), {"UTC"})
            change("time-zone", "UTC", by=ada)
        self.assertEqual(get("time-zone"), "UTC")

    def test_utc_is_shown_without_looking_it_up(self):
        with mock.patch.object(ops, "zoneinfo") as missing, self.assertNoLogs("core.ops"):
            missing.ZoneInfo.side_effect = KeyError("no data")
            self.assertIs(ops.campaign_zone(), datetime.UTC)


class OpsScreenTests(ScreenTestCase):
    def setUp(self):
        super().setUp()
        self.ops = make_user("bea@example.org", "OpsAdmin")
        self.sign_in("bea@example.org")
        self.made_at = datetime.datetime(2026, 7, 1, 12, tzinfo=datetime.UTC)

    def forms(self):
        """What each form was loaded with, in the order of SETTINGS."""
        return STATE.findall(self.client.get(PAGE).content.decode())

    def send(self, name, value, state=None):
        state = state or self.forms()[list(ops.SETTINGS).index(name)]
        return self.client.post(PAGE, {"setting": name, "state": state, "value": value})

    def test_each_setting_is_changed_by_its_own_form(self):
        for name, value in (
            ("site-name", "Winter & Co"),
            ("time-zone", "Europe/Paris"),
            ("colours", "library"),
            ("email-address", "post@example.org"),
            ("email-name", "The Long Game"),
        ):
            with self.subTest(name):
                self.assertRedirects(
                    self.send(name, value), PAGE, fetch_redirect_response=False
                )
                self.assertEqual(get(name), value)
        page = self.client.get(PAGE)
        self.assertContains(page, "The change was saved.")
        self.assertContains(page, 'value="Winter &amp; Co"')
        self.assertContains(page, '<option value="Europe/Paris" selected>')
        self.assertContains(page, '<option value="library" selected>Library</option>')
        self.assertContains(page, 'value="post@example.org"')
        self.assertContains(page, 'value="The Long Game"')

    def test_the_page_says_that_passwords_and_keys_dont_belong_there(self):
        self.assertContains(self.client.get(PAGE), "Passwords and keys don&#x27;t belong here")

    def test_the_site_name_is_on_every_page(self):
        change("site-name", "Winter <Court>", by=ada)
        for url in ("/", PAGE, "/sign-in/"):
            with self.subTest(url):
                page = self.client.get(url)
                self.assertContains(page, "Winter &lt;Court&gt;</a>")
                self.assertContains(page, "Winter &lt;Court&gt;</title>")

    def test_every_page_uses_the_colours_chosen(self):
        signed_out = self.client_class()
        for colours in ("plain", "library"):
            change("colours", colours, by=ada)
            for client, url, status in (
                (self.client, "/", 200),
                (signed_out, "/sign-in/", 200),
                (self.client, "/nowhere/", 404),
            ):
                with self.subTest(url, colours=colours):
                    self.assertContains(
                        client.get(url),
                        f'<html lang="en" data-colours="{colours}">',
                        status_code=status,
                    )

    def test_a_stored_set_that_has_gone_is_drawn_as_plain(self):
        change("colours", "library", by=ada)
        with mock.patch.dict(ops.COLOUR_SETS, {"plain": "Plain"}, clear=True):
            for url in ("/", PAGE):
                with self.subTest(url):
                    self.assertContains(self.client.get(url), 'data-colours="plain"')
            page = self.client.get(PAGE)
            self.assertContains(page, '<option value="" selected>Choose a set of colours</option>')
            self.assertNotContains(page, '<option value="library"')
            self.assertRedirects(
                self.send("colours", "plain"), PAGE, fetch_redirect_response=False
            )
        self.assertEqual(get("colours"), "plain")

    def test_pages_are_plain_if_the_database_cannot_be_read(self):
        change("colours", "library", by=ada)
        signed_out = self.client_class()
        for error in (DatabaseError("malformed"), MissingKey("database")):
            with self.subTest(error), mock.patch.object(ops, "_row", side_effect=error):
                self.assertContains(
                    signed_out.get("/nowhere/"), 'data-colours="plain"', status_code=404
                )

    def test_a_bad_value_is_refused_with_the_reason_and_kept_in_the_box(self):
        response = self.send("site-name", " Winter ")
        self.assertContains(response, "start or end with a space")
        self.assertContains(response, 'value=" Winter "')
        self.assertContains(self.send("time-zone", "Nowhere/Town"), "isn&#x27;t a time zone")
        self.assertEqual(OpsParameter.all_objects.count(), 0)

    def test_an_edit_of_what_someone_else_has_changed_is_kept_for_you(self):
        state = self.forms()[0]
        change("site-name", "Theirs", by=ada)
        response = self.send("site-name", "Mine", state=state)
        self.assertContains(response, "Nothing was changed")
        self.assertEqual(get("site-name"), "Theirs")
        item = AwaitingMerge.objects.get()
        self.assertEqual((item.owner_id, item.submitted), (self.ops.pk, "Mine"))
        page = self.client.get(f"/awaiting-merge/{item.pk}/")
        self.assertContains(page, "Site name")
        self.assertContains(page, "Theirs")

    def test_an_unchanged_value_and_an_unreadable_form_change_nothing(self):
        state = self.forms()[0]
        change("site-name", "Theirs", by=ada)
        self.assertContains(self.send("site-name", "bunnyarchives", state=state), "You didn")
        for wrong in ("nonsense", self.forms()[1]):
            self.assertContains(self.send("site-name", "Mine", state=wrong), "be read")
        self.assertEqual(get("site-name"), "Theirs")
        self.assertEqual(self.client.post(PAGE, {"setting": "no-such"}).status_code, 400)

    def test_each_screen_needs_its_own_tag(self):
        state = self.forms()[0]
        data = {"setting": "site-name", "state": state, "value": "Winter"}
        # bea holds OpsAdmin and not PolicyAdmin.
        self.assertEqual(self.client.get("/policies/").status_code, 403)
        self.assertEqual(self.client.get("/policies/audit-retention/").status_code, 403)
        self.assertEqual(self.client.post("/policies/audit-retention/", {}).status_code, 403)
        # ada holds PolicyAdmin and not OpsAdmin.
        other = self.client_class()
        self.sign_in("ada@example.org", other)
        self.assertEqual(other.get(PAGE).status_code, 403)
        self.assertEqual(other.post(PAGE, data).status_code, 403)
        signed_out = self.client_class()
        self.assertEqual(signed_out.post(PAGE, data).status_code, 302)
        self.assertEqual(OpsParameter.all_objects.count(), 0)
        self.assertNotContains(other.get("/"), f'href="{PAGE}"')
        self.assertContains(self.client.get("/"), f'href="{PAGE}"')

    def test_pages_show_times_in_the_campaign_time_zone(self):
        note = Note(title="A")
        save(Create(note), by=SYSTEM, made_at=self.made_at)
        seen = versions(note)
        save(Update(note, {"title": "B"}, seen), by=ada, made_at=self.made_at)
        by = type(ada)(self.ops.pk)
        save_or_keep(Update(note, {"title": "C"}, seen), by=by, made_at=self.made_at)
        item = AwaitingMerge.objects.get()
        urls = ("/awaiting-merge/", f"/awaiting-merge/{item.pk}/")
        for url in urls:
            self.assertContains(self.client.get(url), "1 July 2026, 12:00 UTC")
        change("time-zone", "America/New_York", by=ada)
        for url in urls:
            self.assertContains(self.client.get(url), "1 July 2026, 08:00 EDT")
        # What is stored stays UTC, and nothing of the zone outlasts the request.
        self.assertEqual(item.created_at, self.made_at)
        self.assertEqual(timezone.get_current_timezone_name(), "UTC")

    def test_the_hour_the_clocks_go_back_says_which_time_it_is(self):
        change("time-zone", "America/New_York", by=ada)
        note = Note(title="A")
        save(Create(note), by=SYSTEM, made_at=self.made_at)
        seen = versions(note)
        save(Update(note, {"title": "B"}, seen), by=ada, made_at=self.made_at)
        by = type(ada)(self.ops.pk)
        # 05:30 and 06:30 UTC are both 1:30 in New York that night.
        for hour, title in ((5, "C"), (6, "D")):
            moment = datetime.datetime(2026, 11, 1, hour, 30, tzinfo=datetime.UTC)
            with clock(moment):
                save_or_keep(Update(note, {"title": title}, seen), by=by, made_at=moment)
        first, second = AwaitingMerge.objects.order_by("created_at")
        listed = self.client.get("/awaiting-merge/")
        self.assertContains(listed, "1 November 2026, 01:30 EDT")
        self.assertContains(listed, "1 November 2026, 01:30 EST")
        for item, zone in ((first, "EDT"), (second, "EST")):
            page = self.client.get(f"/awaiting-merge/{item.pk}/")
            self.assertContains(page, f"refused 1 November 2026, 01:30 {zone}")

    def test_opening_the_page_doesnt_take_the_write_lock(self):
        change("site-name", "Winter", by=ada)
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.client.get(PAGE).status_code, 200)
        opened = [q["sql"] for q in queries if q["sql"].startswith(("SAVEPOINT", "BEGIN"))]
        self.assertEqual(opened, [])

    def test_a_zone_this_machine_doesnt_know_shows_utc_rather_than_breaking(self):
        change("time-zone", "Europe/Paris", by=ada)
        with mock.patch.object(ops, "zoneinfo") as missing, self.assertLogs("core.ops", "ERROR"):
            missing.ZoneInfo.side_effect = KeyError("gone")
            self.assertEqual(self.client.get(PAGE).status_code, 200)
