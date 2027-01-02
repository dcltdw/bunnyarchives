"""deploy/bunny's paths that could lose data, run on a developer's computer.

test_server.sh tests bunny on a real server, but only GitHub can run that. Here bunny is
sourced, and only what needs Linux is stood in for: systemd, becoming the user bunny, fetching
and installing a version, and asking the site whether it answers. The copy, the database
changes, putting the copy back and undoing a cut-off update are bunny's own, on a real
encrypted database. Both "versions" are this checkout, each with its own copy of deploy/, so that a test
can give the newer one another unit, bunny or Caddy. Downloads make little stand-in programs.

Nothing here runs as root or touches anything outside a temporary folder.
"""

import fcntl
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from bunnyarchives import asof
from operations.tests.test_health import Listener

BUNNY = settings.BASE_DIR / "deploy" / "bunny"
RESTIC = shutil.which("restic")
OLD, NEW, OFF_MAIN = "a" * 40, "b" * 40, "c" * 40
PARTS = [
    "manage.py", "bunnyarchives", "cipherdb", "core", "people", "first_run", "operations",
    "mail", "templates", "static",
]
# Stand-ins for downloaded programs are made to misbehave by their pinned sum: one Caddy
# refuses its settings, one takes them and then doesn't answer.
REFUSES = "bad0" + "0" * 60
MUTE = "dead" + "0" * 60

# Stands in for what needs Linux. Everything else is bunny's own.
STAND_INS = r"""
source "$BUNNY_SCRIPT"
OPT=$T/opt DATA=$T/data STATE=$T/state RUN=$T/run SITE_ENV=$T/site.env
KEYS=$BUNNY_TEST_KEYS UNITS_DIR=$T/units SBIN=$T/sbin BIN=$T/bin
HEALTH_SECONDS=2 LOCK_SECONDS=2 TIDY_SECONDS=1 START_SECONDS=3 AGAIN_SECONDS=0.1
BACKUP_WAIT_SECONDS=1 UPDATE_BACKUP_SECONDS=60
RESERVE_BYTES=1048576 ROOM_BYTES=1048576
logger() { :; }
need_root() { :; }
systemctl() {
    echo "systemctl $*" >>"$T/calls"
    if [[ $1 == stop && -e $RUN/may-start ]]; then : >"$T/stopped-while-permitted"; fi
    if [[ $* == "stop caddy.service" && -e $STATE/update-in-progress ]]; then
        : >"$T/caddy-stopped-after-note"
    fi
    # What systemd has loaded is what was in the folder when it was last told to look.
    if [[ $1 == daemon-reload ]]; then
        rm -rf "$T/loaded"
        cp -R "$UNITS_DIR" "$T/loaded"
    fi
    local unit
    if [[ $1 == is-failed ]]; then
        [[ -e $T/failed-${!#} ]] && return 0
        return 1
    fi
    if [[ $1 == start || $1 == restart ]]; then
        [[ $* != *caddy.service* || ! -e $T/caddy-will-not-start ]] || return 1
        for unit in "${@:2}"; do [[ $unit == -* ]] || : >"$T/up-$unit"; done
    fi
    if [[ $1 == stop ]]; then
        for unit in "${@:2}"; do rm -f "$T/up-$unit"; done
    fi
    if [[ $1 == is-active ]]; then
        if [[ -e $T/up-${!#} ]]; then
            [[ $2 == --quiet ]] || echo active
        else
            [[ $2 == --quiet ]] || echo inactive
            return 3
        fi
    fi
    if [[ $1 == show && $2 == apt-daily-upgrade.service ]]; then
        cat "$T/upgrading" 2>/dev/null || true
    fi
}
eval "real_$(declare -f download)"
download() { # address, SHA-256, file
    echo "download $1" >>"$T/calls"
    local work name=caddy
    [[ $1 != */restic/* ]] || name=restic
    work=$(mktemp -d "$T/download.XXXXXX")
    {
        echo '#!/bin/sh'
        echo "echo \"\$0 \$*\" >>'$T/caddy-calls'"
        [[ $2 != bad0* ]] || echo 'exit 1'
        [[ $2 != dead* ]] || echo '# MUTE'
    } >"$work/$name"
    if [[ $name == caddy ]]; then
        tar -czf "$3" -C "$work" caddy
    else
        bzip2 -c "$work/restic" >"$3"
    fi
}
setpriv() {
    while [[ $1 != -- ]]; do shift; done
    shift
    "$@"
}
chown() { :; }
run_settle() { # the new version's own bunny, with the same stand-ins
    BUNNY_SCRIPT=$1/deploy/bunny bash -c 'source "$T/stand-ins.sh"; settle' 6>&- 7>&- 8>&- 9>&-
}
# There is no user bunny here. The one program that can be left running says who it is.
pgrep() { [[ -s $DATA/paused ]] && kill -0 "$(<"$DATA/paused")" 2>/dev/null; }
pkill() { kill -KILL "$(<"$DATA/paused")"; }
# Real locks, the same kind, as a Mac has no flock command.
flock() {
    "$PYTHON" -I -c '
import fcntl, sys, time
arguments, kind, seconds = sys.argv[1:], fcntl.LOCK_EX, None
while len(arguments) > 1:
    option = arguments.pop(0)
    if option == "-s":
        kind = fcntl.LOCK_SH
    elif option == "-n":
        seconds = 0.0
    elif option == "-w":
        seconds = float(arguments.pop(0))
end = None if seconds is None else time.monotonic() + seconds
while True:
    try:
        fcntl.flock(int(arguments[0]), kind | fcntl.LOCK_NB)
        break
    except BlockingIOError:
        if end is not None and time.monotonic() >= end:
            sys.exit(1)
        time.sleep(0.05)
' "$@"
}
to_bunny() { exec "$@"; }
release_python() { echo "$PYTHON"; }
fetch_repository() { echo "noise from fetching"; }
commit_exists() { [[ -d $OPT/releases/$1 ]]; }
on_main() { [[ $1 != "$OFF_MAIN" ]]; }
prepare_release() { [[ -f $OPT/releases/$1/.complete ]]; }
# A version answers only with its own units loaded, as a real one might.
site_answers() {
    [[ -e $T/answers-$(current_commit) ]] &&
        diff -r "$(release_dir "$(current_commit)")/deploy/systemd" "$T/loaded" >/dev/null 2>&1
}
# The file the running Caddy was started from, which only Linux can say.
running_caddy() { cat "$T/running-caddy" 2>/dev/null || true; }
web_server_answers() {
    [[ ! -e $T/web-down && ! -e $T/caddy-will-not-start ]] && ! grep -qs MUTE "$BIN/caddy"
}
timedatectl() { echo yes; }
eval "real_$(declare -f manage_in)"
manage_in() {
    if [[ $1 == "$OPT/releases/$NEW" && $2 == migrate && -n ${NEW_CHANGE:-} ]]; then
        real_manage_in "$1" shell -v 0 --no-imports -c "$NEW_CHANGE"
    else
        real_manage_in "$@"
    fi
}
"""

# A database change of the newer version's that gets part of the way: it is committed, but
# still in the -wal file, when the program dies as if the power had gone.
DIES = """
import os
from django.db import connection
cursor = connection.cursor()
cursor.execute('PRAGMA wal_autocheckpoint = 0')
cursor.execute('CREATE TABLE from_the_newer_version (x)')
cursor.execute("UPDATE ledger SET amount = 0")
os._exit(3)
"""
# The same, but it says it has got there and then takes for ever.
PAUSES = DIES.replace(
    "os._exit(3)",
    "path = os.environ['BUNNY_DATA_DIR'] + '/paused'\n"
    "open(path + '.new', 'w').write(str(os.getpid()))\n"
    "os.replace(path + '.new', path)\n"
    "import time\ntime.sleep(300)",
)

PREPARE = """
from django.db import connection
from first_run.testing import set_up_site
set_up_site()
cursor = connection.cursor()
cursor.execute('CREATE TABLE ledger (amount integer)')
cursor.execute('INSERT INTO ledger VALUES (1000)')
"""

LOOK = """
from django.db import connection
cursor = connection.cursor()
cursor.execute("SELECT count(*) FROM sqlite_master WHERE name = 'from_the_newer_version'")
newer = cursor.fetchone()[0]
cursor.execute('SELECT sum(amount) FROM ledger')
print('ANSWER', newer, cursor.fetchone()[0])
"""

AS_BEFORE = (0, 1000)

# Has bunny or install.sh name the copy it makes for a day more than 30 days ago.
LONG_AGO = "date() { echo 20260101T000000.000000001Z; }\n"


def environment(**values):
    env = {
        name: value
        for name, value in os.environ.items()
        if name == "BUNNY_KEYS_FILE" or not name.startswith("BUNNY_")
    }
    env.update(values)
    return env


def manage(data, *arguments):
    done = subprocess.run(
        [sys.executable, "manage.py", *arguments],
        cwd=settings.BASE_DIR,
        env=environment(BUNNY_DATA_DIR=str(data)),
        capture_output=True,
        text=True,
        timeout=300,
    )
    if done.returncode:
        raise AssertionError(done.stderr)
    return done.stdout


class BunnyTestCase(SimpleTestCase):
    """A server in a temporary folder: two versions, a database, and the stand-ins."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        folder = tempfile.TemporaryDirectory(prefix="bunnyarchives-bunny-")
        cls.addClassCleanup(folder.cleanup)
        cls.prepared = Path(folder.name) / "prepared"
        manage(cls.prepared, "migrate", "--verbosity", "0")
        manage(cls.prepared, "shell", "-v", "0", "--no-imports", "-c", PREPARE)

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="bunnyarchives-bunny-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.data = self.folder / "data"
        self.opt = self.folder / "opt"
        self.marker = self.folder / "state" / "update-in-progress"
        self.database = self.data / "bunnyarchives.sqlite3"
        shutil.copytree(self.prepared, self.data)
        for part in ("sbin", "bin", "state", "run"):
            (self.folder / part).mkdir()
        for sha in (OLD, NEW, OFF_MAIN):
            self.make_release(sha)
        (self.opt / "current").symlink_to(f"releases/{OLD}")
        # As install.sh leaves a server: the old version's units, bunny and programs.
        for folder in ("units", "loaded"):
            shutil.copytree(self.release(OLD) / "deploy" / "systemd", self.folder / folder)
        shutil.copy(self.release(OLD) / "deploy" / "bunny", self.folder / "sbin" / "bunny")
        (self.opt / "programs").mkdir()
        for name in ("caddy", "restic"):
            program = self.program(name, self.pin(OLD, f"{name.upper()}_LINUX_ARM64_SHA256"))
            program.write_text(f"#!/bin/sh\necho \"$0 $*\" >>'{self.folder}/caddy-calls'\n")
            program.chmod(0o755)
            (self.folder / "bin" / name).symlink_to(program)
        (self.folder / "site.env").write_text(
            "BUNNY_SITE_ADDRESS=bunny.example.test\n"
            "BUNNY_HOSTS=bunny.example.test\n"
            f"BUNNY_DATA_DIR={self.data}\n"
            "BUNNY_DATABASE_MUST_EXIST=1\n"
        )
        (self.folder / f"answers-{OLD}").touch()
        (self.folder / f"answers-{NEW}").touch()
        for unit in ("bunnyarchives.service", "caddy.service"):
            self.up(unit).touch()
        (self.folder / "stand-ins.sh").write_text(STAND_INS)
        self.environment = environment(
            T=str(self.folder),
            PYTHON=sys.executable,
            BUNNY_SCRIPT=str(BUNNY),
            BUNNY_TEST_KEYS=os.environ["BUNNY_KEYS_FILE"],
            OLD=OLD,
            NEW=NEW,
            OFF_MAIN=OFF_MAIN,
        )

    def release(self, sha):
        return self.opt / "releases" / sha

    def make_release(self, sha):
        release = self.release(sha)
        release.mkdir(parents=True)
        for part in PARTS:
            (release / part).symlink_to(settings.BASE_DIR / part)
        shutil.copytree(
            settings.BASE_DIR / "deploy", release / "deploy",
            ignore=shutil.ignore_patterns("__pycache__", "tests"),
        )
        (release / ".complete").touch()

    def program(self, name, sum):
        return self.opt / "programs" / f"{name}-{sum[:12]}"

    def pin(self, sha, name, value=None):
        """What a version's versions.env says `name` is, after making it `value` if given."""
        path = self.release(sha) / "deploy" / "versions.env"
        if value is not None:
            path.write_text(re.sub(rf"(?m)^{name}=.*$", f"{name}={value}", path.read_text()))
        return re.search(rf"(?m)^{name}=(.*)$", path.read_text()).group(1)

    def append(self, sha, name, text):
        with open(self.release(sha) / "deploy" / name, "a") as file:
            file.write(text)

    def end_left_behind(self, group):
        try:
            os.killpg(group, signal.SIGKILL)  # the group this test started, and only it
        except (ProcessLookupError, PermissionError):
            pass

    def up(self, unit):
        """There while the unit runs."""
        return self.folder / f"up-{unit}"

    def command(self, script):
        return ["bash", "-c", f'source "$T/stand-ins.sh"\n{script}']

    def bunny(self, script, **values):
        done = subprocess.run(
            self.command(script),
            env={**self.environment, **values},
            cwd=self.folder,
            capture_output=True,
            text=True,
            timeout=120,
        )
        done.output = done.stdout + done.stderr
        return done

    def look(self):
        answer = manage(self.data, "shell", "-v", "0", "--no-imports", "-c", LOOK)
        return tuple(int(word) for word in answer.split()[-2:])

    def calls(self):
        path = self.folder / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def current(self):
        return os.readlink(self.opt / "current").removeprefix("releases/")

    def starts_of_the_site(self):
        return [call for call in self.calls() if call.startswith("systemctl start")]

    def wal_bytes(self):
        wal = Path(f"{self.database}-wal")
        return wal.stat().st_size if wal.exists() else 0

    def assert_gone_back(self, done):
        self.assertIn("The old version is running again", done.output)
        self.assertEqual(self.current(), OLD)
        self.assertFalse(self.marker.exists(), "the note of the update is still there")
        self.assertEqual(self.look(), AS_BEFORE, done.output)

class BunnyTests(BunnyTestCase):
    def test_an_update_switches_to_the_new_version(self):
        done = self.bunny('main update "$NEW"')
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(self.current(), NEW)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.look(), AS_BEFORE)
        (copy,) = (self.data / "before-update").iterdir()
        self.assertEqual(copy.suffix, ".sqlite3")
        calls = self.calls()
        self.assertLess(
            calls.index("systemctl stop caddy.service bunnyarchives.service"),
            calls.index("systemctl start bunnyarchives.service"),
        )

    def keep_a_file(self) -> str:
        code = "from files import store; print(store.keep(b'made up notes'))"
        return manage(self.data, "shell", "-v", "0", "--no-imports", "-c", code).split()[-1]

    def read_file(self, file_id) -> str:
        code = f"from files import store; print(store.read('{file_id}').decode())"
        return manage(self.data, "shell", "-v", "0", "--no-imports", "-c", code).strip()

    def test_going_back_leaves_the_uploaded_files_as_they_are(self):
        kept = self.keep_a_file()
        done = self.bunny('main update "$NEW"', NEW_CHANGE=DIES)
        self.assertNotEqual(done.returncode, 0)
        self.assert_gone_back(done)
        self.assertEqual(self.read_file(kept), "made up notes")

    def test_an_update_of_a_server_from_before_files_makes_their_database(self):
        manage(
            self.data, "shell", "-v", "0", "--no-imports", "-c",
            "from django.db import connection\n"
            "connection.cursor().execute(\"DELETE FROM django_migrations WHERE app = 'files'\")",
        )
        for path in self.data.glob("bunnyarchives-files.sqlite3*"):
            path.unlink()
        done = self.bunny('main update "$NEW"')
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(self.read_file(self.keep_a_file()), "made up notes")

    def test_status_says_so_when_the_uploaded_files_database_is_missing(self):
        done = self.bunny("main status")
        self.assertNotIn("uploaded files", done.output)
        for path in self.data.glob("bunnyarchives-files.sqlite3*"):
            path.unlink()
        done = self.bunny("main status")
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("The database of uploaded files is missing", done.output)
        # A restore loses newer work, so it isn't for them to start by themselves.
        self.assertIn("Tell whoever writes the program before doing anything", done.output)
        self.assertNotIn("sudo bunny restore", done.output)

    def test_a_database_change_that_dies_is_undone_wal_and_all(self):
        done = self.bunny('main update "$NEW"', NEW_CHANGE=DIES)
        self.assertNotEqual(done.returncode, 0)
        self.assert_gone_back(done)

    def test_the_stand_in_change_does_leave_a_wal_that_would_replay(self):
        # So that the test above can fail: without bunny, putting only the file back is not enough.
        kept = self.folder / "kept"
        shutil.copy(self.database, kept)
        with self.assertRaises(AssertionError):
            manage(self.data, "shell", "-v", "0", "--no-imports", "-c", DIES)
        self.assertGreater(self.wal_bytes(), 0)
        shutil.copy(kept, self.database)
        Path(f"{self.database}-shm").unlink(missing_ok=True)
        self.assertEqual(self.look(), (1, 0))

    def test_a_new_version_that_does_not_answer_is_undone(self):
        (self.folder / f"answers-{NEW}").unlink()
        done = self.bunny('main update "$NEW"')
        self.assertNotEqual(done.returncode, 0)
        self.assert_gone_back(done)

    def test_what_going_back_says_reaches_the_screen_and_not_the_log(self):
        # A newer bash, as the server's, runs the exit trap with the failed command's own
        # ">>log" still in force. This Mac's bash doesn't, so it is put there by hand.
        inherited = (
            'eval "real_$(declare -f update_ended)"\n'
            'update_ended() { real_update_ended >>"$STATE/last-update.log" 2>&1; }\n'
        )
        done = self.bunny(inherited + 'main update "$NEW"', NEW_CHANGE=DIES)
        self.assertNotEqual(done.returncode, 0)
        self.assert_gone_back(done)
        log = (self.folder / "state" / "last-update.log").read_text()
        self.assertNotIn("The update failed", log)

    def test_an_update_says_if_the_web_server_is_not_answering(self):
        (self.folder / "web-down").touch()
        done = self.bunny('main update "$NEW"')
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("web server isn't answering", done.output)
        # The new version was accepted before the web server was started: nothing goes back.
        self.assertEqual(self.current(), NEW)
        self.assertFalse(self.marker.exists())

    def paused_update(self, output):
        process = subprocess.Popen(
            self.command('main update "$NEW"'),
            env={**self.environment, "NEW_CHANGE": PAUSES},
            cwd=self.folder,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # a process group of its own, as a session has
        )

        def end():
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()

        self.addCleanup(end)
        deadline = time.monotonic() + 60
        while not (self.data / "paused").exists():
            self.assertIsNone(process.poll(), "the update ended before it paused")
            self.assertLess(time.monotonic(), deadline, "the update never paused")
            time.sleep(0.05)
        return process

    def test_a_dropped_session_puts_the_old_version_back(self):
        process = self.paused_update(subprocess.PIPE)
        process.stdout.close()  # nobody is left to read what it prints
        os.killpg(process.pid, signal.SIGHUP)
        self.assertNotEqual(process.wait(timeout=60), 0)
        self.assertEqual(self.current(), OLD)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.look(), AS_BEFORE)

    def kill_an_update(self):
        with open(self.folder / "killed.log", "wb") as output:
            process = self.paused_update(output)
            os.killpg(process.pid, signal.SIGKILL)  # as a power cut: nothing gets to tidy up
            process.wait(timeout=30)
        self.assertTrue(self.marker.exists(), "nothing says that an update was cut off")
        self.assertGreater(self.wal_bytes(), 0)
        (self.folder / "calls").unlink()

    def test_a_killed_update_is_undone_before_the_site_starts(self):
        self.kill_an_update()
        done = self.bunny("main recover --before-start")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(self.current(), OLD)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.look(), AS_BEFORE)
        # It is systemd that then starts the site, which is waiting for this.
        self.assertNotIn("systemctl start bunnyarchives.service", self.calls())

    def test_a_killed_update_is_undone_by_the_next_command(self):
        for command in ("main status", "main manage check", "main tidy", "main backup"):
            with self.subTest(command):
                self.kill_an_update()
                done = self.bunny(command)
                self.assertEqual(done.returncode, 0, done.output)
                self.assertIn("The old version is running again", done.output)
                self.assertIn("systemctl start bunnyarchives.service", self.calls())
                self.assertEqual(self.current(), OLD)
                self.assertFalse(self.marker.exists())
                self.assertEqual(self.look(), AS_BEFORE)
                (self.data / "paused").unlink()
                (self.folder / "calls").unlink()

    def test_an_update_killed_alone_is_undone_though_its_database_change_runs_on(self):
        with open(self.folder / "killed.log", "wb") as output:
            process = self.paused_update(output)
            change = int((self.data / "paused").read_text())
            self.addCleanup(self.end_left_behind, process.pid)
            os.kill(process.pid, signal.SIGKILL)  # bunny alone: what it started goes on
            process.wait(timeout=30)
        os.kill(change, 0)  # it does go on
        done = self.bunny("main status")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("The old version is running again", done.output)
        self.assertEqual(self.look(), AS_BEFORE)
        with self.assertRaises(ProcessLookupError):
            for _ in range(100):  # until whoever adopted it has reaped it
                os.kill(change, 0)
                time.sleep(0.05)

    def test_a_note_that_cannot_be_acted_on_keeps_the_site_stopped(self):
        self.kill_an_update()
        note = self.marker.read_text()
        (copy,) = (self.data / "before-update").glob("*.sqlite3")
        whole = copy.read_bytes()
        current_link = self.current()

        def restore():
            self.marker.write_text(note)
            copy.write_bytes(whole)
            (self.opt / "releases" / OLD / ".complete").touch()

        breaks = {
            "the copy is missing": copy.unlink,
            "the copy is damaged": lambda: copy.write_bytes(whole[:-100]),
            "the note is garbled": lambda: self.marker.write_text("old=nonsense\n"),
            "the note is empty": lambda: self.marker.write_text(""),
            "the note names a file elsewhere": lambda: self.marker.write_text(
                note.replace("before-update/", "before-update/../")
            ),
            "the old version is gone": (self.opt / "releases" / OLD / ".complete").unlink,
        }
        database = self.database.read_bytes()
        wal = Path(f"{self.database}-wal").read_bytes()
        for what, make in breaks.items():
            for command in ("main recover --before-start", "main status", "main manage check",
                            'main update "$NEW"'):
                with self.subTest(what, command=command):
                    make()
                    done = self.bunny(command)
                    self.assertNotEqual(done.returncode, 0, done.output)
                    self.assertIn("kept stopped", done.output)
                    self.assertIn("sudo bunny recover", done.output)
                    self.assertTrue(self.marker.exists())
                    self.assertEqual(self.starts_of_the_site_itself(), [])
                    self.assertEqual(self.database.read_bytes(), database)
                    self.assertEqual(Path(f"{self.database}-wal").read_bytes(), wal)
                    self.assertEqual(self.current(), current_link)
                    restore()
        done = self.bunny("main recover")  # and once it is put right
        self.assertEqual(done.returncode, 0, done.output)
        self.assert_gone_back(done)

    def starts_of_the_site_itself(self):
        return [call for call in self.calls() if call == "systemctl start bunnyarchives.service"]

    def test_the_update_can_start_the_new_version_but_nobody_else_can(self):
        self.marker.write_text("being written\n")
        holding = 'take_update_lock || exit 9\n'
        other = 'bash -c \'source "$T/stand-ins.sh"; main recover --before-start\' 8>&- 9>&-'
        done = self.bunny(f"{holding}: >\"$RUN/may-start\"\n{other}")
        self.assertEqual(done.returncode, 0, done.output)
        # The permission that one left behind, had it been killed, is not the next one's.
        done = self.bunny(f"{holding}{other}")
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertEqual(self.marker.read_text(), "being written\n")

    def test_the_web_server_cannot_start_while_an_update_is_unfinished(self):
        # Nobody can write anything that going back would throw away.
        self.assertEqual(self.bunny("main may-serve").returncode, 0)
        self.marker.write_text("being written\n")
        done = self.bunny("main may-serve")
        self.assertEqual(done.returncode, 1, done.output)
        self.assertIn("not finished", done.output)
        unit = (settings.BASE_DIR / "deploy" / "systemd" / "caddy.service").read_text()
        self.assertIn("ExecStartPre=+/usr/local/sbin/bunny may-serve\n", unit)

    def test_recovering_under_a_running_site_stops_it_and_starts_it_again(self):
        self.kill_an_update()
        self.up("bunnyarchives.service").touch()  # never stopped: nothing restarted the machine
        done = self.bunny("main recover --before-start")
        self.assertEqual(done.returncode, 0, done.output)
        calls = self.calls()
        self.assertLess(
            calls.index("systemctl stop bunnyarchives.service"),
            calls.index("systemctl start --no-block bunnyarchives.service"),
        )
        self.assertEqual(self.look(), AS_BEFORE)

    def test_a_version_lacking_a_change_already_made_is_refused_before_the_site_stops(self):
        manage(
            self.data,
            "shell", "-v", "0", "--no-imports", "-c",
            "from django.db import connection\n"
            "from django.db.migrations.recorder import MigrationRecorder\n"
            "MigrationRecorder(connection).record_applied('core', '9999_from_later')",
        )
        done = self.bunny('main update "$NEW"')
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("database change", done.output)
        self.assertIn("core.9999_from_later", done.output)
        self.assertEqual([call for call in self.calls() if "stop" in call], [])
        self.assertEqual(self.current(), OLD)
        self.assertFalse((self.data / "before-update").exists())

    def test_refusals_stop_nothing(self):
        for what, commit, says in (
            ("not on main", OFF_MAIN, "not on main"),
            ("no such commit", "d" * 40, "no commit"),
            ("not a commit id", "main", "full commit id"),
        ):
            with self.subTest(what):
                done = self.bunny(f"main update {commit}")
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(says, done.output)
                self.assertEqual([call for call in self.calls() if "stop" in call], [])

    def test_a_missing_database_is_never_made(self):
        self.database.unlink()
        done = self.bunny('main update "$NEW"')
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("no database", done.output)
        self.assertFalse(self.database.exists())

    def test_a_copy_that_cannot_be_made_leaves_the_old_version_running(self):
        (self.data / "before-update").touch()  # a file where the folder should be
        done = self.bunny('main update "$NEW"')
        self.assertNotEqual(done.returncode, 0)
        self.assert_gone_back(done)

    def test_the_last_three_copies_are_kept(self):
        before = self.data / "before-update"
        before.mkdir()
        for number in range(5):
            old = before / f"2000010{number}T000000-old.sqlite3"
            old.touch()
            os.utime(old, (number, number))
        (before / ".x.sqlite3.copying-left").mkdir()
        done = self.bunny('main update "$NEW"')
        self.assertEqual(done.returncode, 0, done.output)
        kept = sorted(path.name for path in before.iterdir())
        self.assertEqual(len(kept), 3, kept)
        self.assertEqual(kept[:2], ["20000103T000000-old.sqlite3", "20000104T000000-old.sqlite3"])

    # -- the copies from before updates, which the daily tidy deletes after 30 days

    def test_the_tidy_deletes_a_copy_that_an_update_made_long_ago(self):
        done = self.bunny(LONG_AGO + 'main update "$NEW"')
        self.assertEqual(done.returncode, 0, done.output)
        (copy,) = (self.data / "before-update").iterdir()
        done = self.bunny("main tidy")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertFalse(copy.exists(), done.output)

    def old_copy(self):
        before = self.data / "before-update"
        before.mkdir()
        copy = before / "20260101T000000.000000001Z-aaaaaaaaaaaa.sqlite3"
        copy.write_bytes(b"not a database, so it can't be put back")
        return copy

    def test_the_tidy_never_deletes_the_copy_an_unfinished_update_needs(self):
        copy = self.old_copy()
        done = self.bunny(f'write_marker "$OLD" "$NEW" "$DATA/before-update/{copy.name}"')
        self.assertEqual(done.returncode, 0, done.output)
        done = self.bunny("main tidy")
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertTrue(copy.exists(), done.output)
        # The same while another bunny has the update lock, so that this one doesn't try to
        # undo the update itself.
        done = self.bunny(
            "take_update_lock || exit 9\n"
            "bash -c 'source \"$T/stand-ins.sh\"; main tidy' 8>&-"
        )
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("An update was cut off", done.output)
        self.assertTrue(copy.exists(), done.output)
        self.assertTrue(self.marker.exists())

    def test_nothing_is_tidied_while_the_clock_is_not_synchronised(self):
        copy = self.old_copy()
        unsynchronised = "timedatectl() { echo no; }\n"
        done = self.bunny(unsynchronised + "main tidy")
        self.assertIn("clock isn't synchronised", done.output)
        self.assertTrue(copy.exists(), done.output)
        # Run as one of the site's commands, it would not be asked.
        done = self.bunny(unsynchronised + "main manage tidy")
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("sudo bunny tidy", done.output)
        self.assertTrue(copy.exists(), done.output)

    def test_the_tidy_deletes_what_a_copy_that_was_cut_off_left(self):
        before = self.data / "before-update"
        before.mkdir()
        target = before / "20260101T000000.000000001Z-aaaaaaaaaaaa.sqlite3"
        # The copy itself, stopped before it is put in place or cleared away.
        manage(
            self.data, "shell", "-v", "0", "--no-imports", "-c",
            "from unittest import mock\n"
            "from operations.copy import copy_database\n"
            "with mock.patch('operations.copy._put_in_place'), mock.patch('shutil.rmtree'):\n"
            f"    copy_database({str(target)!r})\n",
        )
        (left,) = before.iterdir()
        self.assertTrue((left / "copy.sqlite3").is_file())
        done = self.bunny("main tidy")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertFalse(left.exists(), done.output)

    def test_the_tidy_keeps_the_copies_while_the_database_is_damaged(self):
        copy = self.old_copy()
        data = bytearray(self.database.read_bytes())
        data[-4096:] = bytes([0xA5]) * 4096  # its last page, overwritten
        self.database.write_bytes(data)
        done = self.bunny("main tidy")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertTrue(copy.exists(), done.output)
        self.assertIn("Nothing was deleted", done.output)
        self.assertIn("tell whoever writes the program", done.output)

    def test_the_usage_message_names_the_tidy(self):
        done = self.bunny("main no-such-command")
        self.assertEqual(done.returncode, 2, done.output)
        self.assertIn("| tidy", done.output)

    def test_nothing_else_runs_during_an_update(self):
        holding = "take_update_lock && take_data_lock -x 0 || exit 9\n"

        def other(command):
            script = f'source "$T/stand-ins.sh"; {command}'
            return self.bunny(f"{holding}bash -c '{script}' 8>&- 9>&-")

        done = other('main update "$NEW"')
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("already", done.output)
        for command in ("main manage check", "main tidy"):
            with self.subTest(command):
                done = other(command)
                self.assertNotEqual(done.returncode, 0, done.output)
                self.assertIn("update", done.output)
        self.assertEqual(self.current(), OLD)
        self.assertEqual(self.calls(), [])

    # -- what an update brings with it: units, bunny, Caddy and restic

    def newer_everything(self):
        self.append(NEW, "systemd/caddy.service", "# the newer unit\n")
        self.append(NEW, "bunny", "# the newer bunny\n")
        self.pin(NEW, "CADDY_LINUX_ARM64_SHA256", "1" * 64)
        self.pin(NEW, "RESTIC_LINUX_ARM64_SHA256", "2" * 64)

    def test_an_update_installs_the_new_units_bunny_and_programs(self):
        self.newer_everything()
        done = self.bunny('main update "$NEW"')
        self.assertEqual(done.returncode, 0, done.output)
        self.assertNotIn("couldn't be installed", done.output)
        self.assertIn("the newer unit", (self.folder / "loaded" / "caddy.service").read_text())
        self.assertIn("the newer bunny", (self.folder / "sbin" / "bunny").read_text())
        for name, sum in (("caddy", "1" * 64), ("restic", "2" * 64)):
            self.assertEqual(
                (self.folder / "bin" / name).resolve(), self.program(name, sum), name
            )
        for timer in (
            "bunnyarchives-backup.timer",
            "bunnyarchives-health.timer",
            "bunnyarchives-tidy.timer",
            "bunnyarchives-keys-retry.timer",
            "bunnyarchives-removals.timer",
            "bunnyarchives-mail.timer",
        ):
            self.assertIn(f"systemctl enable --quiet --now {timer}", self.calls())

    def test_a_failed_update_puts_the_old_units_back_and_keeps_the_old_programs(self):
        self.newer_everything()
        (self.folder / f"answers-{NEW}").unlink()
        done = self.bunny('main update "$NEW"')
        self.assertNotEqual(done.returncode, 0)
        self.assert_gone_back(done)
        self.assertNotIn("the newer unit", (self.folder / "loaded" / "caddy.service").read_text())
        self.assertNotIn("the newer bunny", (self.folder / "sbin" / "bunny").read_text())
        self.assertEqual(
            (self.folder / "bin" / "caddy").resolve(),
            self.program("caddy", self.pin(OLD, "CADDY_LINUX_ARM64_SHA256")),
        )

    def test_extras_that_cannot_be_installed_leave_the_new_version_open(self):
        self.append(NEW, "bunny", 'settle() { die "No room."; }\n')
        done = self.bunny('main update "$NEW"')
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("couldn't be installed", done.output)
        self.assertIn(f"install.sh {NEW} bunny.example.test", done.output)
        self.assertIn(f"Updated to {NEW}", done.output)
        self.assertEqual(self.current(), NEW)
        self.assertFalse(self.marker.exists())

    def test_everything_is_downloaded_before_the_site_stops(self):
        self.newer_everything()
        done = self.bunny('main update "$NEW"')
        self.assertEqual(done.returncode, 0, done.output)
        calls = self.calls()
        downloads = [at for at, call in enumerate(calls) if call.startswith("download")]
        self.assertEqual(len(downloads), 2, calls)
        self.assertLess(max(downloads), calls.index(
            "systemctl stop caddy.service bunnyarchives.service"
        ))

    def test_the_new_caddy_checks_the_new_settings_before_the_site_stops(self):
        self.pin(NEW, "CADDY_LINUX_ARM64_SHA256", REFUSES)
        done = self.bunny('main update "$NEW"')
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertEqual([call for call in self.calls() if "stop" in call], [])
        self.assertEqual(self.current(), OLD)
        self.assertIn(
            f"{self.program('caddy', REFUSES)} validate",
            (self.folder / "caddy-calls").read_text(),
        )

    def test_a_new_caddy_that_does_not_answer_gives_way_to_the_one_before(self):
        self.pin(NEW, "CADDY_LINUX_ARM64_SHA256", MUTE)
        before = (self.folder / "bin" / "caddy").resolve()
        done = self.bunny('main update "$NEW"')
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("the Caddy from before", done.output)
        self.assertEqual((self.folder / "bin" / "caddy").resolve(), before)
        self.assertEqual(self.current(), NEW)
        self.assertIn("systemctl restart caddy.service", self.calls())

    def test_a_download_is_given_up_on(self):
        done = self.bunny(
            'curl() { echo "$*" >"$T/curl"; return 7; }\n'
            'real_download https://example.test/x 00 "$T/x"'
        )
        self.assertNotEqual(done.returncode, 0)
        arguments = (self.folder / "curl").read_text()
        for option in ("--connect-timeout", "--max-time", "--speed-limit", "--speed-time"):
            self.assertIn(option, arguments)

    # -- the disk

    def test_an_update_is_refused_without_room_to_go_back(self):
        done = self.bunny('free_bytes() { echo 1000; }\nmain update "$NEW"')
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("enough free disk space", done.output)
        self.assertEqual([call for call in self.calls() if "stop" in call], [])
        self.assertEqual(self.current(), OLD)

    def test_going_back_works_when_the_change_filled_the_disk(self):
        # Room is set aside before the change. A full disk is modelled: nothing can be copied
        # until that room is given back.
        full = (
            'eval "real_$(declare -f as_bunny)"\n'
            "as_bunny() {\n"
            '    if [[ $1 == cp && -e $STATE/reserve ]]; then echo "No space left" >&2; return 1; fi\n'
            '    real_as_bunny "$@"\n'
            "}\n"
        )
        note_the_reserve = (
            "import os\nfrom pathlib import Path\n"
            "state = Path(os.environ['BUNNY_DATA_DIR']).parent / 'state'\n"
            "size = (state / 'reserve').stat().st_size\n"
            "(state.parent / 'reserve-size').write_text(str(size))\n"
        )
        size = self.database.stat().st_size
        done = self.bunny(full + 'main update "$NEW"', NEW_CHANGE=note_the_reserve + DIES)
        self.assertNotEqual(done.returncode, 0)
        self.assert_gone_back(done)
        self.assertGreater(int((self.folder / "reserve-size").read_text()), size)
        self.assertFalse((self.folder / "state" / "reserve").exists())

    def test_versions_that_nothing_uses_are_removed(self):
        for sha in ("d" * 40, "e" * 40):
            self.make_release(sha)
        (self.opt / "releases" / "notes").mkdir()  # not a version: not bunny's to remove
        done = self.bunny('main update "$NEW"')
        self.assertEqual(done.returncode, 0, done.output)
        kept = sorted(path.name for path in (self.opt / "releases").iterdir())
        self.assertEqual(kept, sorted([OLD, NEW, "notes"]))
        self.assertFalse((self.folder / "state" / "reserve").exists())

    def test_a_recovery_cut_off_before_systemd_reloads_is_finished_by_the_next(self):
        self.append(NEW, "systemd/caddy.service", "# the newer unit\n")
        (self.folder / f"answers-{NEW}").unlink()
        # Killed the second time systemd is to be told to look again: the old units are
        # written back by then, and that is as far as it gets.
        killed = (
            'eval "real_$(declare -f systemctl)"\n'
            "systemctl() {\n"
            "    if [[ $1 == daemon-reload ]]; then\n"
            "        [[ ! -e $T/reloaded-once ]] || kill -KILL $$\n"
            '        : >"$T/reloaded-once"\n'
            "    fi\n"
            '    real_systemctl "$@"\n'
            "}\n"
        )
        done = self.bunny(killed + 'main update "$NEW"')
        self.assertEqual(done.returncode, -signal.SIGKILL, done.output)
        self.assertTrue(self.marker.exists())
        self.assertNotIn("the newer unit", (self.folder / "units" / "caddy.service").read_text())
        self.assertIn("the newer unit", (self.folder / "loaded" / "caddy.service").read_text())
        done = self.bunny("main recover")
        self.assertNotIn("the newer unit", (self.folder / "loaded" / "caddy.service").read_text())
        self.assertEqual(done.returncode, 0, done.output)
        self.assert_gone_back(done)

    # -- starting and stopping

    def test_nothing_may_start_the_site_once_going_back_begins(self):
        (self.folder / f"answers-{NEW}").unlink()
        done = self.bunny('main update "$NEW"')
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse((self.folder / "stopped-while-permitted").exists(), done.output)

    def test_the_permission_to_start_is_gone_before_a_copy_is_put_back(self):
        self.kill_an_update()
        done = self.bunny(
            'eval "real_$(declare -f restore)"\n'
            "restore() {\n"
            '    [[ ! -e $RUN/may-start ]] || : >"$T/permitted-during-restore"\n'
            '    real_restore "$@"\n'
            "}\n"
            'take_update_lock && take_data_lock -x 0 && : >"$RUN/may-start"\n'
            "recover_now"
        )
        self.assertEqual(done.returncode, 0, done.output)
        self.assertFalse((self.folder / "permitted-during-restore").exists())

    def test_the_web_server_is_stopped_again_once_the_note_is_written(self):
        done = self.bunny('main update "$NEW"')
        self.assertEqual(done.returncode, 0, done.output)
        self.assertTrue((self.folder / "caddy-stopped-after-note").exists())

    def test_a_web_server_that_cannot_be_started_is_said(self):
        (self.folder / "caddy-will-not-start").touch()
        done = self.bunny('main update "$NEW"')
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("web server isn't answering", done.output)

    def test_one_answer_is_not_enough_to_accept_a_version(self):
        once = (
            'eval "real_$(declare -f site_answers)"\n'
            "site_answers() {\n"
            '    [[ $(current_commit) == "$NEW" ]] || { real_site_answers; return; }\n'
            '    [[ ! -e $T/asked ]] || return 1\n'
            '    : >"$T/asked"\n'
            "}\n"
        )
        done = self.bunny(once + 'main update "$NEW"')
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assert_gone_back(done)

    def test_recovering_a_version_that_does_not_answer_is_not_a_success(self):
        for command in ("main recover", "main status"):
            with self.subTest(command):
                self.kill_an_update()
                (self.folder / f"answers-{OLD}").unlink()
                done = self.bunny(command)
                self.assertNotEqual(done.returncode, 0, done.output)
                self.assertIn("doesn't answer", done.output)
                self.assertFalse(self.marker.exists())
                (self.folder / f"answers-{OLD}").touch()
                (self.data / "paused").unlink()

    # -- a command that is interrupted, or killed, after the note has gone

    def paused_recovery(self):
        """A recovery held as it waits for the old version: the note is gone, Caddy stopped."""
        hold = (
            'eval "real_$(declare -f site_answers)"\n'
            "site_answers() {\n"
            '    : >"$T/waiting"\n'
            "    until [[ -e $T/go-on ]]; do sleep 0.05; done\n"
            "    real_site_answers\n"
            "}\n"
        )
        with open(self.folder / "recovery.log", "wb") as output:
            process = subprocess.Popen(
                self.command(hold + "main recover"),
                env=self.environment,
                cwd=self.folder,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        self.addCleanup(self.end_left_behind, process.pid)
        deadline = time.monotonic() + 60
        while not (self.folder / "waiting").exists():
            self.assertIsNone(process.poll(), (self.folder / "recovery.log").read_text())
            self.assertLess(time.monotonic(), deadline, "the recovery never got to waiting")
            time.sleep(0.05)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.up("caddy.service").exists())
        return process

    def test_an_interrupted_recovery_still_opens_the_site(self):
        for name in ("SIGINT", "SIGHUP", "SIGTERM"):
            with self.subTest(name):
                for left in ("waiting", "go-on", "data/paused"):
                    (self.folder / left).unlink(missing_ok=True)
                self.kill_an_update()
                process = self.paused_recovery()
                os.killpg(process.pid, getattr(signal, name))
                time.sleep(0.3)
                (self.folder / "go-on").touch()
                log = self.folder / "recovery.log"
                self.assertEqual(process.wait(timeout=60), 0, log.read_text())
                self.assertTrue(self.up("caddy.service").exists(), log.read_text())

    def test_recover_opens_a_site_that_a_killed_recovery_left_closed(self):
        self.kill_an_update()
        process = self.paused_recovery()
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=30)
        done = self.bunny("main recover")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertTrue(self.up("caddy.service").exists(), done.output)
        self.assertTrue(self.up("bunnyarchives.service").exists(), done.output)

    def test_recover_with_nothing_to_undo_starts_what_is_stopped(self):
        for unit in ("bunnyarchives.service", "caddy.service"):
            self.up(unit).unlink()
        done = self.bunny("main recover")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertTrue(self.up("caddy.service").exists(), done.output)
        self.assertTrue(self.up("bunnyarchives.service").exists(), done.output)

    def test_recover_starts_nothing_during_an_update_or_from_inside_a_unit(self):
        holding = "take_update_lock || exit 9\n"
        other = 'bash -c \'source "$T/stand-ins.sh"; main recover\' 8>&- 9>&-'
        done = self.bunny(holding + other)
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("An update is running", done.output)
        self.assertEqual(self.calls(), [])
        # The unit's own run of it is part of starting them: asking again would wait on itself.
        done = self.bunny("main recover --before-start")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(self.calls(), [])

    def test_status_says_to_recover_when_something_is_stopped(self):
        done = self.bunny("main status")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertNotIn("sudo bunny", done.output)
        for unit in ("bunnyarchives.service", "caddy.service"):
            with self.subTest(unit):
                self.up(unit).unlink()
                done = self.bunny("main status")
                self.assertNotEqual(done.returncode, 0, done.output)
                self.assertIn("sudo bunny recover", done.output)
                # But not while an update has them stopped.
                other = 'bash -c \'source "$T/stand-ins.sh"; main status\' 8>&- 9>&-'
                done = self.bunny("take_update_lock || exit 9\n" + other)
                self.assertEqual(done.returncode, 0, done.output)
                self.assertIn("An update is running", done.output)
                self.assertNotIn("sudo bunny", done.output)
                self.up(unit).touch()

    # -- an update killed after the new version was accepted

    def killed_before_the_extras(self):
        done = self.bunny('run_settle() { kill -KILL $$; }\nmain update "$NEW"')
        self.assertEqual(done.returncode, -signal.SIGKILL, done.output)
        self.assertEqual(self.current(), NEW)
        self.assertFalse(self.marker.exists())

    def test_updating_to_the_version_in_use_installs_what_a_killed_update_did_not(self):
        self.newer_everything()
        self.killed_before_the_extras()
        done = self.bunny("main status")
        self.assertIn(f"sudo bunny update {NEW}", done.output)
        done = self.bunny('main update "$NEW"')
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("the newer bunny", (self.folder / "sbin" / "bunny").read_text())
        for name, sum in (("caddy", "1" * 64), ("restic", "2" * 64)):
            self.assertEqual((self.folder / "bin" / name).resolve(), self.program(name, sum))
        self.assertTrue(self.up("caddy.service").exists())
        done = self.bunny("main status")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertNotIn("sudo bunny", done.output)

    def test_status_says_so_when_only_a_program_was_left_behind(self):
        self.pin(NEW, "CADDY_LINUX_ARM64_SHA256", "1" * 64)
        self.killed_before_the_extras()
        done = self.bunny("main status")
        self.assertIn(f"sudo bunny update {NEW}", done.output)

    # -- the machine's own updates, and old versions

    def test_an_update_waits_for_the_machines_own_upgrade(self):
        for state in ("activating", "active"):
            with self.subTest(state):
                (self.folder / "upgrading").write_text(state + "\n")
                done = self.bunny('main update "$NEW"')
                self.assertNotEqual(done.returncode, 0, done.output)
                self.assertIn("in a few minutes", done.output)
                self.assertEqual([call for call in self.calls() if " stop " in call], [])
                self.assertEqual(self.current(), OLD)

    def test_a_version_half_removed_is_not_taken_for_a_whole_one(self):
        done = self.bunny(
            'rm() { if [[ $1 == -rf ]]; then return 1; fi; command rm "$@"; }\n'
            'prune_releases "$OLD"'
        )
        self.assertTrue(self.release(NEW).exists(), done.output)
        self.assertFalse((self.release(NEW) / ".complete").exists())
        self.assertTrue((self.release(OLD) / ".complete").exists())

    # -- what is said, and who may say it

    def test_without_sudo_it_does_not_claim_that_nothing_needed_doing(self):
        done = subprocess.run(
            ["bash", str(BUNNY), "recover"],
            env=self.environment, cwd=self.folder, capture_output=True, text=True, timeout=60,
        )
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn("sudo bunny recover", done.stdout + done.stderr)

    def test_failed_tries_do_not_push_out_the_copies_from_before_good_updates(self):
        before = self.data / "before-update"
        before.mkdir()
        good = ["20000101T000000-old.sqlite3", "20000102T000000-old.sqlite3"]
        for number, name in enumerate(good):
            (before / name).touch()
            os.utime(before / name, (number, number))
        (self.folder / f"answers-{NEW}").unlink()
        for _ in range(3):
            self.assert_gone_back(self.bunny('main update "$NEW"'))
        self.assertEqual(sorted(path.name for path in before.iterdir()), good)

    def test_a_command_leaves_no_history_of_what_was_typed(self):
        done = self.bunny(
            "main manage shell -v 0 --no-imports -c "
            "'import os; print(\"HOME\", os.environ[\"HOME\"], os.environ.get(\"PYTHON_HISTORY\"))'"
        )
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("HOME /nonexistent /dev/null", done.output)

    def test_a_missing_pin_is_named(self):
        done = self.bunny('value=$(pinned "$T/site.env" NOPE)\necho went on')
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("doesn't say NOPE", done.output)
        self.assertNotIn("went on", done.output)

    def test_missing_keys_are_not_called_only_a_damaged_copy(self):
        self.kill_an_update()
        done = self.bunny('KEYS=$T/no-keys.json\nmain recover')
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("or the keys are missing", done.output)

    def test_a_refusal_is_not_followed_by_the_log(self):
        done = self.bunny('main update "$OFF_MAIN"')
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("not on main", done.output)
        self.assertIn("The site was not stopped", done.output)
        self.assertNotIn("noise from fetching", done.output)
        self.assertNotIn("failed while", done.output)

    def test_a_setting_that_two_readers_would_read_differently_is_refused(self):
        path = self.folder / "site.env"
        good = path.read_text()
        for line in (
            'BUNNY_PORT="8000"', "  BUNNY_PORT=8000", "BUNNY_PORT= 8000", "BUNNY_PORT=8000 ",
            "BUNNY_PORT='8000'", "bunny_port=8000", "BUNNY_PORT=80\\",
        ):
            for command in ('main update "$NEW"', "main manage check", "main status"):
                with self.subTest(line, command=command):
                    path.write_text(f"{good}# a comment is fine\n\n{line}\n")
                    done = self.bunny(command)
                    self.assertNotEqual(done.returncode, 0, done.output)
                    self.assertIn("Line 7", done.output)
                    self.assertEqual(self.calls(), [])

    def test_the_keys_folder_is_roots(self):
        with open(self.folder / "site.env", "a") as file:
            file.write(f"BUNNY_TEST_KEYS_FILE={self.folder}/keys\n")
        done = self.bunny(
            'install() { echo "$*" >>"$T/installed"; }\nmv() { :; }\nKEYS=$T/keys-in-memory/keys.json\n'
            "main keys"
        )
        self.assertEqual(done.returncode, 0, done.output)
        folder, key = (self.folder / "installed").read_text().splitlines()
        self.assertEqual(folder, f"-d -m 750 -o root -g bunny {self.folder}/keys-in-memory")
        self.assertIn("-m 600 -o bunny -g bunny", key)

    def stand_in_python(self, then="exit 0"):
        """A Python that only notes how it was run, so that nothing here can reach AWS."""
        path = self.folder / "stand-in-python"
        path.write_text(
            f"#!/bin/sh\necho \"$*\" >'{self.folder}/ran'\nenv >'{self.folder}/ran-env'\n{then}\n"
        )
        path.chmod(0o755)
        with open(self.folder / "site.env", "a") as file:
            file.write("BUNNY_REGION=us-east-2\n")
        return (
            'release_python() { echo "$1/.venv/bin/python" >>"$T/python-of"; '
            'echo "$T/stand-in-python"; }\n'
            'install() { echo "$*" >>"$T/installed"; }\nKEYS=$T/keys-in-memory/keys.json\n'
        )

    def test_the_keys_are_fetched_with_the_python_of_the_version_in_use(self):
        stand_ins = self.stand_in_python()
        done = self.bunny(
            stand_ins + "main keys", AWS_ACCESS_KEY_ID="made-up", AWS_PROFILE="made-up"
        )
        self.assertEqual(done.returncode, 0, done.output)
        release = self.opt / "releases" / OLD
        self.assertEqual((self.folder / "python-of").read_text(), f"{release}/.venv/bin/python\n")
        self.assertEqual(
            (self.folder / "ran").read_text().strip(),
            f"-I {release}/deploy/fetch_keys.py {self.folder}/keys-in-memory/keys.json --owner bunny",
        )
        # The server signs in as itself: nothing that root's shell had is handed on.
        given = (self.folder / "ran-env").read_text().splitlines()
        self.assertIn("BUNNY_REGION=us-east-2", given)
        self.assertIn("HOME=/nonexistent", given)
        self.assertEqual([line for line in given if line.startswith("AWS_")], [])
        self.assertEqual(
            (self.folder / "installed").read_text(),
            f"-d -m 750 -o root -g bunny {self.folder}/keys-in-memory\n",
        )

    def test_keys_that_cannot_be_fetched_are_a_failure(self):
        done = self.bunny(self.stand_in_python(then="exit 1") + "main keys")
        self.assertNotEqual(done.returncode, 0, done.output)

    # -- the keys couldn't be fetched at a start, so the site and the web server didn't start

    def stopped(self):
        for unit in ("bunnyarchives.service", "caddy.service"):
            self.up(unit).unlink()

    def keys_failed(self):
        (self.folder / "failed-bunnyarchives-keys.service").touch()

    def test_a_start_that_failed_for_want_of_the_keys_is_tried_again(self):
        self.stopped()
        self.keys_failed()
        done = self.bunny("main retry-keys")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(
            self.starts_of_the_site(),
            ["systemctl start --no-block bunnyarchives.service caddy.service"],
        )

    def test_a_site_stopped_for_any_other_reason_stays_stopped(self):
        self.stopped()
        done = self.bunny("main retry-keys")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(self.starts_of_the_site(), [])

    def test_nothing_is_tried_again_during_an_update(self):
        self.stopped()
        self.keys_failed()
        other = 'bash -c \'source "$T/stand-ins.sh"; main retry-keys\' 8>&- 9>&-'
        done = self.bunny("take_update_lock || exit 9\n" + other)
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(self.starts_of_the_site(), [])

    def test_a_timer_does_the_trying_again_and_the_keys_unit_does_not(self):
        def unit(name):
            text = (settings.BASE_DIR / "deploy" / "systemd" / name).read_text()
            return [line for line in text.splitlines() if not line.startswith("#")]

        timer = unit("bunnyarchives-keys-retry.timer")
        for line in ("OnBootSec=5min", "OnUnitActiveSec=5min", "WantedBy=timers.target"):
            self.assertIn(line, timer)
        service = unit("bunnyarchives-keys-retry.service")
        self.assertIn("ExecStart=/usr/local/sbin/bunny retry-keys", service)
        # It mustn't need the keys itself, or it couldn't run when they can't be had.
        self.assertFalse([line for line in service if "bunnyarchives-keys.service" in line])
        # "bunny recover" ignores Ctrl+C while it waits for this unit: it must come to an end.
        keys_unit = unit("bunnyarchives-keys.service")
        self.assertFalse([line for line in keys_unit if line.startswith("Restart")])

    def test_the_keys_wait_for_the_network(self):
        unit = (settings.BASE_DIR / "deploy" / "systemd" / "bunnyarchives-keys.service").read_text()
        self.assertIn("After=network-online.target\n", unit)
        self.assertIn("Wants=network-online.target\n", unit)


class BackupTests(BunnyTestCase):
    """"bunny backup", and the backup before an update, with the real restic and a folder in
    place of S3. Needs restic on PATH, or is skipped, unless BUNNY_NEED_TOOLS=1.
    """

    @classmethod
    def setUpClass(cls):
        if not RESTIC:
            if os.environ.get("BUNNY_NEED_TOOLS") == "1":
                raise AssertionError("BUNNY_NEED_TOOLS=1, but restic isn't on PATH.")
            raise unittest.SkipTest("restic isn't installed")
        super().setUpClass()

    def setUp(self):
        super().setUp()
        self.storage = self.folder / "storage"
        self.restic_first("")
        self.setting(f"BUNNY_BACKUPS={self.storage}")

    def setting(self, line):
        with open(self.folder / "site.env", "a") as file:
            file.write(f"{line}\n")

    def restic_first(self, script):
        """What bunny's restic is from now on: `script`, then the real one."""
        program = self.program("restic", self.pin(OLD, "RESTIC_LINUX_ARM64_SHA256"))
        program.write_text(f"#!/bin/sh\n{script}\nexec '{RESTIC}' \"$@\"\n")
        program.chmod(0o755)

    def stored_backups(self):
        return list(self.storage.glob("*/snapshots/*"))

    def test_bunny_backup_makes_one(self):
        done = self.bunny("main backup")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("Backed up", done.output)
        self.assertEqual(len(self.stored_backups()), 1)
        self.assertEqual(self.look(), AS_BEFORE)

    def test_the_database_is_let_go_of_while_the_copy_is_sent(self):
        # So that an update, which may be what a stuck backup needs, isn't kept waiting.
        look = (
            "import fcntl, sys\n"
            'file = open(sys.argv[1], "a")\n'
            "try:\n"
            "    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            '    print("free")\n'
            "except BlockingIOError:\n"
            '    print("held")\n'
        )
        (self.folder / "look.py").write_text(look)
        self.restic_first(
            f"'{sys.executable}' -I '{self.folder}/look.py' '{self.folder}/run/data.lock' "
            f">>'{self.folder}/seen'"
        )
        done = self.bunny("main backup")
        self.assertEqual(done.returncode, 0, done.output)
        seen = (self.folder / "seen").read_text().split()
        self.assertGreater(len(seen), 2)
        self.assertEqual(set(seen), {"free"})

    def test_a_backup_waits_while_an_update_has_the_data(self):
        other = 'bash -c \'source "$T/stand-ins.sh"; BACKUP_WAIT_SECONDS=%s; main backup\' 9>&-'
        holding = "take_data_lock -x 0 || exit 9\n"
        done = self.bunny(holding + other % 1)
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("no backup was made", done.output)
        self.assertEqual(self.stored_backups(), [])
        done = self.bunny(
            f"{holding}{other % 60} &\nsleep 2\n"
            'find "$T" -path "*/snapshots/*" | wc -l >"$T/stored-meanwhile"\n'
            "release_locks\nwait $!"
        )
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("An update is running", done.output)
        self.assertEqual((self.folder / "stored-meanwhile").read_text().strip(), "0")
        self.assertEqual(len(self.stored_backups()), 1)

    def test_an_update_makes_one_before_it_stops_the_site(self):
        done = self.bunny('main update "$NEW"')
        self.assertEqual(done.returncode, 0, done.output)
        self.assertLess(
            done.output.index("Backed up"), done.output.index("Stopping the site"), done.output
        )
        self.assertEqual(len(self.stored_backups()), 1)
        self.assertNotIn("WARNING", done.output)

    def test_an_update_whose_backup_fails_says_so_loudly_and_goes_on(self):
        for what, break_it, why in (
            ("restic fails", lambda: self.restic_first('echo "no room" >&2; exit 1'), "no room"),
            ("a wrong setting", lambda: self.setting("BUNNY_BACKUPS=daily"), "full path"),
        ):
            with self.subTest(what):
                break_it()
                done = self.bunny('main update "$NEW"')
                self.assertEqual(done.returncode, 0, done.output)
                self.assertIn("WARNING: THE BACKUP BEFORE THIS UPDATE FAILED", done.output)
                self.assertIn(why, done.output)
                self.assertIn("sudo bunny backup", done.output)
                self.assertIn(f"Updated to {NEW}", done.output)
                self.assertEqual(self.current(), NEW)
                self.assertFalse(self.marker.exists())
                self.assertEqual(self.look(), AS_BEFORE)
                (self.opt / "current").unlink()
                (self.opt / "current").symlink_to(f"releases/{OLD}")

    def test_an_update_does_not_wait_long_for_a_backup(self):
        # The backup hangs for twice as long as the update is waited for, which is itself many
        # times what an update takes: being on a busy computer doesn't fail this, but a limit that
        # doesn't work does.
        self.restic_first("exec sleep 600")
        log = self.folder / "update.log"
        with open(log, "wb") as output:
            process = subprocess.Popen(
                self.command('UPDATE_BACKUP_SECONDS=3\nmain update "$NEW"'),
                env=self.environment,
                cwd=self.folder,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,  # so that all it started can be ended
            )
        self.addCleanup(process.wait, timeout=30)  # runs second, as cleanups run last first
        self.addCleanup(self.end_left_behind, process.pid)
        try:
            process.wait(timeout=300)
        except subprocess.TimeoutExpired:
            self.fail(f"the update is still waiting for the backup:\n{log.read_text()}")
        said = log.read_text()
        self.assertEqual(process.returncode, 0, said)
        self.assertIn("WARNING: THE BACKUP BEFORE THIS UPDATE FAILED", said)
        self.assertIn("Gave up waiting for restic", said)
        self.assertEqual(self.current(), NEW)

    def test_an_update_where_there_are_no_backups_raises_no_alarm(self):
        self.setting("BUNNY_BACKUPS=")
        done = self.bunny('main update "$NEW"')
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("aren't set up", done.output)
        self.assertNotIn("WARNING", done.output)
        self.assertFalse(self.storage.exists())

    def test_a_site_nobody_has_set_up_is_not_backed_up_and_raises_no_alarm(self):
        manage(
            self.data, "shell", "-v", "0", "--no-imports", "-c",
            "from django.db import connection\n"
            "connection.cursor().execute('DELETE FROM first_run_setupstate')",
        )
        for command in ("main backup", 'main update "$NEW"'):
            with self.subTest(command):
                done = self.bunny(command)
                self.assertEqual(done.returncode, 0, done.output)
                self.assertIn("isn't set up yet", done.output)
                self.assertNotIn("Backed up", done.output)
                self.assertNotIn("WARNING", done.output)
                self.assertFalse(self.storage.exists())

    def in_storage(self):
        return {
            path: path.read_bytes() if path.is_file() else None
            for path in self.storage.rglob("*")
        }

    def another_servers_backup(self):
        done = self.bunny("main backup")
        self.assertEqual(done.returncode, 0, done.output)
        shutil.rmtree(self.data / "backup")  # as on a server built again: nothing of its own
        return self.in_storage()

    def test_nothing_is_written_over_another_servers_backups(self):
        stored = self.another_servers_backup()
        done = self.bunny("main backup")
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("nothing was written", done.output)
        self.assertIn("sudo bunny backup --confirm", done.output)
        # Nor does the one before an update, which goes on.
        done = self.bunny('main update "$NEW"')
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("WARNING: THE BACKUP BEFORE THIS UPDATE FAILED", done.output)
        self.assertIn("nothing was written", done.output)
        self.assertEqual(self.in_storage(), stored)

    def test_confirming_takes_the_typed_words(self):
        stored = self.another_servers_backup()
        for typed in ("</dev/null", "<<<yes"):
            done = self.bunny(f"main backup --confirm {typed}")
            self.assertNotEqual(done.returncode, 0, done.output)
            self.assertIn("Nothing was confirmed", done.output)
            self.assertEqual(self.in_storage(), stored)
        done = self.bunny("main backup --confirm <<<'back up here'")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("Backed up", done.output)
        self.assertEqual(len(self.stored_backups()), 2)
        done = self.bunny("main backup </dev/null")
        self.assertEqual(done.returncode, 0, done.output)

    def test_an_update_is_not_held_up_while_confirm_waits_for_the_words(self):
        self.another_servers_backup()
        done = self.bunny(
            'mkfifo "$T/typed"\n'
            'main backup --confirm <"$T/typed" >"$T/said" 2>&1 &\n'
            "waiting=$!\n"
            'exec 5>"$T/typed"\n'
            'for _ in {1..600}; do grep -qs "to confirm" "$T/said" && break; sleep 0.1; done\n'
            "updated=0 confirmed=0\n"
            'bash -c \'source "$T/stand-ins.sh"; LOCK_SECONDS=2; main update "$NEW"\' 5>&- '
            "|| updated=$?\n"
            "echo 'back up here' >&5\n"
            "exec 5>&-\n"
            "wait $waiting || confirmed=$?\n"
            'cat "$T/said"\n'
            'echo "updated=$updated confirmed=$confirmed"'
        )
        self.assertIn("updated=0 confirmed=0", done.output)
        self.assertIn("Backed up", (self.folder / "said").read_text())
        self.assertEqual(self.current(), NEW)

    def test_status_says_why_there_is_no_good_backup(self):
        self.another_servers_backup()
        self.assertNotEqual(self.bunny("main backup").returncode, 0)
        self.restic_first("exit 1")  # status asks nothing of the storage
        done = self.bunny("main status")
        self.assertEqual(done.returncode, 0, done.output)
        for part in ("Last good backup: none yet", "nothing was written", "backup --confirm"):
            self.assertIn(part, done.output)

    def test_backup_takes_nothing_but_confirm(self):
        done = self.bunny("main backup --yes")
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("sudo bunny backup --confirm", done.output)
        self.assertEqual(self.stored_backups(), [])

    def test_status_says_when_the_last_good_backup_was(self):
        done = self.bunny("main status")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("Last good backup: none yet", done.output)
        self.assertEqual(self.bunny("main backup").returncode, 0)
        done = self.bunny("main status")
        self.assertRegex(done.output, r"Last good backup: \d{4}-\d\d-\d\d \d\d:\d\d UTC")
        # And it goes on saying the rest if that can't be found out.
        self.setting("BUNNY_BACKUPS=daily")
        done = self.bunny("main status")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("Answers: yes", done.output)
        self.assertIn("Last good backup: couldn't be found out", done.output)


# For the restore tests: an account, a Role to take a tag out of once it has been backed up,
# the taking out, and what there is now.
A_ROLE = """
from core.models import Role
from core.save import SYSTEM, Create, save
from people.models import Person
save(Create(Person(email="made-up@example.org")), by=SYSTEM)
save(Create(Role(name="Made Up", tags=["Committer", "LetterReader"])), by=SYSTEM)
"""
TAKE_A_TAG_OUT = """
from django.db import connection
from core.models import Role
from core.save import SYSTEM, Update, save, versions
role = Role.objects.get(name="Made Up")
save(Update(role, {"tags": ["LetterReader"]}, versions(role)), by=SYSTEM)
connection.cursor().execute("UPDATE ledger SET amount = 1")
"""
LOOK_AT_THE_ROLE = """
from core.models import Role
print("TAGS", ",".join(Role.objects.get(name="Made Up").tags))
"""


class RestoreTests(BunnyTestCase):
    """"bunny restore" and "bunny open", with the real restic, and folders in place of S3.
    Needs restic on PATH, or is skipped, unless BUNNY_NEED_TOOLS=1.
    """

    @classmethod
    def setUpClass(cls):
        if not RESTIC:
            if os.environ.get("BUNNY_NEED_TOOLS") == "1":
                raise AssertionError("BUNNY_NEED_TOOLS=1, but restic isn't on PATH.")
            raise unittest.SkipTest("restic isn't installed")
        super().setUpClass()

    setting = BackupTests.setting
    restic_first = BackupTests.restic_first
    stored_backups = BackupTests.stored_backups

    def setUp(self):
        super().setUp()
        self.storage = self.folder / "storage"
        self.removals = self.folder / "removals"
        self.removals.mkdir()
        self.restic_first("")
        self.setting(f"BUNNY_BACKUPS={self.storage}")
        self.setting(f"BUNNY_REMOVALS=folder:{self.removals}")
        self.closed = self.data / "closed"
        self.unfinished = self.data / "restore-unfinished"

    def a_backup_and_then_a_removal(self):
        manage(self.data, "shell", "-v", "0", "--no-imports", "-c", A_ROLE)
        done = self.bunny("main backup")
        self.assertEqual(done.returncode, 0, done.output)
        # As the site does it, with the server's settings: the list gets it.
        (self.folder / "take.py").write_text(TAKE_A_TAG_OUT)
        done = self.bunny('main manage shell -v 0 --no-imports <"$T/take.py"')
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(len(list(self.removals.rglob("*.json"))), 1)
        (self.folder / "calls").unlink(missing_ok=True)

    def tags(self):
        answer = manage(self.data, "shell", "-v", "0", "--no-imports", "-c", LOOK_AT_THE_ROLE)
        return answer.split()[-1]

    def test_after_a_restore_a_rebuilt_server_backs_up_with_nothing_to_confirm(self):
        self.a_backup_and_then_a_removal()
        shutil.rmtree(self.data / "backup")  # as on a server built again
        done = self.bunny("main backup")
        self.assertIn("nothing was written", done.output)
        self.assertEqual(len(self.stored_backups()), 1)
        self.assert_restored(self.restore())
        done = self.bunny("main open")
        self.assertEqual(done.returncode, 0, done.output)
        done = self.bunny("main backup </dev/null")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("Backed up", done.output)
        self.assertEqual(len(self.stored_backups()), 2)

    def on_the_list(self, what, record_kind, record_id, names=""):
        """A removal added to the list by hand. Returns its id."""
        entry = "11111111-2222-4333-8444-555555555555"
        (self.removals / "2026" / "01").mkdir(parents=True, exist_ok=True)
        (self.removals / "2026" / "01" / f"{entry}.json").write_text(
            f'{{"version": 1, "id": "{entry}", "what": "{what}", '
            f'"record_kind": "{record_kind}", "record_id": "{record_id}", "person_id": null, '
            f'"names": [{names}], "change_id": "{entry}", '
            '"made_at": "2026-01-02T00:00:00+00:00"}'
        )
        return entry

    def restore(self, script="", typed="$'restore\\nremove 1'", arguments="--replace"):
        # Not through a pipe, which would run bunny in a shell of its own, and a power cut
        # must end the very one.
        return self.bunny(f"{script}\nmain restore {arguments} <<<{typed}")

    def assert_restored(self, done):
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(self.look(), AS_BEFORE, done.output)  # as the backup has it
        self.assertEqual(self.tags(), "LetterReader", done.output)  # but removed again
        self.assertFalse(self.unfinished.exists())
        self.assertTrue(self.closed.exists())
        for unit in ("bunnyarchives.service", "caddy.service"):
            self.assertTrue(self.up(unit).exists(), done.output)

    def test_it_restores_and_starts_the_site_closed_and_open_opens_it(self):
        self.a_backup_and_then_a_removal()
        done = self.restore()
        self.assert_restored(done)
        said = done.output
        self.assertLess(said.index("The backup to be restored"), said.index("The backup is in"))
        self.assertIn("Repeated 1 removal", said)
        self.assertIn("sudo bunny open", said)
        calls = self.calls()
        stop = calls.index("systemctl stop caddy.service bunnyarchives.service")
        self.assertLess(stop, calls.index("systemctl start bunnyarchives.service"))
        done = self.bunny("main status")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("closed", done.output)
        self.assertIn("sudo bunny open", done.output)
        done = self.bunny("main backup")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("closed", done.output)
        self.assertEqual(len(self.stored_backups()), 1)  # none was made while closed
        done = self.bunny("main open")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertFalse(self.closed.exists())

    def test_the_tidy_keeps_every_old_copy_until_the_restored_site_is_opened(self):
        self.a_backup_and_then_a_removal()
        self.assert_restored(self.restore())
        copies = [
            self.data / "before-update" / "20260101T000000.000000001Z-aaaaaaaaaaaa.sqlite3",
            self.data / "before-restore" / "20260101T000000Z-abc_1234" / "bunnyarchives.sqlite3",
        ]
        for copy in copies:
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(b"made up")
        done = self.bunny("main tidy")  # as the timer runs it
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual([copy.exists() for copy in copies], [True, True], done.output)
        last = "\n".join(done.output.strip().splitlines()[-6:])
        self.assertEqual(last.count("closed after a restore"), 2, done.output)
        done = self.bunny("main open")
        self.assertEqual(done.returncode, 0, done.output)
        done = self.bunny("main tidy")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual([copy.exists() for copy in copies], [False, False], done.output)

    def test_a_database_is_only_replaced_when_told_to(self):
        self.a_backup_and_then_a_removal()
        done = self.restore(arguments="")
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("--replace", done.output)
        self.assertEqual(self.calls(), [])  # nothing was stopped
        self.assertFalse(self.closed.exists())
        self.assertEqual(self.look(), (0, 1))

    def test_a_database_that_has_gone_is_restored_without_replace(self):
        self.a_backup_and_then_a_removal()
        for suffix in ("", "-wal", "-shm"):
            Path(f"{self.database}{suffix}").unlink(missing_ok=True)
        self.assert_restored(self.restore(arguments=""))

    def a_copy(self):
        """As deploy/backups_as_of.py makes one, beside the folder that is written to. Returns
        its name.
        """
        now = datetime.now(UTC)  # as the backup: a copy is looked through from its own time
        name = asof.folder_name(now, now)
        shutil.copytree(self.storage, self.folder / name)
        (self.folder / name / "copy-is-whole").write_text('{"as_of": "2026-03-01T12:00:00+00:00"}')
        return name

    def test_it_restores_from_a_copy_of_the_backups(self):
        self.a_backup_and_then_a_removal()
        name = self.a_copy()
        shutil.rmtree(self.storage)  # only the copy has the backup
        for arguments in (f"--replace --from {name}", f"--from {name} --replace"):
            with self.subTest(arguments):
                done = self.restore(arguments=arguments)
                self.assert_restored(done)
                self.assertIn(f"the copy {name}", done.output)

    def test_a_name_that_no_copy_has_is_turned_down_before_anything_is_stopped(self):
        self.a_backup_and_then_a_removal()
        for arguments in (
            "--replace --from daily",
            "--replace --from ../daily",
            "--replace --from 'as-of-20260301-1200-made-20260305-1015 --replace'",
            "--replace --from",
            "--from --replace",
            "--replace --form as-of-20260301-1200-made-20260305-1015",
        ):
            with self.subTest(arguments):
                done = self.restore(arguments=arguments)
                self.assertNotEqual(done.returncode, 0, done.output)
                self.assertIn("--from", done.output)
                self.assertEqual(self.calls(), [])
                self.assertEqual(self.look(), (0, 1))

    def test_an_existing_database_is_replaced_from_a_copy_only_when_told_to(self):
        self.a_backup_and_then_a_removal()
        name = self.a_copy()
        done = self.restore(arguments=f"--from {name}")
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn(f"sudo bunny restore --from {name} --replace", done.output)
        self.assertEqual(self.calls(), [])

    def test_a_cut_off_restore_from_a_copy_is_finished_from_it(self):
        self.a_backup_and_then_a_removal()
        name = self.a_copy()
        shutil.rmtree(self.storage)
        cut = (
            'eval "whole_$(declare -f manage_in)"\n'
            'manage_in() { if [[ $2 == migrate ]]; then return 1; fi; whole_manage_in "$@"; }'
        )
        done = self.restore(cut, arguments=f"--replace --from {name}")
        self.assertNotEqual(done.returncode, 0, done.output)
        done = self.restore(arguments="")  # as every message says to
        self.assert_restored(done)
        self.assertIn(f"was from the copy {name}", done.output)

    def test_a_data_folder_the_notes_would_not_be_seen_in_is_refused(self):
        self.setting(f"BUNNY_DATA_DIR={self.folder / 'elsewhere'}")
        done = self.restore()
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("BUNNY_DATA_DIR", done.output)
        self.assertEqual(self.calls(), [])

    def test_one_that_is_given_up_before_replacing_leaves_the_site_as_it_was(self):
        self.a_backup_and_then_a_removal()
        done = self.restore(typed="no")
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("Nothing was replaced", done.output)
        self.assertFalse(self.closed.exists())
        self.assertFalse(self.unfinished.exists())
        self.assertEqual(self.look(), (0, 1))
        for unit in ("bunnyarchives.service", "caddy.service"):
            self.assertTrue(self.up(unit).exists(), done.output)

    def assert_kept_stopped(self):
        """Whatever is run, until the restore is finished."""
        self.assertTrue(self.unfinished.exists())
        self.assertTrue(self.closed.exists())
        for command in (
            "main may-serve",
            "main recover --before-start",
            "main recover",
            "main manage check",
            'main update "$NEW"',
            "main open",
        ):
            with self.subTest(command):
                done = self.bunny(command)
                self.assertNotEqual(done.returncode, 0, done.output)
                self.assertIn("sudo bunny restore", done.output)
        done = self.bunny("main status")
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("sudo bunny restore", done.output)
        self.assertNotIn("sudo bunny recover", done.output)
        # The timers do nothing, and fail at nothing.
        for command in ("main backup", "main send-removals", "main send-mail", "main tidy"):
            with self.subTest(command):
                done = self.bunny(command)
                self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(len(self.stored_backups()), 1)
        self.assertNotIn("systemctl start bunnyarchives.service", self.calls())
        self.assertNotIn("systemctl start caddy.service", self.calls())

    def test_one_that_is_cut_off_is_kept_stopped_until_it_is_run_again(self):
        self.a_backup_and_then_a_removal()
        # Each step after the database is replaced, ended as by a failure, and as by a
        # power cut, when nothing gets to tidy up.
        for step in ("migrate", "repeat_removals"):
            for how, ending in (("fails", "return 1"), ("power cut", "kill -KILL $$")):
                with self.subTest(step, how=how):
                    (self.folder / "calls").unlink(missing_ok=True)
                    cut = (
                        'eval "whole_$(declare -f manage_in)"\n'
                        f'manage_in() {{ if [[ $2 == {step} ]]; then {ending}; fi; '
                        'whole_manage_in "$@"; }'
                    )
                    done = self.restore(cut)
                    self.assertNotEqual(done.returncode, 0, done.output)
                    self.assertFalse(self.up("bunnyarchives.service").exists())
                    self.assertFalse(self.up("caddy.service").exists())
                    self.assert_kept_stopped()
                    # Run again, without --replace: it is the same restore.
                    self.assert_restored(self.restore(arguments=""))

    def test_one_that_is_cut_off_as_the_site_starts_leaves_it_to_start_closed(self):
        self.a_backup_and_then_a_removal()
        done = self.restore("start_site() { kill -KILL $$; }")
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertFalse(self.unfinished.exists())
        self.assertTrue(self.closed.exists())
        self.assertEqual(self.tags(), "LetterReader")
        # What a restart of the machine does.
        done = self.bunny("main recover --before-start")
        self.assertEqual(done.returncode, 0, done.output)
        done = self.bunny("main may-serve")
        self.assertEqual(done.returncode, 0, done.output)

    def test_a_removal_that_cannot_be_repeated_leaves_the_site_closed_until_skipped(self):
        self.a_backup_and_then_a_removal()
        entry = self.on_the_list("made-up", "person", "99999999-2222-4333-8444-555555555555")
        done = self.restore(typed="$'restore\\nremove 2'")
        self.assertEqual(done.returncode, 3, done.output)
        self.assertIn(entry, done.output)
        self.assertIn(entry, self.repeated())
        self.assertFalse(self.unfinished.exists())
        self.assertTrue(self.closed.exists())
        self.assertTrue(self.up("caddy.service").exists(), done.output)
        done = self.bunny("main open")
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertTrue(self.closed.exists())
        done = self.bunny(f'echo "skip 11111111" | main manage repeat_removals --skip {entry}')
        self.assertEqual(done.returncode, 0, done.output)
        done = self.bunny("main open")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertFalse(self.closed.exists())

    def test_it_waits_for_nothing_that_is_running(self):
        other = 'bash -c \'source "$T/stand-ins.sh"; main restore --replace\' 8>&- 9>&-'
        done = self.bunny(f"take_update_lock || exit 9\n{other}")
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("already running", done.output)
        self.assertEqual(self.calls(), [])

    def test_while_it_runs_the_other_commands_say_so(self):
        self.a_backup_and_then_a_removal()
        held = (
            'eval "whole_$(declare -f manage_in)"\n'
            "manage_in() { if [[ $2 == migrate ]]; then\n"
            '    bash -c \'source "$T/stand-ins.sh"; main status\' 8>&- 9>&- >"$T/seen"\n'
            '    bash -c \'source "$T/stand-ins.sh"; main open\' 8>&- 9>&- >>"$T/seen" || true\n'
            'fi; whole_manage_in "$@"; }'
        )
        self.assert_restored(self.restore(held))
        seen = (self.folder / "seen").read_text()
        self.assertIn("A restore is running now", seen)
        self.assertIn("A restore is running, so nothing was done", seen)

    def test_a_closed_site_is_not_updated_to_a_version_that_would_open_it(self):
        self.closed.touch()
        older = self.release(NEW) / "operations"
        older.unlink()
        shutil.copytree(
            settings.BASE_DIR / "operations", older, ignore=shutil.ignore_patterns("closed.py")
        )
        done = self.bunny('main update "$NEW"')
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("closed", done.output)
        self.assertEqual(self.current(), OLD)
        self.assertNotIn("systemctl stop caddy.service bunnyarchives.service", self.calls())

    def test_manage_does_not_restore_with_the_site_running(self):
        self.a_backup_and_then_a_removal()
        for command in ("restore_backup", "restore_backup --replace"):
            with self.subTest(command):
                done = self.bunny(f"main manage {command} <<<restore")
                self.assertNotEqual(done.returncode, 0, done.output)
                self.assertIn("sudo bunny restore", done.output)
        self.assertFalse(self.closed.exists())
        self.assertEqual(self.look(), (0, 1))

    def repeated(self):
        return (self.folder / "state" / "removed-again.txt").read_text()

    def test_what_was_removed_again_is_kept_for_root_to_read(self):
        self.a_backup_and_then_a_removal()
        done = self.restore()
        self.assert_restored(done)
        self.assertIn("Repeated 1 removal", done.output)  # on the screen too
        self.assertIn("Repeated 1 removal", self.repeated())
        self.assertIn("Made Up", self.repeated())
        self.assertIn("removed-again.txt", done.output)
        kept = self.folder / "state" / "removed-again.txt"
        self.assertEqual(kept.stat().st_mode & 0o077, 0)
        # A second restore adds to it.
        self.assert_restored(self.restore())
        self.assertEqual(self.repeated().count("Repeated 1 removal"), 2)

    def test_a_site_that_does_not_answer_is_not_said_to_be_open(self):
        self.a_backup_and_then_a_removal()
        self.assert_restored(self.restore())
        for stopped in ("site_answers() { return 1; }", "web_server_answers() { return 1; }"):
            with self.subTest(stopped):
                done = self.bunny(f"{stopped}\nmain open")
                self.assertNotEqual(done.returncode, 0, done.output)
                self.assertNotIn("The site is open", done.output)
                self.assertIn("sudo bunny recover", done.output)
                self.assertTrue(self.closed.exists())
        done = self.bunny("main open")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("The site is open", done.output)

    def test_saying_no_to_the_removals_leaves_the_site_as_it_was(self):
        self.a_backup_and_then_a_removal()
        was = self.look()
        done = self.restore(typed="restore")  # and nothing to the question after it
        self.assertNotEqual(done.returncode, 0, done.output)
        # Which they are stays to be read, on the screen and in a file for root.
        listed = self.folder / "state" / "to-be-removed.txt"
        self.assertEqual(listed.stat().st_mode & 0o777, 0o600)
        for said in (done.output, listed.read_text()):
            self.assertIn("tags-dropped (role ", said)
        self.assertIn(f"sudo cat {listed}", done.output)
        self.assertIn("Roles with tags taken out: 1", done.output)
        self.assertIn('Type "remove 1"', done.output)
        self.assertIn("Nothing was replaced", done.output)
        self.assertEqual(self.look(), was)
        self.assertFalse(self.closed.exists())
        self.assertFalse(self.unfinished.exists())
        self.assertFalse((self.data / "before-restore").exists())
        for unit in ("bunnyarchives.service", "caddy.service"):
            self.assertTrue(self.up(unit).exists(), done.output)

    def test_open_asks_on_the_screen_before_removing_anything_more(self):
        self.a_backup_and_then_a_removal()
        self.assert_restored(self.restore())
        role = manage(
            self.data, "shell", "-v", "0", "--no-imports", "-c",
            'from core.models import Role\nprint(Role.objects.get(name="Made Up").pk)',
        ).split()[-1]
        self.on_the_list("tags-dropped", "role", role, '"LetterReader"')
        kept = self.repeated()
        listed = self.folder / "state" / "to-be-removed.txt"
        before = listed.read_text()
        done = self.bunny("main open <<<no")
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn('Type "remove 1"', done.output)
        self.assertIn("tags-dropped (role ", done.output)
        self.assertIn("repeat_removals --skip", done.output)
        self.assertIn("tags-dropped (role ", listed.read_text().removeprefix(before))
        self.assertEqual(self.repeated(), kept)  # the question isn't in the file, out of sight
        self.assertTrue(self.closed.exists())
        self.assertEqual(self.tags(), "LetterReader")
        done = self.bunny("main open <<<'remove 1'")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertFalse(self.closed.exists())
        self.assertNotEqual(self.tags(), "LetterReader")
        self.assertIn("Repeated 1 removal", done.output)

    def test_a_restore_that_replaced_the_database_never_says_that_it_did_not(self):
        self.a_backup_and_then_a_removal()
        # Every step has worked, and bunny is then stopped before it gets to say so.
        for step in ("restore_backup", "repeat_removals"):
            with self.subTest(step):
                done = self.restore(
                    'eval "whole_$(declare -f manage_in)"\n'
                    'manage_in() { whole_manage_in "$@" || return; '
                    f"[[ $2 != {step} ]] || exit 129; }}"
                )
                self.assertNotEqual(done.returncode, 0, done.output)
                self.assertNotIn("Nothing was replaced", done.output)
                self.assertIn("sudo bunny", done.output)
                self.assertTrue(self.closed.exists())
                self.assert_restored(self.restore(arguments="" if step == "restore_backup" else
                                                  "--replace"))

    def test_a_closed_site_can_be_updated(self):
        self.closed.touch()
        done = self.bunny('main update "$NEW"')
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(self.current(), NEW)
        self.assertTrue(self.closed.exists())


class BackupUnitTests(SimpleTestCase):
    def unit(self, name):
        text = (settings.BASE_DIR / "deploy" / "systemd" / name).read_text()
        return [line for line in text.splitlines() if not line.startswith("#")]

    def test_the_timer_backs_up_every_hour_and_after_the_server_was_off(self):
        timer = self.unit("bunnyarchives-backup.timer")
        for line in ("OnCalendar=hourly", "OnActiveSec=1min", "Persistent=true",
                     "WantedBy=timers.target"):
            self.assertIn(line, timer)
        service = self.unit("bunnyarchives-backup.service")
        self.assertIn("ExecStart=/usr/local/sbin/bunny backup", service)
        # Only a person confirms that other backups may be backed up over.
        for path in [*(settings.BASE_DIR / "deploy" / "systemd").iterdir(),
                     settings.BASE_DIR / "deploy" / "install.sh"]:
            self.assertNotIn("--confirm", path.read_text(), path.name)
        self.assertTrue([line for line in service if line.startswith("TimeoutStartSec=")])
        # A backup must never start the site, or keep it from stopping. Nor the keys: had it
        # fetched them after they couldn't be had, "bunny retry-keys" would find nothing wrong
        # and leave the site stopped.
        pulls = ("Requires=", "Wants=", "Requisite=", "BindsTo=", "Upholds=")
        pulls_in = [line for line in service if line.startswith(pulls)]
        self.assertFalse([line for line in pulls_in if "bunnyarchives" in line])
        # It waits for a fetch of them that is under way, and is passed over if there are none.
        (after,) = [line for line in service if line.startswith("After=")]
        self.assertIn("bunnyarchives-keys.service", after.split("=")[1].split())
        script = (settings.BASE_DIR / "deploy" / "bunny").read_text()
        (keys,) = re.findall(r"^KEYS=(\S+)$", script, re.MULTILINE)
        self.assertIn(f"ConditionPathExists={keys}", service)


A_REMOVAL = """
from core.models import Role
from core.save import SYSTEM, Create, Delete, save
role = Role(name="Writers")
save(Create(role), by=SYSTEM)
save(Delete(role), by=SYSTEM)
"""


class SendRemovalsTests(BunnyTestCase):
    """"bunny send-removals", which the timer runs each minute, with a folder in place of S3."""

    def setUp(self):
        super().setUp()
        self.list = self.folder / "list"
        self.list.mkdir()
        manage(self.data, "shell", "-v", "0", "--no-imports", "-c", A_REMOVAL)  # nowhere to go

    def settings_of(self, *lines):
        with open(self.folder / "site.env", "a") as file:
            file.writelines(f"{line}\n" for line in lines)

    def sent(self):
        return list(self.list.rglob("*.json"))

    def test_it_sends_what_waits_and_is_quiet_when_nothing_does(self):
        self.settings_of(f"BUNNY_REMOVALS=folder:{self.list}")
        done = self.bunny("main send-removals")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("Sent 1. 0 still waiting.", done.output)
        self.assertEqual(len(self.sent()), 1)
        done = self.bunny("main send-removals")
        self.assertEqual((done.returncode, done.output), (0, ""))

    def test_it_leaves_it_to_the_next_minute_while_an_update_has_the_data(self):
        self.settings_of(f"BUNNY_REMOVALS=folder:{self.list}")
        other = 'bash -c \'source "$T/stand-ins.sh"; main send-removals\' 9>&-'
        done = self.bunny(f"take_data_lock -x 0 || exit 9\n{other}")
        self.assertEqual((done.returncode, done.output), (0, ""))
        self.assertEqual(self.sent(), [])

    def test_it_leaves_a_cut_off_update_to_others(self):
        self.settings_of(f"BUNNY_REMOVALS=folder:{self.list}")
        self.marker.write_text("made up\n")
        done = self.bunny("main send-removals")
        self.assertEqual((done.returncode, done.output), (0, ""))
        self.assertEqual(self.sent(), [])
        self.assertTrue(self.marker.exists())
        # Above all it starts nothing: a unit that runs each minute must never start the keys'.
        self.assertEqual([call for call in self.calls() if call.startswith("systemctl")], [])

    def test_an_update_has_to_wait_while_one_is_being_sent(self):
        # What it marks as sent mustn't be written while an update copies the database.
        listener = Listener()
        self.addCleanup(listener.close)
        self.settings_of(
            "BUNNY_REMOVALS=s3://made-up-bunnyarchives-removals",
            f"AWS_ENDPOINT_URL=http://127.0.0.1:{listener.port}",
            "AWS_ACCESS_KEY_ID=made-up",
            "AWS_SECRET_ACCESS_KEY=made-up",
            "AWS_EC2_METADATA_DISABLED=true",
            f"AWS_CONFIG_FILE={self.folder}/no-config",
            f"AWS_SHARED_CREDENTIALS_FILE={self.folder}/no-credentials",
        )
        sending = subprocess.Popen(
            self.command("main send-removals"),
            env=self.environment,
            cwd=self.folder,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.addCleanup(sending.kill)
        deadline = time.monotonic() + 60
        while not listener.held and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(listener.held, "nothing was sent")
        with open(self.folder / "run" / "data.lock", "a") as lock:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            output, _ = sending.communicate(timeout=60)
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # let go of when it ends
        self.assertEqual(sending.returncode, 0, output)
        self.assertIn("Sent 0. 1 still waiting.", output)


AN_EMAIL = """
from core import ops
from core.save import SYSTEM
from mail import queue
ops.change("email-address", "post@example.org", by=SYSTEM)
queue.add_kind("test_mail", "A made-up email")
queue.put("test_mail", "ada@example.org", "Hello", "A made-up body.\\n")
"""

STILL_WAITING = """
from mail.models import Email
print(Email.objects.filter(sent_at=None, given_up_at=None).count())
"""

# BUNNY_MAIL=print stands in for sending: nothing here may reach AWS. Only debugging allows it.
PRINTED = ("BUNNY_DEBUG=1", "BUNNY_HOSTS=localhost", "BUNNY_MAIL=print")


class SendMailTests(BunnyTestCase):
    """"bunny send-mail", which the timer runs each minute."""

    settings_of = SendRemovalsTests.settings_of

    def setUp(self):
        super().setUp()
        manage(self.data, "shell", "-v", "0", "--no-imports", "-c", AN_EMAIL)

    def waiting(self):
        answer = manage(self.data, "shell", "-v", "0", "--no-imports", "-c", STILL_WAITING)
        return int(answer.split()[-1])

    def test_it_is_quiet_while_sending_is_not_set_up(self):
        done = self.bunny("main send-mail")
        self.assertEqual((done.returncode, done.output), (0, ""))
        self.assertEqual(self.waiting(), 1)

    def test_it_sends_what_waits_and_is_quiet_when_nothing_does(self):
        self.settings_of(*PRINTED)
        done = self.bunny("main send-mail")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("To: ada@example.org", done.output)
        self.assertIn("Sent 1. 0 still waiting.", done.output)
        self.assertEqual(self.waiting(), 0)
        done = self.bunny("main send-mail")
        self.assertEqual((done.returncode, done.output), (0, ""))

    def test_it_leaves_it_to_the_next_minute_while_an_update_has_the_data(self):
        self.settings_of(*PRINTED)
        other = 'bash -c \'source "$T/stand-ins.sh"; main send-mail\' 9>&-'
        done = self.bunny(f"take_data_lock -x 0 || exit 9\n{other}")
        self.assertEqual((done.returncode, done.output), (0, ""))
        self.assertEqual(self.waiting(), 1)

    def test_it_leaves_a_cut_off_update_or_restore_to_others(self):
        self.settings_of(*PRINTED)
        for note in (self.marker, self.data / "restore-unfinished"):
            with self.subTest(note.name):
                note.write_text("made up\n")
                done = self.bunny("main send-mail")
                self.assertEqual((done.returncode, done.output), (0, ""))
                self.assertEqual(self.waiting(), 1)
                note.unlink()
        # Above all it starts nothing: a unit that runs each minute must never start the keys'.
        self.assertEqual([call for call in self.calls() if call.startswith("systemctl")], [])

    def test_an_update_has_to_wait_while_it_is_sending(self):
        # What it marks as sent mustn't be written while an update copies the database.
        program = (
            'be_bunny() { echo "runs ${*:2}"; '
            '(exec 5>>"$RUN/data.lock"; flock -x -w 0 5) || echo "lock held"; }'
        )
        done = self.bunny(f"{program}\nmain send-mail")
        self.assertEqual(done.output, "runs manage.py send_mail\nlock held\n")


class RemovalUnitTests(SimpleTestCase):
    def unit(self, name):
        text = (settings.BASE_DIR / "deploy" / "systemd" / name).read_text()
        return [line for line in text.splitlines() if not line.startswith("#")]

    def test_the_timer_sends_what_is_left_every_minute(self):
        timer = self.unit("bunnyarchives-removals.timer")
        for line in ("OnCalendar=minutely", "WantedBy=timers.target"):
            self.assertIn(line, timer)
        service = self.unit("bunnyarchives-removals.service")
        for line in (
            "Type=oneshot",
            "ExecStart=/usr/local/sbin/bunny send-removals",
            "ConditionPathExists=/run/bunnyarchives-keys/keys.json",
            "TimeoutStartSec=2min",
        ):
            self.assertIn(line, service)
        # As the backup's: it starts nothing of ours, above all not the keys.
        pulls = ("Requires=", "Wants=", "Requisite=", "BindsTo=", "Upholds=")
        self.assertFalse(
            [line for line in service if line.startswith(pulls) and "bunnyarchives" in line]
        )

    def test_the_site_signs_in_to_aws_as_the_server_only(self):
        self.assertIn("Environment=HOME=/nonexistent", self.unit("bunnyarchives.service"))


class MailUnitTests(SimpleTestCase):
    unit = RemovalUnitTests.unit

    def test_the_timer_sends_what_waits_every_minute(self):
        timer = self.unit("bunnyarchives-mail.timer")
        for line in ("OnCalendar=minutely", "WantedBy=timers.target"):
            self.assertIn(line, timer)
        service = self.unit("bunnyarchives-mail.service")
        for line in (
            "Type=oneshot",
            "ExecStart=/usr/local/sbin/bunny send-mail",
            "ConditionPathExists=/run/bunnyarchives-keys/keys.json",
            "TimeoutStartSec=2min",
        ):
            self.assertIn(line, service)
        # As the removals': it starts nothing of ours, above all not the keys.
        pulls = ("Requires=", "Wants=", "Requisite=", "BindsTo=", "Upholds=")
        self.assertFalse(
            [line for line in service if line.startswith(pulls) and "bunnyarchives" in line]
        )


# What install.sh does that needs a real server.
INSTALL_STAND_INS = r"""
need_server() { :; }
install_packages() { :; }
eval "real_$(declare -f security_updates)"
security_updates() { :; }
make_user() { :; }
make_folders() { mkdir -p "$DATA" "$STATE"; }
cmd_keys() { echo "cmd_keys $*" >>"$T/calls"; }
install_python() { :; }
fetch_programs() { :; }
settle() { echo settle >>"$T/calls"; }
"""


class InstallTests(BunnyTestCase):
    """install.sh's own guards on the data: the same stand-ins, around install.sh."""

    def setUp(self):
        super().setUp()
        self.environment["BUNNY_SCRIPT"] = str(BUNNY.parent / "install.sh")
        (self.folder / "stand-ins.sh").write_text(STAND_INS + INSTALL_STAND_INS)

    def install(self, commit, address="bunny.example.test"):
        return self.bunny(f"install_main {commit} {address}")

    def not_installed(self):
        (self.opt / "current").unlink()

    def no_databases(self):
        """As on a server that is new."""
        for path in self.data.glob("bunnyarchives*.sqlite3*"):
            path.unlink()

    def test_an_address_other_than_the_settings_one_is_refused(self):
        self.not_installed()
        done = self.install(OLD, "other.example.test")
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("bunny.example.test", done.output)
        self.assertIn("BUNNY_HOSTS", done.output)
        self.assertNotIn("is installed, and the site is at", done.output)
        self.assertFalse((self.opt / "current").exists())
        self.assertEqual(self.calls(), [])

    def test_a_quoted_setting_is_refused(self):
        with open(self.folder / "site.env", "a") as file:
            file.write('BUNNY_PORT="8000"\n')
        done = self.install(OLD)
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("Line 5", done.output)
        self.assertEqual(self.calls(), [])

    def test_updates_of_the_machine_do_not_restart_the_site(self):
        done = self.bunny(
            "APT_CONFIG=$T/apt NEEDRESTART_CONFIG=$T/needrestart/conf.d/50-bunnyarchives.conf\n"
            "real_security_updates"
        )
        self.assertEqual(done.returncode, 0, done.output)
        config = self.folder / "needrestart" / "conf.d" / "50-bunnyarchives.conf"
        # As needrestart reads it: Perl, filling in %nrconf, whose keys are patterns.
        read = subprocess.run(
            ["perl", "-e", """
                our %nrconf = (); do $ARGV[0]; die $@ if $@;
                for my $unit (qw(caddy.service bunnyarchives.service bunnyarchives-keys.service)) {
                    print "$unit\\n" if grep { $unit =~ $_ && !$nrconf{override_rc}{$_} }
                        keys %{ $nrconf{override_rc} };
                }
            """, str(config)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(
            read.stdout.split(),
            ["caddy.service", "bunnyarchives.service", "bunnyarchives-keys.service"],
            read.stderr,
        )

    def test_running_it_again_restarts_a_caddy_left_running_from_another_file(self):
        # As after a run that put the new Caddy in place and was cut off before restarting it.
        (self.folder / "running-caddy").write_text(str(self.program("caddy", "f" * 64)))
        done = self.install(OLD)
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn("systemctl restart caddy.service", self.calls())

    def test_running_it_again_leaves_the_right_caddy_running(self):
        (self.folder / "running-caddy").write_text(os.readlink(self.folder / "bin" / "caddy"))
        done = self.install(OLD)
        self.assertEqual(done.returncode, 0, done.output)
        self.assertNotIn("systemctl restart caddy.service", self.calls())

    def test_the_caddy_that_was_running_comes_back_if_the_one_in_place_does_not_answer(self):
        link = self.folder / "bin" / "caddy"
        working = os.readlink(link)
        mute = self.program("caddy", MUTE)
        mute.write_text("# MUTE\n")
        mute.chmod(0o755)
        link.unlink()
        link.symlink_to(mute)
        (self.folder / "running-caddy").write_text(working)
        done = self.install(OLD)
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("the Caddy from before", done.output)
        self.assertEqual(os.readlink(link), working)

    def test_running_it_again_leaves_the_data_alone(self):
        before = self.database.read_bytes()
        done = self.install(OLD)
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(self.database.read_bytes(), before)
        self.assertEqual(self.look(), AS_BEFORE)

    def test_it_does_not_claim_success_if_the_web_server_is_not_answering(self):
        (self.folder / "web-down").touch()
        done = self.install(OLD)
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("web server isn't answering", done.output)
        self.assertNotIn("is installed, and the site is at", done.output)

    def test_it_does_not_change_an_installed_version(self):
        done = self.install(NEW)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("bunny update", done.output)
        self.assertEqual(self.current(), OLD)
        self.assertEqual(self.calls(), [])

    def test_it_leaves_an_unfinished_restore_alone(self):
        (self.data / "restore-unfinished").write_text("2026-03-01T12:00:00+00:00")
        done = self.install(OLD)
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("sudo bunny restore", done.output)
        self.assertEqual(self.calls(), [])

    def test_it_never_makes_a_database_that_has_gone(self):
        self.database.unlink()
        done = self.install(OLD)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("no database", done.output)
        self.assertFalse(self.database.exists())
        self.assertEqual(self.calls(), [])

    def test_copies_without_a_database_are_not_a_new_server(self):
        self.not_installed()
        self.database.unlink()
        (self.data / "before-update").mkdir()
        (self.data / "before-update" / "x.sqlite3").touch()
        done = self.install(OLD)
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse(self.database.exists())
        self.assert_says_what_can_be_done(done)

    def test_uploaded_files_without_a_main_database_are_not_a_new_server(self):
        self.not_installed()
        self.database.unlink()
        done = self.install(OLD)
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertIn("database of uploaded files", done.output)
        self.assertFalse(self.database.exists())
        self.assert_says_what_can_be_done(done)

    def assert_says_what_can_be_done(self, done):
        """No version is installed here, so there is no "bunny restore" to run."""
        self.assertNotIn("restore it first", done.output)
        for part in ("Tell whoever writes the program", "build a new server"):
            self.assertIn(part, done.output)

    def records_of_backups(self):
        folder = self.data / "backup"
        folder.mkdir()
        for name in ("backs-up-to", "last-good", "last-good-to", "checked"):
            (folder / name).write_text("made up")
        return folder

    def test_a_new_database_is_not_given_an_old_ones_leave_to_back_up(self):
        self.not_installed()
        self.no_databases()
        folder = self.records_of_backups()
        done = self.install(OLD)
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ["checked"])

    def test_no_link_is_followed_to_take_that_leave_away(self):
        self.not_installed()
        self.no_databases()
        folder = self.records_of_backups()
        elsewhere = self.folder / "elsewhere"
        folder.rename(elsewhere)
        folder.symlink_to(elsewhere)
        done = self.install(OLD)
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(len(list(elsewhere.iterdir())), 4)
        self.assertFalse(folder.is_symlink())

    def test_a_database_that_is_there_keeps_its_leave(self):
        self.not_installed()
        folder = self.records_of_backups()
        done = self.install(OLD)
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(len(list(folder.iterdir())), 4)

    def test_a_first_install_makes_the_database(self):
        self.not_installed()
        self.no_databases()
        done = self.install(OLD)
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(self.current(), OLD)
        self.assertGreater(self.database.stat().st_size, 0)
        self.assertGreater((self.data / "bunnyarchives-files.sqlite3").stat().st_size, 0)

    def test_a_first_install_fetches_the_keys_with_the_version_it_installs(self):
        # No version is in use yet, so there is none to take a Python from unless it is told.
        self.not_installed()
        done = self.install(NEW)
        self.assertEqual(done.returncode, 0, done.output)
        self.assertIn(f"cmd_keys {self.opt}/releases/{NEW}", self.calls())

    def test_a_database_that_is_there_first_is_copied_and_kept(self):
        self.not_installed()
        done = self.install(OLD)
        self.assertEqual(done.returncode, 0, done.output)
        (copy,) = (self.data / "before-update").glob("*.sqlite3")
        self.assertEqual(self.look(), AS_BEFORE)

    def test_the_tidy_deletes_a_copy_that_an_install_made_long_ago(self):
        self.not_installed()
        done = self.bunny(LONG_AGO + f"install_main {OLD} bunny.example.test")
        self.assertEqual(done.returncode, 0, done.output)
        (copy,) = (self.data / "before-update").glob("*.sqlite3")
        done = self.bunny("main tidy")
        self.assertEqual(done.returncode, 0, done.output)
        self.assertFalse(copy.exists(), done.output)

    def test_old_copies_outlast_the_tidy_when_the_database_has_gone(self):
        self.not_installed()
        before = self.data / "before-update"
        before.mkdir()
        copy = before / "20260101T000000.000000001Z-aaaaaaaaaaaa.sqlite3"
        copy.write_bytes(b"made up")
        for what, make_it_so in (("missing", self.database.unlink), ("empty", self.database.touch)):
            with self.subTest(what):
                make_it_so()
                (self.opt / "current").symlink_to(f"releases/{OLD}")
                self.bunny("main tidy")
                self.assertTrue(copy.exists())
                self.not_installed()
                done = self.install(OLD)
                self.assertNotEqual(done.returncode, 0, done.output)
                self.assertIn("A new, empty one was not made", done.output)

    def migrate_until_killed(self, app, alias):
        """As a first install's "migrate" does, killed while `alias`'s database is being given
        `app`'s first change.
        """
        code = (
            "import os\n"
            "from django.core.management import call_command\n"
            "from django.db.migrations.migration import Migration\n"
            "real = Migration.apply\n"
            "def die(self, state, editor, collect_sql=False):\n"
            "    done = real(self, state, editor, collect_sql)\n"
            f"    if self.app_label == '{app}' and editor.connection.alias == '{alias}':\n"
            "        os._exit(9)\n"
            "    return done\n"
            "Migration.apply = die\n"
            "call_command('migrate', verbosity=0)\n"
        )
        done = subprocess.run(
            [sys.executable, "manage.py", "shell", "-v", "0", "--no-imports", "-c", code],
            cwd=settings.BASE_DIR,
            env=environment(BUNNY_DATA_DIR=str(self.data)),
            capture_output=True,
            text=True,
            timeout=300,
        )
        self.assertEqual(done.returncode, 9, done.stderr)

    def test_a_first_install_that_was_cut_off_early_can_be_run_again(self):
        # Where it was killed: in the file database, and in the main one before the table that
        # says who changed what is made.
        for app, alias in (
            ("files", "files"), ("files", "default"), ("contenttypes", "default"),
            ("people", "default"),
        ):
            with self.subTest(app, alias=alias):
                (self.opt / "current").unlink(missing_ok=True)
                shutil.rmtree(self.data / "before-update", ignore_errors=True)
                self.no_databases()
                self.migrate_until_killed(app, alias)
                self.assertGreater(self.database.stat().st_size, 0)
                done = self.install(OLD)
                self.assertEqual(done.returncode, 0, done.output)
                self.assertEqual(self.current(), OLD)
                manage(self.data, "migrate", "--check")
                manage(self.data, "migrate", "files", "--check", "--database", "files")

    def without_tables(self):
        """A main database as reading a lost one can leave it: there, and with nothing in it."""
        self.no_databases()
        code = "from django.db import connection; connection.ensure_connection()"
        manage(self.data, "shell", "-v", "0", "--no-imports", "-c", code)
        self.assertGreater(self.database.stat().st_size, 0)
        return self.database.read_bytes()

    def test_one_without_tables_beside_old_copies_is_not_new(self):
        self.not_installed()
        before = self.without_tables()
        folder = self.records_of_backups()
        (self.data / "before-update").mkdir()
        (self.data / "before-update" / "x.sqlite3").touch()
        done = self.install(OLD)
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertNotIn("Making a new database", done.output)
        self.assertEqual(self.database.read_bytes(), before)
        self.assertEqual(len(list(folder.iterdir())), 4)

    def test_one_without_tables_beside_uploaded_files_is_not_new(self):
        self.not_installed()
        files = self.data / "bunnyarchives-files.sqlite3"
        kept = self.folder / "kept"
        kept.mkdir()
        code = "from files import store; store.keep(b'made up notes')"
        manage(self.data, "shell", "-v", "0", "--no-imports", "-c", code)
        for path in self.data.glob("bunnyarchives-files.sqlite3*"):
            shutil.copy2(path, kept / path.name)
        before = self.without_tables()
        for path in kept.iterdir():
            shutil.copy2(path, self.data / path.name)
        done = self.install(OLD)
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertNotIn("Making a new database", done.output)
        self.assertEqual(self.database.read_bytes(), before)
        self.assertTrue(files.exists())

    def test_one_whose_tables_are_all_still_in_the_wal_is_not_new(self):
        self.not_installed()
        self.no_databases()
        folder = self.records_of_backups()
        code = (
            "import os\n"
            "from django.core.management import call_command\n"
            "from django.db.backends.signals import connection_created\n"
            "def keep_in_wal(sender, connection, **kwargs):\n"
            "    connection.cursor().execute('PRAGMA wal_autocheckpoint=0')\n"
            "connection_created.connect(keep_in_wal)\n"
            "call_command('migrate', verbosity=0)\n"
            "os._exit(0)\n"
        )
        manage(self.data, "shell", "-v", "0", "--no-imports", "-c", code)
        # The file itself holds only its first page: all else is beside it.
        self.assertEqual(self.database.stat().st_size, 4096)
        self.assertGreater(Path(f"{self.database}-wal").stat().st_size, 100_000)
        done = self.install(OLD)
        self.assertEqual(done.returncode, 0, done.output)
        self.assertNotIn("Making a new database", done.output)
        self.assertIn("There is a database already", done.output)
        self.assertEqual(len(list(folder.iterdir())), 4)

    def test_one_that_cannot_be_read_is_not_new(self):
        self.not_installed()
        self.no_databases()
        folder = self.records_of_backups()
        self.database.write_bytes(b"made up" * 1000)
        done = self.install(OLD)
        self.assertNotEqual(done.returncode, 0, done.output)
        self.assertNotIn("Making a new database", done.output)
        self.assertEqual(self.database.read_bytes(), b"made up" * 1000)
        self.assertEqual(len(list(folder.iterdir())), 4)

    def test_a_database_newer_than_the_version_is_left_alone(self):
        self.not_installed()
        manage(
            self.data,
            "shell", "-v", "0", "--no-imports", "-c",
            "from django.db import connection\n"
            "from django.db.migrations.recorder import MigrationRecorder\n"
            "MigrationRecorder(connection).record_applied('core', '9999_from_later')",
        )
        done = self.install(OLD)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("database change", done.output)
        self.assertFalse((self.opt / "current").exists())
        self.assertFalse((self.data / "before-update").exists())


class VersionsTests(SimpleTestCase):
    def test_every_program_that_is_downloaded_is_pinned(self):
        text = (settings.BASE_DIR / "deploy" / "versions.env").read_text()
        for name in (
            "PYTHON_VERSION", "PYTHON_BUILD", "PYTHON_LINUX_ARM64_SHA256",
            "CADDY_VERSION", "CADDY_LINUX_ARM64_SHA256",
            "RESTIC_VERSION", "RESTIC_LINUX_ARM64_SHA256", "RESTIC_DARWIN_ARM64_SHA256",
        ):
            with self.subTest(name):
                self.assertRegex(text, rf"(?m)^{name}=\S+$")
