"""The figures by which AWS watches the server. deploy/aws/alerts.yaml has the alerts.

Every 5 minutes bunnyarchives-health.timer runs "manage.py report_health", which measures them
and sends them to CloudWatch in us-east-1, where Amazon keeps the results of its uptime checks.
Each is a name and a number: nothing says which server, or anything about anybody.

An alert takes a figure that hasn't arrived for a bad one, so that a dead server can't look
healthy. So a figure that can't be measured is left out, with one exception: a certificate that
can't be read is one with 0 days left. And a site that has never been backed up has a very old
backup, not none.

Only the removal list's figure needs the database and its key, which it reads with a connection
that can't write. Everything else is measured without them, so it goes on being reported when the
site can't run.
"""

import contextlib
import logging
import os
import shutil
import socket
import ssl
from datetime import UTC, datetime

import boto3
import botocore.session
from botocore.config import Config
from django.conf import settings
from django.db import connections

from cipherdb.base import open_file
from core.save import MAX_CLOCK_AHEAD
from operations import backup
from operations.models import Removal

NAMESPACE = "bunnyarchives"  # deploy/aws/server.yaml lets the server send to this one only
REGION = "us-east-1"
VERY_OLD_MINUTES = 365 * 24 * 60  # the age of a backup there has never been
CONNECT_SECONDS = 10

logger = logging.getLogger(__name__)


def measure(now: datetime) -> dict[str, float]:
    """The figures as of `now`, by name. One that can't be measured isn't in it."""
    if now.utcoffset() is None:
        raise ValueError("The time of a measurement needs a time zone.")
    figures = {}
    for name, figure in (
        ("BackupAgeMinutes", _backup_age_minutes),
        ("CertificateDaysLeft", _certificate_days_left),
        ("DiskFreePercent", _disk_free_percent),
        ("RemovalsWaitingMinutes", _removals_waiting_minutes),
    ):
        try:
            figures[name] = float(figure(now))
        except Exception as error:
            logger.warning("%s couldn't be measured: %s: %s", name, type(error).__name__, error)
    return figures


def _backup_age_minutes(now):
    made = backup.last_good()
    # A time in the future means a clock is wrong, and would look new for a long time.
    if made is None or made > now:
        return VERY_OLD_MINUTES
    return (now - made).total_seconds() / 60


def _certificate_days_left(now):
    """Of the certificate that a visitor to our address is given now. Amazon's uptime check
    takes an expired one, so this is what notices that it has stopped being renewed. It is
    checked as a browser checks it: one that a browser would refuse has 0 days left.
    """
    try:
        address = os.environ.get("BUNNY_SITE_ADDRESS")
        if not address:
            raise ValueError("BUNNY_SITE_ADDRESS isn't set")
        port = int(os.environ.get("BUNNY_HTTPS_PORT") or 443)  # as the Caddyfile has it
        context = ssl.create_default_context()
        with socket.create_connection((address, port), timeout=CONNECT_SECONDS) as plain:
            with context.wrap_socket(plain, server_hostname=address) as secure:
                until = ssl.cert_time_to_seconds(secure.getpeercert()["notAfter"])
        return max(until - now.timestamp(), 0) / (24 * 60 * 60)
    except Exception as error:
        logger.warning(
            "The certificate couldn't be read, so it counts as having 0 days left: %s: %s",
            type(error).__name__,
            error,
        )
        return 0


def _disk_free_percent(now):
    disk = shutil.disk_usage(settings.DATA_DIR)
    return 100 * disk.free / disk.total


def _removals_waiting_minutes(now):
    """How long the oldest removal still to be sent has waited: 0 when none waits, and never
    0 while one does. It is counted from the database, not by what sends them, so it grows
    when that has stopped running.
    """
    oldest = _oldest_waiting()
    if oldest is None:
        return 0
    # As for a backup, a time well ahead of the clock would look new for a long time.
    if oldest > now + MAX_CLOCK_AHEAD:
        return VERY_OLD_MINUTES
    return max((now - oldest).total_seconds() / 60, 1)


def _oldest_waiting() -> datetime | None:
    """When the oldest removal still to be sent was made. Raises if that can't be found out."""
    database = connections["default"].settings_dict
    opened = open_file(database["NAME"], database["OPTIONS"]["key_name"], read_only=True)
    with contextlib.closing(opened):
        (made,) = opened.execute(
            f"SELECT min(made_at) FROM {Removal._meta.db_table} WHERE sent_at IS NULL"
        ).fetchone()
    # Django keeps a time as text, in UTC.
    return None if made is None else datetime.fromisoformat(str(made)).replace(tzinfo=UTC)


# ------------------------------------------------------------------ sending


def sends() -> bool:
    """Whether what is measured here goes to AWS: only from a server in AWS that isn't a
    practice one, whose figures would hide trouble on the real one. Such a server has its
    region in its settings from its first start, so nothing has to be added to one already
    built, and a developer's computer sends nothing.
    """
    return not backup.practice_server() and bool(os.environ.get("BUNNY_REGION"))


def aws_client():
    """It signs in as the server itself, with the identity that deploy/aws/server.yaml gives
    it, and no try lasts long: the next is in 5 minutes.
    """
    session = botocore.session.get_session()
    session.set_config_variable("metadata_service_num_attempts", 3)  # where its identity is
    session.set_config_variable("metadata_service_timeout", 2)
    config = Config(connect_timeout=5, read_timeout=10, retries={"total_max_attempts": 2})
    return boto3.session.Session(botocore_session=session).client(
        "cloudwatch", region_name=REGION, config=config
    )


def send(figures: dict[str, float], now: datetime) -> None:
    aws_client().put_metric_data(
        Namespace=NAMESPACE,
        MetricData=[
            {"MetricName": name, "Value": value, "Timestamp": now}
            for name, value in figures.items()
        ],
    )
