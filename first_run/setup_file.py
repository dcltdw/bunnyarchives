"""The setup file (BUNNY_SETUP_FILE, TOML, optional): the wizard's answers, written in advance.

It saves nothing by itself: the wizard fills its boxes from it, and each step is still sent by
hand. All of it is checked, by the same rules as what is typed, before any of it is used, and
anything wrong or unknown refuses the whole file. Once setup is finished it is not read at all.

A reason says which setting is wrong and why. It never quotes a value, which may be someone's
name or address, as what a command prints can end up in a log.
"""

import tomllib
import uuid
from dataclasses import dataclass

from django.conf import settings

from core import ops, policies
from core.save import Refusal
from people.forms import AccountForm

_TEXTS = ("site-name", "time-zone", "rulebook-edition")
_NUMBERS = ("root-min", "root-max")
_LARGEST = 999_999  # as many digits as the wizard's own boxes take
_TABLES = {"waiver": ("name", "version"), "root-holder": ("name", "email")}


class BadSetupFile(Exception):
    """The file can't be used. Its text says why."""


@dataclass(frozen=True)
class SetupFile:
    """What the file answers. None, or empty, for what it leaves out."""

    site_name: str | None = None
    time_zone: str | None = None
    root_min: int | None = None
    root_max: int | None = None
    rulebook_edition: str | None = None
    waivers: tuple[dict, ...] = ()  # each with "name" and "version"
    root_holders: tuple[dict, ...] = ()  # each with "name" and "email"


def load_setup_file() -> SetupFile:
    """What BUNNY_SETUP_FILE answers: nothing, if it names no file. Raises BadSetupFile."""
    path = settings.SETUP_FILE
    if not path:
        return SetupFile()
    try:
        with open(path, "rb") as file:
            data = tomllib.load(file)
    except OSError as error:
        raise BadSetupFile(f"The setup file can't be read: {error.strerror}.") from None
    except UnicodeDecodeError:  # its message would quote the file
        raise BadSetupFile("The setup file is not UTF-8 text.") from None
    except tomllib.TOMLDecodeError as error:
        raise BadSetupFile(f"The setup file is not valid TOML: {error}.") from None
    except ValueError:  # as Python raises for a number of thousands of digits
        raise BadSetupFile(
            "The setup file has a value that can't be read, such as a number far too long."
        ) from None
    except RecursionError:
        raise BadSetupFile(
            "The setup file has brackets inside brackets too deep to be read."
        ) from None
    return _checked(data)


def _checked(data: dict) -> SetupFile:
    known = {*_TEXTS, *_NUMBERS, *_TABLES}
    if unknown := sorted(set(data) - known):
        # ascii(), as a name may hold anything, such as what would clear the terminal.
        names = ", ".join(ascii(name[:40]) for name in unknown[:5])
        raise BadSetupFile(f"The setup file has no setting called {names}.")
    for name in _TEXTS:
        if name in data and not isinstance(data[name], str):
            raise BadSetupFile(f"{name} has to be text, in quotes.")
    for name in _NUMBERS:
        if name in data and type(data[name]) is not int:  # not isinstance: True is an int
            raise BadSetupFile(f"{name} has to be a whole number, without quotes.")
        if data.get(name, 0) > _LARGEST:
            raise BadSetupFile(f"{name} can be {_LARGEST} at the most.")
    if "site-name" in data:
        _rule("site-name", ops.SETTINGS["site-name"].check, data["site-name"])
    if "time-zone" in data:
        _rule("time-zone", ops.SETTINGS["time-zone"].check, data["time-zone"])
    if "rulebook-edition" in data:
        edition = policies.POLICIES["rulebook-edition"]
        _rule("rulebook-edition", edition.check, data["rulebook-edition"])
    limits = policies.POLICIES["root-holders"]
    fewest = data.get("root-min", limits.default["min"])
    most = data.get("root-max", limits.default["max"])
    _rule("root-min and root-max", limits.check, {"min": fewest, "max": most})
    waivers = _tables(data, "waiver")
    with_ids = [{"id": str(uuid.uuid4()), **waiver} for waiver in waivers]
    _rule("waiver", policies.POLICIES["required-waivers"].check, with_ids)
    return SetupFile(
        site_name=data.get("site-name"),
        time_zone=data.get("time-zone"),
        root_min=data.get("root-min"),
        root_max=data.get("root-max"),
        rulebook_edition=data.get("rulebook-edition"),
        waivers=waivers,
        root_holders=_holders(_tables(data, "root-holder"), most),
    )


def _rule(name: str, check, value) -> None:
    try:
        check(value)
    except Refusal as refusal:
        raise BadSetupFile(f"{name}: {refusal}") from None


def _tables(data: dict, name: str) -> tuple[dict, ...]:
    """The [[name]] tables, each with just the keys it should have, all text."""
    keys = _TABLES[name]
    found = data.get(name, [])
    if not isinstance(found, list) or not all(
        isinstance(each, dict)
        and set(each) == set(keys)
        and all(isinstance(value, str) for value in each.values())
        for each in found
    ):
        raise BadSetupFile(
            f"Each {name} has to be written as [[{name}]], with {' and '.join(keys)} in quotes, "
            "and nothing else."
        )
    return tuple(found)


def _holders(holders, most: int) -> tuple[dict, ...]:
    """The root holders, tidied as the wizard would store them."""
    tidied = []
    for number, holder in enumerate(holders, start=1):
        form = AccountForm(holder)
        if not form.is_valid():
            told = " ".join(
                f"{form.fields[field].label}: {message}"
                for field, messages in form.errors.items()
                for message in messages
            )
            raise BadSetupFile(f"root-holder number {number}: {told}")
        tidied.append(dict(form.cleaned_data))
    if len({each["email"] for each in tidied}) < len(tidied):
        raise BadSetupFile("Two root-holder tables have the same email address.")
    if len(tidied) > most:
        raise BadSetupFile(
            f"There are {len(tidied)} root-holder tables, and no more than {most} people can "
            "hold root."
        )
    return tuple(tidied)
