"""The program's secret keys.

They live in one JSON file, named by BUNNY_KEYS_FILE, that only its owner can read.
`python -m bunnyarchives.keys make <path>` writes a new one. The program never makes keys
on its own.

No error raised here includes a key's value.
"""

import base64
import json
import os
import re
import secrets
import string
import sys

# name -> (what a good value looks like, how to say so)
_RULES = {
    "database": (r"[0-9a-fA-F]{64}", "64 hex digits"),
    "django-secret": (r".{50,}", "50 or more characters"),
    "authenticator": (r"[A-Za-z0-9_-]{43}=", "a Fernet key (44 characters)"),
}


class MissingKey(Exception):
    """There is no key file, or it lacks the key asked for."""


class BadKey(Exception):
    """The key file or the key in it can't be used."""


def get_key(name: str) -> str:
    """Return one key, reading the key file afresh each time."""
    pattern, description = _RULES[name]
    value = _read_keys(name).get(name)
    if value is None:
        raise MissingKey(f"The key file has no '{name}' key.")
    if not (isinstance(value, str) and re.fullmatch(pattern, value)):
        del value  # so an error page that lists local variables can't show it
        raise BadKey(f"The '{name}' key in the key file is not {description}.")
    return value


def _read_keys(name):
    path = os.environ.get("BUNNY_KEYS_FILE")
    if not path:
        raise MissingKey(f"No '{name}' key: BUNNY_KEYS_FILE doesn't say where the key file is.")
    try:
        with open(path, encoding="utf-8") as file:
            if os.fstat(file.fileno()).st_mode & 0o077:
                raise BadKey(
                    f"Not reading the '{name}' key: other people can open the key file. "
                    "Its mode must be 0600 (chmod 600)."
                )
            keys = json.load(file)
    except FileNotFoundError:
        raise MissingKey(f"No '{name}' key: BUNNY_KEYS_FILE names a file that isn't there.") from None
    except OSError as error:
        raise BadKey(f"The key file can't be read: {error.strerror}.") from None
    except ValueError:
        # "from None": the original error holds the whole file.
        raise BadKey("The key file is not readable JSON.") from None
    if not isinstance(keys, dict):
        del keys
        raise BadKey("The key file must hold a JSON object of key names and values.")
    return keys


def make(path) -> None:
    """Write a new key file. Raises FileExistsError rather than replace one."""
    alphabet = string.ascii_letters + string.digits
    keys = {
        "database": secrets.token_hex(32),
        "django-secret": "".join(secrets.choice(alphabet) for _ in range(50)),
        "authenticator": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
    }
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        os.fchmod(descriptor, 0o600)  # whatever the umask says
        json.dump(keys, file, indent=2)


def main(arguments) -> int:
    if len(arguments) != 2 or arguments[0] != "make":
        print("Usage: python -m bunnyarchives.keys make <path>", file=sys.stderr)
        return 2
    path = arguments[1]
    try:
        make(path)
    except FileExistsError:
        print(f"{path} already exists, so it was left as it is.", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"Couldn't write {path}: {error.strerror}.", file=sys.stderr)
        return 1
    print(f"Wrote new keys to {path}")
    print("Keep a second copy somewhere safe. Without it the database can't be opened.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
