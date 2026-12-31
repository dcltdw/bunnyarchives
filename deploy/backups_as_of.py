"""Copy the backups as they were at a chosen time into a new folder of the backups bucket.

For when the newest backups already hold the damage (docs/running/restore.md). Run it in AWS
CloudShell, signed in as yourself, from the top of this repository:

    python3 -m deploy.backups_as_of <the backups bucket> "2026-03-01 14:30"

The time is UTC. The bucket keeps each version of a file, so what has since been written over or
removed is still there for its 30 days. This copies every file under daily/ as it was at that
time. It removes nothing, and writes nowhere but in the new folder. What it writes is locked like
a backup: nobody can remove it for 30 days. The server can't do this itself, as it isn't let
list versions.

CloudShell comes with Python 3 and boto3:
https://docs.aws.amazon.com/cloudshell/latest/userguide/vm-specs.html. Its Python may be 3.9.
"""

import base64
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone

import boto3
from botocore.config import Config

from bunnyarchives import asof
from deploy.make_keys import why

REGION = "us-west-2"  # where the storage stack puts the backups bucket
SOURCE = "daily/"  # where the server puts its backups (operations/backup.py)
KEPT = timedelta(days=30)  # how long the storage keeps a file (deploy/aws/storage.yaml)
WORD = "copy"
USAGE = 'Usage: python3 -m deploy.backups_as_of <the backups bucket> "YYYY-MM-DD HH:MM"  (UTC)'
_TIME = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})[ T]([0-9]{2}:[0-9]{2})(?: ?(?:Z|UTC))?")
_BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")


def aws_client():
    config = Config(connect_timeout=10, read_timeout=60)
    return boto3.session.Session().client("s3", region_name=REGION, config=config)


def as_they_were(client, bucket, when) -> list:
    """Each file under SOURCE that was there at `when`, as the version of it that was current
    then: {"Key", "VersionId", "Size", "LastModified", ...}, by name.
    """
    newest = {}
    pages = client.get_paginator("list_object_versions").paginate(Bucket=bucket, Prefix=SOURCE)
    for page in pages:
        for removal, listed in ((False, "Versions"), (True, "DeleteMarkers")):
            for each in page.get(listed, ()):
                if each["LastModified"] > when:
                    continue
                # Times are to the second. In the same one, the version that is current now is
                # the later, and then a removal is later than what it removed.
                order = (each["LastModified"], each["IsLatest"], removal)
                if each["Key"] not in newest or order > newest[each["Key"]][0]:
                    newest[each["Key"]] = (order, removal, each)
    return [each for _, (_, removal, each) in sorted(newest.items()) if not removal]


def _set(file) -> str:
    """The folder of the day's set that a file is in, such as 2026-03-01 or 2026-03-01-2."""
    return file["Key"][len(SOURCE) :].split("/")[0]


def _day(file) -> str:
    return _set(file)[:10]


def _backups(files):
    """The backups among `files` that can be opened, and, by set, how many can't.

    A set lists each backup by a file daily/<set>/snapshots/<id>, and opens none without its
    settings file, daily/<set>/config, and a key, daily/<set>/keys/<id>.
    """
    has = {}
    listed = []
    for file in files:
        parts = file["Key"].split("/")
        if len(parts) >= 3:
            has.setdefault(parts[1], set()).add(parts[2])
        if len(parts) == 4 and parts[2] == "snapshots":
            listed.append(file)
    openable, broken = [], {}
    for file in listed:
        if {"config", "keys"} <= has[_set(file)]:
            openable.append(file)
        else:
            broken[_set(file)] = broken.get(_set(file), 0) + 1
    return openable, broken


def _count(number, thing) -> str:
    return f"{number} {thing}{'' if number == 1 else 's'}"


def _size(files) -> str:
    size = sum(file["Size"] for file in files)
    if size >= 1_000_000:
        return f"{size / 1_000_000:,.1f} MB"
    return f"{size / 1000:.1f} kB"


def _when(time) -> str:
    return f"{time.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC"


def _complain(message):
    print(message, file=sys.stderr)


def _not_copied(message) -> int:
    _complain(f"{message} Nothing was copied.")
    return 1


def _asked_for(arguments):
    """The bucket and the time that were typed, or None and why not."""
    if len(arguments) < 2 or not _BUCKET.fullmatch(arguments[0]):
        return None, USAGE
    typed = " ".join(arguments[1:])
    found = _TIME.fullmatch(typed)
    try:
        when = datetime.strptime(f"{found[1]} {found[2]}", "%Y-%m-%d %H:%M") if found else None
    except ValueError:
        when = None
    if when is None:
        return None, f"{typed!r} isn't a date and time in UTC. {USAGE}"
    return (arguments[0], when.replace(tzinfo=timezone.utc)), None


def _warn(broken):
    for folder, number in sorted(broken.items()):
        print(
            f"Warning: {_count(number, 'backup')} in {folder} can't be opened, as the settings "
            "file or the key of that folder is missing. Not counted. Ask whoever writes the "
            "program if you didn't expect this."
        )


def _show(files, backups, broken, when, name):
    days = sorted({_day(file) for file in files})
    print(f"The backups as they were at {_when(when)}:\n")
    for day in days:
        of_it = [file for file in files if _day(file) == day]
        number = sum(_day(file) == day for file in backups)
        print(f"  {day}: {_count(number, 'backup')}, {_count(len(of_it), 'file')}, {_size(of_it)}")
    print(
        f"\nIn all {_count(len(days), 'day')}, {_count(len(backups), 'backup')}, "
        f"{_count(len(files), 'file')}, {_size(files)}. The newest backup in it was stored at "
        f"{_when(max(file['LastModified'] for file in backups))}."
    )
    _warn(broken)
    print(
        f"\nThey are copied into a new folder of the same bucket: {name}\n"
        "Nothing is removed or changed. Nobody can remove the copy for 30 days: not you, not the "
        "account's owner, not AWS support. It is paid for like the backups, and AWS removes it "
        "by itself some time after that.\n"
    )


def _copy(client, bucket, files, when, name) -> int:
    print(
        "Copying. Keep this window open, and press a key in it every few minutes: CloudShell "
        "closes a window that nobody has touched for 20 to 30 minutes. If it stops before it "
        "says Done, the copy isn't whole: run the same command again."
    )
    done = 0
    try:
        for file in files:
            client.copy_object(
                Bucket=bucket,
                Key=f"{name}/{file['Key'][len(SOURCE):]}",
                CopySource={"Bucket": bucket, "Key": file["Key"], "VersionId": file["VersionId"]},
                # A bucket with a lock may refuse a copy that names no checksum.
                ChecksumAlgorithm="SHA256",
            )
            done += 1
            if done % 200 == 0:
                print(f"  {done} of {len(files)} files")
        said = {
            "as_of": when.isoformat(),
            "files": len(files),
            "bytes": sum(file["Size"] for file in files),
        }
        body = json.dumps(said).encode()
        client.put_object(
            Bucket=bucket,
            Key=f"{name}/{asof.WHOLE}",  # last of all: restore takes no copy without it
            Body=body,
            # A bucket with a lock takes no file without a checksum.
            ContentMD5=base64.b64encode(hashlib.md5(body).digest()).decode(),
        )
    except (Exception, KeyboardInterrupt) as error:
        _complain(
            f"\nThe copy stopped part way ({why(error)}), after {done} of {len(files)} files. The "
            f'folder {name} is NOT whole, and "sudo bunny restore" won\'t take it. What is in it '
            "does no harm, and goes by itself after 30 days. Wait a minute, then run the same "
            "command again: it makes a new folder."
        )
        return 1
    print(f"\nDone. The copy is whole: {_count(done, 'file')} in the folder {name}")
    print("To restore from it, on the server (read docs/running/restore.md first):\n")
    # --from first: a server too old to know it then turns the command down. With --replace
    # first, it would leave the name off and restore the newest backup.
    print(f"    sudo bunny restore --from {name} --replace")
    return 0


def main(arguments, client_for=aws_client, now=None) -> int:
    asked, wrong = _asked_for(arguments)
    if asked is None:
        _complain(wrong)
        return 2
    bucket, when = asked
    now = now or datetime.now(timezone.utc)
    if when > now:
        return _not_copied(f"{_when(when)} hasn't come yet: it is {_when(now)} now.")
    if when < now - KEPT:
        return _not_copied(
            "The storage keeps each file for 30 days and then removes it, so it can't give back "
            f"the backups as they were at {_when(when)}. The furthest back you can ask for now is "
            f"about {_when(now - KEPT)}."
        )
    name = asof.folder_name(when, now)
    try:
        client = client_for()
        there = client.list_object_versions(Bucket=bucket, Prefix=f"{name}/", MaxKeys=1)
        if there.get("Versions") or there.get("DeleteMarkers"):
            return _not_copied(
                f"The folder {name} already holds something, so it is left alone. Wait a minute, "
                "then run the same command again: it makes another."
            )
        print("Looking at what was stored. This can take a minute.")
        files = as_they_were(client, bucket, when)
    except Exception as error:
        return _not_copied(f"The storage couldn't be looked at ({why(error)}).")
    backups, broken = _backups(files)
    if not backups:
        _warn(broken)
        return _not_copied(
            f"There is nothing to copy: at {_when(when)} the storage holds no backup. Is the time "
            "in UTC, and the bucket the backups one?"
        )
    _show(files, backups, broken, when, name)
    try:
        typed = input(f'Type "{WORD}" to make the copy, or anything else to stop: ')
    except (EOFError, KeyboardInterrupt):
        typed = ""
    if typed.strip() != WORD:
        return _not_copied("Stopped.")
    return _copy(client, bucket, files, when, name)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
