"""Make the site's secret keys and store them in AWS, in both regions. Once, for a new site.

Run it in AWS CloudShell, from the top of this repository (docs/running/server.md):

    python3 -m deploy.make_keys

The keys are made in memory and sent straight to AWS: they are never printed or written to a
file. It never replaces a parameter, and never removes one.

CloudShell's Python is 3.9, and its boto3 comes with it.
"""

import json
import sys

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from bunnyarchives import keys

PARAMETER = "/bunnyarchives/keys"
REGIONS = ("us-east-2", "us-west-2")  # where the server is, and where the backups are
DESCRIPTION = (
    "bunnyarchives' secret keys. Never change or remove them: the database and the backups "
    "can't be opened without them."
)
BY_HAND = '"If only one region has the keys" in docs/running/server.md'


def aws_client(region):
    config = Config(connect_timeout=10, read_timeout=30)
    return boto3.session.Session().client("ssm", region_name=region, config=config)


def why(error) -> str:
    """An error by its name, and never its message: AWS puts a value that it turns down into
    what it says, and the SDK does too."""
    if isinstance(error, ClientError):
        return str(error.response.get("Error", {}).get("Code") or "ClientError")
    return type(error).__name__


def _complain(message):
    print(message, file=sys.stderr)


def _regions_with_keys(clients):
    there = []
    for region, client in clients.items():
        try:
            client.get_parameter(Name=PARAMETER)  # not decrypted: only whether it is there
        except ClientError as error:
            if why(error) == "ParameterNotFound":
                continue
            raise
        there.append(region)
    return there


def main(arguments, client_for=aws_client) -> int:
    if arguments:
        _complain("Usage: python3 -m deploy.make_keys")
        return 2
    try:
        clients = {region: client_for(region) for region in REGIONS}
        there = _regions_with_keys(clients)
    except Exception as error:
        _complain(f"AWS couldn't be asked whether there are keys already ({why(error)}). "
                  "Nothing was changed.")
        return 1
    if there:
        _complain(
            f"There are already keys in {' and '.join(there)}, as {PARAMETER}. Nothing was "
            "changed. A site and its backups can only be opened with the keys they were made "
            f"with, so keep them. If the other region has none, see {BY_HAND}."
        )
        return 1

    value = json.dumps(keys.new_keys())
    stored = []
    for region, client in clients.items():
        try:
            client.put_parameter(
                Name=PARAMETER,
                Value=value,
                Type="SecureString",  # encrypted with the account's own key for this (aws/ssm)
                Overwrite=False,
                Tier="Standard",  # costs nothing
                Description=DESCRIPTION,
            )
        except Exception as error:
            if stored:
                _complain(
                    f"The keys are stored in {stored[0]} but not in {region} ({why(error)}). "
                    f"Running this again would refuse. Copy them by hand: see {BY_HAND}."
                )
            elif isinstance(error, ClientError):
                _complain(f"{region} didn't take the keys ({why(error)}). Nothing was changed.")
            else:
                _complain(
                    f"The keys couldn't be sent to {region} ({why(error)}), and it isn't known "
                    f"whether they arrived. Run this again. If it says {region} has keys, "
                    f"see {BY_HAND}."
                )
            return 1
        stored.append(region)

    print(f"New keys are stored in {' and '.join(REGIONS)}, as {PARAMETER}.")
    print("Before anything else, copy them into the password manager that the two of you share:")
    print(f"on the AWS website, open Systems Manager, then Parameter Store, in {REGIONS[0]},")
    print(f"open {PARAMETER} and turn on Show decrypted value (docs/running/server.md).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
