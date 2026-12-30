"""Fetch the site's keys from AWS into memory. "bunny keys" runs it, as root, at each start of
the server (deploy/systemd/bunnyarchives-keys.service), and once during the first install:

    BUNNY_REGION=us-east-2 python deploy/fetch_keys.py <target> --owner bunny

It signs in as the server itself, with the identity that deploy/aws/server.yaml gives it. The
target's folder must be in memory, and the file is written whole or not at all. Nothing of the
keys is ever printed. Every try has a time limit, and so has the whole: a fetch that hung would
make "bunny recover" impossible to stop.
"""

import json
import os
import pwd
import sys
import time
from pathlib import Path

# It is run by its path, with -I, which adds no folder to where Python looks.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import boto3
import botocore.session
from botocore.config import Config

from bunnyarchives import keys
from deploy.make_keys import PARAMETER, why

MOUNTS = Path("/proc/self/mounts")  # what is mounted where, and as what
IN_MEMORY = ("tmpfs", "ramfs")
PATIENCE_SECONDS = 150  # how long a network that isn't ready yet is waited for
PAUSE_SECONDS = 5


class Failed(Exception):
    """Why the keys weren't fetched, in words that hold nothing of them."""


def aws_client(region):
    session = botocore.session.get_session()
    session.set_config_variable("metadata_service_num_attempts", 3)  # where its identity is
    session.set_config_variable("metadata_service_timeout", 2)
    config = Config(connect_timeout=5, read_timeout=10, retries={"total_max_attempts": 2})
    return boto3.session.Session(botocore_session=session).client(
        "ssm", region_name=region, config=config
    )


def in_memory(folder) -> bool:
    folder = os.path.realpath(folder)
    deepest, kind = "", None
    with open(MOUNTS, encoding="utf-8") as mounts:
        for line in mounts:
            fields = line.split()
            if len(fields) < 3:
                continue
            point = fields[1].replace("\\040", " ")
            inside = folder == point or folder.startswith(point.rstrip("/") + "/")
            if inside and len(point) >= len(deepest):  # a later mount covers an earlier one
                deepest, kind = point, fields[2]
    return kind in IN_MEMORY


def fetch(region, client_for, sleep, clock) -> str:
    end = clock() + PATIENCE_SECONDS
    while True:
        try:
            # A new client each time: it looks for the server's identity only when it is made.
            answer = client_for(region).get_parameter(Name=PARAMETER, WithDecryption=True)
            return answer["Parameter"]["Value"]
        except Exception as error:
            reason = why(error)
        if reason == "ParameterNotFound":
            raise Failed(
                f"There are no keys in {region}, as {PARAMETER}. They are made once, with "
                "deploy/make_keys.py: see docs/running/server.md."
            )
        if clock() + PAUSE_SECONDS > end:
            raise Failed(f"AWS didn't give them ({reason}).")
        print(f"Couldn't fetch the keys yet ({reason}). Trying again.", file=sys.stderr)
        sleep(PAUSE_SECONDS)


def check(value) -> dict:
    try:
        found = json.loads(value)
    except ValueError:
        raise Failed(f"What is in {PARAMETER} is not readable JSON.") from None
    if not isinstance(found, dict):
        raise Failed(f"What is in {PARAMETER} is not a JSON object of key names and values.")
    wrong = keys.problems(found)
    if wrong:
        raise Failed(f"What is in {PARAMETER} can't be used. {' '.join(wrong)}")
    return found


def write(target, found, owner):
    temporary = f"{target}.new"
    try:
        os.unlink(temporary)  # left by a fetch that was cut off
    except FileNotFoundError:
        pass
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(temporary, flags, 0o600), "w", encoding="utf-8") as file:
        os.fchmod(file.fileno(), 0o600)
        if owner:
            user = pwd.getpwnam(owner)
            os.fchown(file.fileno(), user.pw_uid, user.pw_gid)
        json.dump(found, file, indent=2)
    os.replace(temporary, target)


def main(arguments, client_for=aws_client, sleep=time.sleep, clock=time.monotonic) -> int:
    if not (len(arguments) == 1 or (len(arguments) == 3 and arguments[1] == "--owner")):
        print("Usage: python fetch_keys.py <target> [--owner <user>]", file=sys.stderr)
        return 2
    target = os.path.abspath(arguments[0])
    owner = arguments[2] if len(arguments) == 3 else None
    try:
        region = os.environ.get("BUNNY_REGION")
        if not region:
            raise Failed(
                "BUNNY_REGION isn't set. /etc/bunnyarchives/site.env must name the server's "
                "AWS region."
            )
        folder = os.path.dirname(target)
        try:
            safe = in_memory(folder)
        except OSError:
            safe = False
        if not safe:
            raise Failed(f"{folder} is not in memory, and the keys are never written to a disk.")
        write(target, check(fetch(region, client_for, sleep, clock)), owner)
    except Failed as failure:
        print(f"The keys weren't fetched. {failure}", file=sys.stderr)
        return 1
    except Exception as error:
        print(f"The keys weren't fetched ({why(error)}).", file=sys.stderr)
        return 1
    print("Fetched the keys.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
