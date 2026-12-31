"""Where the removal list is kept (operations.storage): a folder, or S3.

Nothing here reaches AWS: see AwsTestCase. S3's answers come from botocore's Stubber, and
"can't be reached" is a server of the test's own, on this computer, that says nothing.
"""

import io
import os
import tempfile
import time
from pathlib import Path

import boto3
from botocore.response import StreamingBody
from botocore.stub import Stubber
from django.test import SimpleTestCase

from deploy.tests.test_keys_in_aws import AwsTestCase
from operations import storage
from operations.tests.test_health import Listener

NAME = "2027/01/11111111-2222-3333-4444-555555555555.json"
OTHER = "2027/02/66666666-7777-8888-9999-000000000000.json"
BUCKET = "made-up-bunnyarchives-removals"


class FolderTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.storage = storage.open_storage(f"folder:{self.folder}")

    def test_what_is_put_can_be_listed_and_read(self):
        self.storage.put(NAME, b"one")
        self.storage.put(OTHER, b"two")
        self.assertEqual(sorted(self.storage.names()), [NAME, OTHER])
        self.assertEqual(self.storage.get(NAME), b"one")
        self.assertEqual((self.folder / NAME).read_bytes(), b"one")

    def test_nothing_is_written_over(self):
        self.storage.put(NAME, b"one")
        self.assertRaises(storage.Taken, self.storage.put, NAME, b"two")
        self.assertEqual(self.storage.get(NAME), b"one")
        self.assertEqual(os.listdir((self.folder / NAME).parent), [Path(NAME).name])

    def test_a_half_made_file_is_not_listed(self):
        self.storage.put(NAME, b"one")
        (self.folder / "2027/01/.half").write_bytes(b"o")
        self.assertEqual(list(self.storage.names()), [NAME])

    def test_what_is_not_there(self):
        self.assertRaises(FileNotFoundError, self.storage.get, NAME)

    def test_a_folder_that_is_not_there_is_not_made(self):
        # An unmounted disk must not look like an empty list, or take entries that vanish.
        gone = storage.open_storage(f"folder:{self.folder}/gone")
        for attempt in (
            lambda: gone.put(NAME, b"one"),
            lambda: list(gone.names()),
            lambda: gone.get(NAME),
        ):
            self.assertRaises(storage.Unreachable, attempt)
        self.assertFalse((self.folder / "gone").exists())

    def test_a_folder_that_cannot_be_written_to(self):
        if os.geteuid() == 0:
            self.skipTest("root can write anywhere")
        self.folder.chmod(0o500)
        self.addCleanup(self.folder.chmod, 0o700)
        self.assertRaises(storage.Refused, self.storage.put, NAME, b"one")


class AddressTests(SimpleTestCase):
    def test_an_address_that_says_neither_is_refused(self):
        for address in (
            "/var/lib/removals",
            "folder:removals",
            "folder:",
            "s3://",
            "s3:///entries",
            "https://made-up.example/removals",
        ):
            with self.subTest(address), self.assertRaisesMessage(ValueError, "folder:/"):
                storage.open_storage(address)


class S3TestCase(AwsTestCase):
    def stubbed(self, prefix=""):
        client = boto3.session.Session().client("s3", region_name="us-west-2")
        stubber = Stubber(client)
        stubber.activate()
        self.addCleanup(stubber.assert_no_pending_responses)
        address = f"s3://{BUCKET}/{prefix}"
        return storage.open_storage(address, client=client), stubber

    def refuses(self, stubber, method, status, code):
        stubber.add_client_error(
            method, service_error_code=code, service_message=f"about {BUCKET}",
            http_status_code=status,
        )


class S3Tests(S3TestCase):
    def test_putting_asks_for_nothing_to_be_written_over(self):
        for prefix, key in (("", NAME), ("some/where/", f"some/where/{NAME}")):
            with self.subTest(prefix=prefix):
                s3, stubber = self.stubbed(prefix)
                expected = {
                    "Bucket": BUCKET,
                    "Key": key,
                    "Body": b"one",
                    "IfNoneMatch": "*",
                    "ContentType": "application/json",
                }
                stubber.add_response("put_object", {}, expected)
                s3.put(NAME, b"one")

    def test_a_name_that_is_taken(self):
        s3, stubber = self.stubbed()
        self.refuses(stubber, "put_object", 412, "PreconditionFailed")
        self.assertRaises(storage.Taken, s3.put, NAME, b"one")

    def test_an_answer_that_is_not_yes(self):
        for status, code in (
            (409, "ConditionalRequestConflict"),
            (403, "AccessDenied"),
            (503, "SlowDown"),
        ):
            with self.subTest(code):
                s3, stubber = self.stubbed()
                self.refuses(stubber, "put_object", status, code)
                with self.assertRaisesMessage(storage.Refused, code) as raised:
                    s3.put(NAME, b"one")
                self.assertNotIn(BUCKET, str(raised.exception))

    def test_reading(self):
        s3, stubber = self.stubbed("some")
        body = StreamingBody(io.BytesIO(b"one"), 3)
        stubber.add_response(
            "get_object", {"Body": body}, {"Bucket": BUCKET, "Key": f"some/{NAME}"}
        )
        self.assertEqual(s3.get(NAME), b"one")
        self.refuses(stubber, "get_object", 404, "NoSuchKey")
        self.assertRaises(FileNotFoundError, s3.get, NAME)
        self.refuses(stubber, "get_object", 403, "AccessDenied")
        self.assertRaises(storage.Refused, s3.get, NAME)

    def test_no_more_is_read_than_shows_an_entry_is_too_large(self):
        s3, stubber = self.stubbed()
        data = b"x" * 1_000_000
        body = StreamingBody(io.BytesIO(data), len(data))
        stubber.add_response("get_object", {"Body": body}, {"Bucket": BUCKET, "Key": NAME})
        self.assertEqual(len(s3.get(NAME)), storage.MOST_BYTES + 1)

    def test_listing_every_page(self):
        s3, stubber = self.stubbed("some")
        asked = {"Bucket": BUCKET, "Prefix": "some/"}
        first = {
            "Contents": [{"Key": f"some/{NAME}"}],
            "IsTruncated": True,
            "NextContinuationToken": "more",
        }
        stubber.add_response("list_objects_v2", first, asked)
        stubber.add_response(
            "list_objects_v2",
            {"Contents": [{"Key": f"some/{OTHER}"}], "IsTruncated": False},
            asked | {"ContinuationToken": "more"},
        )
        self.assertEqual(list(s3.names()), [NAME, OTHER])

    def test_a_list_that_is_refused_is_not_an_empty_list(self):
        s3, stubber = self.stubbed()
        self.refuses(stubber, "list_objects_v2", 403, "AccessDenied")
        self.assertRaises(storage.Refused, list, s3.names())


class UnreachableTests(AwsTestCase):
    def silent(self):
        listener = Listener()
        self.addCleanup(listener.close)
        return listener

    def give_up(self):
        s3 = storage.open_storage(f"s3://{BUCKET}")
        began = time.monotonic()
        with self.assertRaises(storage.Unreachable) as raised:
            s3.put(NAME, b"one")
        self.assertLess(time.monotonic() - began, 5)
        self.assertNotIsInstance(raised.exception, storage.Refused)
        self.assertNotIn(BUCKET, str(raised.exception))

    def test_storage_that_says_nothing_is_asked_once(self):
        listener = self.silent()
        os.environ["AWS_ENDPOINT_URL"] = f"http://127.0.0.1:{listener.port}"
        self.give_up()
        self.assertEqual(len(listener.held), 1)

    def test_nothing_listening(self):
        self.give_up()

    def test_an_identity_service_that_says_nothing(self):
        # Without keys in the environment, the server asks the machine who it is.
        listener = self.silent()
        for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_EC2_METADATA_DISABLED"):
            del os.environ[name]
        os.environ["AWS_EC2_METADATA_SERVICE_ENDPOINT"] = f"http://127.0.0.1:{listener.port}/"
        boto3.DEFAULT_SESSION = None
        self.give_up()
        self.assertTrue(listener.held)
