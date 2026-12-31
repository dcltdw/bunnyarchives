"""Where the removal list is kept: "folder:/a/full/path", or "s3://bucket/prefix".

Nothing here deletes an entry, or writes over one: `put` under a name that is taken raises
Taken and changes nothing. An error says what kind of thing went wrong and nothing more, as
it is printed into logs, and AWS's own messages can name the bucket and the server's role.
"""

import os
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol

import boto3
import botocore.session
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

REGION = "us-west-2"  # where the storage stack puts the removals bucket
# An entry is a few hundred bytes. No more than this is read of one, and a byte to show
# that there was more: whoever holds the server can add to the list.
MOST_BYTES = 64 * 1024
# A page is waiting while this is asked, so there is no second try: the timer makes one.
SECONDS_TO_CONNECT = 2
SECONDS_TO_ANSWER = 2
# A restore has nobody waiting on a page, and mustn't give up over one slow answer.
PATIENT_SECONDS_TO_CONNECT = 10
PATIENT_SECONDS_TO_ANSWER = 30
PATIENT_TRIES = 5


class Unreachable(Exception):
    """It couldn't be reached, or didn't do what was asked. Nothing is known to be stored."""


class Refused(Unreachable):
    """It answered, and didn't do it. It may well do the next thing."""


class Taken(Exception):
    """Something is already stored under that name. Nothing was written."""


class Storage(Protocol):
    def put(self, name: str, data: bytes) -> None: ...

    def names(self) -> Iterator[str]: ...

    def get(self, name: str) -> bytes: ...


def open_storage(address: str, *, client=None, patient=False) -> Storage:
    """The storage at this address. Nothing is read, or asked of anyone, until it is used.

    ValueError says what an address has to look like. `client` is for tests. With `patient`,
    as for a restore, it waits far longer and tries again.
    """
    kind, _, rest = address.partition(":")
    if kind == "folder" and rest.startswith("/"):
        return FolderStorage(Path(rest))
    if kind == "s3" and rest.startswith("//"):
        bucket, _, prefix = rest[2:].partition("/")
        if bucket:
            return S3Storage(bucket, prefix.rstrip("/"), client, patient=patient)
    raise ValueError(
        'BUNNY_REMOVALS must be "folder:/a/full/path" or "s3://bucket/prefix". Without it, '
        "a server works the address out from BUNNY_REMOVALS_BUCKET."
    )


class FolderStorage:
    """A folder on this computer, for development and tests. It has to exist already: a disk
    that isn't there must not look like an empty list.
    """

    def __init__(self, folder: Path):
        self.folder = folder

    def put(self, name, data):
        self._there()
        path = self.folder / name
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # Written whole under another name first, then given its own: half an entry would
            # hold the name for good.
            handle, made = tempfile.mkstemp(dir=path.parent, prefix=".")
            try:
                with open(handle, "wb") as file:
                    file.write(data)
                    file.flush()
                    os.fsync(file.fileno())
                os.link(made, path)  # unlike a rename, this never writes over a file
            finally:
                os.unlink(made)  # the other name only: never an entry
        except FileExistsError:
            raise Taken from None
        except OSError as error:
            raise Refused(f"The folder wouldn't take it ({type(error).__name__}).") from None

    def names(self):
        self._there()

        def stop(error):
            raise Refused(f"The folder couldn't be listed ({type(error).__name__}).")

        for folder, inside, files in os.walk(self.folder, onerror=stop):
            inside.sort()
            for file in sorted(files):
                if not file.startswith("."):
                    yield Path(folder, file).relative_to(self.folder).as_posix()

    def get(self, name):
        self._there()
        try:
            with open(self.folder / name, "rb") as file:
                return file.read(MOST_BYTES + 1)
        except FileNotFoundError:
            raise
        except OSError as error:
            raise Refused(f"The folder couldn't be read ({type(error).__name__}).") from None

    def _there(self):
        if not self.folder.is_dir():
            raise Unreachable("The removal list's folder isn't there.")


class S3Storage:
    def __init__(self, bucket: str, prefix: str, client=None, *, patient=False):
        self.patient = patient
        self.bucket = bucket
        self.prefix = f"{prefix}/" if prefix else ""
        self._made = client

    def put(self, name, data):
        try:
            self._client().put_object(
                Bucket=self.bucket,
                Key=self.prefix + name,
                Body=data,
                IfNoneMatch="*",  # the bucket refuses a write without it
                ContentType="application/json",
            )
        except ClientError as error:
            if error.response["ResponseMetadata"].get("HTTPStatusCode") == 412:
                raise Taken from None
            raise _refused(error) from None
        except (BotoCoreError, OSError) as error:
            raise _unreachable(error) from None

    def names(self):
        try:
            pages = self._client().get_paginator("list_objects_v2")
            for page in pages.paginate(Bucket=self.bucket, Prefix=self.prefix):
                for found in page.get("Contents", ()):
                    yield found["Key"].removeprefix(self.prefix)
        except ClientError as error:
            raise _refused(error) from None
        except (BotoCoreError, OSError) as error:
            raise _unreachable(error) from None

    def get(self, name):
        try:
            found = self._client().get_object(Bucket=self.bucket, Key=self.prefix + name)
            return found["Body"].read(MOST_BYTES + 1)
        except ClientError as error:
            if error.response["Error"].get("Code") == "NoSuchKey":
                raise FileNotFoundError(f"There is no entry called {name}.") from None
            raise _refused(error) from None
        except (BotoCoreError, OSError) as error:
            raise _unreachable(error) from None

    def _client(self):
        if not self._made:
            connect, answer, tries = SECONDS_TO_CONNECT, SECONDS_TO_ANSWER, 1
            if self.patient:
                connect, answer = PATIENT_SECONDS_TO_CONNECT, PATIENT_SECONDS_TO_ANSWER
                tries = PATIENT_TRIES
            found = botocore.session.get_session()
            # Who this machine is gets asked while the page waits, too.
            found.set_config_variable("metadata_service_num_attempts", 3 if self.patient else 1)
            found.set_config_variable("metadata_service_timeout", connect)
            config = Config(
                connect_timeout=connect,
                read_timeout=answer,
                retries={"total_max_attempts": tries},
            )
            session = boto3.session.Session(botocore_session=found)
            self._made = session.client("s3", region_name=REGION, config=config)
        return self._made


def _refused(error: ClientError) -> Refused:
    code = error.response["Error"].get("Code", "no code")
    return Refused(f"Storage answered, and didn't do it ({code}).")


def _unreachable(error: Exception) -> Unreachable:
    return Unreachable(f"Storage couldn't be reached ({type(error).__name__}).")
