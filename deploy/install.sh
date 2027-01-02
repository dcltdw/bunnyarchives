#!/usr/bin/env bash
# Turns a new Ubuntu server on ARM into a bunnyarchives server, or puts right an installed one.
#
#   sudo bash deploy/install.sh <full commit id> <site address>
#
# The commit is the version to install. This first time it may be one that isn't on main; after
# that the version is changed with "sudo bunny update". Run again with the same commit, it
# changes nothing. It never makes a database where there was one and it is gone.
#
# Settings already in /etc/bunnyarchives/site.env are kept. See deploy/bunny for what is where.
set -euo pipefail

HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$HERE/bunny"

PACKAGES=(git curl ca-certificates bzip2 procps unattended-upgrades)
APT_CONFIG=/etc/apt/apt.conf.d/52bunnyarchives # read after Ubuntu's own, so it has the last word
NEEDRESTART_CONFIG=/etc/needrestart/conf.d/50-bunnyarchives.conf
CADDY_HOME=/var/lib/caddy

install_packages() {
    local name missing=()
    for name in "${PACKAGES[@]}"; do
        [[ $(dpkg-query --show --showformat='${db:Status-Status}' "$name" 2>/dev/null) == installed ]] ||
            missing+=("$name")
    done
    ((${#missing[@]})) || return 0
    say "Installing ${missing[*]}."
    export DEBIAN_FRONTEND=noninteractive
    apt-get -o DPkg::Lock::Timeout=600 update
    apt-get -o DPkg::Lock::Timeout=600 install -y --no-install-recommends "${missing[@]}"
}

security_updates() {
    local made
    made=$(mktemp)
    cat >"$made" <<'EOF'
// Written by bunnyarchives' deploy/install.sh. Security updates install themselves, and the
// machine is never restarted by them.
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
Unattended-Upgrade::Automatic-Reboot "false";
EOF
    cmp -s "$made" "$APT_CONFIG" || install -m 644 "$made" "$APT_CONFIG"
    # needrestart, which runs after an update, restarts what uses what was updated. A restart
    # must never land during an event, so these two are left running.
    cat >"$made" <<'EOF'
# Written by bunnyarchives' deploy/install.sh: the site and its web server are never restarted
# by an update of the machine.
$nrconf{override_rc}{q(^bunnyarchives)} = 0;
$nrconf{override_rc}{q(^caddy\.service$)} = 0;
EOF
    install -d -m 755 "$(dirname "$NEEDRESTART_CONFIG")"
    cmp -s "$made" "$NEEDRESTART_CONFIG" || install -m 644 "$made" "$NEEDRESTART_CONFIG"
    rm -f -- "$made"
    systemctl unmask --quiet apt-daily.timer apt-daily-upgrade.timer
    systemctl enable --quiet --now apt-daily.timer apt-daily-upgrade.timer
}

# A user that runs one program, and that nobody can sign in as.
make_user() { # name, home folder
    getent group "$1" >/dev/null || groupadd --system "$1"
    getent passwd "$1" >/dev/null ||
        useradd --system --gid "$1" --home-dir "$2" --no-create-home --shell /usr/sbin/nologin "$1"
}

make_folders() {
    install -d -m 755 /etc/bunnyarchives "$OPT" "$OPT/releases"
    install -d -m 700 -o bunny -g bunny "$DATA"
    install -d -m 700 "$STATE"
}

# Adds a setting that isn't there. One that is there is left as it is.
add_setting() { # name, value
    [[ -z $(setting "$1") ]] || return 0
    [[ -z $(tail -c 1 "$SITE_ENV") ]] || echo >>"$SITE_ENV"
    printf '%s=%s\n' "$1" "$2" >>"$SITE_ENV"
}

write_settings() { # the site's address
    [[ -e $SITE_ENV ]] || install -m 644 /dev/null "$SITE_ENV"
    add_setting BUNNY_SITE_ADDRESS "$1"
    add_setting BUNNY_HOSTS "$1"
    add_setting BUNNY_DATA_DIR "$DATA"
    add_setting BUNNY_DATABASE_MUST_EXIST 1
}

# Prints NOTHING if the main database has no tables at all, and the other keeps no file.
NO_TABLES='
from pathlib import Path
from django.db import connections
from cipherdb.base import open_file

def found(alias, query, *values):
    opened = open_file(connections[alias].settings_dict["NAME"], "database")
    try:
        return opened.execute(query, values).fetchone()
    finally:
        opened.close()

if not found("default", "SELECT 1 FROM sqlite_master"):
    files = Path(connections["files"].settings_dict["NAME"])
    table = "SELECT 1 FROM sqlite_master WHERE name = ?"
    if not (files.exists() and files.stat().st_size
            and found("files", table, "files_storedfile")
            and found("files", "SELECT 1 FROM files_storedfile")):
        print("NOTHING")
'

# Whether the database is no more than an install cut off at its very start leaves: no tables
# at all, and nothing beside it to say that it ever had any. One that can't be read is not.
only_begun() { # the folder of the version
    local output
    ! compgen -G "$DATA/before-update/*.sqlite3" >/dev/null || return 1
    output=$(manage_in "$1" shell -v 0 --no-imports -c "$NO_TABLES" 2>/dev/null) || return 1
    [[ $output == NOTHING ]]
}

# The first install of a version. It is put in use only once the database suits it.
first_install() { # commit
    local release copy pins=$HERE/versions.env
    say "Fetching."
    fetch_repository
    commit_exists "$1" || die "There is no commit $1 in the repository."
    say "Installing Python, Caddy and restic."
    install_python "$pins"
    fetch_programs "$pins"
    say "Installing the site."
    prepare_release "$1" "$pins"
    release=$(release_dir "$1")
    cmd_keys "$release"
    if [[ -s $(database) ]] && ! only_begun "$release"; then
        # A database put here before the install, or left by one that was cut off.
        say "There is a database already. Copying it, and changing it to suit this version."
        refuse_unknown_changes "$release" "$1"
        as_bunny mkdir -p -m 700 "$DATA/before-update"
        copy=$DATA/before-update/$(date -u +%Y%m%dT%H%M%S.%NZ)-install.sqlite3
        manage_in "$release" copy_database "$copy"
        manage_in "$release" migrate --no-input
    else
        say "Making a new database."
        # Notes left of an old database's backups mustn't let this empty one be backed up over
        # them (operations/backup.py). Removed as bunny, and no link is followed.
        if [[ -L $DATA/backup ]]; then
            as_bunny rm -f -- "$DATA/backup"
        else
            as_bunny rm -f -- "$DATA/backup/backs-up-to" "$DATA/backup/last-good" \
                "$DATA/backup/last-good-to"
        fi
        # Only now may a database be made: everything else has BUNNY_DATABASE_MUST_EXIST.
        (
            exec 8>&- 9>&- # as in manage_in
            cd "$release" && as_bunny env -u BUNNY_DATABASE_MUST_EXIST \
                "$(release_python "$release")" manage.py migrate --no-input
        )
    fi
    link_current "$1"
}

need_server() {
    ((EUID == 0)) || die "Run it with sudo."
    [[ $(uname -m) == aarch64 ]] || die "This needs an ARM (aarch64) server."
}

install_main() { # commit, address
    local commit=${1:-} address=${2:-} installed named current caddy_before got=0
    [[ $commit =~ ^[0-9a-f]{40}$ && $address =~ ^[a-z0-9][a-z0-9.-]*$ ]] ||
        die "Use: sudo bash deploy/install.sh <full commit id, 40 letters and digits> <site address, such as larp.example.org>"
    need_server
    umask 022
    cd /

    recover_if_cut_off
    [[ -z $BUSY ]] || die "An update is running. Try again when it has finished."
    [[ ! -e $(restore_note) ]] || die "$RESTORE_UNFINISHED"
    # Everything that could be wrong is looked at before anything is changed.
    check_settings
    named=$(setting BUNNY_SITE_ADDRESS)
    [[ -z $named || $named == "$address" ]] ||
        die "$SITE_ENV has the address $named, not $address. Give that one, or change BUNNY_SITE_ADDRESS and BUNNY_HOSTS there first. Nothing was done."
    installed=
    # For what is found where no version is installed, so that there is no "bunny restore".
    local not_here="Tell whoever writes the program. To have the site back from a backup, build a new server: \"Build a new server\" in docs/running/restore.md."
    if [[ -L $OPT/current ]]; then
        installed=$(current_commit)
        [[ $installed == "$commit" ]] ||
            die "$installed is installed here. To change the version: sudo bunny update $commit. Nothing was changed."
        [[ -s $(database) ]] ||
            die "There is no database at $(database). A new, empty one was not made: restore it first. Nothing was done."
    elif [[ ! -s $(database) ]] && compgen -G "$DATA/before-update/*.sqlite3" >/dev/null; then
        die "There are copies of a database in $DATA/before-update, but no database. A new, empty one was not made, and nothing was done. $not_here"
    elif [[ ! -s $(database) && -s $(files_database) ]]; then
        # A new main database would name none of them, so the tidy would delete them.
        die "There is a database of uploaded files at $(files_database), but no main database. A new, empty one was not made, and nothing was done. $not_here"
    fi

    install_packages
    security_updates
    make_user bunny "$DATA"
    make_user caddy "$CADDY_HOME"
    take_update_lock || die "An update is running. Try again when it has finished."
    take_data_lock -x "$LOCK_SECONDS" ||
        die "A bunny command is running. Try again when it has finished."
    [[ ! -e $(marker) ]] || die "An update was just cut off. Run: sudo bunny recover"
    make_folders
    write_settings "$address"
    [[ $(setting BUNNY_DATA_DIR) == "$DATA" ]] ||
        die "BUNNY_DATA_DIR in $SITE_ENV must be $DATA. Nothing was installed."

    [[ -n $installed ]] || first_install "$commit"
    # What the version in use pins, which settle puts in place.
    current=$(current_commit)
    fetch_programs "$(release_dir "$current")/deploy/versions.env"
    caddy_before=$(readlink "$BIN/caddy" 2>/dev/null) || caddy_before=
    settle
    release_locks

    # shellcheck disable=SC2034 # read by wait_for_site
    HEALTH_SECONDS=90 # the first start of all is the slowest
    start_site || die "The site couldn't be started. See: sudo journalctl -u bunnyarchives"
    wait_for_site ||
        die "The site is installed but doesn't answer. See: sudo journalctl -u bunnyarchives"
    open_web_server "$caddy_before" || got=$?
    ((got != 2)) ||
        die "The site is installed and open, but with the Caddy from before: the new one didn't work. Tell whoever writes the program."
    ((got == 0)) ||
        die "The site is installed, but the web server isn't answering. Is something else using port 80 or 443? See: sudo journalctl -u caddy -n 30"
    say "$commit is installed, and the site is at https://$address/"
}

# Sourced, as by the tests, it only gives its functions.
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    install_main "$@"
fi
