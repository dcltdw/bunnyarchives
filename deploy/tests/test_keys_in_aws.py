"""The keys in AWS: deploy/make_keys.py stores them, deploy/fetch_keys.py gets them back.

Nothing here reaches AWS, even on a computer that is signed in to it: AwsTestCase hides every
AWS setting, gives made-up ones, and points the SDK at a port that nothing listens on. The
answers come from botocore's Stubber.
"""

import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

import boto3
import botocore.session
from botocore.exceptions import EndpointConnectionError, NoCredentialsError
from botocore.stub import ANY, Stubber
from django.test import SimpleTestCase

from bunnyarchives import keys
from deploy import fetch_keys, make_keys

OHIO, OREGON = "us-east-2", "us-west-2"
PARAMETER = "/bunnyarchives/keys"
NOWHERE = "http://127.0.0.1:9"  # the discard port: nothing there answers

# Made up, and like the real ones, so that a test can look for them in what is said.
MADE_UP = {
    "database": "ab" * 32,
    "django-secret": "made-up-django-secret-" + "x" * 30,
    "authenticator": "A" * 43 + "=",
    "backup": "made-up-backup-password-" + "y" * 30,
}
VALUE = json.dumps(MADE_UP)


class AwsTestCase(SimpleTestCase):
    """Each test has its own folder, and an AWS that exists only here."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in [name for name in os.environ if name.startswith(("AWS_", "BOTO_", "BUNNY_"))]:
            del os.environ[name]
        os.environ.update(
            HOME=str(self.folder / "home"),
            AWS_ACCESS_KEY_ID="made-up",
            AWS_SECRET_ACCESS_KEY="made-up",
            AWS_DEFAULT_REGION=OHIO,
            AWS_CONFIG_FILE=str(self.folder / "no-config"),
            AWS_SHARED_CREDENTIALS_FILE=str(self.folder / "no-credentials"),
            AWS_EC2_METADATA_DISABLED="true",
            AWS_ENDPOINT_URL=NOWHERE,
        )
        boto3.DEFAULT_SESSION = None
        self.clients, self.stubbers = {}, {}
        self.said, self.complained = io.StringIO(), io.StringIO()

    def stub(self, region):
        client = boto3.session.Session().client("ssm", region_name=region)
        stubber = Stubber(client)
        stubber.activate()
        self.clients[region], self.stubbers[region] = client, stubber
        return stubber

    def said_by(self, function, *args, **kwargs):
        with contextlib.redirect_stdout(self.said), contextlib.redirect_stderr(self.complained):
            return function(*args, **kwargs)

    def output(self):
        return self.said.getvalue() + self.complained.getvalue()

    def assert_no_values_said(self, values):
        for value in values:
            self.assertNotIn(value, self.output())

    def assert_stubs_used(self):
        for stubber in self.stubbers.values():
            stubber.assert_no_pending_responses()


class NoRealAwsTests(AwsTestCase):
    def test_a_client_that_is_not_stubbed_points_nowhere(self):
        client = boto3.session.Session().client("ssm", region_name=OHIO)
        self.assertEqual(client.meta.endpoint_url, NOWHERE)


# What was opened for writing while WRITES is a list. An audit hook can't be taken away again,
# so there is one, which does nothing until asked.
WRITES = None


def _note_writes(event, args):
    if WRITES is None or event != "open":
        return
    path, mode, flags = args
    if isinstance(path, int):  # a file that was already open, given a Python object
        return
    writing = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND
    if (isinstance(mode, str) and set(mode) & set("wax+")) or (isinstance(flags, int) and flags & writing):
        WRITES.append(str(path))


sys.addaudithook(_note_writes)


@contextlib.contextmanager
def noting_writes():
    global WRITES
    WRITES = []
    try:
        # A module that the SDK imports late mustn't count for its compiled file.
        with mock.patch.object(sys, "dont_write_bytecode", True):
            yield WRITES
    finally:
        WRITES = None


class MakeKeysTests(AwsTestCase):
    def setUp(self):
        super().setUp()
        self.stored = {}

    def stub(self, region):
        stubber = super().stub(region)

        def keep(params, **kwargs):
            self.stored[region] = params["Value"]

        self.clients[region].meta.events.register("provide-client-params.ssm.PutParameter", keep)
        return stubber

    def has_none(self, stubber):
        stubber.add_client_error(
            "get_parameter", "ParameterNotFound", expected_params={"Name": PARAMETER}
        )

    def has_some(self, stubber):
        stubber.add_response(
            "get_parameter",
            {"Parameter": {"Name": PARAMETER, "Type": "SecureString", "Value": "locked"}},
            {"Name": PARAMETER},
        )

    def takes(self, stubber):
        stubber.add_response(
            "put_parameter",
            {"Version": 1},
            {
                "Name": PARAMETER,
                "Value": ANY,
                "Type": "SecureString",
                "Overwrite": False,
                "Tier": "Standard",
                "Description": ANY,
            },
        )

    def both_empty(self):
        for region in (OHIO, OREGON):
            stubber = self.stub(region)
            self.has_none(stubber)
            self.takes(stubber)

    def make(self):
        return self.said_by(make_keys.main, [], client_for=self.clients.__getitem__)

    def values(self):
        return [value for stored in self.stored.values() for value in json.loads(stored).values()]

    def test_making_keys_never_prints_or_writes_them(self):
        self.both_empty()
        with noting_writes() as written:
            self.assertEqual(self.make(), 0, self.output())
        self.assertEqual(written, [])
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertEqual(len(self.values()), 8)
        self.assert_no_values_said(self.values())
        self.assertIn("password manager", self.said.getvalue())
        self.assertIn(PARAMETER, self.said.getvalue())

    def test_the_check_for_writes_would_see_one(self):
        with noting_writes() as written:
            (self.folder / "file").write_text("x")
            os.close(os.open(self.folder / "other", os.O_WRONLY | os.O_CREAT))
        self.assertEqual(len(written), 2)

    def test_both_regions_get_the_same_keys(self):
        self.both_empty()
        self.assertEqual(self.make(), 0, self.output())
        self.assert_stubs_used()
        self.assertEqual(set(self.stored), {OHIO, OREGON})
        self.assertEqual(self.stored[OHIO], self.stored[OREGON])
        self.assertEqual(keys.problems(json.loads(self.stored[OHIO])), [])

    def test_clients_are_for_the_two_regions(self):
        self.assertEqual(make_keys.REGIONS, (OHIO, OREGON))
        self.assertEqual(make_keys.aws_client(OREGON).meta.region_name, OREGON)

    def test_making_keys_never_replaces_any(self):
        for there, empty in ((OHIO, OREGON), (OREGON, OHIO)):
            with self.subTest(there):
                self.stubbers, self.clients = {}, {}
                self.said, self.complained = io.StringIO(), io.StringIO()
                self.has_some(self.stub(there))
                self.has_none(self.stub(empty))
                self.assertEqual(self.make(), 1)
                self.assert_stubs_used()
                self.assertEqual(self.stored, {})
                self.assertIn(there, self.complained.getvalue())
                self.assertIn("Nothing was changed", self.complained.getvalue())
                # What is there may be the only keys of a site with real data.
                self.assertNotIn("delete", self.output().lower())

    def test_nothing_is_stored_when_a_region_cannot_be_asked(self):
        self.has_none(self.stub(OHIO))
        self.stub(OREGON).add_client_error("get_parameter", "AccessDeniedException")
        self.assertEqual(self.make(), 1)
        self.assertEqual(self.stored, {})
        self.assertIn("AccessDeniedException", self.complained.getvalue())
        self.assertIn("Nothing was changed", self.complained.getvalue())

    def test_keys_that_appear_meanwhile_are_left_alone(self):
        for region in (OHIO, OREGON):
            self.has_none(self.stub(region))
        # Also what is answered when the first try was taken, its answer was lost, and the SDK
        # tried again: so nothing may say that nothing changed, or that a region has no keys.
        self.stubbers[OHIO].add_client_error("put_parameter", "ParameterAlreadyExists")
        self.assertEqual(self.make(), 1)
        self.assertNotIn(OREGON, self.stored)
        complaint = self.complained.getvalue()
        self.assertIn(f"There are keys in {OHIO} now", complaint)
        self.assertIn("Run this again to see where", complaint)
        self.assertNotIn("Nothing was changed", complaint)
        self.assertNotIn(f"not in {OREGON}", complaint)

    def test_keys_already_in_the_second_region_are_not_said_to_be_missing(self):
        for region in (OHIO, OREGON):
            self.has_none(self.stub(region))
        self.takes(self.stubbers[OHIO])
        self.stubbers[OREGON].add_client_error("put_parameter", "ParameterAlreadyExists")
        self.assertEqual(self.make(), 1)
        complaint = self.complained.getvalue()
        self.assertIn(f"stored in {OHIO}", complaint)
        self.assertIn(f"There are keys in {OREGON} now", complaint)
        self.assertIn("the same", complaint)
        self.assertIn("If only one region has the keys", complaint)
        self.assertNotIn(f"not in {OREGON}", complaint)

    def test_a_lost_answer_from_the_second_region_is_not_taken_for_a_refusal(self):
        for region in (OHIO, OREGON):
            self.has_none(self.stub(region))
        self.takes(self.stubbers[OHIO])
        lost = EndpointConnectionError(endpoint_url=NOWHERE)
        with mock.patch.object(self.clients[OREGON], "put_parameter", side_effect=lost):
            self.assertEqual(self.make(), 1)
        complaint = self.complained.getvalue()
        self.assertIn(f"stored in {OHIO}", complaint)
        self.assertIn(f"isn't known whether they reached {OREGON}", complaint)
        self.assertNotIn(f"not in {OREGON}", complaint)

    def test_a_second_region_that_fails_says_how_to_finish_and_no_value(self):
        for region in (OHIO, OREGON):
            self.has_none(self.stub(region))
        self.takes(self.stubbers[OHIO])
        # AWS puts the value itself into some of its messages.
        echo = mock.patch.object(keys, "new_keys", return_value=dict(MADE_UP))
        self.stubbers[OREGON].add_client_error(
            "put_parameter", "ValidationException", f"Value '{VALUE}' at 'value' is too long"
        )
        with echo:
            self.assertEqual(self.make(), 1)
        self.assert_no_values_said(MADE_UP.values())
        complaint = self.complained.getvalue()
        self.assertIn("ValidationException", complaint)
        self.assertIn(f"stored in {OHIO}", complaint)
        self.assertIn(f"not in {OREGON}", complaint)
        self.assertIn("If only one region has the keys", complaint)

    def test_an_error_that_holds_the_value_is_not_shown(self):
        self.both_empty()
        with mock.patch.object(keys, "new_keys", return_value=dict(MADE_UP)):
            with mock.patch.object(
                self.clients[OHIO], "put_parameter", side_effect=ValueError(VALUE)
            ):
                self.assertEqual(self.make(), 1)
        self.assert_no_values_said(MADE_UP.values())
        self.assertIn("ValueError", self.complained.getvalue())


class FetchKeysTestCase(AwsTestCase):
    def setUp(self):
        super().setUp()
        os.environ["BUNNY_REGION"] = OHIO
        self.memory = self.folder / "memory"
        self.disk = self.folder / "disk"
        self.memory.mkdir()
        self.disk.mkdir()
        self.target = self.memory / "keys.json"
        self.mounts = self.folder / "mounts"
        self.mounts.write_text(
            f"/dev/root {self.folder} ext4 rw 0 0\ntmpfs {self.memory} tmpfs rw,nosuid 0 0\n"
        )
        patcher = mock.patch.object(fetch_keys, "MOUNTS", self.mounts)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.now = 0.0

    def sleep(self, seconds):
        self.now += seconds

    def fetch(self, *arguments, client=None):
        return self.said_by(
            fetch_keys.main,
            list(arguments or [str(self.target)]),
            client_for=lambda region: client or self.clients[region],
            sleep=self.sleep,
            clock=lambda: self.now,
        )

    def answers(self, stubber, value=VALUE):
        stubber.add_response(
            "get_parameter",
            {"Parameter": {"Name": PARAMETER, "Type": "SecureString", "Value": value}},
            {"Name": PARAMETER, "WithDecryption": True},
        )


class FetchKeysTests(FetchKeysTestCase):
    def test_fetched_keys_go_only_to_memory(self):
        stubber = self.stub(OHIO)
        link = self.memory / "link"
        link.symlink_to(self.disk)
        # A folder whose name only starts like the one in memory is on the disk too.
        beside = self.folder / "memory-not"
        beside.mkdir()
        for folder in (self.disk, link, beside):
            with self.subTest(folder.name):
                # Refused before anything is asked for: the stub has no answer to give.
                self.assertEqual(self.fetch(str(folder / "keys.json")), 1)
                self.assertIn("in memory", self.complained.getvalue())
                self.assertEqual(list(self.disk.iterdir()), [])
                self.assertEqual(list(beside.iterdir()), [])

        self.answers(stubber)
        with noting_writes() as written:
            self.assertEqual(self.fetch(), 0, self.output())
        self.assertTrue(all(path.startswith(f"{self.memory}/") for path in written), written)
        self.assertEqual(json.loads(self.target.read_text()), MADE_UP)
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o600)
        self.assertEqual(sorted(p.name for p in self.memory.iterdir()), ["keys.json", "link"])
        self.assert_no_values_said(MADE_UP.values())

    def test_a_computer_that_cannot_say_what_is_in_memory_gets_no_keys(self):
        self.stub(OHIO)
        self.mounts.unlink()
        self.assertEqual(self.fetch(), 1)
        self.assertFalse(self.target.exists())

    def test_the_file_is_given_to_the_owner_named(self):
        self.answers(self.stub(OHIO))
        owner = mock.Mock(pw_uid=123, pw_gid=456)
        with mock.patch.object(fetch_keys.pwd, "getpwnam", return_value=owner) as asked:
            with mock.patch.object(fetch_keys.os, "fchown") as chown:
                self.assertEqual(self.fetch(str(self.target), "--owner", "bunny"), 0, self.output())
        asked.assert_called_once_with("bunny")
        chown.assert_called_once_with(ANY, 123, 456)

    def test_a_file_left_by_a_fetch_that_was_cut_off_does_not_stop_the_next(self):
        self.answers(self.stub(OHIO))
        Path(f"{self.target}.new").write_text("half")
        self.assertEqual(self.fetch(), 0, self.output())
        self.assertFalse(Path(f"{self.target}.new").exists())

    def test_a_failed_fetch_says_why_without_the_value(self):
        self.target.write_text("the keys from before")
        short = dict(MADE_UP, database="deadbeef")
        for value, says in (
            ("made-up-not-json " + "z" * 40, "not readable JSON"),
            (json.dumps([MADE_UP]), "not a JSON object"),
            (json.dumps(short), "database"),
            (json.dumps({k: v for k, v in MADE_UP.items() if k != "backup"}), "backup"),
        ):
            with self.subTest(says):
                self.said, self.complained = io.StringIO(), io.StringIO()
                stubber = self.stub(OHIO)
                self.answers(stubber, value)
                self.assertEqual(self.fetch(), 1)
                self.assertIn(says, self.complained.getvalue())
                self.assert_no_values_said([*MADE_UP.values(), "deadbeef", "z" * 40])
                self.assertEqual(self.target.read_text(), "the keys from before")

    def test_keys_that_were_never_made_are_said_at_once(self):
        stubber = self.stub(OHIO)
        stubber.add_client_error("get_parameter", "ParameterNotFound")
        self.assertEqual(self.fetch(), 1)
        self.assertEqual(self.now, 0.0)
        self.assertIn(PARAMETER, self.complained.getvalue())
        self.assertIn(OHIO, self.complained.getvalue())

    def test_a_refusal_from_aws_is_tried_for_a_while_and_then_said(self):
        # A server's new identity can take some seconds to work.
        stubber = self.stub(OHIO)
        for _ in range(100):
            stubber.add_client_error("get_parameter", "AccessDeniedException", f"no: {VALUE}")
        self.assertEqual(self.fetch(), 1)
        self.assertTrue(60 <= self.now <= fetch_keys.PATIENCE_SECONDS, self.now)
        self.assertIn("AccessDeniedException", self.complained.getvalue())
        self.assert_no_values_said(MADE_UP.values())

    def test_it_waits_for_the_network_and_the_servers_identity(self):
        client = mock.Mock()
        client.get_parameter.side_effect = [
            EndpointConnectionError(endpoint_url="https://example.invalid"),
            NoCredentialsError(),
            {"Parameter": {"Value": VALUE}},
        ]
        self.assertEqual(self.fetch(client=client), 0, self.output())
        self.assertEqual(client.get_parameter.call_count, 3)
        self.assertTrue(self.now > 0)

    def test_each_try_has_a_client_of_its_own(self):
        # A client looks for the server's identity once, when it is made. One made before the
        # identity was there would never find it.
        clients = [mock.Mock(), mock.Mock()]
        clients[0].get_parameter.side_effect = NoCredentialsError()
        clients[1].get_parameter.return_value = {"Parameter": {"Value": VALUE}}
        made = iter(clients)
        done = self.said_by(
            fetch_keys.main,
            [str(self.target)],
            client_for=lambda region: next(made),
            sleep=self.sleep,
            clock=lambda: self.now,
        )
        self.assertEqual(done, 0, self.output())

    def test_it_gives_up_when_the_network_never_comes(self):
        client = mock.Mock()
        client.get_parameter.side_effect = EndpointConnectionError(endpoint_url="https://example.invalid")
        self.assertEqual(self.fetch(client=client), 1)
        self.assertTrue(self.now <= fetch_keys.PATIENCE_SECONDS, self.now)
        self.assertIn("EndpointConnectionError", self.complained.getvalue())
        self.assertFalse(self.target.exists())

    def test_no_request_can_hang(self):
        sessions, real = [], botocore.session.get_session

        def noting(*args, **kwargs):
            sessions.append(real(*args, **kwargs))
            return sessions[-1]

        with mock.patch.object(botocore.session, "get_session", noting):
            client = fetch_keys.aws_client(OHIO)
        # The server's identity is asked of the machine itself, before the request: more than
        # once, as it may not be ready, and never for long. Only the SDK's insides can say.
        chain = sessions[0].get_component("credential_provider")
        identity = chain.get_provider("iam-role")._role_fetcher
        self.assertEqual((identity._num_attempts, identity._timeout), (3, 2))
        config = client.meta.config
        self.assertEqual((config.connect_timeout, config.read_timeout), (5, 10))
        self.assertEqual(config.retries["total_max_attempts"], 2)
        self.assertEqual(client.meta.region_name, OHIO)
        # The longest one try can take, after the last wait, fits in what the unit allows.
        unit = (Path(fetch_keys.__file__).parent / "systemd" / "bunnyarchives-keys.service").read_text()
        allowed = int(unit.split("TimeoutStartSec=")[1].split()[0])
        self.assertGreater(allowed, fetch_keys.PATIENCE_SECONDS + 2 * (5 + 10) + 30)

    def test_the_region_must_be_said(self):
        del os.environ["BUNNY_REGION"]
        self.assertEqual(self.fetch(), 1)
        self.assertIn("BUNNY_REGION", self.complained.getvalue())

    def test_an_unexpected_error_does_not_show_what_it_holds(self):
        client = mock.Mock()
        client.get_parameter.side_effect = ValueError(VALUE)
        self.assertEqual(self.fetch(client=client), 1)
        self.assert_no_values_said(MADE_UP.values())
        self.assertIn("ValueError", self.complained.getvalue())


class AsScriptsTests(SimpleTestCase):
    """As bunny and a volunteer run them. Neither gets as far as making a client of AWS."""

    def run_it(self, *arguments):
        root = Path(make_keys.__file__).resolve().parent.parent
        return subprocess.run(
            [sys.executable, *arguments],
            cwd=root if arguments[0] == "-m" else "/",
            env={"PATH": os.environ["PATH"]},
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_fetch_keys_runs_by_its_path_as_bunny_runs_it(self):
        done = self.run_it("-I", fetch_keys.__file__, "/nowhere/keys.json")
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("BUNNY_REGION", done.stderr)
        self.assertNotIn("Traceback", done.stderr)

    def test_make_keys_runs_as_the_written_steps_run_it(self):
        done = self.run_it("-m", "deploy.make_keys", "--help")
        self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)
        self.assertIn("python3 -m deploy.make_keys", done.stderr)


class AddMissingTests(AwsTestCase):
    """python -m bunnyarchives.keys add-missing, for a key file made before there was "backup"."""

    def write(self, content, mode=0o600):
        path = self.folder / "keys.json"
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        path.chmod(mode)
        return path

    def add(self, path):
        return self.said_by(keys.main, ["add-missing", str(path)])

    def test_add_missing_keeps_the_keys_there_are(self):
        older = {name: MADE_UP[name] for name in ("database", "django-secret", "authenticator")}
        older["something-else"] = "kept as it is"
        path = self.write(older)
        self.assertEqual(self.add(path), 0, self.output())
        now = json.loads(path.read_text())
        self.assertEqual({name: now[name] for name in older}, older)
        self.assertEqual(set(now), {*older, "backup"})
        self.assertEqual(keys.problems(now), [])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual([p.name for p in self.folder.iterdir()], ["keys.json"])
        self.assertIn("backup", self.said.getvalue())
        self.assert_no_values_said(now.values())

    def test_a_file_that_lacks_nothing_is_not_written(self):
        path = self.write(MADE_UP)
        before = path.stat()
        self.assertEqual(self.add(path), 0, self.output())
        self.assertEqual(path.stat().st_ino, before.st_ino)
        self.assertEqual(path.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertIn("nothing", self.said.getvalue().lower())

    def test_a_bad_key_is_not_replaced(self):
        path = self.write({"database": "made-up-too-short"})
        self.assertEqual(self.add(path), 0, self.output())
        self.assertEqual(json.loads(path.read_text())["database"], "made-up-too-short")

    def test_the_file_keeps_its_owner(self):
        path = self.write({})
        with mock.patch.object(keys.os, "fchown") as chown:
            self.assertEqual(self.add(path), 0, self.output())
        chown.assert_called_once_with(ANY, path.stat().st_uid, path.stat().st_gid)

    def test_a_link_to_the_file_stays_a_link(self):
        path = self.write({})
        link = self.folder / "link.json"
        link.symlink_to(path)
        self.assertEqual(self.add(link), 0, self.output())
        self.assertTrue(link.is_symlink())
        self.assertEqual(keys.problems(json.loads(path.read_text())), [])

    def test_a_file_that_cannot_be_used_is_left_alone(self):
        for content, mode in (("made-up, not JSON", 0o600), ('["made-up"]', 0o600), ("{}", 0o644)):
            with self.subTest(content=content, mode=mode):
                path = self.write(content, mode)
                self.assertEqual(self.add(path), 1)
                self.assertEqual(path.read_text(), content)
                self.assertNotIn("made-up, not", self.output())

    def test_no_file_is_made_where_there_is_none(self):
        self.assertEqual(self.add(self.folder / "none.json"), 1)
        self.assertEqual(list(self.folder.iterdir()), [])


class CloudShellTests(SimpleTestCase):
    def test_what_runs_in_cloudshell_reads_as_its_older_python(self):
        """AWS CloudShell's python3 is 3.9, and the guides run make_keys and backups_as_of there."""
        import ast

        root = Path(make_keys.__file__).resolve().parent.parent
        for name in ("deploy/__init__.py", "deploy/make_keys.py", "bunnyarchives/__init__.py",
                     "bunnyarchives/keys.py", "bunnyarchives/asof.py",
                     "deploy/backups_as_of.py"):
            with self.subTest(name):
                ast.parse((root / name).read_text(), feature_version=(3, 9))
