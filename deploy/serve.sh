#!/usr/bin/env bash
# Starts the site on the server, behind Caddy (see Caddyfile). It listens only on this computer,
# so only Caddy and others on the server can reach it.
#
# BUNNY_PORT    the port to listen on. Default: 8000, where the Caddyfile looks.
# BUNNY_PYTHON  the Python that has the packages in requirements.txt. Default: python3.
# The site's own settings are in bunnyarchives/settings.py.
set -euo pipefail

port="${BUNNY_PORT:-8000}"
if ! [[ $port =~ ^[1-9][0-9]{0,4}$ ]] || ((port > 65535)); then
    echo "BUNNY_PORT is '$port'. Give a port number from 1 to 65535." >&2
    exit 1
fi

# uvicorn also takes settings from variables that begin UVICORN_, some of which would have it
# listen somewhere else. It runs as written here and no other way.
for name in "${!UVICORN_@}"; do
    unset "$name"
done

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

# One worker: the limit of four password hashes at once is for each process.
# The two proxy options make uvicorn take the visitor's address, and that the page came over
# https, from what Caddy says, and from nobody else.
exec "${BUNNY_PYTHON:-python3}" -m uvicorn \
    --host 127.0.0.1 \
    --port "$port" \
    --workers 1 \
    --proxy-headers \
    --forwarded-allow-ips 127.0.0.1 \
    --limit-concurrency 200 \
    bunnyarchives.asgi:application
