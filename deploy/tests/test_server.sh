#!/usr/bin/env bash
# Tests deploy/install.sh and deploy/bunny by turning this machine into a server and then
# breaking things on it. ONLY for a machine that will be thrown away, such as GitHub's:
#
#     sudo env BUNNY_THROWAWAY=1 bash deploy/tests/test_server.sh
#     sudo env BUNNY_THROWAWAY=1 bash deploy/tests/test_server.sh upgrade
#
# The first installs this version and breaks things. The second installs the version on
# origin/main (or the commit BUNNY_BEFORE names) and updates it to this one, with the bunny it
# has: what a server already built goes through. Each needs a fresh machine.
#
# Everything here is made up. The commits it installs are HEAD of this checkout, plus changes of
# its own, in a repository of its own. Backups go to a folder (BUNNY_BACKUPS), and so does the
# removal list (BUNNY_REMOVALS): neither ever to AWS.
# Health figures are measured and not sent: site.env names no AWS region (BUNNY_REGION), and
# nothing here may write one there. The test's certificate is one this machine is made to trust,
# and its address leads to this machine, so that the figure for the certificate is a real one.
#
# What it expects of install.sh and bunny. The tests are about behaviour; these are the names.
#
#   bash deploy/install.sh <full commit id> <site address>        as root
#     Uses the versions.env beside it, which names PYTHON_, CADDY_ and RESTIC_VERSION and their
#     _SHA256s. A download with the wrong checksum stops it, and the output says "checksum".
#     Every line of site.env is NAME=value, unquoted, a # comment, or empty.
#     Keeps what /etc/bunnyarchives/site.env already says, and adds BUNNY_SITE_ADDRESS,
#     BUNNY_HOSTS (the address), BUNNY_DATA_DIR=/var/lib/bunnyarchives and
#     BUNNY_DATABASE_MUST_EXIST=1. It reads from there:
#       BUNNY_REPOSITORY      where to fetch from. Default: the public repository.
#       BUNNY_TEST_KEYS_FILE  only for this test: the key file that the keys service copies to
#                             /run/bunnyarchives-keys/keys.json, which is in memory.
#       BUNNY_CADDY_TLS       only for this test: the Caddyfile's certificate file.
#     Automatic updates of the machine never restart the site or Caddy (needrestart is told).
#     Run again with the same commit, it changes nothing and restarts nothing. With another, it
#     does nothing and names "bunny update". On a server whose database is missing, it fails,
#     and makes none.
#     Its apt settings must win over files in /etc/apt/apt.conf.d whose names start 21.
#
#   bunny update <full commit id> | manage <command> ... | status | recover
#   bunny backup [--confirm] | restore [--from NAME] [--replace] | open            as root
#     In PATH, and restic is too. "status" prints the commit that is running. A command that
#     fails exits with something other than 0.
#     update fetches, and takes only a commit on the repository's main: else it says "main".
#     Once the site has been stopped, a failure puts things back, waits until the old version
#     answers, and says "The old version is running again". That happens too when bunny gets
#     SIGHUP or SIGTERM, even with nobody left to read what it prints.
#     Before it stops the site it backs up, and says "Backed up".
#     A second update says "already" and does nothing. During an update "bunny manage" refuses,
#     saying "update", as what it wrote would be lost if the update went back. So does the
#     tidy service.
#     It refuses a version that doesn't know a database change already made, saying "database
#     change", and stops nothing.
#     An update that is cut off (killed, or a power cut) is undone before the site can start,
#     and by the next bunny command, which says "The old version is running again". It is noted
#     in /var/lib/bunnyarchives-update/update-in-progress. If it can't be undone, the site and
#     Caddy stay stopped, commands say "kept stopped", and putting it right and starting them,
#     or "bunny recover", finishes it.
#     status says to run recover when the site or Caddy is stopped, and, with no update to undo,
#     recover starts them. manage runs manage.py as the user bunny, with site.env's settings.
#     restore --from takes the backup from a copy of the backups, and only from a whole one
#     restore puts the newest backup back and repeats what was removed since it was made. It
#     replaces a database only with --replace, asks for the word "restore" first and then, if
#     anything is to be removed, lists it and asks for "remove" and how many. What it listed is
#     also added to /var/lib/bunnyarchives-update/to-be-removed.txt, for root. It starts the site
#     closed: every page but signing in refuses, and nothing is backed up until "bunny open".
#     What it removed again is kept in /var/lib/bunnyarchives-update/removed-again.txt, for
#     root. "open" says nothing is open while the site doesn't answer.
#     While /var/lib/bunnyarchives/restore-unfinished is there, as when a restore was cut off,
#     the site and Caddy stay stopped, commands say "sudo bunny restore", which finishes it, and
#     the backup, removals and mail units do nothing without failing.
#     A server that holds no record of having made or restored from what is stored, as one built
#     again, writes nothing there and says "nothing was written", as "status" then does, until a
#     restore, or "backup --confirm" with "back up here" typed. One that was backing up already
#     carries on.
#
#   /opt/bunnyarchives/releases/<commit>/ is the repository at that commit, with its packages,
#     and /opt/bunnyarchives/current links to the one in use. The site's process works in it.
#   /var/lib/bunnyarchives/before-update/*.sqlite3 are the copies from before the last three
#     updates that worked. Of the versions, the one in use and the one before it are kept.
#     An update that works installs that version's units, bunny, Caddy and restic. If only
#     that last part fails, the new version stays in use, and it says how to finish.
#   Units: bunnyarchives.service, bunnyarchives-keys.service, bunnyarchives-recover.service,
#     caddy.service, bunnyarchives-keys-retry.service and .timer, bunnyarchives-tidy.service and
#     .timer, bunnyarchives-backup.service and .timer, bunnyarchives-health.service and .timer,
#     bunnyarchives-removals.service and .timer, bunnyarchives-mail.service and .timer.
#     The site and Caddy are restarted if they stop. The health timer runs every 5 minutes, and a
#     minute after it is started. Its unit never starts the keys' unit, and each run prints its
#     figures as "Name: number", with one decimal. The backup timer runs hourly, and a minute
#     after it is started, and status says when the last good backup was. Until the site is set
#     up nothing is backed up, and a run says "isn't set up yet" without failing. The backup unit
#     never starts the keys' unit. The removals timer runs every minute; "bunny send-removals"
#     does nothing, without failing or waiting, while an update has the data, and its unit never
#     starts the keys' unit. The mail timer and "bunny send-mail" do likewise, and while sending
#     email isn't set up they leave what is queued, and say nothing.
#     The site must stop quickly even while a new version hangs as it starts, or the old one
#     can't be back within a minute. The tidy service asks
#     "timedatectl show --property=NTPSynchronized --value", and tidies only on "yes".
set -Eeuo pipefail
# So that a failure inside $(...) is one too. An old Mac's bash, which only ever sources this,
# has no such option.
shopt -s inherit_errexit 2>/dev/null || true

ADDRESS=bunny.example.test # .test is reserved: it is never anybody's
REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK=/srv/bunny-test
SRC=$WORK/source     # where the commits are made
SERVED=$WORK/repo    # the repository the server fetches from
SITE_ENV=/etc/bunnyarchives/site.env
DATA=/var/lib/bunnyarchives
DB=$DATA/bunnyarchives.sqlite3
FILES_DB=$DATA/bunnyarchives-files.sqlite3
OPT=/opt/bunnyarchives
KEYS=/run/bunnyarchives-keys/keys.json
NOTE=/var/lib/bunnyarchives-update/update-in-progress
# In place of the storage in AWS. Not under /srv, where bunny may write nothing.
BACKUPS=/var/bunnyarchives-test-backups
REMOVALS=/var/bunnyarchives-test-removals
UPDATE_SECONDS=900 # far longer than an update takes, so that a stuck one ends the test
UPDATER=           # an update running in the background
WATCHER=
FAILURE= # why the test failed, said again at the very end
APT_TIMERS=(apt-daily.timer apt-daily-upgrade.timer)
APT_SERVICES=(apt-daily.service apt-daily-upgrade.service)
UPGRADES_BEFORE= # how often apt had upgraded by itself before the test began

# ---------------------------------------------------------------- the machinery

guard() {
    if [[ ${BUNNY_THROWAWAY:-} != 1 ]]; then
        echo "This turns the machine into a server and breaks things on it on purpose. It is" \
            "only for a machine that will be thrown away: set BUNNY_THROWAWAY=1." >&2
        exit 2
    fi
    if ((EUID != 0)); then
        echo "Run it as root: sudo env BUNNY_THROWAWAY=1 bash $0" >&2
        exit 2
    fi
    # Whatever BUNNY_THROWAWAY says, a machine that is a server already is left alone.
    local there
    for there in /etc/bunnyarchives "$DATA" "$OPT" "$WORK" "$BACKUPS" "$REMOVALS"; do
        if [[ -e $there ]]; then
            echo "$there is already here, so this is not a fresh machine. Nothing was done." >&2
            exit 2
        fi
    done
}

step() { printf '\n== %s\n' "$*"; }
pass() { echo "ok: $*"; }
# Shown on the run's page on GitHub, without failing the test.
warn() { printf '::warning::%s\n' "$*"; }
fail() {
    FAILURE=$*
    printf '\nFAIL: %s\n' "$*" >&2
    exit 1
}

at_exit() {
    local status=$?
    set +e
    [[ -n $WATCHER ]] && kill "$WATCHER" 2>/dev/null
    mountpoint -q /usr/bin/timedatectl && umount /usr/bin/timedatectl
    if ((status)) && [[ -e $OPT ]]; then
        echo "---------- state of the machine after the failure"
        ls -l "$OPT" "$OPT/releases" "$DATA" "$DATA/before-update"
        systemctl --no-pager status bunnyarchives bunnyarchives-keys bunnyarchives-recover caddy
        ss --listening --tcp --numeric --processes
        journalctl --no-pager -n 150 -u bunnyarchives -u bunnyarchives-keys -u bunnyarchives-recover -u caddy \
            -u bunnyarchives-tidy -u bunnyarchives-keys-retry -u bunnyarchives-backup \
            -u bunnyarchives-health -u bunnyarchives-removals -u bunnyarchives-mail
    fi
    if ((status)) && [[ -n $FAILURE ]]; then printf '\nFAIL: %s\n' "$FAILURE" >&2; fi
}

# Waits until "$@" succeeds.
wait_for() {
    local seconds=$1 what=$2
    shift 2
    local end=$((SECONDS + seconds))
    until "$@"; do
        ((SECONDS < end)) || fail "waited $seconds seconds for $what"
        sleep 1
    done
}

# The status Caddy answers /up/ with, or 000 for none.
health() {
    curl --silent --output /dev/null --write-out '%{http_code}' --max-time 5 \
        --resolve "$ADDRESS:443:127.0.0.1" --cacert "$WORK/cert.pem" "https://$ADDRESS/up/" || true
}
answers() { [[ $(health) == 200 ]]; }

# Notes every half second whether the site answers, to measure how long it didn't.
watch_site() {
    : >"$WORK/polls"
    while true; do
        echo "$(date +%s) $(health)" >>"$WORK/polls"
        sleep 0.5
    done &
    WATCHER=$!
}
stop_watching() {
    sleep 1
    kill "$WATCHER"
    wait "$WATCHER" 2>/dev/null || true
    WATCHER=
    (($(wc -l <"$WORK/polls") > 1)) || fail "the site was not being watched"
}
# The longest time, in seconds, from the site's not answering until it did again.
longest_outage() {
    awk '$2 != 200 { if (!down) down = $1; if ($1 - down > worst) worst = $1 - down; next }
         down { if ($1 - down > worst) worst = $1 - down; down = 0 }
         END { print worst + 0 }' "$WORK/polls"
}
polls_unanswered() { awk '$2 != 200' "$WORK/polls" | wc -l; }

# Runs Python on the server, as bunny runs it: the installed version, its settings and user.
on_site() { bunny manage shell --verbosity 0 --no-imports --command "$1"; }

# What the code prints after "ANSWER ".
ask() {
    local out
    out=$(on_site "$1") || fail "bunny manage failed, running: $1"
    sed -n 's/^ANSWER //p' <<<"$out"
}

expect_answer() {
    local expected=$1 got
    got=$(ask "$2")
    [[ $got == "$expected" ]] || fail "expected '$expected', got '$got', from: $2"
}

add_person() {
    # The password comes from the file, so that no command line or log ever has it.
    on_site "
from django.contrib.auth.hashers import make_password
from core.save import SYSTEM, Create, save
from deploy.tests.browser import RIGHT
from people.models import Person
save(Create(Person(email='$1', password=make_password(RIGHT))), by=SYSTEM)
" || fail "couldn't add $1"
}

# Every account, the test's own tables and every database change made.
data_now() {
    ask "
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from people.models import Person
print('ANSWER',
      sorted(Person.all_objects.values_list('email', flat=True)),
      sorted(t for t in connection.introspection.table_names() if t.startswith('servertest')),
      sorted(f'{m.app}.{m.name}' for m in MigrationRecorder.Migration.objects.all()))
"
}

expect_same_data() {
    local now
    now=$(data_now)
    [[ $now == "$1" ]] || fail "the data changed.
before: $1
now:    $now"
}

# For after the update from the version before, which may bring database changes of its own:
# the same accounts and test tables, and every change there was still there.
expect_data_kept() { # what data_now said before
    local now
    now=$(data_now)
    python3 -I -c 'import ast, sys
before, now = (ast.literal_eval("(" + said.replace("] [", "], [") + ")") for said in sys.argv[1:])
sys.exit(not (now[:2] == before[:2] and set(before[2]) <= set(now[2])))' "$1" "$now" ||
        fail "the data changed.
before: $1
now:    $now"
}

sound() {
    expect_answer "[('ok',)] []" "
from django.db import connection
cursor = connection.cursor()
cursor.execute('PRAGMA integrity_check')
whole = cursor.fetchall()
cursor.execute('PRAGMA cipher_integrity_check')
print('ANSWER', whole, cursor.fetchall())
"
    # And the file, with its -wal, as a copy of it comes out.
    bunny manage copy_database "$DATA/servertest-check.sqlite3" >/dev/null ||
        fail "the database can't be copied"
    rm -- "$DATA/servertest-check.sqlite3"
    # The database of uploaded files likewise, with every file as it was kept.
    on_site "
from pathlib import Path
from django.db import connections
from operations.copy import check_live, copy_database
copy = Path('$DATA/servertest-check.sqlite3')
copy_database(copy, 'files')
copy.unlink()
check_live(connections['files'].settings_dict['NAME'], 'files')
" || fail "the database of uploaded files isn't sound"
}

keep_a_file() { # what is in it
    on_site "from files import store; store.keep(b'$1')" || fail "couldn't keep a file"
}

# The files kept on the server, in the order of what is in them.
expect_files() { # as Python prints the list
    expect_answer "$1" "
from files.models import FileBytes
print('ANSWER', sorted(bytes(data) for data in FileBytes.objects.values_list('data', flat=True)))
"
}

site_pid() { systemctl show bunnyarchives --property=MainPID --value; }

expect_running() {
    local release=$OPT/releases/$1 current pid works_in
    current=$(readlink -f "$OPT/current")
    [[ $current == "$release" ]] || fail "current is $current, not $release"
    systemctl is-active --quiet bunnyarchives || fail "the site's service isn't running"
    wait_for 30 "the site to answer" answers
    pid=$(site_pid)
    works_in=$(readlink "/proc/$pid/cwd")
    [[ $works_in == "$release" || $works_in == "$release"/* ]] ||
        fail "the running program is in $works_in, not $release"
    [[ $(pgrep -c -u bunny -f uvicorn) == 1 ]] || fail "there isn't exactly one uvicorn"
}

running_commit() { basename "$(readlink -f "$OPT/current")"; }

# What systemd reads for the site, when it was last written, and what apt has done lately: for
# finding out who changed something.
show_who_changed_the_units() {
    local path
    systemctl show bunnyarchives --property=FragmentPath --property=DropInPaths
    # shellcheck disable=SC2046 # none of these paths has a space
    for path in $(systemctl show bunnyarchives --property=FragmentPath,DropInPaths --value); do
        stat -c '%y %n' "$path" || true
    done
    what_apt_has_done
}
what_apt_has_done() {
    grep -hE '^(Start-Date|Commandline|Upgrade|Install|End-Date)' /var/log/apt/history.log |
        cut -c1-200 | tail -n 16 || true
}

# The units in place are those of version $1, systemd has loaded them, and the running site
# was started with what they say: BUNNY_SERVERTEST=$2, or nothing.
expect_units() {
    local unit pid said=
    for unit in "$OPT/releases/$1"/deploy/systemd/*; do
        cmp -s "$unit" "/etc/systemd/system/$(basename "$unit")" ||
            fail "$(basename "$unit") isn't that version's"
    done
    if [[ $(systemctl show bunnyarchives --property=NeedDaemonReload --value) != no ]]; then
        show_who_changed_the_units
        fail "systemd hasn't loaded the units as they are"
    fi
    pid=$(site_pid)
    # Only this one variable is read, so that nothing else of the process is printed.
    said=$(tr '\0' '\n' <"/proc/$pid/environ" | sed -n 's/^BUNNY_SERVERTEST=//p')
    [[ $said == "$2" ]] || fail "the site was started by another version's unit: '$said', not '$2'"
}

expect_private_data() {
    local found file
    [[ $(stat -c '%U %a' "$DATA") == "bunny 700" ]] || fail "$DATA isn't bunny's alone"
    found=$(find "$DATA" \( ! -user bunny -o -perm /077 \) -print)
    [[ -z $found ]] || fail "not bunny's alone: $found"
    for file in "$DB" "$FILES_DB" "$DATA"/before-update/*.sqlite3; do
        [[ -e $file ]] || continue
        if cmp --silent --bytes=15 "$file" <(printf 'SQLite format 3'); then
            fail "$file is not encrypted"
        fi
    done
}

# No key is anywhere on the disk but in the test's own file, and nothing secret is in the logs.
expect_no_secrets() {
    local found
    found=$(grep -rlF --devices=skip --no-messages -f "$WORK/key-patterns" /etc "$OPT" "$DATA" \
        "$BACKUPS" "$REMOVALS" /usr/local/etc /usr/local/bin /usr/local/sbin /var/log /var/tmp /tmp /root || true)
    [[ -z $found ]] || fail "a key is in: $found"
    journalctl --sync
    journalctl --no-pager -o cat >"$WORK/journal"
    [[ -s $WORK/journal ]] || fail "the journal couldn't be read"
    if grep -qF -f "$WORK/secret-patterns" "$WORK/journal"; then
        fail "a key or a password is in the journal"
    fi
}

# ---------------------------------------------------------------- the made-up things

git_() {
    git -C "$SRC" -c user.name='Server test' -c user.email=server-test@example.org \
        -c commit.gpgsign=false -c core.hooksPath=/dev/null "$@"
}

commit() {
    git_ add --all
    git_ commit --quiet --message "$1"
    git_ rev-parse HEAD
}

# A commit on main with something wrong in it, and then one that takes it out again, so that
# each is on main and none is left in the next.
broken() {
    local name=$1 sha change
    shift
    for change in "$@"; do "$change"; done
    sha=$(commit "broken: $name")
    git_ revert --no-edit HEAD >/dev/null
    echo "$sha"
}

# An app of the test's own, so that its database changes never clash with the program's.
add_database_change() {
    mkdir -p "$SRC/servertest/migrations"
    : >"$SRC/servertest/__init__.py"
    : >"$SRC/servertest/migrations/__init__.py"
    cat >"$SRC/servertest/migrations/0001_initial.py" <<'EOF'
from django.db import migrations


class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [migrations.RunSQL("CREATE TABLE servertest_added (id integer PRIMARY KEY)")]
EOF
    printf '\nINSTALLED_APPS.append("servertest")\n' >>"$SRC/bunnyarchives/settings.py"
}

# A change that goes through, and that only putting the copy back can undo.
change_the_data() {
    cat >"$SRC/servertest/migrations/0002_newer.py" <<'EOF'
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("servertest", "0001_initial"), ("people", "__first__")]
    operations = [
        migrations.RunSQL(
            [
                "CREATE TABLE servertest_newer (id integer PRIMARY KEY)",
                "UPDATE people_person SET email = 'newer-' || email",
            ]
        )
    ]
EOF
}

# The next database change ends the process where it stands, as a power cut would, leaving the
# change before it in the -wal file.
die_while_migrating() {
    cat >"$SRC/servertest/migrations/0003_dies.py" <<'EOF'
import os

from django.db import migrations


def die(apps, schema_editor):
    os._exit(3)


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("servertest", "0002_newer")]
    operations = [migrations.RunPython(die)]
EOF
}

# The next database change says it has been reached, and then takes for ever.
pause_while_migrating() {
    cat >"$SRC/servertest/migrations/0003_pauses.py" <<'EOF'
import time
from pathlib import Path

from django.conf import settings
from django.db import migrations


def pause(apps, schema_editor):
    Path(settings.DATA_DIR, "servertest-paused").touch()
    time.sleep(1800)


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("servertest", "0002_newer")]
    operations = [migrations.RunPython(pause)]
EOF
}

fail_the_check() {
    cat >>"$SRC/operations/apps.py" <<'EOF'


from django.core import checks


@checks.register()
def servertest_check(app_configs, **kwargs):
    return [checks.Error("The server test's check, which fails.", id="servertest.E001")]
EOF
}

stop_at_start() {
    printf '\nraise RuntimeError("The server test: this version does not start.")\n' \
        >>"$SRC/bunnyarchives/asgi.py"
}

hang_at_start() {
    cat >>"$SRC/bunnyarchives/asgi.py" <<'EOF'

import time
from pathlib import Path

from django.conf import settings

Path(settings.DATA_DIR, "servertest-paused").touch()
time.sleep(1800)
EOF
}

# What a version brings besides the program: a unit and a bunny of its own.
change_a_unit() {
    sed -i "/^\[Service\]$/a Environment=BUNNY_SERVERTEST=$1" \
        "$SRC/deploy/systemd/bunnyarchives.service"
    grep -qxF "Environment=BUNNY_SERVERTEST=$1" "$SRC/deploy/systemd/bunnyarchives.service" ||
        fail "the fixture changed nothing"
}
change_the_unit_again() {
    sed -i '/^Environment=BUNNY_SERVERTEST=newer$/a Environment=BUNNY_SERVERTEST=broken' \
        "$SRC/deploy/systemd/bunnyarchives.service"
    grep -qxF 'Environment=BUNNY_SERVERTEST=broken' "$SRC/deploy/systemd/bunnyarchives.service" ||
        fail "the fixture changed nothing"
}
change_bunny() { echo '# servertest: a newer bunny' >>"$SRC/deploy/bunny"; }

# Its bunny can't install what comes after the version itself.
settle_that_fails() {
    sed -i '/^# Sourced, it only gives its functions.$/i settle() { die "server test: settle fails"; }' \
        "$SRC/deploy/bunny"
    grep -q 'settle fails' "$SRC/deploy/bunny" || fail "the fixture changed nothing"
}

# It starts, but /up/ fails.
break_the_health_page() {
    cat >>"$SRC/operations/views.py" <<'EOF'


@public_page("it only says whether the site is running", during_setup=True)
def up(request):
    raise RuntimeError("The server test: this version cannot say that it is up.")
EOF
}

make_commits() {
    mkdir -p "$SRC"
    git -c safe.directory="$REPO_ROOT" -C "$REPO_ROOT" archive HEAD | tar -x -C "$SRC"
    git -c init.defaultBranch=main init --quiet "$SRC"
    BASE=$(commit base)

    git_ checkout --quiet -b first # the first install may be of a commit not on main
    echo first >"$SRC/servertest-first.txt"
    FIRST=$(commit "first, not on main")
    git_ checkout --quiet main
    git_ checkout --quiet -b side
    echo side >"$SRC/servertest-side.txt"
    SIDE=$(commit "a branch that never reaches main")
    git_ checkout --quiet main

    echo second >"$SRC/servertest-second.txt"
    change_a_unit newer
    change_bunny
    SECOND=$(commit "an ordinary change, to a unit and bunny too")
    add_database_change
    CHANGE=$(commit "a database change")
    BAD_CHECK=$(broken "fails its check" fail_the_check)
    DIES=$(broken "dies while migrating" change_the_data die_while_migrating)
    CRASHES=$(broken "doesn't start" change_the_data stop_at_start)
    UNHEALTHY=$(broken "/up/ fails" change_the_data break_the_health_page change_the_unit_again)
    HANGS=$(broken "hangs as it starts" change_the_data hang_at_start)
    PAUSES=$(broken "takes for ever to migrate" change_the_data pause_while_migrating)
    SETTLE_FAILS=$(broken "its settle fails" settle_that_fails)
    echo last >"$SRC/servertest-last.txt"
    LAST=$(commit "the newest")

    git -c init.defaultBranch=main init --quiet --bare "$SERVED"
    git_ push --quiet "$SERVED" "$BASE:refs/heads/main" "$FIRST:refs/heads/first"
}

# For "upgrade": main holds the version before, then this one, then a try that fails and is taken
# out again, then one after it.
make_upgrade_commits() {
    local before=${BUNNY_BEFORE:-origin/main}
    mkdir -p "$SRC" "$WORK/before"
    git -c safe.directory="$REPO_ROOT" -C "$REPO_ROOT" archive "$before" | tar -x -C "$SRC"
    git -c init.defaultBranch=main init --quiet "$SRC"
    BASE=$(commit "what is on main")
    git_ archive HEAD | tar -x -C "$WORK/before" # its own install.sh installs it
    git_ rm -r --quiet .
    git -c safe.directory="$REPO_ROOT" -C "$REPO_ROOT" archive HEAD | tar -x -C "$SRC"
    echo this >"$SRC/servertest-this.txt"
    THIS=$(commit "this version")
    BROKEN=$(broken "/up/ fails" break_the_health_page)
    echo later >"$SRC/servertest-later.txt"
    LATER=$(commit "one after it")
    git -c init.defaultBranch=main init --quiet --bare "$SERVED"
    git_ push --quiet "$SERVED" "$BASE:refs/heads/main"
}

fixtures() { # what makes the commits
    step "Made-up keys, certificate and repository"
    mkdir -p "$WORK"
    chmod 755 "$WORK"
    (cd "$REPO_ROOT" && python3 -m bunnyarchives.keys make "$WORK/keys.json") >/dev/null
    python3 -c 'import json, sys; print("\n".join(json.load(open(sys.argv[1])).values()))' \
        "$WORK/keys.json" >"$WORK/key-patterns"
    (cd "$REPO_ROOT" && python3 -c 'from deploy.tests.browser import RIGHT; print(RIGHT)') |
        cat "$WORK/key-patterns" - >"$WORK/secret-patterns"
    chmod 600 "$WORK/key-patterns" "$WORK/secret-patterns"

    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 2 \
        -subj "/CN=$ADDRESS" -addext "subjectAltName=DNS:$ADDRESS" \
        -addext "keyUsage=critical,digitalSignature,keyCertSign" \
        -keyout "$WORK/key.pem" -out "$WORK/cert.pem" 2>/dev/null
    chmod 644 "$WORK/key.pem" "$WORK/cert.pem" # made for this test, and Caddy must read them
    printf 'tls %s %s\n' "$WORK/cert.pem" "$WORK/key.pem" >"$WORK/tls.conf"

    "$1"
    chmod -R go+rX "$SERVED"
    pass "made"
}

# ---------------------------------------------------------------- installing

# What listens for web visitors. A new server has nothing there.
web_listeners() {
    ss --no-header --listening --tcp --numeric --processes '( sport = :80 or sport = :443 )'
}

# Stops whatever has the web's ports, saying what it was. Never what runs this job.
free_the_web_ports() {
    local listening pid unit
    listening=$(web_listeners)
    [[ -n $listening ]] || return 0
    echo "Something is listening on the web's ports already:"
    echo "$listening"
    systemctl --no-pager list-sockets || true
    for pid in $({ grep -o 'pid=[0-9]*' <<<"$listening" || true; } | cut -d= -f2 | sort -u); do
        unit=$(ps -o unit= -p "$pid" | tr -d ' ')
        echo "Process $pid, of unit ${unit:-none}: $(ps -o args= -p "$pid")"
        [[ $unit == *.service && ! $unit =~ (runner|actions|hosted-compute|waagent|walinux|ssh) ]] ||
            fail "${unit:-a process of no unit} has a web port, and stopping it could end this job"
        echo "Stopping $unit."
        systemctl stop "$unit"
    done
    listening=$(web_listeners)
    [[ -z $listening ]] || fail "the web's ports are still taken: $listening"
}

prepare_machine() {
    free_the_web_ports
    # GitHub's machines let everyone write in /opt, /usr/local/bin and more, which no server
    # does, and which would let bunny replace what root runs.
    chmod o-w /usr /var /var/lib /srv /opt
    chmod -R o-w /etc /usr/local
    # They also have rights handed down, by access lists, to whatever is made in some folders.
    command -v setfacl >/dev/null || apt-get install -y acl
    getfacl --absolute-names /opt /usr/local
    setfacl --remove-all --remove-default /usr /usr/local /usr/local/bin /usr/local/sbin /etc \
        /etc/systemd/system /etc/apt/apt.conf.d /var /var/lib /srv /opt
    # Settings the install script has to override.
    cat >/etc/apt/apt.conf.d/21bunny-test <<'EOF'
APT::Periodic::Update-Package-Lists "0";
APT::Periodic::Unattended-Upgrade "0";
Unattended-Upgrade::Automatic-Reboot "true";
// So that apt's daily script says what it did not do: see expect_a_run_to_do_nothing.
APT::Periodic::Verbose "1";
EOF
    as_if_updated_today
    mkdir -p "$(dirname "$SITE_ENV")"
    cat >"$SITE_ENV" <<EOF
BUNNY_REPOSITORY=$SERVED
BUNNY_TEST_KEYS_FILE=$WORK/keys.json
BUNNY_CADDY_TLS=$WORK/tls.conf
BUNNY_BACKUPS=$BACKUPS
BUNNY_REMOVALS=folder:$REMOVALS
EOF
    # Before the install makes the user bunny, which both are written by.
    install -d -m 1777 "$BACKUPS" "$REMOVALS"
    # For the health report, which connects to the site's address and checks the certificate as
    # a browser would, with the machine's own list of whom to trust.
    echo "127.0.0.1 $ADDRESS" >>/etc/hosts
    install -m 644 "$WORK/cert.pem" /usr/local/share/ca-certificates/bunny-test.crt
    update-ca-certificates
}

# How often apt has upgraded by itself, by its history.
unattended_runs() {
    local count
    count=$(grep -c '^Commandline: /usr/bin/unattended-upgrade' /var/log/apt/history.log 2>/dev/null) ||
        true
    echo "${count:-0}"
}

# install.sh turns automatic updates on. A machine that has had them off may then catch up, in
# the middle of the test, on all it missed: the older its image, the more, and a slow mirror can
# take longer over it than the test will wait. So, before install.sh, the machine is made to look
# as if it has just done this itself: to systemd, as if both timers have just run; to apt's daily
# script, as if today's work is done, so that a run does nothing. The timers are left off, so that
# it is install.sh that turns them on. apt's stamps are dated tomorrow in case the test runs past
# midnight; the script throws away only one dated further ahead than that.
as_if_updated_today() {
    local timer stamp
    systemctl disable --quiet --now "${APT_TIMERS[@]}"
    mkdir -p /var/lib/systemd/timers /var/lib/apt/periodic
    for timer in "${APT_TIMERS[@]}"; do
        if systemctl is-enabled --quiet "$timer" || systemctl is-active --quiet "$timer"; then
            fail "$timer is on before install.sh, so this can't show that install.sh turns it on"
        fi
        touch "/var/lib/systemd/timers/stamp-$timer"
    done
    for stamp in update download-upgradeable upgrade; do
        touch --date=tomorrow "/var/lib/apt/periodic/$stamp-stamp"
    done
    UPGRADES_BEFORE=$(unattended_runs)
    ls -l --time-style=full-iso /var/lib/systemd/timers/stamp-apt-* /var/lib/apt/periodic/*-stamp
}

# A download that isn't the pinned file is refused, for each program that is downloaded.
wrong_checksums_are_refused() {
    local program bad status zeros
    zeros=$(printf '%064d' 0)
    for program in PYTHON CADDY RESTIC; do
        step "A wrong $program checksum stops the install"
        bad=$WORK/bad-$program
        mkdir -p "$bad"
        git_ archive HEAD | tar -x -C "$bad"
        grep -Eq "^${program}_[A-Z0-9_]*SHA256=[0-9a-f]{64}$" "$bad/deploy/versions.env" ||
            fail "deploy/versions.env has no checksum for $program"
        sed -i -E "s/^(${program}_[A-Z0-9_]*SHA256=).*/\1$zeros/" "$bad/deploy/versions.env"
        status=0
        timeout 900 bash "$bad/deploy/install.sh" "$FIRST" "$ADDRESS" >"$WORK/bad.log" 2>&1 ||
            status=$?
        cat "$WORK/bad.log"
        ((status != 0 && status != 124)) || fail "install.sh took a $program it hadn't pinned"
        grep -qi checksum "$WORK/bad.log" || fail "it didn't say the checksum was wrong"
        [[ ! -e $OPT/current ]] || fail "it installed a version all the same"
        if systemctl is-active --quiet bunnyarchives; then fail "it started the site"; fi
        pass "refused"
    done
}

install_it() {
    step "Install a commit that isn't on main, which only the first time may be"
    timeout 1800 bash "$REPO_ROOT/deploy/install.sh" "$FIRST" "$ADDRESS" ||
        fail "install.sh failed"
    local line
    for line in "BUNNY_REPOSITORY=$SERVED" "BUNNY_SITE_ADDRESS=$ADDRESS" "BUNNY_HOSTS=$ADDRESS" \
        "BUNNY_DATA_DIR=$DATA" "BUNNY_DATABASE_MUST_EXIST=1"; do
        grep -qxF "$line" "$SITE_ENV" || fail "$SITE_ENV lacks: $line"
    done
    expect_running "$FIRST"
    pass "installed"
}

# ---------------------------------------------------------------- what an installed server is

site_answers_through_caddy() {
    step "The site answers through Caddy, and signing in works"
    local body redirect
    body=$(curl --silent --fail --max-time 10 --resolve "$ADDRESS:443:127.0.0.1" \
        --cacert "$WORK/cert.pem" "https://$ADDRESS/up/")
    [[ $body == ok ]] || fail "/up/ said: $body"
    redirect=$(curl --silent --output /dev/null --write-out '%{http_code} %{redirect_url}' \
        --resolve "$ADDRESS:80:127.0.0.1" "http://$ADDRESS/up/")
    [[ $redirect == "308 https://$ADDRESS/up/" ]] || fail "plain http answered: $redirect"

    on_site "from first_run.testing import set_up_site; set_up_site()" || fail "no setup"
    add_person ada@example.org
    (cd "$REPO_ROOT" && python3 -m deploy.tests.browser "$ADDRESS" "$WORK/cert.pem" \
        ada@example.org) || fail "signing in failed"

    local listening
    listening=$(ss --no-header --listening --tcp --numeric 'sport = :8000' | awk '{ print $4 }')
    [[ $listening == 127.0.0.1:8000 ]] || fail "uvicorn listens on: $listening"
    listening=$(ss --no-header --listening --tcp --numeric 'sport = :2019')
    [[ -z $listening ]] || fail "Caddy's admin port is open"
    pass "answers"
}

bunny_commands() {
    step "bunny manage and bunny status"
    expect_answer "bunny True False" "
import os, pwd
from django.conf import settings
print('ANSWER', pwd.getpwuid(os.getuid()).pw_name,
      settings.DATABASES['default']['OPTIONS']['must_exist'], settings.DEBUG)
"
    # No history of what was typed can be written: see bunny.
    expect_answer "/nonexistent /dev/null" "
import os
print('ANSWER', os.environ['HOME'], os.environ['PYTHON_HISTORY'])
"
    local out
    out=$(bunny status) || fail "bunny status failed"
    grep -qF "$(running_commit)" <<<"$out" || fail "bunny status doesn't say what is running: $out"
    if bunny manage no_such_command >/dev/null 2>&1; then
        fail "a failing command exited with 0"
    fi
    pass "work"
}

the_program_is_shut_in() {
    step "The program can't write outside its data folder"
    local pid folder
    pid=$(site_pid)
    [[ $(awk '/^Uid:/ { print $2 }' "/proc/$pid/status") == $(id -u bunny) ]] ||
        fail "the site doesn't run as bunny"
    [[ $(awk '/^NoNewPrivs:/ { print $2 }' "/proc/$pid/status") == 1 ]] ||
        fail "it can gain privileges"
    [[ $(awk '/^Umask:/ { print $2 }' "/proc/$pid/status") == 0077 ]] ||
        fail "its files can be read by others"
    # In the site's own view of the files, where even root is held to what the unit allows.
    nsenter --target "$pid" --mount -- touch "$DATA/servertest-probe" ||
        fail "the site can't write in $DATA"
    rm -- "$DATA/servertest-probe"
    for folder in /etc /etc/bunnyarchives "$OPT" "$OPT/releases" /usr /usr/local /var/lib /home; do
        if nsenter --target "$pid" --mount -- touch "$folder/servertest-probe" 2>/dev/null; then
            fail "the site's service could write in $folder"
        fi
    done
    for folder in /tmp /var/tmp; do
        nsenter --target "$pid" --mount -- touch "$folder/servertest-private" || true
        [[ ! -e $folder/servertest-private ]] || fail "the site shares $folder with everyone"
    done

    local found
    found=$(runuser -u bunny -- find "$DATA" -maxdepth 0 -writable)
    [[ $found == "$DATA" ]] || fail "this check can't see what bunny may write"
    found=$(runuser -u bunny -- find "$OPT" /etc /usr/local /srv ! -type l -writable 2>/dev/null ||
        true)
    [[ -z $found ]] || fail "bunny may change: $found"
    local bunny_at
    bunny_at=$(readlink -f "$(command -v bunny)")
    [[ $(stat -c %U "$bunny_at") == root && -z $(find "$bunny_at" -perm /022) ]] ||
        fail "others than root may change $bunny_at, which root runs"
    pass "shut in"
}

nobody_else_reads_the_data_or_keys() {
    step "No other user can read the data or the keys, and the keys are only in memory"
    expect_private_data
    [[ $(findmnt --noheadings --output FSTYPE --target "$KEYS") == tmpfs ]] ||
        fail "$KEYS is on a disk"
    [[ $(stat -c '%U' "$KEYS") == bunny && -z $(find "$KEYS" -perm /077) ]] ||
        fail "$KEYS isn't bunny's alone"
    cmp --silent "$KEYS" "$WORK/keys.json" || fail "$KEYS isn't the key file it was given"
    [[ $(stat -c '%U:%G %a' "$(dirname "$KEYS")") == "root:bunny 750" ]] ||
        fail "the folder of $KEYS isn't root's, for bunny to read"
    cat "$KEYS" "$DB" "$FILES_DB" >/dev/null || fail "root can't read them, so this shows nothing"
    local other
    for other in "$KEYS" "$DB" "$FILES_DB"; do
        if runuser -u nobody -- head -c 1 "$other" >/dev/null 2>&1; then
            fail "nobody can read $other"
        fi
    done
    if runuser -u nobody -- ls "$DATA" >/dev/null 2>&1; then fail "nobody can look in $DATA"; fi
    expect_no_secrets
    pass "private"
}

the_pinned_programs() {
    step "The programs are the pinned versions"
    local PYTHON_VERSION CADDY_VERSION RESTIC_VERSION python caddy version
    # shellcheck source=/dev/null
    source "$REPO_ROOT/deploy/versions.env"
    python=$(readlink -f "/proc/$(site_pid)/exe")
    version=$("$python" --version)
    [[ $version == "Python $PYTHON_VERSION" ]] || fail "the site runs on $version"
    caddy=$(readlink -f "/proc/$(systemctl show caddy --property=MainPID --value)/exe")
    version=$("$caddy" version | awk '{ print $1 }')
    [[ $version == "v$CADDY_VERSION" ]] || fail "Caddy is $version"
    # bunny restarts Caddy when it runs from another file than the one in place, so it must
    # be able to tell.
    version=$(bash -c 'source /usr/local/sbin/bunny && running_caddy')
    [[ $version == "$(readlink -f /usr/local/bin/caddy)" ]] ||
        fail "bunny says Caddy runs from '$version'"
    version=$(restic version | awk '{ print $2 }')
    [[ $version == "$RESTIC_VERSION" ]] || fail "restic is $version"
    pass "pinned"
}

# ---------------------------------------------------------------- backups

stored_backups() { find "$BACKUPS" -path '*/snapshots/*' -type f | wc -l; }
backed_up_more_than() { (($(stored_backups) > $1)); }
no_backup_is_running() {
    [[ $(systemctl show bunnyarchives-backup.service --property=ActiveState --value) != activating ]]
}

# What the unit printed, and what systemd said of it.
backups_have_said() { # words, and a journal cursor they must come after, if that matters
    local said
    journalctl --sync
    said=$(journalctl --no-pager -o cat -u bunnyarchives-backup.service ${2:+"--after-cursor=$2"})
    grep -qF "$1" <<<"$said"
}

# A server built again starts like this, and an empty database must not become the newest backup.
nothing_is_backed_up_before_setup() {
    step "Nothing is backed up before the site is set up, and that is no failure"
    local out
    systemctl is-active --quiet bunnyarchives-backup.timer || fail "the timer isn't running"
    wait_for 240 "the timer's first run" backups_have_said "isn't set up yet"
    wait_for 60 "it to end" no_backup_is_running
    out=$(timeout 600 bunny backup 2>&1) || fail "bunny backup failed: $out"
    echo "$out"
    grep -qF "isn't set up yet" <<<"$out" || fail "it didn't say why not: $out"
    systemctl start bunnyarchives-backup.service || fail "the unit failed"
    [[ -z $(ls -A "$BACKUPS") ]] || fail "a site nobody has set up was backed up"
    pass "nothing stored"
}

backups_run_by_themselves() { # how many are stored already, if any
    step "A set-up server is backed up by itself, every hour, and soon after its timer starts"
    systemctl is-enabled --quiet bunnyarchives-backup.timer || fail "not started at boot"
    systemctl is-active --quiet bunnyarchives-backup.timer || fail "the timer isn't running"
    grep -qF 'OnCalendar=*-*-* *:00:00' \
        <<<"$(systemctl show bunnyarchives-backup.timer -p TimersCalendar)" || fail "not hourly"
    [[ $(systemctl show bunnyarchives-backup.timer --property=Persistent --value) == yes ]] ||
        fail "one missed while the server is off isn't made up"
    # A minute and systemd's slack, in theory; on GitHub it has taken three.
    wait_for 420 "a backup that the timer makes" backed_up_more_than "${1:-0}"
    wait_for 60 "it to end" no_backup_is_running
    pass "backed up"
}

# The newest backup can be had back, opens, and holds these four, the settings as they are.
newest_backup_is_good() {
    expect_answer "['Caddyfile', 'bunnyarchives-files.sqlite3', 'bunnyarchives.sqlite3', 'site.env'] True" "
import shutil, tempfile
from pathlib import Path
from operations.backup import fetch, newest_copies
from operations.copy import check_copy
folder = Path(tempfile.mkdtemp(prefix='servertest-', dir='$DATA'))
fetch(next(newest_copies()), folder)
check_copy(folder / 'bunnyarchives.sqlite3')
check_copy(folder / 'bunnyarchives-files.sqlite3', 'files')
print('ANSWER', sorted(path.name for path in folder.iterdir()),
      (folder / 'site.env').read_text() == Path('$SITE_ENV').read_text())
shutil.rmtree(folder)
"
}

status_says_when_the_last_backup_was() {
    local out
    out=$(bunny status) || fail "bunny status failed"
    grep -qE "Last good backup: [0-9]{4}-" <<<"$out" || fail "status doesn't say when: $out"
}

backups_by_hand() {
    step "bunny backup, the unit, and what a backup holds"
    local out before
    before=$(stored_backups)
    out=$(timeout 600 bunny backup 2>&1) || fail "bunny backup failed: $out"
    echo "$out"
    grep -qF "Backed up" <<<"$out" || fail "it didn't say it had"
    (($(stored_backups) > before)) || fail "there isn't one more backup"
    before=$(stored_backups)
    systemctl start bunnyarchives-backup.service || fail "the unit failed"
    (($(stored_backups) > before)) || fail "the unit made no backup"
    newest_backup_is_good
    status_says_when_the_last_backup_was
    expect_private_data
    pass "made and fetched"
}

# Held while the test makes backups itself, or cuts updates off, so that the hourly timer can't
# get in first: the test's own would be told one is "already running", and a cut-off update would
# be undone before the step about that. An update that works, and install.sh, start it again.
hold_the_backups() {
    systemctl stop bunnyarchives-backup.timer bunnyarchives-backup.service
}

# ---------------------------------------------------------------- the health figures

# How many times the unit has reported.
health_reports() {
    journalctl --sync
    journalctl --no-pager -o cat -u bunnyarchives-health.service | grep -c '^BackupAgeMinutes: ' ||
        true
}
health_reported_more_than() { (($(health_reports) > $1)); }

# Starts the unit, and puts what that run said in REPORTED. A run of the timer's own that is
# under way is joined rather than followed, so it may need asking a second time.
report_now() {
    local from
    for _ in 1 2; do
        from=$(journal_cursor)
        systemctl start bunnyarchives-health.service || fail "the health unit failed"
        journalctl --sync
        REPORTED=$(journalctl --no-pager -o cat -u bunnyarchives-health.service \
            --after-cursor="$from")
        [[ $REPORTED != *BackupAgeMinutes* ]] || break
    done
    echo "$REPORTED"
}

expect_figure() { # name, at least, at most
    local value
    value=$(sed -n "s/^$1: //p" <<<"$REPORTED" | tail -n 1) # the timer may have run too
    [[ $value =~ ^[0-9]+\.[0-9]$ ]] || fail "there is no figure for $1 in: $REPORTED"
    awk -v v="$value" -v low="$2" -v high="$3" 'BEGIN { exit !(v >= low && v <= high) }' ||
        fail "$1 is $value, not from $2 to $3"
}

# What the unit says of a server with a certificate made for 2 days, and nothing sent.
expect_good_report() { # the oldest the backup may be, and the youngest
    report_now
    expect_figure BackupAgeMinutes "$1" "$2"
    expect_figure CertificateDaysLeft 1 2 # read from Caddy
    expect_figure DiskFreePercent 1 99
    expect_figure RemovalsWaitingMinutes 0 0
    grep -qF "isn't a server in AWS" <<<"$REPORTED" || fail "it didn't say nothing was sent"
    if grep -qxF "Sent." <<<"$REPORTED"; then fail "it sent the figures from here"; fi
}

health_reports_by_itself() {
    systemctl is-enabled --quiet bunnyarchives-health.timer || fail "not started at boot"
    systemctl is-active --quiet bunnyarchives-health.timer || fail "the timer isn't running"
    wait_for 420 "a report that the timer starts" health_reported_more_than "$1"
}

health_before_setup() {
    step "The health figures are reported by themselves, and an unset-up site has a very old backup"
    health_reports_by_itself 0
    expect_good_report 525600 525600
    pass "reported"
}

health_after_backups() {
    step "After a backup, its age is what is reported"
    expect_good_report 0 30
    expect_private_data
    pass "reported"
}

no_report_is_running() {
    [[ $(systemctl show bunnyarchives-health.service --property=ActiveState --value) != activating ]]
}

# A timer that has just been started runs the unit a minute later whatever its schedule says, and
# so does one enabled again. Only the schedule makes a second run of it. Nothing but the timer may
# start the unit meanwhile, or have systemd read the units again.
health_repeats() {
    step "The timer goes on reporting, by its 5-minute schedule"
    local had
    systemctl is-enabled --quiet bunnyarchives-health.timer || fail "not started at boot"
    systemctl stop bunnyarchives-health.timer
    wait_for 60 "a report under way to end" no_report_is_running
    had=$(health_reports)
    systemctl start bunnyarchives-health.timer || fail "the timer didn't start"
    wait_for 480 "two reports from a timer just started, the second on its schedule" \
        health_reported_more_than $((had + 1))
    pass "again"
}

# ---------------------------------------------------------------- the removal list

removals_listed() { find "$REMOVALS" -name '*.json' -type f | wc -l; }
listed_more_than() { (($(removals_listed) > $1)); }
no_removals_run() {
    [[ $(systemctl show bunnyarchives-removals.service --property=ActiveState --value) != activating ]]
}

# Something for the list: a Role made and deleted.
remove_a_role() { # name
    on_site "
from core.models import Role
from core.save import SYSTEM, Create, Delete, save
role = Role(name='$1')
save(Create(role), by=SYSTEM)
save(Delete(role), by=SYSTEM)
" || fail "couldn't make and delete a role"
}

# One that can't be sent as it is made: the list's folder isn't there just then. The timer is
# stopped, so that what the test asks next is all that sends it.
remove_with_the_list_away() { # name
    systemctl stop bunnyarchives-removals.timer
    wait_for 60 "a run under way to end" no_removals_run
    mv -- "$REMOVALS" "$REMOVALS.away"
    remove_a_role "$1"
}
bring_back_the_list() { mv -- "$REMOVALS.away" "$REMOVALS"; }

removals_are_sent() {
    step "What is removed goes on the removal list, at once or by the timer"
    systemctl is-enabled --quiet bunnyarchives-removals.timer || fail "not started at boot"
    systemctl is-active --quiet bunnyarchives-removals.timer || fail "the timer isn't running"
    local had
    had=$(removals_listed)
    remove_a_role servertest-sent-at-once
    (($(removals_listed) == had + 1)) || fail "it wasn't sent as it was removed"

    remove_with_the_list_away servertest-waits
    report_now
    expect_figure RemovalsWaitingMinutes 1 30
    bring_back_the_list
    (($(removals_listed) == had + 1)) || fail "something sent it with the timer stopped"
    systemctl start bunnyarchives-removals.timer || fail "the timer didn't start"
    wait_for 240 "the timer to send it" listed_more_than $((had + 1))
    wait_for 60 "it to end" no_removals_run
    report_now
    expect_figure RemovalsWaitingMinutes 0 0

    step "While an update has the data, nothing is sent, and it isn't waited for"
    remove_with_the_list_away servertest-held
    bring_back_the_list
    flock --exclusive /run/bunnyarchives-update/data.lock timeout 60 bunny send-removals ||
        fail "with the data held, send-removals failed or waited"
    (($(removals_listed) == had + 2)) || fail "it sent while the data was held"
    timeout 600 bunny send-removals || fail "bunny send-removals failed"
    (($(removals_listed) == had + 3)) || fail "it wasn't sent"
    systemctl start bunnyarchives-removals.timer || fail "the timer didn't start"
    expect_private_data
    pass "listed"
}

# ---------------------------------------------------------------- email

no_mail_run() {
    [[ $(systemctl show bunnyarchives-mail.service --property=ActiveState --value) != activating ]]
}

# The server can't send yet, as BUNNY_MAIL is unset: nothing here may reach AWS.
email_waits_until_sending_is_set_up() {
    step "The email timer runs, and an email waits while sending isn't set up"
    systemctl is-enabled --quiet bunnyarchives-mail.timer || fail "not started at boot"
    systemctl is-active --quiet bunnyarchives-mail.timer || fail "the timer isn't running"
    on_site "
from mail import queue
queue.add_kind('server_test', 'A made-up email')
queue.put('server_test', 'cat@example.org', 'Hello', 'A made-up body.')
" || fail "couldn't queue an email"
    systemctl start bunnyarchives-mail.service || fail "the mail unit failed"
    local out
    out=$(timeout 600 bunny send-mail 2>&1) || fail "bunny send-mail failed: $out"
    [[ -z $out ]] || fail "it wasn't quiet: $out"
    flock --exclusive /run/bunnyarchives-update/data.lock timeout 60 bunny send-mail ||
        fail "with the data held, send-mail failed or waited"
    expect_answer 1 "
from mail import queue
print('ANSWER', queue.waiting().filter(to='cat@example.org').count())
"
    expect_private_data
    pass "waiting"
}

# ---------------------------------------------------------------- restoring

# The HTTP status of a page, which is left in $WORK/page.
page_status() { # path
    curl --silent --output "$WORK/page" --write-out '%{http_code}' --max-time 10 \
        --resolve "$ADDRESS:443:127.0.0.1" --cacert "$WORK/cert.pem" "https://$ADDRESS$1" || true
}

expect_closed() {
    [[ $(page_status /) == 403 ]] || fail "the home page isn't refused while the site is closed"
    grep -qF "Closed while it is restored" "$WORK/page" || fail "it isn't the closed page"
    [[ $(page_status /sign-in/) == 200 ]] || fail "nobody can sign in while it is closed"
    answers || fail "/up/ doesn't answer while the site is closed"
}

# Every file in storage, and what is in it: for seeing that nothing at all was written.
storage_now() { find "$BACKUPS" -type f -exec sha256sum {} + | sort; }

# As a server built again: it has no record that what is stored is its own.
forget_that_the_backups_are_ours() { rm -rf -- "$DATA/backup"; }

# A backup that is refused, as the server is built again, and writes nothing.
expect_a_backup_to_be_refused() { # what is typed, and what bunny is given besides "backup"
    local typed=$1 out status=0 before
    shift
    before=$(storage_now)
    out=$(timeout 600 bunny backup "$@" <<<"$typed" 2>&1) || status=$?
    echo "$out"
    ((status != 0 && status != 124)) || fail "it backed up over another server's backups"
    grep -qF "nothing was written" <<<"$out" || fail "it didn't say nothing was written: $out"
    [[ $(storage_now) == "$before" ]] || fail "something was written to storage"
}

# "bunny restore $@", answering what it asks: the word, and, as there is one removal to carry
# out again, "remove" with that number.
restore_works() {
    local status=0
    timeout 900 bunny restore "$@" <<<$'restore\nremove 1' >"$WORK/restore.log" 2>&1 || status=$?
    cat "$WORK/restore.log"
    ((status == 0)) || fail "bunny restore failed with $status"
}

restore_and_open() {
    step "bunny restore puts a backup back, removes again what was removed, and starts closed"
    local out status had command unit
    on_site "
from core.models import Role
from core.save import SYSTEM, Create, save
save(Create(Role(name='servertest-restore', tags=['Committer', 'LetterReader'])), by=SYSTEM)
" || fail "couldn't make a role"
    keep_a_file servertest-before-the-backup
    hold_the_backups
    out=$(timeout 600 bunny backup 2>&1) || fail "bunny backup failed: $out"
    grep -qF "Backed up" <<<"$out" || fail "it made no backup: $out"
    keep_a_file servertest-after-the-backup
    # Since the backup: an account, which restoring loses, and a tag taken away, which it mustn't.
    add_person after-the-backup@example.org
    on_site "
from core.models import Role
from core.save import SYSTEM, Update, save, versions
role = Role.objects.get(name='servertest-restore')
save(Update(role, {'tags': ['LetterReader']}, versions(role)), by=SYSTEM)
" || fail "couldn't take the tag away"

    # The restore is done as on a server built again, which may not back up until it has.
    forget_that_the_backups_are_ours
    expect_a_backup_to_be_refused ""
    out=$(bunny status) || fail "bunny status failed: $out"
    grep -qF "nothing was written" <<<"$out" || fail "status doesn't say why none is made: $out"
    systemctl start bunnyarchives-backup.service && fail "the unit didn't fail"
    systemctl reset-failed bunnyarchives-backup.service

    status=0
    timeout 600 bunny restore >"$WORK/restore.log" 2>&1 || status=$?
    cat "$WORK/restore.log"
    ((status != 0 && status != 124)) || fail "it replaced a database without --replace"
    grep -qF -- --replace "$WORK/restore.log" || fail "it didn't say how to replace it"
    answers || fail "the site was stopped"

    # Answering only the first question: what it would remove is said, and nothing changes.
    status=0
    timeout 900 bunny restore --replace <<<restore >"$WORK/restore.log" 2>&1 || status=$?
    cat "$WORK/restore.log"
    ((status != 0 && status != 124)) || fail "it restored without being told to remove"
    grep -qF "Roles with tags taken out: 1" "$WORK/restore.log" || fail "it didn't say what it would remove"
    grep -qF "Nothing was replaced" "$WORK/restore.log" || fail "it didn't say nothing was replaced"
    # The program, which isn't root, is handed this file open.
    local listed=/var/lib/bunnyarchives-update/to-be-removed.txt
    [[ $(stat -c '%U %a' "$listed") == "root 600" ]] || fail "$listed isn't root's alone"
    grep -qF "tags-dropped (role " "$listed" || fail "what it would remove isn't listed in $listed"
    wait_for 60 "the site to answer" answers

    restore_works --replace
    grep -qF "Repeated 1 removal" "$WORK/restore.log" || fail "it didn't say what it repeated"
    local kept=/var/lib/bunnyarchives-update/removed-again.txt
    [[ $(stat -c '%U %a' "$kept") == "root 600" ]] || fail "$kept isn't root's alone"
    grep -qF "Repeated 1 removal" "$kept" || fail "what was removed again isn't kept in $kept"
    expect_answer "['LetterReader'] 0" "
from core.models import Role
from people.models import Person
print('ANSWER', Role.objects.get(name='servertest-restore').tags,
      Person.all_objects.filter(email='after-the-backup@example.org').count())
"
    # The uploaded files are the backup's too.
    expect_files "[b'servertest-before-the-backup']"
    sound
    expect_private_data
    expect_closed
    out=$(bunny status) || fail "bunny status failed: $out"
    grep -qF "sudo bunny open" <<<"$out" || fail "status doesn't say the site is closed: $out"
    had=$(stored_backups)
    timeout 600 bunny backup || fail "bunny backup failed on a closed site"
    (($(stored_backups) == had)) || fail "a backup was made while the site was closed"
    pass "restored, and closed"

    step "A restart leaves it closed, and a restore that isn't finished keeps it stopped"
    restart_the_machine || fail "the units don't start on a closed site"
    wait_for 60 "the site to answer" answers
    expect_closed
    # As a restore that was cut off after it replaced the database leaves it, with a note
    # that says nothing sensible: that it is there is what counts.
    runuser -u bunny -- sh -c "echo garbage >$DATA/restore-unfinished"
    if restart_the_machine; then fail "the units started on a half restored database"; fi
    if systemctl is-active --quiet bunnyarchives; then fail "the site was started"; fi
    if systemctl is-active --quiet caddy; then fail "the web server was started"; fi
    for command in status "manage check" recover open; do
        status=0
        # shellcheck disable=SC2086 # the words of the command
        out=$(timeout 600 bunny $command 2>&1) || status=$?
        echo "$out"
        ((status != 0 && status != 124)) || fail "bunny $command went on"
        grep -qF "sudo bunny restore" <<<"$out" || fail "bunny $command didn't say to restore"
    done
    for unit in backup removals mail; do
        systemctl start "bunnyarchives-$unit.service" || fail "the $unit unit failed"
    done
    (($(stored_backups) == had)) || fail "a backup was made of an unfinished restore"
    restore_works
    wait_for 60 "the site to answer" answers
    systemctl is-active --quiet caddy || fail "the web server isn't running"
    expect_closed
    pass "finished"

    step "bunny open lets everyone back in"
    timeout 600 bunny open || fail "bunny open failed"
    [[ $(page_status /) == 200 ]] || fail "the site isn't open"
    out=$(timeout 600 bunny backup 2>&1) || fail "bunny backup failed: $out"
    grep -qF "Backed up" <<<"$out" || fail "backups didn't begin again: $out"
    expect_no_secrets
    pass "open"

    step "Other than by a restore, only typed words let it back up over another's backups"
    forget_that_the_backups_are_ours
    expect_a_backup_to_be_refused "yes" --confirm
    out=$(timeout 600 bunny backup --confirm <<<"back up here" 2>&1) || fail "confirming failed: $out"
    echo "$out"
    grep -qF "Backed up" <<<"$out" || fail "confirmed, it made no backup: $out"
    out=$(timeout 600 bunny backup 2>&1) || fail "bunny backup failed after confirming: $out"
    grep -qF "Backed up" <<<"$out" || fail "it asked again: $out"
    pass "confirmed"
}

# The copy is made here as deploy/backups_as_of.py makes one in the bucket: beside the folder
# that is written to, with the file that says it is whole.
restore_from_a_copy() {
    step "bunny restore --from takes the backup from a copy, and backups go on to the usual place"
    local name now copy out status=0 had copied
    hold_the_backups
    out=$(timeout 600 bunny backup 2>&1) || fail "bunny backup failed: $out"
    grep -qF "Backed up" <<<"$out" || fail "it made no backup: $out"
    # A copy of now, as a restore looks through a copy from the time in its name.
    now=$(date -u +%Y%m%d-%H%M)
    name=as-of-$now-made-$now
    copy=$(dirname "$BACKUPS")/$name
    rm -rf -- "$copy"
    cp -a -- "$BACKUPS" "$copy"
    # What the copy is there to get round: a newer backup of something that is not wanted.
    add_person the-damage@example.org
    out=$(timeout 600 bunny backup 2>&1) || fail "bunny backup failed: $out"

    # Not yet marked as whole, as a copy that stopped part way.
    timeout 900 bunny restore --from "$name" --replace <<<restore >"$WORK/restore.log" 2>&1 ||
        status=$?
    cat "$WORK/restore.log"
    ((status != 0 && status != 124)) || fail "it restored from a copy that isn't whole"
    grep -qF "no whole copy" "$WORK/restore.log" || fail "it didn't say the copy isn't whole"
    grep -qF "Nothing was replaced" "$WORK/restore.log" || fail "it didn't say nothing was replaced"
    wait_for 60 "the site to answer" answers

    printf '{"as_of": "2026-01-01T12:00:00+00:00"}' >"$copy/copy-is-whole"
    chmod 644 "$copy/copy-is-whole"
    copied=$(find "$copy" -type f -exec sha256sum {} + | sort)
    timeout 900 bunny restore --from "$name" --replace <<<restore >"$WORK/restore.log" 2>&1 ||
        status=failed
    cat "$WORK/restore.log"
    [[ $status != failed ]] || fail "bunny restore --from failed"
    grep -qF "the copy $name" "$WORK/restore.log" || fail "it didn't say it used the copy"
    expect_answer "0" "
from people.models import Person
print('ANSWER', Person.all_objects.filter(email='the-damage@example.org').count())
"
    sound
    expect_private_data
    expect_closed
    timeout 600 bunny open || fail "bunny open failed"
    had=$(stored_backups)
    out=$(timeout 600 bunny backup 2>&1) || fail "bunny backup failed: $out"
    grep -qF "Backed up" <<<"$out" || fail "backups didn't begin again: $out"
    (($(stored_backups) > had)) || fail "the backup didn't go to the usual place"
    [[ $(find "$copy" -type f -exec sha256sum {} + | sort) == "$copied" ]] ||
        fail "something was written into the copy"
    expect_no_secrets
    rm -rf -- "$copy"
    pass "restored from a copy"
}

# ---------------------------------------------------------------- a server already built

upgrade_from_main() {
    step "Install the version on main, as a server already built has"
    timeout 1800 bash "$WORK/before/deploy/install.sh" "$BASE" "$ADDRESS" || fail "install.sh failed"
    expect_running "$BASE"
    on_site "from first_run.testing import set_up_site; set_up_site()" || fail "no setup"
    add_person ada@example.org
    stop_automatic_updates
    local data out before stored had_backups=1 had_health=1 had_removals=1 had_mail=1 reports
    local had_files=1 name='' copy='' now said
    [[ -e $FILES_DB ]] || had_files=
    data=$(data_now)
    [[ -e /etc/systemd/system/bunnyarchives-backup.timer ]] || had_backups=
    [[ -e /etc/systemd/system/bunnyarchives-health.timer ]] || had_health=
    [[ -e /etc/systemd/system/bunnyarchives-removals.timer ]] || had_removals=
    [[ -e /etc/systemd/system/bunnyarchives-mail.timer ]] || had_mail=
    reports=$(health_reports)
    if [[ -n $had_backups ]]; then
        hold_the_backups
        out=$(timeout 600 bunny backup 2>&1) || fail "bunny backup failed before the update: $out"
        grep -qF "Backed up" <<<"$out" || fail "the version before made no backup: $out"
        # A copy of the backups as they are now, to restore from once this version is on.
        now=$(date -u +%Y%m%d-%H%M)
        name=as-of-$now-made-$now
        copy=$(dirname "$BACKUPS")/$name
        rm -rf -- "$copy"
        cp -a -- "$BACKUPS" "$copy"
        printf '{"as_of": "%s"}' "$(date -u +%Y-%m-%dT%H:%M:00+00:00)" >"$copy/copy-is-whole"
        chmod 644 "$copy/copy-is-whole"
    fi

    step "An update to this version that fails goes back to the one before, with its data"
    git_ push --quiet "$SERVED" "$BROKEN:refs/heads/main"
    chmod -R go+rX "$SERVED"
    update_fails "$BROKEN" "old version is running again"
    expect_running "$BASE"
    expect_same_data "$data"
    # Made before the try failed, and left: the version before takes no notice of it.
    [[ -s $FILES_DB ]] || fail "the try made no $FILES_DB"
    expect_private_data

    step "Update it to this version, with the bunny it has"
    update_works "$THIS"
    # Counted at once: the timer, just started, makes its first a minute later.
    stored=$(stored_backups)
    expect_running "$THIS"
    expect_data_kept "$data"
    data=$(data_now) # with this version's database changes, for the next update to keep
    [[ -n $had_backups ]] || echo "The version before had no backups: they start now."

    # Nothing else is done to the server: the timer is there, and makes one.
    backups_run_by_themselves "$stored"
    hold_the_backups
    newest_backup_is_good
    status_says_when_the_last_backup_was
    step "A server that was backing up already carries on, with nothing to confirm"
    out=$(timeout 600 bunny backup 2>&1) || fail "bunny backup failed after the update: $out"
    grep -qF "Backed up" <<<"$out" || fail "it didn't carry on: $out"

    step "The update made the database of uploaded files, and a file kept in it is backed up"
    [[ -s $FILES_DB ]] || fail "there is no $FILES_DB"
    keep_a_file servertest-file
    out=$(timeout 600 bunny backup 2>&1) || fail "bunny backup failed: $out"
    grep -qF "Backed up" <<<"$out" || fail "it made no backup: $out"
    expect_answer "[b'servertest-file']" "
import shutil, tempfile
from pathlib import Path
from cipherdb.base import open_file
from operations.backup import fetch, newest_copies
folder = Path(tempfile.mkdtemp(prefix='servertest-', dir='$DATA'))
fetch(next(newest_copies()), folder)
opened = open_file(folder / 'bunnyarchives-files.sqlite3', 'database')
print('ANSWER', [bytes(data) for (data,) in opened.execute('SELECT data FROM files_filebytes')])
opened.close()
shutil.rmtree(folder)
"
    expect_private_data

    if [[ -n $had_backups ]]; then
        step "The backup that the version before made is restored with this one"
        hold_the_backups
        restore_works --from "$name" --replace
        grep -qF "the copy $name" "$WORK/restore.log" || fail "it didn't say it used the copy"
        said="That backup is from before the site kept files"
        [[ -z $had_files ]] || said="The uploaded files here are moved aside too"
        grep -qF "$said" "$WORK/restore.log" || fail "it didn't say: $said"
        # The accounts it had, and every database change of this version made to it.
        expect_same_data "$data"
        expect_files "[]" # the one kept since is set aside with its database
        compgen -G "$DATA/before-restore/*/bunnyarchives-files.sqlite3" >/dev/null ||
            fail "the database of uploaded files wasn't set aside"
        sound
        expect_private_data
        expect_closed
        timeout 600 bunny open || fail "bunny open failed"
        out=$(timeout 600 bunny backup 2>&1) || fail "bunny backup failed after the restore: $out"
        grep -qF "Backed up" <<<"$out" || fail "backups didn't begin again: $out"
        rm -rf -- "$copy"
    fi

    step "And its health is reported, with nothing done by hand"
    [[ -n $had_health ]] || echo "The version before reported no health: it starts now."
    health_reports_by_itself "$reports"
    expect_good_report 0 30

    [[ -n $had_removals ]] || echo "The version before had no removal list: it starts now."
    removals_are_sent
    [[ -n $had_mail ]] || echo "The version before had no email queue: it starts now."
    email_waits_until_sending_is_set_up
    # With the region that a server's first start writes, it would send. Asked without writing
    # that to the settings, as the timer would then really try.
    expect_answer False "from operations.health import sends; print('ANSWER', sends())"
    expect_answer True "
import os
os.environ['BUNNY_REGION'] = 'us-east-2'
from operations.health import sends
print('ANSWER', sends())
"

    step "Its settings name a bucket and no folder, as a built server's do: where they would go"
    sed -i '/^BUNNY_BACKUPS=/d' "$SITE_ENV"
    expect_answer "s3:s3.us-west-2.amazonaws.com/made-up-bunnyarchives-test/daily" "
from operations.backup import destination
print('ANSWER', destination())
"
    echo "BUNNY_BACKUPS=$BACKUPS" >>"$SITE_ENV"
    # The removal list's likewise. Asked without taking the folder out of the settings, as the
    # timer would then really try to send there.
    expect_answer "s3://made-up-bunnyarchives-test-removals" "
import os
del os.environ['BUNNY_REMOVALS']
from operations.removals import destination
print('ANSWER', destination())
"

    step "The next update makes a backup before it starts"
    before=$(stored_backups)
    git_ push --quiet "$SERVED" "$LATER:refs/heads/main"
    chmod -R go+rX "$SERVED"
    update_works "$LATER"
    grep -qF "Backed up" "$WORK/update.log" || fail "it didn't say it had backed up"
    (($(stored_backups) > before)) || fail "there is no new backup"
    expect_running "$LATER"
    expect_same_data "$data"
    out=$(systemctl is-active bunnyarchives-backup.timer) || fail "the timer wasn't started again: $out"
    expect_private_data
    expect_no_secrets
    pass "upgraded"
}

# Whether unit $1 has a process again, and not the one $2.
restarted() {
    local now
    now=$(systemctl show "$1" --property=MainPID --value)
    [[ $now != 0 && $now != "$2" ]]
}

it_comes_back_by_itself() {
    step "The units are started at boot, and restarted if they stop"
    local unit
    for unit in bunnyarchives.service bunnyarchives-keys.service bunnyarchives-keys-retry.timer \
        bunnyarchives-tidy.timer bunnyarchives-backup.timer bunnyarchives-health.timer \
        bunnyarchives-removals.timer bunnyarchives-mail.timer caddy.service; do
        systemctl is-enabled --quiet "$unit" || fail "$unit isn't started at boot"
    done
    [[ $(systemctl show caddy --property=MemoryMax --value) =~ ^[0-9]+$ ]] ||
        fail "Caddy may use all the memory"
    local before
    for unit in bunnyarchives caddy; do
        before=$(systemctl show "$unit" --property=MainPID --value)
        kill -KILL "$before"
        wait_for 30 "$unit to be restarted" restarted "$unit" "$before"
        wait_for 30 "the site to answer again" answers
    done

    # A restart of the machine empties /run.
    systemctl stop bunnyarchives caddy bunnyarchives-keys
    rm -rf /run/bunnyarchives-keys
    systemctl start bunnyarchives caddy || fail "they don't start again"
    wait_for 30 "the site to answer" answers
    [[ -s $KEYS ]] || fail "the keys weren't fetched again"
    pass "comes back"
}

keys_that_cannot_be_had_are_tried_again() {
    step "If the keys can't be fetched at a start, it starts by itself once they can"
    systemctl is-active --quiet bunnyarchives-keys-retry.timer || fail "nothing will try again"
    systemctl stop bunnyarchives caddy bunnyarchives-keys
    rm -rf /run/bunnyarchives-keys
    mv -- "$WORK/keys.json" "$WORK/keys.json.away"
    if systemctl start bunnyarchives caddy; then fail "they started with no keys"; fi
    systemctl is-failed --quiet bunnyarchives-keys || fail "the keys' unit didn't fail"
    mv -- "$WORK/keys.json.away" "$WORK/keys.json"

    # The hourly backup must not fetch them, now that they can be: trying again acts only while
    # their unit has failed, so the site would be left stopped.
    local before from
    before=$(stored_backups)
    from=$(journal_cursor)
    systemctl start bunnyarchives-backup.service || fail "with no keys, the backup unit failed"
    systemctl is-failed --quiet bunnyarchives-keys || fail "the backup started the keys' unit"
    # systemd's words, which differ from version to version: these are the part to go by.
    backups_have_said "unmet condition check ConditionPathExists=$KEYS" "$from" ||
        fail "it wasn't passed over for want of the keys"
    [[ ! -e $KEYS ]] || fail "the backup fetched the keys"
    (($(stored_backups) == before)) || fail "a backup was made with no keys"

    # Nor must the removal list's, which its timer runs every minute.
    systemctl start bunnyarchives-removals.service || fail "with no keys, the removals unit failed"
    systemctl is-failed --quiet bunnyarchives-keys || fail "sending removals started the keys' unit"
    [[ ! -e $KEYS ]] || fail "sending removals fetched the keys"

    # Nor the email queue's, which its timer runs every minute too.
    systemctl start bunnyarchives-mail.service || fail "with no keys, the mail unit failed"
    systemctl is-failed --quiet bunnyarchives-keys || fail "sending email started the keys' unit"
    [[ ! -e $KEYS ]] || fail "sending email fetched the keys"

    # The health report goes on without the keys: with the web server stopped there is no
    # certificate to read. It must not fetch them either. Without them it can't count the
    # removals that wait, and says nothing of them rather than 0.
    report_now
    expect_figure CertificateDaysLeft 0 0
    if grep -q '^RemovalsWaitingMinutes: ' <<<"$REPORTED"; then fail "it counted with no keys"; fi
    systemctl is-failed --quiet bunnyarchives-keys || fail "the report started the keys' unit"
    [[ ! -e $KEYS ]] || fail "the report fetched the keys"

    # What the timer runs, so as not to wait for it.
    systemctl start bunnyarchives-keys-retry.service || fail "trying again failed"
    wait_for 60 "the site to answer" answers
    wait_for 30 "the web server" systemctl is-active --quiet caddy

    step "One that was stopped on purpose stays stopped"
    systemctl stop bunnyarchives caddy
    systemctl start bunnyarchives-keys-retry.service || fail "trying again failed"
    expect_kept_stopped
    systemctl start bunnyarchives caddy || fail "they don't start again"
    wait_for 30 "the site to answer" answers
    pass "tried again"
}

security_updates() {
    step "Security updates install themselves, without restarting the machine"
    local config
    config=$(apt-config dump)
    grep -qxF 'APT::Periodic::Update-Package-Lists "1";' <<<"$config" ||
        fail "the lists of packages aren't refreshed"
    grep -qxF 'APT::Periodic::Unattended-Upgrade "1";' <<<"$config" ||
        fail "updates aren't installed by themselves"
    grep -qxF 'Unattended-Upgrade::Automatic-Reboot "false";' <<<"$config" ||
        fail "an update may restart the machine"
    [[ $(dpkg-query --show --showformat='${db:Status-Status}' unattended-upgrades) == installed ]] ||
        fail "unattended-upgrades isn't installed"
    # The timers were off before install.sh ran: see as_if_updated_today.
    local timer
    for timer in "${APT_TIMERS[@]}"; do
        systemctl is-enabled --quiet "$timer" || fail "nothing runs the updates: $timer is off"
        systemctl is-active --quiet "$timer" || fail "nothing runs the updates: $timer is stopped"
    done
    # As needrestart reads it: it must not restart these after an update of the machine.
    perl -e '
        our %nrconf = ();
        do $ARGV[0]; die $@ if $@;
        for my $unit (qw(caddy.service bunnyarchives.service)) {
            die "$unit would be restarted\n"
                unless grep { $unit =~ $_ && !$nrconf{override_rc}{$_} } keys %{$nrconf{override_rc}};
        }
    ' /etc/needrestart/conf.d/50-bunnyarchives.conf || fail "updates may restart the site"
    pass "set"
}

# What timedatectl says about the clock, for as long as this stands in for it.
pretend_the_clock() {
    printf '#!/bin/sh\necho %s\n' "$1" >"$WORK/timedatectl"
    chmod 755 "$WORK/timedatectl"
    mount --bind "$WORK/timedatectl" /usr/bin/timedatectl
}
stop_pretending() { umount /usr/bin/timedatectl; }

journal_cursor() {
    journalctl --sync
    journalctl --no-pager --lines=1 --show-cursor | sed -n 's/^-- cursor: //p'
}
# How many things tidy has said it cleared since the cursor: none if it didn't run.
tidied_since() {
    journalctl --sync
    journalctl --no-pager -o cat -u bunnyarchives-tidy.service --after-cursor="$1" |
        grep -c 'cleared:' || true
}

tidy_needs_a_right_clock() {
    step "Tidy runs daily, and only when the clock is synchronised"
    grep -qF 'OnCalendar=*-*-*' <<<"$(systemctl show bunnyarchives-tidy.timer -p TimersCalendar)" ||
        fail "the timer isn't daily"
    systemctl is-active --quiet bunnyarchives-tidy.timer || fail "the timer isn't running"
    local from
    pretend_the_clock yes
    from=$(journal_cursor)
    systemctl start bunnyarchives-tidy.service || fail "tidy failed"
    (($(tidied_since "$from") > 0)) || fail "tidy didn't run, or says nothing"
    stop_pretending
    pretend_the_clock no
    from=$(journal_cursor)
    systemctl start bunnyarchives-tidy.service || true
    (($(tidied_since "$from") == 0)) || fail "tidy ran with a clock that may be wrong"
    stop_pretending
    systemctl reset-failed bunnyarchives-tidy.service 2>/dev/null || true
    pass "waits for the clock"
}

installing_again() {
    step "Running install.sh again changes nothing"
    snapshot() {
        readlink -f "$OPT/current"
        cat "$SITE_ENV"
        systemctl cat bunnyarchives.service bunnyarchives-keys.service caddy.service \
            bunnyarchives-tidy.service bunnyarchives-tidy.timer \
            bunnyarchives-health.service bunnyarchives-health.timer \
            bunnyarchives-removals.service bunnyarchives-removals.timer \
            bunnyarchives-mail.service bunnyarchives-mail.timer
        systemctl show bunnyarchives caddy --property=MainPID
        ls "$OPT/releases"
        sha256sum "$KEYS"
        data_now
    }
    local before after status
    before=$(snapshot)
    timeout 1800 bash "$REPO_ROOT/deploy/install.sh" "$FIRST" "$ADDRESS" ||
        fail "install.sh failed the second time"
    after=$(snapshot)
    [[ $after == "$before" ]] || fail "something changed:
$(diff <(echo "$before") <(echo "$after") || true)"
    expect_running "$FIRST"

    status=0
    timeout 900 bash "$REPO_ROOT/deploy/install.sh" "$BASE" "$ADDRESS" >"$WORK/other.log" 2>&1 ||
        status=$?
    cat "$WORK/other.log"
    ((status != 0 && status != 124)) || fail "install.sh changed the version"
    grep -qF "bunny update" "$WORK/other.log" || fail "it didn't say how to change the version"
    [[ $(snapshot) == "$before" ]] || fail "something changed"

    hold_the_backups # running it again started the timer
    # A database that has gone, or a data folder that isn't the one, must never be answered
    # with a new, empty site.
    local data
    data=$(data_now)
    hide_the_database
    status=0
    timeout 900 bash "$REPO_ROOT/deploy/install.sh" "$FIRST" "$ADDRESS" || status=$?
    ((status != 0 && status != 124)) || fail "install.sh went on without the database"
    [[ ! -e $DB ]] || fail "a new database was made"
    bring_back_the_database
    expect_running "$FIRST"
    expect_same_data "$data"
    pass "unchanged"
}

hide_the_database() {
    # The removals and mail timers too: a run under way as the files are moved closes the
    # database, and the -wal and -shm files beside it can then go between being listed and moved.
    systemctl stop bunnyarchives bunnyarchives-removals.timer bunnyarchives-mail.timer
    wait_for 60 "a send under way to end" no_removals_run
    wait_for 60 "a mail run under way to end" no_mail_run
    mkdir -p "$WORK/hidden"
    mv -- "$DB"* "$WORK/hidden/"
}
bring_back_the_database() {
    systemctl stop bunnyarchives
    rm -f -- "$DB"*
    mv -- "$WORK/hidden/"* "$DATA/"
    systemctl reset-failed bunnyarchives 2>/dev/null || true
    systemctl start bunnyarchives bunnyarchives-removals.timer bunnyarchives-mail.timer
}

# Nothing apt runs by itself is running, or waiting to.
no_automatic_update() {
    local unit state jobs
    for unit in "${APT_SERVICES[@]}"; do
        # systemd doesn't answer while an upgrade of it restarts it: that says nothing.
        state=$(systemctl show "$unit" --property=ActiveState --value) || return 1
        [[ $state == inactive || $state == failed ]] || return 1
    done
    jobs=$(systemctl list-jobs --no-legend) || return 1
    [[ $jobs != *apt-daily* ]]
}

# For reading a failure: what apt is in the middle of, which is left to go on.
show_what_apt_is_doing() {
    echo "---------- what apt is doing"
    systemctl --no-pager status "${APT_SERVICES[@]}"
    systemctl --no-pager list-jobs
    # shellcheck disable=SC2009 # pgrep shows neither the state nor how long
    ps -e -o pid,ppid,stat,etime,args | grep -E 'PID|/apt|apt-|apt |dpkg|unattended' | cut -c1-200
    tail -n 30 /var/log/apt/history.log /var/log/apt/term.log \
        /var/log/unattended-upgrades/unattended-upgrades.log
    journalctl --no-pager -n 60 -u apt-daily.service -u apt-daily-upgrade.service
}

# The safety: whatever apt has started is waited for, never stopped, until SECONDS reaches $1.
# stop_automatic_updates gives its two waits one limit between them, 900 seconds: that much, with
# all the rest of the test, fits in the job's timeout-minutes, and twice that would not.
finish_automatic_updates() {
    local deadline=$1 from=$SECONDS
    until no_automatic_update; do
        if ((SECONDS >= deadline)); then
            show_what_apt_is_doing || true
            fail "waited 900 seconds for the automatic updates that are running to finish"
        fi
        sleep 1
    done
    echo "Waited $((SECONDS - from)) seconds for automatic updates."
}

# A timer may still come round later in the test. This runs what they run, to show on every run
# that as_if_updated_today has left it nothing to do. $1 is as for finish_automatic_updates.
expect_a_run_to_do_nothing() {
    local deadline=$1 from said
    from=$(journal_cursor)
    systemctl start --no-block "${APT_SERVICES[@]}"
    finish_automatic_updates "$deadline"
    journalctl --sync
    said=$(journalctl --no-pager -o cat -u apt-daily.service -u apt-daily-upgrade.service \
        --after-cursor="$from")
    echo "$said"
    # Refreshing the lists, downloading the upgrades (the slow one) and installing them.
    if grep -qF 'download updated metadata (not run)' <<<"$said" &&
        grep -qF 'unattended-upgrade -d (not run)' <<<"$said" &&
        grep -qF 'unattended-upgrade (not run)' <<<"$said"; then
        echo "A run of apt's daily script now does nothing."
    else
        warn "apt's daily script was not shown to do nothing: see as_if_updated_today"
    fi
}

# install.sh has turned automatic updates on. An upgrade changes what systemd reads for every
# service before it tells systemd to look again. From here the test checks what bunny changes, so
# nothing else may change the machine meanwhile.
stop_automatic_updates() {
    step "Automatic updates finish, and are held for the rest of the test"
    # NEXT and LAST say when systemd means to run them, and when it did.
    systemctl list-timers --all --no-pager "${APT_TIMERS[@]}" || true
    systemctl stop "${APT_TIMERS[@]}"
    local deadline=$((SECONDS + 900))
    finish_automatic_updates "$deadline"
    what_apt_has_done
    if (($(unattended_runs) > UPGRADES_BEFORE)); then
        warn "apt upgraded by itself during the test: see as_if_updated_today"
    else
        echo "apt has upgraded nothing by itself."
    fi
    expect_a_run_to_do_nothing "$deadline"
    systemctl daemon-reload
    pass "held"
}

# ---------------------------------------------------------------- updating

update_works() {
    local sha=$1 status=0
    timeout $UPDATE_SECONDS bunny update "$sha" >"$WORK/update.log" 2>&1 || status=$?
    cat "$WORK/update.log"
    ((status == 0)) || fail "bunny update failed with $status"
}

# The update fails, and what it says matches $2.
update_fails() {
    local sha=$1 says=$2 status=0
    timeout $UPDATE_SECONDS bunny update "$sha" >"$WORK/update.log" 2>&1 || status=$?
    cat "$WORK/update.log"
    ((status != 0)) || fail "bunny update should have failed"
    ((status != 124)) || fail "bunny update never ended"
    grep -qi -- "$says" "$WORK/update.log" || fail "it didn't say: $says"
}

copies_before_updates() { ls -A "$DATA/before-update" 2>/dev/null || true; }

ordinary_updates() {
    step "An ordinary update"
    git_ push --quiet "$SERVED" main side # new since the install, so update has to fetch
    chmod -R go+rX "$SERVED"
    local data kept
    add_person before-second@example.org
    data=$(data_now)
    local backups
    backups=$(stored_backups)
    update_works "$SECOND"
    grep -qF "Backed up" "$WORK/update.log" || fail "it didn't back up before it started"
    (($(stored_backups) > backups)) || fail "there is no new backup"
    [[ $(health) == 200 ]] || fail "bunny update ended before the site answered"
    expect_running "$SECOND"
    expect_same_data "$data"
    expect_units "$SECOND" newer
    grep -qF '# servertest: a newer bunny' "$(command -v bunny)" || fail "bunny wasn't updated"
    sound
    expect_private_data
    kept=$(find "$DATA/before-update" -name '*.sqlite3' -print -quit)
    [[ -n $kept ]] || fail "no copy was kept"
    expect_answer 1 "
from cipherdb.base import open_file
from operations.copy import check_copy
check_copy('$kept')
copy = open_file('$kept', 'database')
sql = 'SELECT count(*) FROM people_person WHERE email = ?'
print('ANSWER', copy.execute(sql, ['before-second@example.org']).fetchone()[0])
copy.close()
"
    pass "updated"

    step "Updating to the version that is running"
    update_works "$SECOND"
    expect_running "$SECOND"
    expect_same_data "$data"

    step "Only commits on main"
    watch_site
    update_fails "$SIDE" main
    update_fails 0123456789012345678901234567890123456789 .
    update_fails not-a-commit .
    stop_watching
    (($(polls_unanswered) == 0)) || fail "the site was stopped"
    expect_running "$SECOND"
    expect_same_data "$data"
    pass "refused"

    step "An update with a database change"
    update_works "$CHANGE"
    expect_running "$CHANGE"
    expect_answer True "
from django.db import connection
print('ANSWER', 'servertest_added' in connection.introspection.table_names())
"
    sound
    pass "changed"

    step "A version from before that database change is refused"
    data=$(data_now)
    watch_site
    update_fails "$SECOND" "database change"
    stop_watching
    (($(polls_unanswered) == 0)) || fail "the site was stopped"
    expect_running "$CHANGE"
    expect_same_data "$data"
    pass "refused"
}

a_version_that_fails_its_check() {
    step "A version that fails its check never stops the site"
    local data copies
    data=$(data_now)
    copies=$(copies_before_updates)
    watch_site
    update_fails "$BAD_CHECK" .
    stop_watching
    (($(polls_unanswered) == 0)) || fail "the site was stopped"
    [[ $(copies_before_updates) == "$copies" ]] || fail "it got as far as copying"
    expect_running "$CHANGE"
    expect_same_data "$data"
    pass "never stopped"
}

a_copy_that_cannot_be_made() {
    step "An update whose copy can't be made leaves the old version running"
    local data
    add_person before-no-copy@example.org
    data=$(data_now)
    mv -- "$DATA/before-update" "$WORK/before-update"
    runuser -u bunny -- touch "$DATA/before-update" # a file where the folder should be
    watch_site
    update_fails "$LAST" .
    stop_watching
    (($(longest_outage) <= 60)) || fail "the site was down $(longest_outage) seconds"
    rm -- "$DATA/before-update"
    mv -- "$WORK/before-update" "$DATA/before-update"
    expect_running "$CHANGE"
    expect_same_data "$data"
    pass "went back"
}

# After a failed update: the old version, with its data, sound and private, and able to save.
expect_gone_back() {
    local data=$1 name=$2
    rm -f -- "$DATA/servertest-paused" # the test's own, however it was made
    (($(longest_outage) <= 60)) || fail "the site was down $(longest_outage) seconds"
    expect_running "$CHANGE"
    expect_units "$CHANGE" newer
    expect_same_data "$data"
    sound
    add_person "after-$name@example.org"
    expect_private_data
    pass "went back, after $(longest_outage) seconds of no answer"
}

failed_update_goes_back() {
    local sha=$1 name=$2 data
    step "An update that fails goes back: $name"
    add_person "before-$name@example.org"
    data=$(data_now)
    grep -qF "before-$name@example.org" <<<"$data" || fail "this check can't see the data"
    rm -f -- "$DATA/servertest-paused"
    watch_site
    update_fails "$sha" "old version is running again"
    [[ $(health) == 200 ]] || fail "bunny update ended before the old version answered"
    stop_watching
    expect_gone_back "$data" "$name"
}

gone() { [[ ! -e /proc/$1 ]] || grep -q '^State:[[:space:]]*Z' "/proc/$1/status" 2>/dev/null; }

reached_or_gone() { [[ -e $DATA/servertest-paused ]] || gone "$1"; }

# While one update is stopped part way, nothing else may touch the data.
while_updating() {
    local updater=$1 status from
    status=0
    timeout 120 bunny update "$LAST" >"$WORK/second.log" 2>&1 || status=$?
    cat "$WORK/second.log"
    ((status != 0 && status != 124)) || fail "a second update ran, or waited"
    grep -qi already "$WORK/second.log" || fail "it didn't say an update was already running"

    status=0
    timeout 120 bunny manage check >"$WORK/second.log" 2>&1 || status=$?
    cat "$WORK/second.log"
    ((status != 0 && status != 124)) || fail "bunny manage ran, or waited, during an update"
    grep -qi update "$WORK/second.log" || fail "it didn't say an update was running"

    pretend_the_clock yes
    from=$(journal_cursor)
    systemctl start --no-block bunnyarchives-tidy.service || true
    sleep 20
    (($(tidied_since "$from") == 0)) || fail "tidy ran during an update"
    systemctl stop bunnyarchives-tidy.service
    systemctl reset-failed bunnyarchives-tidy.service 2>/dev/null || true
    stop_pretending

    if systemctl is-active --quiet bunnyarchives; then fail "something started the site"; fi
    # Asked to, the web server doesn't start until the update is over, and the way the update
    # ends takes the request back.
    systemctl start --no-block caddy.service
    sleep 10
    if systemctl is-active --quiet caddy; then fail "the web server started during an update"; fi
    if gone "$updater"; then fail "the first update ended"; fi
    pass "nothing else ran"
}

# The update is cut off part way, as when a remote session drops: its output has nobody left to
# read it, and it and what it started are sent the signal.
interrupted_update_goes_back() {
    local sha=$1 name=$2 signal=$3 data reader updater group status
    step "An update that gets SIG$signal goes back: $name"
    add_person "before-$name@example.org"
    data=$(data_now)
    rm -f -- "$DATA/servertest-paused"
    mkfifo "$WORK/session-$name"
    cat "$WORK/session-$name" >"$WORK/session-$name.log" &
    reader=$!
    # In a process group of its own, with the signals as a session has them.
    python3 -c '
import os, signal, sys
for each in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM, signal.SIGPIPE):
    signal.signal(each, signal.SIG_DFL)
os.setsid()
os.execvp(sys.argv[1], sys.argv[1:])
' bunny update "$sha" >"$WORK/session-$name" 2>&1 &
    updater=$!

    wait_for $UPDATE_SECONDS "the update to reach the new version" reached_or_gone "$updater"
    cat "$WORK/session-$name.log"
    [[ -e $DATA/servertest-paused ]] || fail "the update ended before it was interrupted"
    group=$(ps -o pgid= -p "$updater" | tr -d ' ')
    [[ $group == "$updater" ]] || fail "the update has no process group of its own"
    if [[ $signal == HUP ]]; then while_updating "$updater"; fi

    kill "$reader"
    wait "$reader" 2>/dev/null || true
    watch_site
    kill -"$signal" -- "-$group"
    wait_for 60 "the old version to answer" answers
    wait_for 60 "bunny to end" gone "$updater"
    status=0
    wait "$updater" || status=$?
    ((status != 0)) || fail "an interrupted update said it worked"
    stop_watching
    if pgrep -u bunny -f 'manage.py migrate' >/dev/null; then fail "a migration was left running"; fi
    expect_gone_back "$data" "$name"
}

# Starts "bunny update $1" in a process group of its own, as a session has, and waits until it
# has got into the new version. Sets UPDATER. Its output goes to $WORK/$2.log.
start_update_that_pauses() {
    rm -f -- "$DATA/servertest-paused"
    python3 -c 'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' \
        bunny update "$1" >"$WORK/$2.log" 2>&1 &
    UPDATER=$!
    wait_for $UPDATE_SECONDS "the update to reach the new version" reached_or_gone "$UPDATER"
    cat "$WORK/$2.log"
    [[ -e $DATA/servertest-paused ]] || fail "the update ended before it was interrupted"
    [[ $(ps -o pgid= -p "$UPDATER" | tr -d ' ') == "$UPDATER" ]] ||
        fail "the update has no process group of its own"
}

a_killed_update_is_undone_by_the_next_command() {
    step "An update that is killed outright is undone by the next command"
    local data out status=0
    add_person before-killed@example.org
    data=$(data_now)
    start_update_that_pauses "$PAUSES" killed
    kill -KILL "$UPDATER" # bunny alone: the database change it started goes on
    wait "$UPDATER" 2>/dev/null || true
    pgrep -u bunny -f 'manage.py migrate' >/dev/null ||
        fail "the database change isn't running any more, so this shows nothing"
    [[ -e $NOTE ]] || fail "nothing notes that an update was cut off"
    watch_site
    out=$(timeout 600 bunny status 2>&1) || status=$?
    echo "$out"
    ((status == 0)) || fail "bunny status failed with $status"
    grep -qF "old version is running again" <<<"$out" || fail "it didn't undo the update"
    wait_for 30 "the site to answer" answers
    stop_watching
    if pgrep -u bunny -f 'manage.py migrate' >/dev/null; then fail "a migration was left running"; fi
    [[ ! -e $NOTE ]] || fail "the note is still there"
    expect_gone_back "$data" killed
}

# As a restart of the machine: everything stops, /run is emptied, and the units are started.
restart_the_machine() {
    systemctl stop caddy bunnyarchives bunnyarchives-keys
    pkill -KILL -u bunny || true
    rm -rf /run/bunnyarchives-keys /run/bunnyarchives-update
    systemctl reset-failed bunnyarchives caddy bunnyarchives-recover 2>/dev/null || true
    systemctl start bunnyarchives caddy
}

# Nothing of the site's is running, and it stays that way.
expect_kept_stopped() {
    sleep 10
    if systemctl is-active --quiet bunnyarchives; then fail "the site was started"; fi
    if systemctl is-active --quiet caddy; then fail "the web server was started"; fi
    if pgrep -u bunny -f uvicorn >/dev/null; then fail "something is running the site"; fi
}

a_restart_undoes_a_cut_off_update() {
    step "After a power cut part way, the update is undone before the site can start"
    local data copy out command status
    add_person before-power-cut@example.org
    data=$(data_now)
    start_update_that_pauses "$HANGS" power-cut # the database is changed, the new version starting
    kill -KILL -- "-$UPDATER"
    wait "$UPDATER" 2>/dev/null || true
    [[ -e $NOTE ]] || fail "nothing notes that an update was cut off"
    copy=$(sed -n 's/^copy=//p' "$NOTE")
    [[ -f $copy ]] || fail "the note names no copy"

    step "While it can't be undone, the site is kept stopped"
    mv -- "$copy" "$WORK/copy-taken-away"
    if restart_the_machine; then fail "the units started"; fi
    expect_kept_stopped
    journalctl --sync
    out=$(journalctl --no-pager -o cat -u bunnyarchives-recover.service)
    grep -qF "kept stopped" <<<"$out" || fail "the journal doesn't say why nothing starts"
    for command in status "manage check" "update $LAST"; do
        status=0
        # shellcheck disable=SC2086 # the words of the command
        out=$(timeout 600 bunny $command 2>&1) || status=$?
        echo "$out"
        ((status != 0 && status != 124)) || fail "bunny $command went on"
        grep -qF "kept stopped" <<<"$out" || fail "bunny $command didn't say the site is kept stopped"
    done
    expect_kept_stopped
    [[ -e $NOTE ]] || fail "the note was thrown away"

    step "Once it is put right, a restart undoes the update"
    mv -- "$WORK/copy-taken-away" "$copy"
    watch_site
    restart_the_machine || fail "the units don't start"
    wait_for 60 "the old version to answer" answers
    stop_watching
    [[ ! -e $NOTE ]] || fail "the note is still there"
    expect_gone_back "$data" power-cut
}

an_update_without_the_database() {
    step "An update never makes a database that is missing"
    local data status=0
    data=$(data_now)
    hide_the_database
    timeout $UPDATE_SECONDS bunny update "$LAST" >"$WORK/update.log" 2>&1 || status=$?
    cat "$WORK/update.log"
    ((status != 0 && status != 124)) || fail "it went on without the database"
    [[ ! -e $DB ]] || fail "a new database was made"
    bring_back_the_database
    expect_running "$CHANGE"
    expect_same_data "$data"
    pass "made none"
}

a_version_whose_extras_cannot_be_installed() {
    step "A version whose settle fails is in use all the same, and says how to finish"
    local data
    add_person before-settle-fails@example.org
    data=$(data_now)
    update_works "$SETTLE_FAILS"
    grep -qF "couldn't be installed" "$WORK/update.log" || fail "it didn't say so"
    grep -qF "install.sh $SETTLE_FAILS $ADDRESS" "$WORK/update.log" ||
        fail "it didn't say how to finish"
    [[ $(health) == 200 ]] || fail "the site isn't open"
    expect_running "$SETTLE_FAILS"
    expect_units "$SETTLE_FAILS" newer
    expect_same_data "$data"
    local out
    out=$(bunny status) || fail "bunny status failed"
    grep -qF "sudo bunny update $SETTLE_FAILS" <<<"$out" ||
        fail "bunny status doesn't say something is left to install: $out"
    pass "open"
}

afterwards() {
    step "After all that, updating still works"
    local data name
    data=$(data_now)
    update_works "$LAST"
    expect_running "$LAST"
    expect_same_data "$data"
    sound
    for name in second no-copy dies crashes unhealthy hangs pauses cut-off killed power-cut \
        settle-fails; do
        grep -qF "before-$name@example.org" <<<"$data" || fail "the row before-$name is gone"
    done
    [[ $(copies_before_updates | wc -l) == 3 ]] ||
        fail "before-update holds, not the last three copies: $(copies_before_updates)"
    [[ $(copies_before_updates | grep -c '\.sqlite3$') == 3 ]] ||
        fail "before-update holds something else: $(copies_before_updates)"
    [[ $(ls "$OPT/releases") == "$(printf '%s\n' "$SETTLE_FAILS" "$LAST" | sort)" ]] ||
        fail "not just the last two versions are kept: $(ls "$OPT/releases")"
    systemctl is-active --quiet bunnyarchives-tidy.timer || fail "the tidy timer was left stopped"
    systemctl is-active --quiet bunnyarchives-backup.timer ||
        fail "the update didn't start the backup timer again"
    newest_backup_is_good
    expect_private_data
    expect_no_secrets
    pass "all good"
}

main() {
    guard
    trap at_exit EXIT
    trap 'echo "failed at line $LINENO: $BASH_COMMAND" >&2' ERR
    cd /
    if [[ ${1:-} == upgrade ]]; then
        fixtures make_upgrade_commits
        prepare_machine
        # As the first start of a server writes them. The folder named above wins.
        printf '%s\n' BUNNY_PRACTICE=0 BUNNY_BACKUPS_BUCKET=made-up-bunnyarchives-test \
            BUNNY_REMOVALS_BUCKET=made-up-bunnyarchives-test-removals >>"$SITE_ENV"
        upgrade_from_main
        echo
        echo "The upgrade test passed."
        return
    fi
    fixtures make_commits

    local script
    for script in install.sh bunny; do
        [[ -f $REPO_ROOT/deploy/$script ]] || fail "deploy/$script doesn't exist"
    done

    prepare_machine
    wrong_checksums_are_refused
    install_it
    nothing_is_backed_up_before_setup
    health_before_setup
    site_answers_through_caddy # which sets the site up
    systemctl restart bunnyarchives-backup.timer # a minute from now, rather than at the hour
    backups_run_by_themselves
    hold_the_backups
    bunny_commands
    the_program_is_shut_in
    nobody_else_reads_the_data_or_keys
    the_pinned_programs
    security_updates
    tidy_needs_a_right_clock
    backups_by_hand
    health_after_backups
    removals_are_sent
    email_waits_until_sending_is_set_up
    installing_again
    stop_automatic_updates # before the next, which counts what the timer alone starts
    health_repeats
    restore_and_open
    restore_from_a_copy
    it_comes_back_by_itself
    keys_that_cannot_be_had_are_tried_again

    ordinary_updates
    hold_the_backups # for the updates that are cut off
    a_version_that_fails_its_check
    a_copy_that_cannot_be_made
    failed_update_goes_back "$DIES" dies
    failed_update_goes_back "$CRASHES" crashes
    failed_update_goes_back "$UNHEALTHY" unhealthy
    failed_update_goes_back "$HANGS" hangs
    interrupted_update_goes_back "$PAUSES" pauses HUP
    interrupted_update_goes_back "$HANGS" cut-off TERM
    a_killed_update_is_undone_by_the_next_command
    a_restart_undoes_a_cut_off_update
    an_update_without_the_database
    a_version_whose_extras_cannot_be_installed
    afterwards
    echo
    echo "All server tests passed."
}

# Sourced, as when trying the parts of it on a developer's computer, it does nothing.
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    main "$@"
fi
