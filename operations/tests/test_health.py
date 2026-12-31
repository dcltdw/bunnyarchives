"""The health figures (operations.health) and how they are sent (manage.py report_health).

Nothing here reaches AWS: see AwsTestCase. The certificates are made here, and are read from a
server of the test's own on this computer. Only RemovalsFigureTests touch the database.
"""

import contextlib
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import namedtuple
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from unittest import mock

import boto3
from botocore.stub import ANY, Stubber
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import connection, transaction
from django.test import override_settings
from django.utils import timezone

from core.save import MAX_CLOCK_AHEAD
from core.testing import BunnyTransactionTestCase
from deploy.tests.test_keys_in_aws import AwsTestCase
from operations import health
from operations.models import Removal

FIGURES = {
    "BackupAgeMinutes",
    "CertificateDaysLeft",
    "DiskFreePercent",
    "RemovalsWaitingMinutes",
}
Usage = namedtuple("Usage", "total used free")


def _name(text):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])


def _usage(**kinds):
    names = ("digital_signature", "content_commitment", "key_encipherment", "data_encipherment",
             "key_agreement", "key_cert_sign", "crl_sign", "encipher_only", "decipher_only")
    return x509.KeyUsage(**{name: kinds.get(name, False) for name in names})


class Authority:
    """A certificate authority of the test's own, and the certificates it signs."""

    def __init__(self, folder):
        self.folder = folder
        self.key = ec.generate_private_key(ec.SECP256R1())
        now = datetime.now(UTC)
        self.certificate = (
            x509.CertificateBuilder()
            .subject_name(_name("Made-up authority"))
            .issuer_name(_name("Made-up authority"))
            .public_key(self.key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=100))
            .not_valid_after(now + timedelta(days=1000))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(_usage(key_cert_sign=True, crl_sign=True), critical=True)
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(self.key.public_key()), critical=False
            )
            .sign(self.key, hashes.SHA256())
        )
        self.file = folder / "authority.pem"
        self.file.write_bytes(self.certificate.public_bytes(serialization.Encoding.PEM))

    def sign(self, host, until):
        """Files holding a certificate for `host`, good until `until`, and its key."""
        key = ec.generate_private_key(ec.SECP256R1())
        certificate = (
            x509.CertificateBuilder()
            .subject_name(_name(host))
            .issuer_name(self.certificate.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(UTC) - timedelta(days=90))
            .not_valid_after(until)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(_usage(digital_signature=True), critical=True)
            .add_extension(
                x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
            )
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()), False
            )
            .sign(self.key, hashes.SHA256())
        )
        stem = self.folder / f"leaf-{certificate.serial_number}"
        chain, secret = stem.with_suffix(".pem"), stem.with_suffix(".key")
        chain.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        secret.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return chain, secret


class Listener:
    """A server on this computer. With a certificate it speaks TLS, and without one it takes
    the connection and says nothing.
    """

    def __init__(self, chain=None, key=None):
        self.context = None
        if chain:
            self.context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            self.context.load_cert_chain(chain, key)
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.held = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                connection, _ = self.socket.accept()
            except OSError:
                return  # closed
            if not self.context:
                self.held.append(connection)
                continue
            try:
                connection.settimeout(5)
                with self.context.wrap_socket(connection, server_side=True) as secure:
                    secure.recv(1)
            except OSError:
                pass

    def close(self):
        # On Linux, closing alone leaves it listening while the thread waits in accept(). A Mac
        # may refuse the shutdown of a socket that only listens.
        with contextlib.suppress(OSError):
            self.socket.shutdown(socket.SHUT_RDWR)
        self.socket.close()
        for connection in self.held:
            connection.close()


class HealthTestCase(AwsTestCase):
    """A server of made-up name, its data folder, and a certificate for "localhost"."""

    def setUp(self):
        super().setUp()
        self.data = self.folder / "data"
        (self.data / "backup").mkdir(parents=True)
        data = override_settings(DATA_DIR=self.data)
        data.enable()
        self.addCleanup(data.disable)
        self.authority = Authority(self.folder)
        os.environ["SSL_CERT_FILE"] = str(self.authority.file)  # what is trusted
        os.environ["BUNNY_SITE_ADDRESS"] = "localhost"
        self.now = datetime.now(UTC).replace(microsecond=0)
        # The database is looked at by RemovalsFigureTests only.
        looked = mock.patch.object(health, "_oldest_waiting", return_value=None)
        self.oldest_waiting = looked.start()
        self.addCleanup(looked.stop)

    def listen(self, *certificate):
        listener = Listener(*certificate)
        self.addCleanup(listener.close)
        os.environ["BUNNY_HTTPS_PORT"] = str(listener.port)
        return listener

    def listen_nowhere(self):
        """A port that nothing listens on: taken, and given up before anything waits on it."""
        with socket.create_server(("127.0.0.1", 0)) as unused:
            os.environ["BUNNY_HTTPS_PORT"] = str(unused.getsockname()[1])

    def serve_certificate(self, days=40, host="localhost"):
        return self.listen(*self.authority.sign(host, self.now + timedelta(days=days)))

    def backed_up(self, when):
        (self.data / "backup" / "last-good").write_text(when.isoformat())


class MeasureTests(HealthTestCase):
    def test_each_figure(self):
        self.backed_up(self.now - timedelta(minutes=30))
        self.serve_certificate(days=40)
        with mock.patch("shutil.disk_usage", return_value=Usage(200, 150, 50)) as usage:
            figures = health.measure(self.now)
        self.assertEqual(set(figures), FIGURES)
        self.assertEqual(figures["BackupAgeMinutes"], 30)
        self.assertAlmostEqual(figures["CertificateDaysLeft"], 40, places=3)
        self.assertEqual(figures["DiskFreePercent"], 25)
        self.assertEqual(figures["RemovalsWaitingMinutes"], 0)
        usage.assert_called_once_with(self.data)  # the disk the database is on
        self.assertTrue(all(isinstance(value, float) for value in figures.values()))

    def test_the_disk_is_really_measured(self):
        self.serve_certificate()
        self.assertTrue(0 < health.measure(self.now)["DiskFreePercent"] < 100)

    def test_a_time_with_no_zone_is_refused(self):
        with self.assertRaisesMessage(ValueError, "time zone"):
            health.measure(datetime(2026, 3, 1, 12))

    def test_how_long_a_removal_has_waited(self):
        self.serve_certificate()
        for made, minutes in (
            (timedelta(minutes=-30), 30),
            # Never 0 while one waits, however new, or dated a moment ahead of this clock.
            (timedelta(seconds=-1), 1),
            (MAX_CLOCK_AHEAD, 1),
            # Further ahead a clock is wrong, and it would look new for a long time.
            (timedelta(days=1), health.VERY_OLD_MINUTES),
        ):
            with self.subTest(str(made)):
                self.oldest_waiting.return_value = self.now + made
                self.assertEqual(health.measure(self.now)["RemovalsWaitingMinutes"], minutes)

    def age(self):
        self.serve_certificate()
        return health.measure(self.now)["BackupAgeMinutes"]

    def test_never_backed_up_counts_as_very_old(self):
        self.assertEqual(self.age(), health.VERY_OLD_MINUTES)
        self.assertGreater(health.VERY_OLD_MINUTES, 7 * 24 * 60)

    def test_a_note_that_cannot_be_understood_counts_as_very_old(self):
        (self.data / "backup" / "last-good").write_text("not a time")
        self.assertEqual(self.age(), health.VERY_OLD_MINUTES)

    def test_a_last_good_time_in_the_future_does_not_look_healthy(self):
        self.backed_up(self.now + timedelta(seconds=1))
        self.assertEqual(self.age(), health.VERY_OLD_MINUTES)

    def test_one_figure_failing_does_not_stop_the_others(self):
        self.serve_certificate()
        with (
            mock.patch("shutil.disk_usage", side_effect=OSError("made-up trouble")),
            self.assertLogs("operations.health", "WARNING") as logs,
        ):
            figures = health.measure(self.now)
        self.assertEqual(set(figures), FIGURES - {"DiskFreePercent"})
        self.assertIn("DiskFreePercent", logs.output[0])
        self.assertIn("made-up trouble", logs.output[0])
        with (
            mock.patch("operations.backup.last_good", side_effect=PermissionError()),
            self.assertLogs("operations.health", "WARNING"),
        ):
            figures = health.measure(self.now)
        self.assertEqual(set(figures), FIGURES - {"BackupAgeMinutes"})
        self.oldest_waiting.side_effect = OSError("made-up trouble")
        with self.assertLogs("operations.health", "WARNING"):
            figures = health.measure(self.now)
        self.assertEqual(set(figures), FIGURES - {"RemovalsWaitingMinutes"})

    def assert_no_certificate(self, why):
        with self.assertLogs("operations.health", "WARNING") as logs:
            figures = health.measure(self.now)
        self.assertEqual(figures["CertificateDaysLeft"], 0, why)
        self.assertEqual(set(figures), FIGURES, why)
        self.assertIn("certificate", logs.output[0])
        return logs.records[0].args[-1]  # what went wrong

    def test_a_certificate_that_cannot_be_read_counts_as_0_days(self):
        # Each for its own reason. The numbers are OpenSSL's, for why it refused one.
        expired, another_name, unknown_signer = 10, 62, 20
        self.listen_nowhere()
        self.assertIsInstance(
            self.assert_no_certificate("nothing is listening"), ConnectionRefusedError
        )
        self.serve_certificate(days=-1)
        self.assertEqual(self.assert_no_certificate("it has expired").verify_code, expired)
        self.serve_certificate(host="another.example.org")
        self.assertEqual(
            self.assert_no_certificate("it is for another name").verify_code, another_name
        )
        self.serve_certificate()
        del os.environ["SSL_CERT_FILE"]
        self.assertEqual(
            self.assert_no_certificate("a browser wouldn't trust it").verify_code, unknown_signer
        )

    def test_a_server_that_says_nothing_is_not_waited_for_long(self):
        self.listen()
        self.assertLessEqual(health.CONNECT_SECONDS, 10)
        with mock.patch.object(health, "CONNECT_SECONDS", 0.2):
            self.assertIsInstance(self.assert_no_certificate("it says nothing"), TimeoutError)

    def test_with_no_address_nothing_is_connected_to(self):
        self.serve_certificate()
        del os.environ["BUNNY_SITE_ADDRESS"]
        with mock.patch("socket.create_connection") as connect:
            said = self.assert_no_certificate("there is no address")
        connect.assert_not_called()
        self.assertIn("BUNNY_SITE_ADDRESS", str(said))

    def test_the_address_is_asked_on_the_port_for_https(self):
        del os.environ["SSL_CERT_FILE"]
        with (
            mock.patch("socket.create_connection", side_effect=ConnectionRefusedError) as connect,
            self.assertLogs("operations.health", "WARNING"),
        ):
            health.measure(self.now)
        self.assertEqual(connect.call_args.args[0], ("localhost", 443))


class RemovalsFigureTests(BunnyTransactionTestCase):
    """The look at the database for what waits to be sent. It has to see what the site has
    saved, so these commit.
    """

    def waiting(self, minutes, sent=False):
        now = timezone.now()
        Removal.objects.create(
            what="deleted",
            record_kind="role",
            record_id=uuid.uuid4(),
            change_id=uuid.uuid4(),
            made_at=now - timedelta(minutes=minutes),
            sent_at=now if sent else None,
        )

    def figure(self):
        return health._removals_waiting_minutes(datetime.now(UTC))

    def test_nothing_waiting_is_0(self):
        self.assertEqual(self.figure(), 0)
        self.waiting(60, sent=True)
        self.assertEqual(self.figure(), 0)

    def test_it_is_the_age_of_the_oldest_that_waits(self):
        self.waiting(90, sent=True)
        self.waiting(5)
        self.waiting(30)
        self.assertAlmostEqual(self.figure(), 30, delta=1)

    def test_it_only_looks(self):
        # It runs beside the site and an update, and has no business changing anything.
        with mock.patch.object(health, "open_file", wraps=health.open_file) as opened:
            self.figure()
        self.assertIs(opened.call_args.kwargs.get("read_only"), True)

    def test_it_does_not_wait_for_the_site_or_an_update_to_finish_writing(self):
        self.waiting(30)
        with transaction.atomic():
            self.waiting(60)  # not saved yet
            began = time.monotonic()
            self.assertAlmostEqual(self.figure(), 30, delta=1)
            self.assertLess(time.monotonic() - began, 5)

    def test_a_database_that_is_not_there_is_not_0(self):
        with tempfile.TemporaryDirectory() as folder:
            missing = {**connection.settings_dict, "NAME": str(Path(folder, "no.sqlite3"))}
            with (
                mock.patch.object(connection, "settings_dict", missing),
                mock.patch.object(health, "_certificate_days_left", return_value=1),
                self.assertLogs("operations.health", "WARNING"),
            ):
                figures = health.measure(datetime.now(UTC))
            self.assertNotIn("RemovalsWaitingMinutes", figures)
            self.assertEqual(os.listdir(folder), [])


class ReportTests(HealthTestCase):
    def setUp(self):
        super().setUp()
        os.environ["BUNNY_REGION"] = "us-east-2"
        os.environ["BUNNY_BACKUPS_BUCKET"] = "made-up-backups"
        self.backed_up(self.now - timedelta(minutes=5))
        self.serve_certificate()

    def stubbed_client(self):
        client = boto3.session.Session().client("cloudwatch", region_name=health.REGION)
        stubber = Stubber(client)
        stubber.activate()
        self.addCleanup(stubber.assert_no_pending_responses)
        return client, stubber

    def report(self):
        said = StringIO()
        call_command("report_health", stdout=said)
        return said.getvalue()

    def test_the_figures_are_sent_and_no_names_or_addresses(self):
        client, stubber = self.stubbed_client()
        stubber.add_response(
            "put_metric_data", {}, {"Namespace": "bunnyarchives", "MetricData": ANY}
        )
        with (
            mock.patch.object(health, "aws_client", return_value=client),
            mock.patch.object(client, "put_metric_data", wraps=client.put_metric_data) as put,
        ):
            said = self.report()
        sent = put.call_args.kwargs
        self.assertEqual(set(sent), {"Namespace", "MetricData"})
        self.assertEqual({datum["MetricName"] for datum in sent["MetricData"]}, FIGURES)
        for datum in sent["MetricData"]:
            # No dimensions, which is where a server's name or address would go.
            self.assertEqual(set(datum), {"MetricName", "Value", "Timestamp"})
            self.assertIsInstance(datum["Value"], float)
            self.assertLess(abs(datum["Timestamp"] - self.now), timedelta(minutes=1))
        everything = repr(sent)
        for private in ("localhost", "127.0.0.1", socket.gethostname(), "made-up-backups",
                        str(self.data), "@"):
            self.assertNotIn(private, everything)
        self.assertIn("Sent.", said)
        self.assertIn("BackupAgeMinutes: 5.", said)

    def assert_nothing_sent(self):
        with mock.patch.object(health, "aws_client") as made:
            said = self.report()
        made.assert_not_called()
        self.assertNotIn("Sent.", said)
        return said

    def test_a_practice_server_sends_nothing(self):
        for value in ("1", "on"):
            os.environ["BUNNY_PRACTICE"] = value
            self.assertIn("practice server", self.assert_nothing_sent())

    def test_a_computer_that_is_not_a_server_in_aws_sends_nothing(self):
        del os.environ["BUNNY_REGION"]
        said = self.assert_nothing_sent()
        self.assertIn("BUNNY_REGION", said)
        self.assertIn("CertificateDaysLeft", said)  # the figures are still shown

    def test_a_practice_setting_that_makes_no_sense_is_refused(self):
        os.environ["BUNNY_PRACTICE"] = "yes"
        with (
            mock.patch.object(health, "aws_client") as made,
            self.assertRaisesMessage(CommandError, "BUNNY_PRACTICE"),
        ):
            self.report()
        made.assert_not_called()

    def test_a_failed_send_says_only_what_kind_of_error_it_was(self):
        client, stubber = self.stubbed_client()
        stubber.add_client_error(
            "put_metric_data", "AccessDenied", "arn:aws:iam::000000000000:role/made-up may not"
        )
        with (
            mock.patch.object(health, "aws_client", return_value=client),
            self.assertRaisesMessage(CommandError, "AccessDenied") as failed,
        ):
            self.report()
        self.assertNotIn("000000000000", str(failed.exception))

    def test_they_go_to_us_east_1_and_no_try_lasts_long(self):
        client = health.aws_client()  # making it asks nobody anything
        self.assertEqual(client.meta.region_name, "us-east-1")
        config = client.meta.config
        self.assertLessEqual(config.connect_timeout + config.read_timeout, 20)
        self.assertLessEqual(config.retries["total_max_attempts"], 2)

    def test_it_goes_on_without_the_keys_or_the_database(self):
        del os.environ["BUNNY_REGION"]
        data = self.folder / "fresh"
        data.mkdir()
        done = subprocess.run(
            [sys.executable, "manage.py", "report_health"],
            cwd=settings.BASE_DIR,
            env={
                **os.environ,
                "BUNNY_DATA_DIR": str(data),
                "BUNNY_KEYS_FILE": str(self.folder / "no-keys.json"),
                "BUNNY_DATABASE_MUST_EXIST": "1",
            },
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f"BackupAgeMinutes: {health.VERY_OLD_MINUTES:.1f}", done.stdout)
        self.assertIn("CertificateDaysLeft: ", done.stdout)
        # Not 0: it can't be measured, so it is left out, and the alert for that goes off.
        self.assertNotIn("RemovalsWaitingMinutes: ", done.stdout)
        self.assertEqual(list(data.iterdir()), [])


class HealthUnitTests(AwsTestCase):
    def unit(self, name):
        text = (Path(settings.BASE_DIR) / "deploy" / "systemd" / name).read_text()
        return [line for line in text.splitlines() if not line.startswith("#")]

    def test_the_timer_reports_every_5_minutes(self):
        timer = self.unit("bunnyarchives-health.timer")
        for line in ("OnCalendar=*:0/5", "OnActiveSec=1min", "WantedBy=timers.target"):
            self.assertIn(line, timer)

    def test_the_service_runs_as_bunny_and_is_ended_if_it_hangs(self):
        service = self.unit("bunnyarchives-health.service")
        for line in (
            "Type=oneshot",
            "User=bunny",
            "Group=bunny",
            "EnvironmentFile=/etc/bunnyarchives/site.env",
            # So that no AWS sign-in left in a folder is used instead of the server's own.
            "Environment=HOME=/nonexistent",
            "TimeoutStartSec=2min",
            # To count what waits of the removal list: it reads the database.
            "Environment=BUNNY_KEYS_FILE=/run/bunnyarchives-keys/keys.json",
            "ReadWritePaths=-/var/lib/bunnyarchives",
            "ExecStart=/opt/bunnyarchives/current/.venv/bin/python "
            "/opt/bunnyarchives/current/manage.py report_health",
        ):
            self.assertIn(line, service)

    def test_the_service_never_starts_anything_of_ours_and_waits_for_no_lock(self):
        # Above all not the keys: see bunnyarchives-backup.service. And not through bunny,
        # which would undo a cut-off update and wait for another command.
        service = self.unit("bunnyarchives-health.service")
        pulls = ("Requires=", "Wants=", "Requisite=", "BindsTo=", "Upholds=")
        self.assertFalse(
            [line for line in service if line.startswith(pulls) and "bunnyarchives" in line]
        )
        self.assertFalse([line for line in service if "sbin/bunny" in line])
        # Nor does it queue behind the site or the web server: their start can itself be waiting
        # for a running update, for minutes.
        self.assertFalse(
            [line for line in service if line.startswith("After=")
             and ("bunnyarchives" in line or "caddy" in line)]
        )
