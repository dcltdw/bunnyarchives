"""deploy/bunny's paths that could lose data, run on a developer's computer.

test_server.sh tests bunny on a real server, but only GitHub can run that. Here bunny is
sourced, and only what needs Linux is stood in for: systemd, becoming the user bunny, fetching
and installing a version, and asking the site whether it answers. The copy, the database
changes, putting the copy back and undoing a cut-off update are bunny's own, on a real
encrypted database. Both "versions" are this checkout.

Nothing here runs as root or touches anything outside a temporary folder.
"""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

BUNNY = settings.BASE_DIR / "deploy" / "bunny"
OLD, NEW, OFF_MAIN = "a" * 40, "b" * 40, "c" * 40
PARTS = [
    "manage.py", "bunnyarchives", "cipherdb", "core", "people", "first_run", "operations",
    "templates", "static", "deploy",
]

# Stands in for what needs Linux. Everything else is bunny's own.
STAND_INS = r"""
source "$BUNNY_SCRIPT"
OPT=$T/opt DATA=$T/data STATE=$T/state RUN=$T/run SITE_ENV=$T/site.env
KEYS=$BUNNY_TEST_KEYS UNITS_DIR=$T/units SBIN=$T/sbin BIN=$T/bin
HEALTH_SECONDS=2 LOCK_SECONDS=2 TIDY_SECONDS=1 START_SECONDS=3
logger() { :; }
systemctl() {
    echo "systemctl $*" >>"$T/calls"
    if [[ $1 == is-active ]]; then [[ -e $T/site-up ]]; fi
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
fetch_repository() { :; }
commit_exists() { [[ -d $OPT/releases/$1 ]]; }
on_main() { [[ $1 != "$OFF_MAIN" ]]; }
prepare_release() { [[ -f $OPT/releases/$1/.complete ]]; }
check_release() { :; }
site_answers() { [[ -e $T/answers-$(current_commit) ]]; }
web_server_answers() { [[ ! -e $T/web-down ]]; }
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
        for part in ("units", "sbin", "bin", "state", "run"):
            (self.folder / part).mkdir()
        for sha in (OLD, NEW, OFF_MAIN):
            release = self.opt / "releases" / sha
            release.mkdir(parents=True)
            for part in PARTS:
                (release / part).symlink_to(settings.BASE_DIR / part)
            (release / ".complete").touch()
        (self.opt / "current").symlink_to(f"releases/{OLD}")
        (self.folder / "site.env").write_text(
            "BUNNY_SITE_ADDRESS=bunny.example.test\n"
            "BUNNY_HOSTS=bunny.example.test\n"
            f"BUNNY_DATA_DIR={self.data}\n"
            "BUNNY_DATABASE_MUST_EXIST=1\n"
        )
        (self.folder / f"answers-{OLD}").touch()
        (self.folder / f"answers-{NEW}").touch()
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
        for command in ("main status", "main manage check", "main tidy"):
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

    def end_left_behind(self, group):
        try:
            os.killpg(group, signal.SIGKILL)  # the group this test started, and only it
        except (ProcessLookupError, PermissionError):
            pass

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
        (self.folder / "site-up").touch()  # it was never stopped: nothing restarted the machine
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


# What install.sh does that needs a real server.
INSTALL_STAND_INS = r"""
need_server() { :; }
install_packages() { :; }
security_updates() { :; }
make_user() { :; }
make_folders() { mkdir -p "$DATA" "$STATE"; }
cmd_keys() { :; }
install_python() { :; }
install_program() { :; }
settle() {
    echo settle >>"$T/calls"
    CADDY_CHANGED=
}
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

    def test_a_first_install_makes_the_database(self):
        self.not_installed()
        self.database.unlink()
        done = self.install(OLD)
        self.assertEqual(done.returncode, 0, done.output)
        self.assertEqual(self.current(), OLD)
        self.assertGreater(self.database.stat().st_size, 0)

    def test_a_database_that_is_there_first_is_copied_and_kept(self):
        self.not_installed()
        done = self.install(OLD)
        self.assertEqual(done.returncode, 0, done.output)
        (copy,) = (self.data / "before-update").glob("*.sqlite3")
        self.assertEqual(self.look(), AS_BEFORE)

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
            "RESTIC_VERSION", "RESTIC_LINUX_ARM64_SHA256",
        ):
            with self.subTest(name):
                self.assertRegex(text, rf"(?m)^{name}=\S+$")
