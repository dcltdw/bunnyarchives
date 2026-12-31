# Server, Backups and Restoring (pieces 9 to 11) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** bunnyarchives runs on a real server that one volunteer can update, that backs itself up
every hour, and that a stand-in can rebuild from written steps without bringing back anything that
was removed.

**Architecture:** A new Django app, `operations`, holds database copies, backups, the removal list,
the closed-after-restore mode and health figures. `core` gains one hook and imports nothing from it.
A `deploy/` folder holds an install script that turns a plain Ubuntu machine into the server, and
CloudFormation templates that make that machine and its storage in AWS. The install script never
needs AWS, so GitHub can test it on every pull request.

**Tech Stack:** As before, plus Caddy 2.11.9, restic 0.20.0, boto3 1.45.10, systemd, AWS
CloudFormation, Ubuntu 26.04 on ARM.

**Spec:** [2026-12-27-site-and-laptop-design.md](../specs/2026-12-27-site-and-laptop-design.md),
"Hosting", "Backups and restoring" and pieces 9 to 11. Requirements, cited as §:
[incoming-requirements.md](../../requirements/incoming-requirements.md), mainly §5, §15 and §20.

**Issue:** #75

## How the work is divided

| Task | Piece | Pull request | Uses AWS |
|---|---|---|---|
| 0 | T4 | None. Throwaway | Yes |
| 1 | Review fixes | Small fixes, and when the tests run | |
| 2 | Review fixes | Resetting someone's sign-in | |
| 3 | 9 | Working behind the web server | |
| 4 | 9 | The install script and the update command | |
| 5 | 9 | Keys, and the server in AWS | Yes |
| 6 | 10 | Hourly backups | Yes |
| 7 | 10 | Alerts | Yes |
| 8 | 11 | The removal list | Yes |
| 9 | 11 | Restoring | |
| 10 | 11 | A practice restore in Oregon | Yes |

Do them in order, each from `main` after the one before is merged. Task 0 needs only AWS, so it can
run beside Tasks 1 to 4, but **Task 6 can't start until it has passed**.

### Finishing a task

Every task from 1 to 10 starts and ends the same way. The tasks don't repeat this.

1. **Before the branch:** create an issue for the task (Task 1 also closes #76), add it to project 9,
   and set it to In Progress. Make a worktree at `~/Github/.worktrees/bunnyarchives/<branch>`.
2. **Commit** after each passing test step, with the model's `Co-Authored-By:` line.
3. **In a clean checkout on the Mac:** `python manage.py test`, `python manage.py check` and
   `python manage.py makemigrations --check`. Test apps side by side as separate commands, never with
   `--parallel`, and use at most half the computer.
4. **Add a changelog entry** under `[Unreleased]`, in the same pull request.
5. **Open the pull request** with the `dcltdw:opening-a-pr` skill. Then stop and wait for approval.
   Never merge.

### Working in AWS

- **Only the main session runs AWS commands.** Subagents write templates and tests, and never sign in.
- dcltdw signs in and names the profile. Use it through `AWS_PROFILE`. Never read `~/.aws`.
- **Before anything that creates, changes or deletes something in AWS**, show dcltdw what it does and
  what it costs, and wait for a yes. Read-only commands don't need asking.
- **The real server runs merged code.** Do the real-server steps of Tasks 6 to 8 straight after the pull
  request is merged, and put any fix in a small pull request of its own. Task 5 is the exception: it
  installs its own branch's commit the first time.
- Keep the account number, profile name, bucket names, server addresses and email addresses out of the
  repository, issues and pull requests. Templates take them as parameters.

## Global Constraints

- Everything in the first plan's
  [Global Constraints](2026-12-28-foundations.md#global-constraints) still holds, above all: no
  unencrypted database or key on disk; no credentials in logs, errors or output; no real names or
  emails in the repository; invalid values refused with an explanation.
- `core` imports nothing from `people`, `first_run` or `operations`.
- Hosting is AWS, `us-east-2` (Ohio), one `t4g.medium`. Backups and the removal list are in `us-west-2`
  (Oregon). The target is $50 a month and the limit is $100.
- At most one hour of work can be lost. Backups are kept for 30 days, and nobody can delete one sooner.
- No AWS password or key is stored on the server. It uses its own AWS identity.
- Every downloaded program is pinned to a version and a SHA-256 checksum in `deploy/versions.env`.
- One `uvicorn` process. The limit of four password hashes at once is per process.
- Written steps in `docs/running/` are for a volunteer who didn't build this. Each step says what to
  type and what they should see.
- Shell scripts start with `set -euo pipefail`, and pass `shellcheck`.

## Review Focus

Likely problems that the design doesn't spell out. Each has a test in the task named.

1. **A practice server writes to the real backups or removal list.** It must be unable to (Tasks 5, 6, 8).
2. **An update fails halfway.** The old version must come back, with its data (Task 4).
3. **The site is restored twice in a year.** The second restore must not repeat what the first one
   repeated, such as making everyone choose a new password again (Task 9).
4. **One backup is still running when the next is due**, or the server was off at midnight. No overlap,
   and the new day's set still starts (Task 6).
5. **The certificate stops renewing while the site still answers.** Amazon's uptime check ignores
   expired certificates, so our own check must notice (Task 7).

## Decisions made while planning

dcltdw settled the first five on 2026-12-29. The rest are for dcltdw to check while reviewing,
except where they say that dcltdw decided them.

| # | Decision | Why |
|---|---|---|
| 1 | Backups copy the encrypted file while saving is paused for a moment | SQLite's own backup feature encrypts every page afresh. An unchanged 37 MB test database was sent in full again. Copied directly, it sent nothing |
| 2 | A lost authenticator app is reset in root mode, together with a new temporary password. The access-change warning links there, and doesn't force it | A reset alone would let whoever knows the old password set up their own app |
| 3 | Wrong tries dated in the future are ignored | They kept an account locked until that date |
| 4 | "A password set for someone else" joins the always-logged list in §15 | The program does it already |
| 5 | Mac tests run weekly and on demand. Linux runs on every pull request and on `main` | GitHub often has no Mac to give, so `main` looked broken when it wasn't |
| 6 | A removal counts as "already in the backup" if the restored database has the removal's own row, not its change log line | The daily tidy deletes old change log lines. Going by those, a restore would blank passwords changed long ago |
| 7 | Taking a tag out of a Role goes on the removal list too | Otherwise a restore gives it back to everyone who holds the Role |
| 8 | If a removal is repeated and a rule refuses it (too few root holders), the site stays closed until someone fixes it | A restore must not quietly skip a removal |
| 9 | Nobody signs in to the server over SSH. AWS's Session Manager is used, and only ports 80 and 443 are open | One less thing to protect, and no extra passwords |
| 10 | The server's processor can't borrow extra time at a cost (`CpuCredits: standard`) | The bill can't surprise anyone. A long busy spell would be slower instead |
| 11 | Security updates install by themselves. Restarting the server for one is done by hand | A restart must never land during an event |
| 12 | A server writes nothing to storage that holds backups it neither made nor restored from until a person confirms: dcltdw's decision, 2026-12-31 (#110). As built: `sudo bunny backup --confirm` confirms, and notes in the data folder, in no backup or settings file, name the storage that is the server's own | A rebuilt server starts with an empty database, and its backups would be newer than the real ones |
| 13 | There is a way to bring the backups back as they were at a chosen time, and to restore from that: dcltdw's decision, 2026-12-31 (#112). As built: a volunteer runs `deploy/backups_as_of.py` in CloudShell with their own sign-in, which copies them into a new folder of the backups bucket, and `sudo bunny restore --from NAME` reads it. The server is given no new rights | The newest backups can already hold the damage (a fault, or a broken-into server overwriting or filling the storage), and a restore takes the newest good one |

## Files

```
operations/     apps.py  models.py  copy.py  backup.py  storage.py  removals.py  closed.py
                health.py  middleware.py  views.py  urls.py  management/commands/
deploy/         versions.env  install.sh  bunny  Caddyfile  fetch_keys.py  make_keys.py
                systemd/      aws/storage.yaml  aws/server.yaml  aws/alerts.yaml  tests/
docs/running/   server.md  restore.md
people/         temporary.py (reset_sign_in)  management/commands/reset_sign_in.py
```

## What later pieces rely on

| Later piece | What it needs, and where it comes from |
|---|---|
| 12 Email | Nothing here sends email from the site. Alerts come from AWS. Before P30 opens sign-up: hide timing and account leaks, limit sign-ups per address, and a way to correct a mistyped email |
| 15 Bans, 25 Wikis | `removals.register` adds a new kind of removal (Task 8) |
| 16 Deleting accounts | End sign-ins in the same action as the delete; take away Roles and tags on restore; check `Saved.superseded`; empty `AwaitingMerge.submitted` |
| 19 Payments, 36 Laptop | Steps 5 and 6 of the design's restore list. `restore.md` has a marked place for each |
| 21 Waivers | The second database file joins `BACKED_UP` in `operations/backup.py`. Caddy's 2 MB limit on what a visitor sends must rise, and Django must be stopped from putting large uploads in an unencrypted temporary file |
| 29 Load test | dcltdw expects about 100 people in all, and 40 connected at once at the busiest. §20 says to test with 100 at once |
| 30 Laptop | `copy_database` (Task 4) also suits the USB stick. The laptop has no Caddy, so it keeps `--no-proxy-headers` |
| 33 Sync | `core.save.on_saved` (Task 8) runs for every save, so replayed changes reach the removal list too |

**Not done here, on purpose:** noting that root mode ended for a browser that never comes back, the
setup banner on Django's plain error pages, temporary passwords that expire, and weak passwords such
as 123456789012. The last must be settled before piece 12 opens sign-up.

---

### Task 0: Trial T4, locked backups (throwaway)

**If any check fails, stop and ask dcltdw.** The design's fallback is plain encrypted copies without
`restic`, but that is dcltdw's choice to make.

**Costs:** a few cents. Nothing from this trial is kept.

- [ ] **Step 1:** Create an issue "Trial T4: restic with locked files in AWS" on project 9. Ask dcltdw to
  sign in to AWS and name the profile.
- [ ] **Step 2:** With dcltdw's yes, make a trial bucket in `us-west-2` with versioning and Object Lock,
  using **governance** mode (which can still be undone) for 1 day, and a lifecycle rule that expires
  files after 1 day and old versions 1 day later. Also make a trial identity that may list the bucket,
  read and write files, and delete only under `*/locks/*`.
- [ ] **Step 3:** Make a 40 MB encrypted database with made-up rows. Using only the trial identity, run
  each check:

| Check | Passes when |
|---|---|
| Making a set | `restic init` and `restic backup` finish, and every stored file shows a retention date |
| Hourly copies | A second backup of an unchanged file adds under 1 MB. One after 20 changed rows finishes |
| Restoring | `restic restore latest` gives back a file with the same SHA-256, and it opens with its key |
| `restic`'s own lock files | A backup made straight after another isn't blocked by a left-over lock |
| Nobody can delete | Deleting a stored version is refused for the trial identity. So is overwriting: the older version is still there |
| Damage is noticed | With one pack file replaced by a newer version full of zeros, `restic check --read-data` reports it, and the older version can still be fetched |
| A new day | A second set under another day's folder works, and the first day's set still restores |

- [ ] **Step 4:** Post the results on the issue as a table, without the bucket or account names.
- [ ] **Step 5:** Two or three days later, check that the lifecycle rule really removed the files. Task 6
  may start before this. Then, with dcltdw's yes, delete the bucket and identity, and close the issue.

---

### Task 1: Small fixes, and when the tests run

**Files:** Modify `people/failures.py`, `people/tests/test_failures.py`,
`people/tests/test_clock_put_right.py`, `docs/requirements/incoming-requirements.md` (§15),
`requirements.txt`, `.github/workflows/tests.yml`, `.gitignore`, `README.md`. Create
`.github/workflows/mac.yml`.

- [ ] **Step 1: Make the unreliable test exact.** In `test_the_email_is_kept_only_as_a_keyed_hash`,
  replace the two `assertNotIn` lines with these, which chance can't break:

```python
self.assertEqual(set(row), {"id", "email_hash", "address", "at"})
self.assertNotIn(ADA, {str(value) for value in row.values()})
self.assertRegex(row["email_hash"], r"\A[0-9a-f]{64}\Z")
```

  Then make `note` store the email in `email_hash` and run the test. Expected: FAIL. Undo that.
- [ ] **Step 2: Write the failing lock-out tests** in `people/tests/test_clock_put_right.py`

```python
def test_wrong_passwords_typed_while_the_clock_was_ahead_stop_counting(self): ...
    # 5 tries dated a year ahead, clock put right: not locked, and a right password signs in
def test_wrong_codes_typed_while_the_clock_was_ahead_stop_counting(self): ...   # the ten per account
def test_tries_of_the_last_few_seconds_still_count(self): ...  # clock moved back 2 s: still locked
```

- [ ] **Step 3: Implement.** Both counts in `people/failures.py` leave out tries dated more than one
  minute after now. The minute stops small clock corrections from freeing tries. `forget_old` also
  clears those tries. Take the matching paragraph out of the README's "If the server's clock was wrong".
- [ ] **Step 4: Add to §15's always-logged list:** "a password set for someone else".
- [ ] **Step 5: Split the workflows.** `tests.yml` runs on pull requests and `main`, on
  `ubuntu-26.04-arm` only, which is the server's own Linux. `mac.yml` runs the same commands on
  `macos-15`, on a weekly `schedule` and on `workflow_dispatch`. Pin each action to its commit, with the
  version in a comment: checkout v7.0.1 is `3d3c42e5aac5ba805825da76410c181273ba90b1`, and setup-python
  v7.1.0 is `6d4fd22b20465ccc0f7354476588e8df7c9ca0e0`.
- [ ] **Step 6: Add checksums to `requirements.txt`**, for every platform the file promises. Install with
  `--require-hashes --only-binary=:all:` in both workflows and the README. Change one digit of a
  checksum. Expected: `pip install` refuses. Undo that.
- [ ] **Step 7:** Ignore `*.bak`, `*~` and `*.swp` in `.gitignore`, so a copy of a key file can't be
  committed.
- [ ] **Step 8:** Run everything. Expected: PASS. After the merge, start the Mac workflow by hand once.

---

### Task 2: Resetting someone's sign-in

**Files:** Modify `people/temporary.py`, `people/second_step.py`, `people/views/people.py`,
`people/urls.py`, `core/access_change.py`, `core/views/warning.py`, `templates/people_list.html`,
`templates/change_warning.html`, `README.md`. Create `templates/reset_sign_in.html` and
`people/management/commands/reset_sign_in.py`. Test in `people/tests/test_reset_sign_in.py`.

**Interfaces — produces:**
- `reset_sign_in(person: Person, by: Actor, *, seen: str | None = None) -> str` returns the new
  temporary password. It raises `Refusal` and `Busy`.
- Action `person.reset_sign_in` = `RootMode()`, on a page at `/people/<id>/reset-sign-in/`.
- `python manage.py reset_sign_in <email>` does the same as `SYSTEM`, and prints the password once.

- [ ] **Step 1: Write the failing tests**

```python
def test_it_removes_the_app_and_sets_a_temporary_password_together(self): ...
    # old password, old app codes and old sign-ins all stop; must_change_password is True
def test_if_any_part_fails_nothing_changes(self): ...          # reset() made to raise: the old password still works
def test_only_root_mode_may(self): ...                         # AccountManager with TagAdmin: 403
def test_it_works_for_someone_with_no_app(self): ...           # used before giving them power
def test_not_for_your_own_or_a_deleted_account(self): ...
def test_reloading_does_not_reset_again(self): ...             # as test_people.py does with `seen`
def test_the_password_is_shown_once_and_never_logged(self): ...
def test_wrong_tries_are_forgotten(self): ...
def test_the_warning_links_to_it_in_root_mode(self): ...       # for each person marked no_app
def test_without_root_mode_the_warning_says_who_can(self): ... # "ask a root holder", and no link
def test_the_command_prints_the_password_and_nothing_else_secret(self): ...
```

- [ ] **Step 2:** Run `python manage.py test people`. Expected: FAIL.
- [ ] **Step 3: Implement.** Hash the new password before the transaction, as `set_temporary_password`
  does. Then `reset` and `set_password` run in one transaction. The page says, before the button:
  "First make sure it is really them: in person, or by calling a number you already had." After it: "They
  sign in with this password, choose their own, and set up an app. If you are about to give them more
  access, wait until they have done that." The warning's link text is "Reset their sign-in first".

  > **Changed on 2026-12-30, by the owner's decision. Don't restore the words above.** The text
  > after the button is: "They sign in with this password and choose their own. If their access
  > needs an authenticator app, they are then asked to set one up. If you are about to give them
  > more access, wait until they have chosen their own password. They are asked for the app once
  > they have the access." Someone with no tag that needs a code can't set up an app until they are
  > given one, so there is nothing to wait for.
- [ ] **Step 4:** Replace the README's `reset` snippet under "To start again" with the new command, and
  mention the page.
- [ ] **Step 5:** Run the tests. Expected: PASS. Try the page with only a keyboard.

---

### Task 3: Working behind the web server

**What was found:** run as the README says, with Caddy in front, every form is refused with a 403,
because Django thinks the page came over plain `http`. Every visitor also seems to have Caddy's address,
so five wrong passwords from anyone would lock an account for everyone. In a test on 2026-12-29,
starting `uvicorn` with `--proxy-headers --forwarded-allow-ips 127.0.0.1` fixed both, and a visitor who
sent a false `X-Forwarded-For` was not believed.

**Files:** Create `deploy/Caddyfile`, `deploy/serve.sh`, `deploy/versions.env`,
`deploy/tests/test_proxy.py`, and `operations/` with `apps.py`, `views.py` and `urls.py`. Modify
`bunnyarchives/settings.py`, `cipherdb/base.py`, `.github/workflows/tests.yml`, `README.md`.

**Interfaces — produces:**
- `deploy/serve.sh` starts `uvicorn` for the server. The README keeps `--no-proxy-headers` for
  development.
- `/up/`, a public page marked `during_setup=True`. It reads one row from the database and answers `ok`.
- `BUNNY_DATABASE_MUST_EXIST=1`: the program never makes a new database.

- [ ] **Step 1: Write the failing proxy tests** in `deploy/tests/test_proxy.py`. They start
  `deploy/serve.sh` and the real Caddy with `deploy/Caddyfile`, on spare ports, with a certificate that
  Caddy makes for itself. They are skipped if Caddy is missing, unless `BUNNY_NEED_TOOLS=1`, when they
  fail.

```python
def test_signing_in_works_through_the_proxy(self): ...         # form, password, then a page only for people signed in
def test_the_lock_counts_the_visitor_not_the_proxy(self): ...
    # 5 wrong tries from 127.0.0.1; the same account from ::1 still signs in
def test_a_false_forwarded_address_is_ignored(self): ...       # X-Forwarded-For: 203.0.113.9 isn't what is counted
def test_cookies_are_secure_and_hsts_is_sent(self): ...
def test_plain_http_goes_to_https(self): ...
def test_other_host_names_never_reach_the_program(self): ...   # nothing in uvicorn's log
def test_a_form_over_2_mb_is_refused_by_caddy(self): ...       # 413, and Django never sees it
```

- [ ] **Step 2:** Run them with Caddy 2.11.9 installed. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - `serve.sh` binds `127.0.0.1:8000`, with one worker, the two proxy options above, and
    `--limit-concurrency 200`.
  - The `Caddyfile` takes the site's address from the environment, sends everything to
    `127.0.0.1:8000`, and sets `request_body` to at most 2 MB. It imports an optional
    `/etc/caddy/bunny-tls.conf`, which only tests have.
  - `SECURE_HSTS_SECONDS` is 30 days unless `BUNNY_DEBUG` is on. Leave out subdomains and preloading,
    which can't be undone quickly.
  - Our own code still reads only `REMOTE_ADDR`.
- [ ] **Step 4: Write the failing database tests**, in `cipherdb/tests/test_base.py`

```python
def test_a_missing_database_is_not_made_when_it_must_exist(self): ...
    # the error names BUNNY_DATA_DIR, and no file or folder appears
def test_several_processes_can_open_a_new_database_at_once(self): ...   # 6 processes, 10 rounds, no "locked"
def test_the_database_and_its_wal_are_mode_0600(self): ...              # inside a folder that others can read
```

- [ ] **Step 5: Implement in `cipherdb/base.py`.** Read `PRAGMA journal_mode` first, and switch to WAL
  only if it isn't on already. SQLite doesn't wait for locks during that switch, so try again for up to
  `LOCK_WAIT_SECONDS`.
- [ ] **Step 6:** In `tests.yml`, install Caddy from `deploy/versions.env`, checking its checksum, and set
  `BUNNY_NEED_TOOLS=1`. Run everything. Expected: PASS, with no proxy test skipped on GitHub.

---

### Task 4: The install script and the update command

**Files:** Create `deploy/install.sh`, `deploy/bunny`, `deploy/systemd/*`, `deploy/tests/test_server.sh`,
`operations/copy.py`, `operations/management/commands/copy_database.py`, `docs/running/server.md`.
Modify `deploy/versions.env` and `tests.yml`. Test `copy.py` in `operations/tests/test_copy.py`.

**Interfaces — produces:**
- `copy_database(target: Path) -> None` writes a checked, still encrypted copy. `check_copy(path: Path)
  -> None` raises `BadCopy`.
- `/etc/bunnyarchives/site.env` holds the settings, and no secrets. The data is in
  `/var/lib/bunnyarchives`, and the key file is `/run/bunnyarchives-keys/keys.json`, which is in memory.
- `bunny update <commit>`, `bunny manage <command>` and `bunny status`, all run with `sudo`.
- Units: `bunnyarchives.service`, `bunnyarchives-keys.service`, and `bunnyarchives-tidy.timer`.

- [ ] **Step 1: Write the failing copy tests**

```python
def test_a_copy_made_while_others_save_is_whole(self): ...
    # 3 threads move amounts between rows during 20 copies; every copy's total is right
def test_an_unchanged_database_copies_to_the_same_bytes(self): ...   # so hourly backups send little
def test_changes_still_in_the_wal_are_in_the_copy(self): ...
def test_the_copy_is_encrypted_and_mode_0600(self): ...
def test_a_damaged_copy_is_refused(self): ...                        # one byte flipped: BadCopy
def test_a_failed_copy_leaves_no_file_and_releases_the_lock(self): ...
```

- [ ] **Step 2: Implement `copy.py`.** Inside `transaction.atomic()`, which holds the write lock, copy the
  database file **first** and its `-wal` file **second**. In that order, anything SQLite moves from the
  `-wal` file meanwhile is still in the `-wal` copy. After the transaction, open the copy, run
  `PRAGMA wal_checkpoint(TRUNCATE)`, `integrity_check` and `cipher_integrity_check`, then rename it into
  place. Refuse to run inside another transaction. Expected: PASS.
- [ ] **Step 3: Write the failing server test**, `deploy/tests/test_server.sh`. It is for a throwaway
  machine only, and refuses to run unless `BUNNY_THROWAWAY=1`. On GitHub's `ubuntu-26.04-arm` machine it
  runs `install.sh` with a made-up key file and address, then checks that:
  - the site answers through Caddy, and Task 3's sign-in test passes against it
  - running `install.sh` again changes nothing and loses no data
  - the program can't write outside its data folder, and no other user can read that folder or the keys
  - `bunny update` to the same commit works, and so does one that adds a database change
  - **an update that fails goes back**: with a commit whose migration breaks, and one whose site doesn't
    start, the old version is running again within a minute and a row saved before the update is there
  - `bunny update` refuses a commit that isn't on `main`. The test makes its own small repository, with
    its own `main`, and names it as `BUNNY_REPOSITORY` in `site.env`
- [ ] **Step 4: Implement `install.sh`.** It installs Python 3.15.3 (from `python-build-standalone`), Caddy
  and restic, each checked against `versions.env`. It makes a `bunny` user, the folders and the units,
  turns on automatic security updates without automatic restarts, and then installs the
  commit it is given, which only this first time may be one that isn't on `main`.
- [ ] **Step 5: Implement `bunny update`.** Each version has its own folder and packages under
  `/opt/bunnyarchives/releases/<commit>`, and a link names the current one.
  1. Fetch and install the new version beside the old one, and run `manage.py check`.
  2. Stop the site. Copy the database to `before-update/`, keeping the last three.
     The daily tidy also deletes each copy 30 days after it was made, like backups: kept longer,
     it would hold what was purged later (dcltdw's decision, 2026-12-31). What a copy that was
     cut off left there goes at the same age.
     Before the tidy deletes any old database copy, here or among those a restore set aside, it
     checks the live database's health. If it is damaged, or can't be checked, everything is kept:
     the copies may be the only good data left (dcltdw's decision, 2026-12-31, issue #115).
     Nor is any deleted while the site is closed after a restore: until it is opened, the restore
     may prove to be the wrong one (dcltdw's decision, 2026-12-31, issue #115).
  3. Migrate, switch the link, start, and wait up to 30 seconds for `/up/`.
  4. If any of step 3 fails, put back the copy and the link, start the old version, and say so.
- [ ] **Step 6: Write the units.** The site runs as `bunny` with `UMask=0077`, `ProtectSystem=strict`,
  `PrivateTmp=yes` and `NoNewPrivileges=yes`. Tidy runs daily, and only if `timedatectl` says the clock is
  synchronised, because a wrong clock can make it delete too much.
- [ ] **Step 7:** Add the server test to `tests.yml` as a job of its own. Expected: PASS on GitHub.
- [ ] **Step 8:** Write "Update the site" and "Run a command" in `docs/running/server.md`.

---

### Task 5: Keys, and the server in AWS

**Files:** Create `deploy/aws/storage.yaml`, `deploy/aws/server.yaml`, `deploy/fetch_keys.py`,
`deploy/make_keys.py`. Modify `bunnyarchives/keys.py`, `requirements.txt` (boto3 and what it brings in),
`docs/running/server.md`. Test in `deploy/tests/test_keys_in_aws.py`, using botocore's `Stubber`.

**Interfaces — produces:**
- A fourth key, `backup` (43 or more random characters), in `keys.py`. `python -m bunnyarchives.keys
  add-missing <path>` adds it to an older key file, and changes nothing already there.
- One encrypted parameter in AWS, `/bunnyarchives/keys`, holding the whole key file. It is in both regions.
- Stack parameters `SiteAddress`, `Commit`, `AmiId` and `Practice` (`true` or `false`). The last becomes
  `BUNNY_PRACTICE` in `site.env`.

- [ ] **Step 1: Write the failing tests**

```python
def test_making_keys_never_prints_or_writes_them(self): ...    # stdout, stderr and the disk are checked
def test_making_keys_never_replaces_any(self): ...             # one in either region: nothing is changed
def test_both_regions_get_the_same_keys(self): ...
def test_fetched_keys_go_only_to_memory(self): ...             # refuses a target that isn't on tmpfs
def test_a_failed_fetch_says_why_without_the_value(self): ...
def test_add_missing_keeps_the_keys_there_are(self): ...
```

- [ ] **Step 2: Implement the key scripts.** `make_keys.py` makes the keys in memory, and stores them in
  both regions. It then tells the person to copy the parameter from the AWS website into the shared
  password manager. `fetch_keys.py` is what `bunnyarchives-keys.service` runs at each start.
- [ ] **Step 3: Write `storage.yaml`** (Oregon). Both buckets are private, encrypted and versioned, and
  stay if the stack is deleted.
  - **Backups:** Object Lock in **compliance** mode for 30 days, and a lifecycle rule that expires files
    after 30 days and old versions a day later.
  - **Removals:** no lock and no expiry, as entries are kept for good. Its policy refuses every write
    that could overwrite, and every delete (see the notes under Task 8).
- [ ] **Step 4: Write `server.yaml`**, which must work unchanged in Ohio and Oregon: one `t4g.medium` with
  `CpuCredits: standard`, a 60 GB encrypted disk, a fixed address, ports 80 and 443 only, IMDSv2 only, and
  Session Manager. Its first start checks out `Commit` and runs `install.sh`.
  - **The server's identity may** read `/bunnyarchives/keys`; read and write the backups bucket, deleting
    only under `*/locks/*`; and read and add to the removals bucket, never delete.
  - **With `Practice=true` it may only read both buckets**, and may send no health figures.
  - **`AmiId` must never change by itself.** A new value makes AWS replace the server and its disk. So the
    template takes a fixed ID, not "the latest", and a stack policy refuses to replace the server.
- [ ] **Step 5:** Run `cfn-lint` on the templates, in `tests.yml` too. Expected: no errors.
- [ ] **Step 6: Write "Set up AWS" in `docs/running/server.md`**, for dcltdw to follow: a second sign-in
  step on the account, access for both volunteers, and a spending alert at $75; then the keys, the two
  stacks, the address record (kept for 5 minutes, so it can be moved quickly), and the setup wizard.
- [ ] **Step 7: Build it for real**, with dcltdw, by following those steps exactly. Fix the steps wherever
  they were wrong. Expected: the site opens at its address with no warning, a phone signs in, restarting
  the server brings the site back by itself, and `bunny update` works. **Costs about $33 a month from
  here on.** Ask dcltdw whether to keep it running between tasks.

---

### Task 6: Hourly backups

**Needs Task 0 to have passed.**

**Files:** Create `operations/backup.py`, `operations/management/commands/backup.py`, and a service and
timer in `deploy/systemd/`. Modify `deploy/bunny`, `docs/running/server.md`, `tests.yml`. Test in
`operations/tests/test_backup.py`, with the real restic and a folder in place of S3.

**Interfaces — produces:**
- `back_up(now: datetime) -> None`; `last_good() -> datetime | None`; `BACKED_UP`, a tuple naming the
  database files
- `newest_copies() -> Iterator[Snapshot]`, newest first across all days, with `Snapshot(day: date, id: str,
  made_at: datetime)`; `fetch(snapshot, into: Path) -> None`
- `BUNNY_BACKUPS`: where sets are kept, one folder a day, such as `.../daily/2026-12-29`. Unset: no
  backups, as on a developer's computer.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_first_of_a_day_starts_a_new_set(self): ...            # days go by UTC
def test_later_ones_the_same_day_add_little(self): ...             # unchanged: under 1 MB more
def test_a_backup_can_be_fetched_and_opened(self): ...
def test_it_holds_the_settings_and_never_the_keys(self): ...
def test_only_a_checked_backup_counts_as_good(self): ...           # damaged copy, restic failing, storage gone: last_good stays
def test_two_never_run_at_once(self): ...                          # the second says so and stops, without an error
def test_a_day_with_no_backup_is_skipped_over(self): ...           # newest_copies goes on to the day before
def test_a_practice_server_never_backs_up(self): ...               # BUNNY_PRACTICE=1: refused
def test_the_restic_password_is_not_in_its_arguments_or_errors(self): ...
```

- [ ] **Step 2: Implement.** Copy each file in `BACKED_UP` with `copy_database`, to the same place each
  time, together with `site.env` and the `Caddyfile`. Run restic with its password in the environment. The
  backup is good once restic succeeds and lists the new snapshot; then save the time. Leave the copy on
  the disk, still encrypted, so that the next run is quick.
- [ ] **Step 3: Check one for real each day.** The first backup of a day also fetches the newest one from
  the day before, and runs `check_copy` on it. If that fails, the run counts as failed.
- [ ] **Step 4:** The timer runs hourly, and catches up after the server was off. `bunny update` also makes
  a backup before it starts, and `bunny backup` runs one by hand.
- [ ] **Step 5:** Run the tests. Expected: PASS, with none skipped on GitHub.
- [ ] **Step 6: On the real server**, with dcltdw's yes: update, wait for two hourly backups, and fetch one
  on the server. Try to delete a stored version as the account's administrator. Expected: AWS refuses.
  **Files stored from now on can't be deleted for 30 days by anyone**, so say that before starting.

---

### Task 7: Alerts

**Files:** Create `operations/health.py`, `operations/management/commands/report_health.py`,
`deploy/aws/alerts.yaml`, and a service and timer. Modify `deploy/aws/server.yaml` (the server may send
figures), `docs/running/server.md`. Test in `operations/tests/test_health.py`.

**Interfaces — produces:** `measure(now: datetime) -> dict[str, float]`. Every 5 minutes, its figures go to
CloudWatch in `us-east-1`, where Amazon keeps the results of its uptime checks.

| Alert | When both volunteers are emailed |
|---|---|
| The site doesn't answer | Amazon's check of `https://<address>/up/` has failed for 3 minutes |
| `BackupAgeMinutes` | Over 90, or no figure has arrived |
| `CertificateDaysLeft` | Under 14 |
| `DiskFreePercent` | Under 15 |
| `RemovalsWaitingMinutes` (sent from Task 8 on) | Over 15 |

- [ ] **Step 1: Write the failing tests**

```python
def test_each_figure(self): ...
def test_never_backed_up_counts_as_very_old(self): ...
def test_one_figure_failing_does_not_stop_the_others(self): ...
def test_a_certificate_that_cannot_be_read_counts_as_0_days(self): ...
def test_no_names_or_addresses_are_sent(self): ...
def test_a_practice_server_sends_nothing(self): ...      # it would hide trouble on the real one
```

- [ ] **Step 2: Implement.** `CertificateDaysLeft` comes from connecting to our own address and reading the
  certificate really in use. A missing figure counts as bad for every alert, so a dead server can't look
  healthy. Volunteers' email addresses are stack parameters.
- [ ] **Step 3:** Write "What each alert means, and what to do" in `docs/running/server.md`, one short
  section each. Include checking monthly whether the server needs a restart, and never within three days
  of an event.
- [ ] **Step 4: Try it for real**, with dcltdw's yes. Both addresses confirm the subscription. Stop the site
  for five minutes. Expected: an email when it stops, and one when it is back. Trigger each other alert
  with `aws cloudwatch set-alarm-state`. Expected: an email for each. This adds about $3 a month.

---

### Task 8: The removal list

**Files:** Create `operations/models.py`, `operations/removals.py`, `operations/storage.py`,
`operations/management/commands/send_removals.py`, and a service and timer. Modify `core/save.py`,
`core/records.py` (`NOT_RECORDS`), `operations/health.py`. Test in `operations/tests/test_removals.py`,
`operations/tests/test_storage.py` and `core/tests/test_save.py`.

**Interfaces — produces:**

```python
# core/save.py: called inside save's transaction, after the checks, with every line it wrote
def on_saved(hook: Callable[[tuple[Change, ...]], None]) -> None
# operations/storage.py: "folder:/path", or "s3://bucket/prefix", from BUNNY_REMOVALS
class Storage(Protocol): put(name: str, data: bytes); names() -> Iterator[str]; get(name: str) -> bytes
class Unreachable(Exception)
# operations/removals.py
def register(what: str, *, find, repeat) -> None      # how to notice one, and how to do it again
def send_waiting() -> tuple[int, int]                 # sent, still waiting
```

`Removal` columns: `id`, `what`, `record_kind`, `record_id`, `person_id` (from whom, if anyone), `names`
(parts or tags), `change_id`, `made_at`, `sent_at`. Its rows are never cleared (decision 6). Each is stored
as `<year>/<month>/<id>.json`, with those columns except `sent_at`, and `"version": 1`.

| `what` | Noticed when |
|---|---|
| `deleted` | A record is deleted by itself. What goes along with a parent isn't listed, as repeating the parent's deletion takes it too |
| `purged` | Parts are purged. This includes an authenticator reset |
| `taken-away` | A grant's `removed_at` is set |
| `tags-dropped` | A Role's `tags` loses any |
| `password-changed` | A stored password changes, by anyone |

- [ ] **Step 1: Write the failing tests**

```python
def test_each_kind_is_noted_in_the_same_transaction(self): ...     # an undone save leaves no row
def test_nothing_else_is_noted(self): ...                          # creating, giving, adding a tag, restoring
def test_late_and_repeated_removals_are_not_noted(self): ...       # superseded lines; before == after
def test_it_is_sent_as_soon_as_the_save_is_done(self): ...
def test_entries_hold_ids_only(self): ...                          # no name, email, value or hash
def test_unreachable_storage_does_not_stop_the_removal(self): ...
    # the tag is gone at once, the page answers within 5 s, the row waits
def test_waiting_ones_are_sent_later_and_only_once(self): ...
def test_tidy_never_clears_them(self): ...
def test_every_record_type_that_can_be_deleted_is_covered(self): ...
def test_a_practice_server_never_sends(self): ...
```

- [ ] **Step 2: Implement.** Send on commit, waiting at most 2 seconds to connect and 2 for an answer, with
  no second try. A timer runs `send_removals` each minute for whatever is left.

  > **Changed on 2026-12-30, by the owner's decision. An entry is added, never overwritten.** The
  > removals bucket's policy (`deploy/aws/storage.yaml`) refuses any write without the header
  > `If-None-Match: *`, so the sender must send it, with boto3's `IfNoneMatch="*"`. AWS answers
  > `412 Precondition Failed` when the name is taken, as a resend no longer silently overwrites:
  > read that entry back, and count it sent only if it matches what was to be sent. If it doesn't,
  > leave the row waiting and alert. So `Removal.id` must be a UUID, never a number that a restored
  > or rebuilt database could hand out again. A `409 Conflict` is not sent either: leave the row
  > for the next run.

  > **dcltdw's decision, 2026-12-30: nobody deletes an entry either.** The same policy refuses
  > `s3:DeleteObject` and `s3:DeleteObjectVersion` to everyone, so nothing here may delete from that
  > storage, and entries made while trying things on the real server stay for good. It doesn't stop
  > a lifecycle rule, or somebody changing the policy. If an entry ever really must be removed, the
  > policy has to be changed first.

- [ ] **Step 3:** Run the tests. Expected: PASS. On the real server, with a made-up person, take away a
  tag, and find its entry in Oregon within a few seconds. Then, with that real entry and a volunteer's
  sign-in (CloudShell), fetch it (`aws s3api get-object`) and confirm that these are all refused, in
  this order: a second write under its name of the same content (`aws s3api put-object --body` the
  fetched file, with and without `--if-none-match '*'`); a delete (`aws s3api delete-object`); and
  last, a delete with `--version-id`. See that the entry is as it was. Same content and that order,
  so that a missing refusal would do as little harm as it can.

---

### Task 9: Restoring

**Files:** Create `operations/closed.py`, `operations/middleware.py`, `templates/closed.html`, commands
`restore_backup`, `repeat_removals` and `open_site`, and `docs/running/restore.md`. Modify
`operations/removals.py`, `deploy/bunny`, `bunnyarchives/settings.py`, `deploy/tests/test_server.sh`. Test
in `operations/tests/test_closed.py` and `test_restore.py`.

**Interfaces:**
- Consumes: `newest_copies`, `fetch`, `check_copy`, `Storage`, `register`, `reset_sign_in`.
- Produces: `closed.close()`, `closed.is_closed() -> bool`, `closed.open_site()`, kept as a file in the data
  folder so a restored database can't change it; `repeat_missing() -> Repeated(done: int, absent: int,
  refused: tuple[str, ...])`; `bunny restore` and `bunny open`.

- [ ] **Step 1: Write the failing tests**

```python
def test_everything_removed_since_the_backup_is_removed_again(self): ...   # one test for each `what`
def test_what_the_backup_already_had_is_not_repeated(self): ...
def test_an_old_removal_whose_log_line_was_tidied_is_not_repeated(self): ...   # decision 6
def test_a_second_restore_does_not_repeat_the_first_ones(self): ...        # Review Focus 3
def test_a_removal_of_something_newer_than_the_backup_is_counted_as_absent(self): ...
def test_a_changed_password_stops_working_until_it_is_set_again(self): ...
def test_a_refused_removal_is_listed_and_the_site_cannot_be_opened(self): ...  # too few root holders
def test_an_unknown_kind_stops_the_restore(self): ...
def test_all_sign_ins_end(self): ...
def test_while_closed_only_root_mode_gets_past_signing_in(self): ...       # every route is tried
def test_a_damaged_newest_backup_falls_back_to_the_one_before_and_says_so(self): ...
def test_an_existing_database_is_never_overwritten(self): ...              # moved aside, only with --replace
def test_if_the_removal_list_cannot_be_read_the_site_stays_closed(self): ...
```

- [ ] **Step 2: Implement `repeat_missing`.** Take the entries in storage whose `id` has no `Removal` row,
  oldest first, and do each as `SYSTEM`. **Save the original entry as a row with the same `id` in the same
  transaction**, or the next restore would repeat it. Only names missing from the database are fetched.
  `password-changed` empties the password. Nothing here deletes an entry: the storage refuses it
  (dcltdw's decision, see Task 8).

  An unknown or refused entry stops a restore, and entries can't be deleted. So a person can skip
  one named entry, by its id, after typing a confirmation (dcltdw's decision, 2026-12-30). Its row is
  saved as skipped, so that no later restore of that database stops on it.
  The databases that a restore sets aside are deleted after 30 days, like backups, by the daily
  tidy: kept for good, they would hold what was purged later (dcltdw's decision, 2026-12-31).
  A server that has been broken into could add false entries, so restore asks before it carries
  any out: it says how many the backup lacks, by kind, and the number is typed (dcltdw's decision,
  2026-12-31).
  The owner accepts that a restore may blank passwords that were only re-scrambled by a stronger
  method: password upgrades stay on the list (dcltdw's decision, 2026-12-31).
- [ ] **Step 3: Implement `bunny restore`:** close the site, fetch the newest copy that passes
  `check_copy`, put it in place, migrate, end all sign-ins, repeat the removals, and start. It ends with
  what it did, how old the backup was, and what to do next. `bunny open` refuses while a removal is
  refused or the list hasn't been read.
- [ ] **Step 4:** Add to the server test: install, back up to a folder, remove a tag, restore, and check
  that the tag is still gone. Run everything. Expected: PASS.
- [ ] **Step 5: Write `docs/running/restore.md`** in the order of the design's "Restoring the site": when to
  restore and when to wait (§20); building a server in Ohio or Oregon; `bunny restore`; getting a root
  holder in, with `reset_sign_in` if their password was changed; a marked place each for Stripe
  (piece 19) and the laptop (piece 36); what to check; moving the web address; `bunny open`.

---

### Task 10: A practice restore in Oregon

**Files:** Modify `docs/running/restore.md`, and whatever turns out to be wrong.

This shows that the written steps work. The stand-in's own practice, which the design asks for before the
site opens, comes later and uses the same page.

- [ ] **Step 1:** With dcltdw's yes, put made-up people on the real server, wait for a backup, then delete
  one account, take one tag away and change one password.
- [ ] **Step 2:** Follow `restore.md` in Oregon with `Practice=true` and a spare address, typing only what it
  says. Note the time at the start and end, and every place where the steps were unclear or wrong.
- [ ] **Step 3: Check.** Expected: the account is still deleted, the tag is still gone, the old password
  fails, nobody is still signed in, and a visitor sees the closed page until `bunny open`. The practice
  server wrote nothing to either bucket: list both by date.
- [ ] **Step 4:** With dcltdw's yes, delete the practice server the same day. It costs about a dollar.
- [ ] **Step 5:** Fix the steps, and open the pull request. Say how long the restore took, that pieces 9 to
  11 are complete, and that piece 12 needs its own plan.
