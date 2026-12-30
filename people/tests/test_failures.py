import datetime

from django.test import override_settings
from django.utils import timezone

from core.testing import BunnyTestCase
from people import failures
from people.models import FailedSignIn
from people.tests.helpers import at

ADA, IP = "ada@example.org", "192.0.2.1"


def note(times, email=ADA, ip=IP):
    for _ in range(times):
        failures.note(email, ip)


class FailureTests(BunnyTestCase):
    def test_the_fifth_locks(self):
        note(4)
        self.assertFalse(failures.is_locked(ADA, IP))
        note(1)
        self.assertTrue(failures.is_locked(ADA, IP))

    def test_only_that_account_from_that_address(self):
        note(5)
        self.assertFalse(failures.is_locked(ADA, "192.0.2.2"))
        self.assertFalse(failures.is_locked("bea@example.org", IP))

    def test_capitals_and_spaces_count_together(self):
        note(3)
        note(2, email=" Ada@Example.org ")
        self.assertTrue(failures.is_locked(ADA, IP))
        self.assertTrue(failures.is_locked("ADA@EXAMPLE.ORG", IP))

    def test_ipv6_neighbours_count_as_one_address(self):
        for last in range(1, 6):
            note(1, ip=f"2001:db8:1:2::{last}")
        self.assertTrue(failures.is_locked(ADA, "2001:db8:1:2:ffff:ffff:ffff:ffff"))
        self.assertTrue(failures.is_locked(ADA, "2001:0DB8:0001:0002::9"))
        self.assertFalse(failures.is_locked(ADA, "2001:db8:1:3::1"))

    def test_an_ipv4_address_written_as_ipv6_is_still_that_ipv4_address(self):
        note(5, ip="::ffff:192.0.2.1")
        self.assertTrue(failures.is_locked(ADA, "192.0.2.1"))
        self.assertFalse(failures.is_locked(ADA, "::ffff:192.0.2.2"))
        self.assertFalse(failures.is_locked(ADA, "192.0.2.2"))

    def test_a_link_local_zone_makes_no_difference(self):
        note(5, ip="fe80::1%en0")
        self.assertTrue(failures.is_locked(ADA, "fe80::2%en1"))

    def test_something_that_is_no_address_still_counts(self):
        note(5, ip="")
        self.assertTrue(failures.is_locked(ADA, ""))
        self.assertFalse(failures.is_locked(ADA, IP))

    def test_the_lock_ends_after_15_minutes(self):
        start = timezone.now()
        with at(start):
            note(5)
        with at(start + datetime.timedelta(minutes=14, seconds=59)):
            self.assertTrue(failures.is_locked(ADA, IP))
        with at(start + datetime.timedelta(minutes=15, seconds=1)):
            self.assertFalse(failures.is_locked(ADA, IP))

    def test_clear_forgets_that_account_and_address_only(self):
        note(5)
        note(5, ip="192.0.2.2")
        failures.clear(" Ada@Example.org", IP)
        self.assertFalse(failures.is_locked(ADA, IP))
        self.assertTrue(failures.is_locked(ADA, "192.0.2.2"))

    def test_the_email_is_kept_only_as_a_keyed_hash(self):
        note(1)
        row = FailedSignIn.objects.values().get()
        self.assertEqual(set(row), {"id", "email_hash", "address", "at"})
        self.assertNotIn(ADA, {str(value) for value in row.values()})
        self.assertRegex(row["email_hash"], r"\A[0-9a-f]{64}\Z")
        self.assertEqual((len(row["email_hash"]), row["address"]), (64, IP))
        with override_settings(SECRET_KEY="another-key-" * 5):
            self.assertFalse(failures.is_locked(ADA, IP))
            note(1)
        self.assertEqual(FailedSignIn.objects.values("email_hash").distinct().count(), 2)

    def test_count_try_counts_each_try_until_the_lock(self):
        counted = [failures.count_try(ADA, IP) for _ in range(7)]
        self.assertEqual([row is not None for row in counted], [True] * 5 + [False] * 2)
        self.assertEqual(FailedSignIn.objects.count(), 5)  # a refused try isn't counted

    def test_a_withdrawn_try_no_longer_counts(self):
        note(4)
        failures.withdraw(failures.count_try(ADA, IP))
        self.assertFalse(failures.is_locked(ADA, IP))
        self.assertEqual(FailedSignIn.objects.count(), 4)
