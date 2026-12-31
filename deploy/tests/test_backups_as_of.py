"""deploy/backups_as_of.py, which copies the backups as they were at a chosen time.

Nothing here reaches AWS: FakeS3 stands in for the backups bucket, with its versions and delete
markers. What it is asked for is checked against the SDK's own description of S3.
"""

import base64
import hashlib
import io
import itertools
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

import botocore.session
from botocore.exceptions import ClientError
from botocore.validate import validate_parameters
from django.test import SimpleTestCase

from deploy import backups_as_of

BUCKET = "made-up-backups"
NOW = datetime(2026, 3, 20, 9, 30, 15, tzinfo=UTC)
NAME = "as-of-20260302-1200-made-20260320-0930"
ASKED = ["2026-03-02 12:00"]
_S3 = botocore.session.get_session().get_service_model("s3")


def on(day, hour=12, minute=0, second=0):
    return datetime(2026, 3, day, hour, minute, second, tzinfo=UTC)


class FakeS3:
    """The backups bucket, as far as the tool uses S3. Each name keeps every version of it, and
    a removal adds a delete marker. It lists a few at a time, as S3 lists a thousand.
    """

    A_PAGE = 3

    def __init__(self):
        self.history = {}  # key -> [(when, version id, content, or None for a delete marker)]
        self.writes = []  # the keys written by a client, in order
        self.copies_before_it_fails = None
        self.failure = None
        self._ids = itertools.count(1)

    # -- what happened before the tool is run

    def stored(self, key, content, when):
        self.history.setdefault(key, []).append((when, f"v{next(self._ids)}", content))

    def removed(self, key, when):
        self.stored(key, None, when)

    def current(self, prefix=""):
        """What is there now: the name and content of each file."""
        return {
            key: versions[-1][2]
            for key, versions in self.history.items()
            if key.startswith(prefix) and versions[-1][2] is not None
        }

    def everything(self, prefix):
        return {key: list(versions) for key, versions in self.history.items()
                if key.startswith(prefix)}

    # -- S3

    def _asked(self, operation, values):
        validate_parameters(values, _S3.operation_model(operation).input_shape)
        if values["Bucket"] != BUCKET:
            raise _error("NoSuchBucket", operation)

    def _listed(self, prefix):
        for key in sorted(self.history):
            if not key.startswith(prefix):
                continue
            versions = self.history[key]
            for number, (when, version, content) in enumerate(reversed(versions)):
                entry = {"Key": key, "VersionId": version, "IsLatest": number == 0,
                         "LastModified": when}
                if content is not None:
                    entry["Size"] = len(content)
                yield "DeleteMarkers" if content is None else "Versions", entry

    def list_object_versions(self, **values):
        self._asked("ListObjectVersions", values)
        listed = list(itertools.islice(self._listed(values["Prefix"]), values.get("MaxKeys", 1000)))
        return self._page(listed)

    def get_paginator(self, operation):
        assert operation == "list_object_versions", operation
        fake = self

        class Paginator:
            def paginate(self, **values):
                fake._asked("ListObjectVersions", values)
                listed = list(fake._listed(values["Prefix"]))
                for start in range(0, max(len(listed), 1), fake.A_PAGE):
                    yield fake._page(listed[start : start + fake.A_PAGE])

        return Paginator()

    def _page(self, listed):
        page = {}
        for kind, entry in listed:
            page.setdefault(kind, []).append(entry)
        return page

    def copy_object(self, **values):
        source = values["CopySource"]
        self._asked(
            "CopyObject",
            {**values, "CopySource": f"{source['Bucket']}/{source['Key']}"},
        )
        # A bucket with a lock may refuse a copy that names no checksum.
        if values.get("ChecksumAlgorithm") != "SHA256":
            raise _error("InvalidRequest", "CopyObject")
        if self.copies_before_it_fails is not None:
            if not self.copies_before_it_fails:
                raise self.failure or _error("SlowDown", "CopyObject")
            self.copies_before_it_fails -= 1
        for _, version, content in self.history[source["Key"]]:
            if version == source["VersionId"] and content is not None:
                self.writes.append(values["Key"])
                self.stored(values["Key"], content, NOW)
                return {}
        raise _error("NoSuchVersion", "CopyObject")

    def put_object(self, **values):
        self._asked("PutObject", values)
        digest = base64.b64encode(hashlib.md5(values["Body"]).digest()).decode()
        # A bucket with a lock takes no file without a checksum.
        assert values["ContentMD5"] == digest
        self.writes.append(values["Key"])
        self.stored(values["Key"], values["Body"], NOW)
        return {}


def _error(code, operation):
    return ClientError({"Error": {"Code": code, "Message": "made-up detail"}}, operation)


def a_bucket():
    """Two days of backups, and then what a broken-into server might do."""
    fake = FakeS3()
    first = "daily/2026-03-01"
    fake.stored(f"{first}/config", b"config of the 1st", on(1, 10))
    fake.stored(f"{first}/keys/k1", b"key", on(1, 10))
    fake.stored(f"{first}/data/aa/pack1", b"pack one", on(1, 10))
    fake.stored(f"{first}/index/i1", b"index one", on(1, 10))
    fake.stored(f"{first}/snapshots/s1", b"snapshot one", on(1, 10))
    fake.stored(f"{first}/locks/lock1", b"a lock", on(1, 10))
    fake.removed(f"{first}/locks/lock1", on(1, 10, 1))
    fake.stored("daily/2026-03-02/config", b"config of the 2nd", on(2, 11))
    fake.stored("daily/2026-03-02/keys/k2", b"key two", on(2, 11))
    fake.stored("daily/2026-03-02/snapshots/s2", b"snapshot two", on(2, 12))  # at the very time
    # Since the time that is asked for: written over, removed, and added.
    fake.stored(f"{first}/data/aa/pack1", b"rubbish", on(3))
    fake.removed(f"{first}/snapshots/s1", on(3))
    fake.stored("daily/2026-03-02/snapshots/s3", b"a damaged one", on(2, 12, 0, 1))
    fake.stored("daily/2026-03-03/snapshots/s4", b"another", on(3))
    return fake


# The copy of a_bucket() as it was at ASKED, without the file that says it is whole.
AS_IT_WAS = {
    "2026-03-01/config": b"config of the 1st",
    "2026-03-01/keys/k1": b"key",
    "2026-03-01/data/aa/pack1": b"pack one",
    "2026-03-01/index/i1": b"index one",
    "2026-03-01/snapshots/s1": b"snapshot one",
    "2026-03-02/config": b"config of the 2nd",
    "2026-03-02/keys/k2": b"key two",
    "2026-03-02/snapshots/s2": b"snapshot two",
}


class CopyTestCase(SimpleTestCase):
    def setUp(self):
        self.fake = a_bucket()
        self.said = io.StringIO()
        self.complained = io.StringIO()
        self.asked = []  # what was on the screen at each question

    def run_it(self, *arguments, typed="copy", now=NOW):
        def answer(question):
            self.asked.append(self.said.getvalue() + question)
            if isinstance(typed, BaseException):
                raise typed
            return typed

        with mock.patch("sys.stdout", self.said), mock.patch("sys.stderr", self.complained):
            with mock.patch("builtins.input", answer):
                return backups_as_of.main(
                    [BUCKET, *(arguments or ASKED)], client_for=lambda: self.fake, now=now
                )

    def copied(self, name=NAME):
        return {key.removeprefix(f"{name}/"): content
                for key, content in self.fake.current(f"{name}/").items()}

    def output(self):
        return self.said.getvalue() + self.complained.getvalue()


class CopyingTests(CopyTestCase):
    def test_it_copies_the_backups_as_they_were_at_that_time(self):
        self.assertEqual(self.run_it(), 0, self.output())
        copied = self.copied()
        whole = copied.pop("copy-is-whole")
        self.assertEqual(copied, AS_IT_WAS)
        self.assertEqual(
            json.loads(whole), {"as_of": "2026-03-02T12:00:00+00:00", "files": 8,
                                "bytes": sum(map(len, AS_IT_WAS.values()))}
        )
        # --from first: a server too old to know it then turns the command down, rather than
        # restore the newest backup with the name left off.
        self.assertIn(f"sudo bunny restore --from {NAME} --replace", self.said.getvalue())

    def test_nothing_is_removed_and_nothing_written_outside_the_new_folder(self):
        before = self.fake.everything("daily/")
        self.assertEqual(self.run_it(), 0, self.output())
        self.assertEqual(self.fake.everything("daily/"), before)
        self.assertEqual(len(self.fake.writes), 9)
        for key in self.fake.writes:
            self.assertTrue(key.startswith(f"{NAME}/"), key)
        # FakeS3 has no way to remove anything, so a call for one would have failed.
        self.assertFalse(hasattr(self.fake, "delete_object"))

    def test_the_file_that_says_it_is_whole_is_written_last(self):
        self.run_it()
        self.assertEqual(self.fake.writes[-1], f"{NAME}/copy-is-whole")

    def test_a_time_can_be_typed_in_several_ways(self):
        for arguments in (["2026-03-02", "12:00"], ["2026-03-02T12:00Z"],
                          ["2026-03-02 12:00 UTC"], ["2026-03-02", "12:00", "UTC"]):
            with self.subTest(arguments):
                self.fake = a_bucket()
                self.assertEqual(self.run_it(*arguments), 0, self.output())
                self.assertEqual(len(self.copied()), 9)

    def test_a_removal_in_the_same_second_counts(self):
        # In one page, and with the list cut up, as which comes first depends on it.
        for a_page in (1000, 1):
            with self.subTest(a_page=a_page):
                self.fake = a_bucket()
                self.fake.A_PAGE = a_page
                self.fake.stored("daily/2026-03-02/locks/quick", b"lock", on(2, 11, 30))
                self.fake.removed("daily/2026-03-02/locks/quick", on(2, 11, 30))
                self.fake.stored("daily/2026-03-02/locks/quick", b"later", on(4))
                self.assertEqual(self.run_it(), 0, self.output())
                self.assertNotIn("2026-03-02/locks/quick", self.copied())

    def test_what_is_to_be_copied_is_shown_before_anything_is_written(self):
        self.assertEqual(self.run_it(typed="no"), 1)
        self.assertEqual(self.fake.writes, [])
        (seen,) = self.asked
        for text in (
            "as they were at 2026-03-02 12:00 UTC",
            "2026-03-01: 1 backup, 5 files",
            "2026-03-02: 1 backup, 3 files",
            "2 days, 2 backups, 8 files, 0.1 kB",
            "The newest backup in it was stored at 2026-03-02 12:00 UTC",
            NAME,
            "Nobody can remove the copy for 30 days",
            'Type "copy"',
        ):
            self.assertIn(text, seen)
        self.assertIn("Nothing was copied", self.output())

    def test_nothing_is_copied_without_the_word(self):
        for typed in ("", "yes", "COPY", EOFError(), KeyboardInterrupt()):
            with self.subTest(typed=repr(typed)):
                self.assertEqual(self.run_it(typed=typed), 1)
                self.assertEqual(self.fake.writes, [])
                self.assertIn("Nothing was copied", self.output())


class SetsThatCannotBeOpenedTests(CopyTestCase):
    """A backup can only be opened if its set has its settings file and a key."""

    def add_broken_sets(self):
        for number, has in ((2, ("config",)), (3, ("keys/k",)), (4, ())):
            folder = f"daily/2026-03-02-{number}"
            for name in (*has, "snapshots/s"):
                self.fake.stored(f"{folder}/{name}", b"x", on(2, 11, 45))

    def test_their_backups_are_not_counted_and_are_warned_of(self):
        self.add_broken_sets()
        self.assertEqual(self.run_it(), 0, self.output())
        said = self.said.getvalue()
        self.assertIn("2026-03-02: 1 backup, 8 files", said)
        self.assertIn("2 days, 2 backups, 13 files", said)
        self.assertIn("The newest backup in it was stored at 2026-03-02 12:00 UTC", said)
        (seen,) = self.asked
        for folder in ("2026-03-02-2", "2026-03-02-3", "2026-03-02-4"):
            self.assertIn(f"Warning: 1 backup in {folder} can't be opened", seen)
        # They are copied all the same: the copy is of what was there.
        self.assertIn("2026-03-02-4/snapshots/s", self.copied())

    def test_one_newer_than_the_others_is_not_the_newest(self):
        self.fake.stored("daily/2026-03-02-2/snapshots/s", b"x", on(2, 11, 59))
        self.fake.stored("daily/2026-03-01-2/snapshots/s", b"x", on(2, 12))
        self.assertEqual(self.run_it("2026-03-02 11:59"), 0, self.output())
        self.assertIn(
            "The newest backup in it was stored at 2026-03-01 10:00 UTC", self.said.getvalue()
        )

    def test_with_no_other_backup_there_is_nothing_to_copy(self):
        self.fake = FakeS3()
        self.add_broken_sets()
        self.assertEqual(self.run_it(), 1, self.output())
        self.assertIn("Warning: 1 backup in 2026-03-02-2 can't be opened", self.output())
        self.assertIn("holds no backup", self.output())
        self.assertEqual(self.fake.writes, [])
        self.assertEqual(self.asked, [])


class RefusedTests(CopyTestCase):
    def assert_nothing_done(self, says, *arguments, **kwargs):
        self.assertEqual(self.run_it(*arguments, **kwargs), 1, self.output())
        self.assertIn(says, self.output())
        self.assertIn("Nothing was copied", self.output())
        self.assertEqual(self.fake.writes, [])
        self.assertEqual(self.asked, [])  # there is nothing to agree to

    def test_a_folder_that_already_holds_anything_is_refused(self):
        for kind, do in (
            ("a file", lambda: self.fake.stored(f"{NAME}/x", b"x", on(19))),
            ("only a removed file", lambda: self.fake.removed(f"{NAME}/x", on(19))),
        ):
            with self.subTest(kind):
                self.fake = a_bucket()
                do()
                self.assert_nothing_done("already holds something")

    def test_a_time_before_the_first_backup(self):
        self.assert_nothing_done("holds no backup", "2026-03-01 09:00")

    def test_a_time_with_files_but_no_backup(self):
        self.fake = FakeS3()
        self.fake.stored("daily/2026-03-01/config", b"config", on(1, 10))
        self.assert_nothing_done("holds no backup")

    def test_a_time_further_back_than_the_storage_keeps(self):
        self.assert_nothing_done("keeps each file for 30 days", now=on(2, 12) + timedelta(days=31))
        self.assertIn("2026-03-03 12:00 UTC", self.output())  # the furthest back there is

    def test_a_time_just_inside_what_the_storage_keeps(self):
        self.assertEqual(self.run_it(now=on(2, 12) + timedelta(days=29, hours=23)), 0,
                         self.output())

    def test_a_time_that_has_not_come(self):
        self.assert_nothing_done("hasn't come yet", "2026-03-20 09:31")

    def test_what_is_not_a_time(self):
        for arguments in (["yesterday"], ["2026-03-02"], ["2026-13-02 12:00"],
                          ["2026-03-02 12:00 CET"], ["2026-03-02 12:00+01:00"]):
            with self.subTest(arguments):
                self.said, self.complained = io.StringIO(), io.StringIO()
                self.assertEqual(self.run_it(*arguments), 2)
                self.assertIn("UTC", self.complained.getvalue())
                self.assertEqual(self.fake.writes, [])

    def test_without_a_bucket_and_a_time_it_says_how_to_use_it(self):
        with mock.patch("sys.stderr", self.complained):
            for arguments in ([], [BUCKET], ["Not A Bucket", "2026-03-02 12:00"]):
                self.assertEqual(backups_as_of.main(arguments, client_for=None), 2)
        self.assertIn("python3 -m deploy.backups_as_of", self.complained.getvalue())

    def test_a_bucket_that_cannot_be_listed_is_said_by_name_alone(self):
        with mock.patch.object(self.fake, "list_object_versions",
                               side_effect=_error("AccessDenied", "ListObjectVersions")):
            self.assert_nothing_done("AccessDenied")
        self.assertNotIn("made-up detail", self.output())


class PartWayTests(CopyTestCase):
    def assert_not_whole(self, done):
        self.assertEqual(self.fake.current(f"{NAME}/").get(f"{NAME}/copy-is-whole"), None)
        said = self.complained.getvalue()
        self.assertIn(f"{done} of 8 files", said)
        self.assertIn(f"{NAME} is NOT whole", said)
        self.assertIn("run the same command again", said)
        self.assertNotIn("--from", self.said.getvalue())

    def test_a_copy_that_fails_part_way_is_not_taken_for_a_whole_one(self):
        self.fake.copies_before_it_fails = 3
        self.assertEqual(self.run_it(), 1, self.output())
        self.assert_not_whole(3)
        self.assertIn("SlowDown", self.complained.getvalue())
        self.assertNotIn("made-up detail", self.output())

    def test_nor_one_that_is_interrupted(self):
        self.fake.copies_before_it_fails = 2
        self.fake.failure = KeyboardInterrupt()
        self.assertEqual(self.run_it(), 1, self.output())
        self.assert_not_whole(2)

    def test_nor_one_that_could_not_be_marked_as_whole(self):
        with mock.patch.object(self.fake, "put_object", side_effect=_error("x", "PutObject")):
            self.assertEqual(self.run_it(), 1, self.output())
        self.assert_not_whole(8)

    def test_run_again_a_minute_later_it_makes_a_new_folder(self):
        self.fake.copies_before_it_fails = 3
        self.assertEqual(self.run_it(), 1)
        self.fake.copies_before_it_fails = None
        self.assertEqual(self.run_it(now=NOW + timedelta(minutes=1)), 0, self.output())
        self.assertEqual(len(self.copied("as-of-20260302-1200-made-20260320-0931")), 9)


class AsAScriptTests(SimpleTestCase):
    def test_it_runs_as_the_written_steps_run_it(self):
        done = subprocess.run(
            [sys.executable, "-m", "deploy.backups_as_of"],
            cwd=Path(backups_as_of.__file__).resolve().parent.parent,
            env={"PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)
        self.assertIn("python3 -m deploy.backups_as_of", done.stderr)
