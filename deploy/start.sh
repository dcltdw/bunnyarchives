#!/usr/bin/env bash
# What the site's unit runs: serve.sh of the version in use, with that version's own Python.
# The folder's real name is used throughout, so that moving /opt/bunnyarchives/current can't
# give a running site another version's packages.
set -euo pipefail

release="$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
BUNNY_PYTHON="$release/.venv/bin/python" exec "$release/deploy/serve.sh"
