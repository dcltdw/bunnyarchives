"""The copies of the backups as they were at a chosen time: what their folders are called.

deploy/backups_as_of.py makes them, in AWS CloudShell, whose Python is 3.9, and
"sudo bunny restore --from" reads them (operations/backup.py). deploy/bunny knows the shape of
the name too.
"""

import re

# as-of-<the time that was asked for>-made-<when the copy was made>, both UTC
NAME = re.compile(r"as-of-[0-9]{8}-[0-9]{4}-made-[0-9]{8}-[0-9]{4}")
# Written into a folder last of all: without it, the copy stopped part way.
WHOLE = "copy-is-whole"


def folder_name(as_of, made) -> str:
    return f"as-of-{as_of:%Y%m%d-%H%M}-made-{made:%Y%m%d-%H%M}"
