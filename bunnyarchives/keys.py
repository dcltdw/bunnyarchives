"""The program's secret keys.

They live in one JSON file, named by BUNNY_KEYS_FILE, that only its owner can read.
`python -m bunnyarchives.keys make <path>` writes a new one, and
`python -m bunnyarchives.keys add-missing <path>` adds to an older file the keys made since.
The program never makes keys on its own.

No error raised here includes a key's value.

deploy/make_keys.py runs this in AWS CloudShell, whose Python is 3.9.
"""

import base64
import json
import os
import re
import secrets
import string
import sys
import tempfile

# name -> (what a good value looks like, how to say so)
_RULES = {
    "database": (r"[0-9a-fA-F]{64}", "64 hex digits"),
    "django-secret": (r".{50,}", "50 or more characters"),
    "authenticator": (r"[A-Za-z0-9_-]{43}=", "a Fernet key (44 characters)"),
    "backup": (r".{43,}", "43 or more characters"),  # the backups' password
}


class MissingKey(Exception):
    """There is no key file, or it lacks the key asked for."""


class BadKey(Exception):
    """The key file or the key in it can't be used."""


def get_key(name: str) -> str:
    """Return one key, reading the key file afresh each time."""
    path = os.environ.get("BUNNY_KEYS_FILE")
    if not path:
        raise MissingKey(f"No '{name}' key: BUNNY_KEYS_FILE doesn't say where the key file is.")
    try:
        keys = _read(path, f"the '{name}' key")
    except FileNotFoundError:
        raise MissingKey(f"No '{name}' key: BUNNY_KEYS_FILE names a file that isn't there.") from None
    value = keys.get(name)
    if value is None:
        del keys  # so an error page that lists local variables can't show it
        raise MissingKey(f"The key file has no '{name}' key.")
    if not _good(name, value):
        del keys, value
        raise BadKey(f"The '{name}' key in the key file is not {_RULES[name][1]}.")
    return value


def _good(name, value):
    return isinstance(value, str) and re.fullmatch(_RULES[name][0], value) is not None


def problems(keys: dict) -> list:
    """What is wrong with a whole set of keys, in words that hold no value. [] if nothing."""
    return [
        f"It has no '{name}' key." if name not in keys
        else f"The '{name}' key is not {description}."
        for name, (_, description) in _RULES.items()
        if name not in keys or not _good(name, keys[name])
    ]


def _read(path, wanted):
    try:
        with open(path, encoding="utf-8") as file:
            if os.fstat(file.fileno()).st_mode & 0o077:
                raise BadKey(
                    f"Not reading {wanted}: other people can open the key file. "
                    "Its mode must be 0600 (chmod 600)."
                )
            keys = json.load(file)
    except FileNotFoundError:
        raise
    except OSError as error:
        raise BadKey(f"The key file can't be read: {error.strerror}.") from None
    except ValueError:
        # "from None": the original error holds the whole file.
        raise BadKey("The key file is not readable JSON.") from None
    if not isinstance(keys, dict):
        del keys
        raise BadKey("The key file must hold a JSON object of key names and values.")
    return keys


def new_keys() -> dict:
    """A new set of keys, only in memory."""
    alphabet = string.ascii_letters + string.digits
    return {
        "database": secrets.token_hex(32),
        "django-secret": "".join(secrets.choice(alphabet) for _ in range(50)),
        "authenticator": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        "backup": secrets.token_urlsafe(32),
    }


def _write(descriptor, keys):
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        os.fchmod(descriptor, 0o600)  # whatever the umask says
        json.dump(keys, file, indent=2)
        file.flush()
        os.fsync(descriptor)


def make(path) -> None:
    """Write a new key file. Raises FileExistsError rather than replace one."""
    _write(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), new_keys())


def add_missing(path) -> list:
    """Add to a key file the keys it lacks, and return their names. One that is there is
    never changed, even a bad one. The file is replaced whole, or not at all."""
    path = os.path.realpath(path)  # so that a link to the file stays one
    keys = _read(path, "the key file")
    made = new_keys()
    added = [name for name in made if name not in keys]
    if not added:
        return added
    keys.update({name: made[name] for name in added})
    before = os.stat(path)
    descriptor, temporary = tempfile.mkstemp(
        dir=os.path.dirname(path), prefix=".keys-", suffix=".json"
    )
    try:
        os.fchown(descriptor, before.st_uid, before.st_gid)  # as when root does it for the site
        _write(descriptor, keys)
        os.replace(temporary, path)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)
    return added


def main(arguments) -> int:
    if len(arguments) != 2 or arguments[0] not in ("make", "add-missing"):
        print("Usage: python -m bunnyarchives.keys make <path>", file=sys.stderr)
        print("       python -m bunnyarchives.keys add-missing <path>", file=sys.stderr)
        return 2
    action, path = arguments
    try:
        if action == "make":
            make(path)
        else:
            added = add_missing(path)
    except FileExistsError:
        print(f"{path} already exists, so it was left as it is.", file=sys.stderr)
        return 1
    except FileNotFoundError:
        print(f"There is no {path}, so nothing was written.", file=sys.stderr)
        return 1
    except BadKey as error:
        print(f"{error} {path} was left as it is.", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"Couldn't write {path}: {error.strerror}.", file=sys.stderr)
        return 1
    if action == "make":
        print(f"Wrote new keys to {path}")
        print("Keep a second copy somewhere safe. Without it the database can't be opened.")
    elif added:
        print(f"Added to {path}: {', '.join(added)}. The keys that were there are unchanged.")
        print("Keep a second copy of the file somewhere safe.")
    else:
        print(f"{path} has every key, so nothing was changed.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
