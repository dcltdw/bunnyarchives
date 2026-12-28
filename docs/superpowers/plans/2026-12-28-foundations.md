# Foundations (T3 and pieces 1 to 8) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A bunnyarchives site that can be installed from nothing, with an encrypted database, a
change log behind every save, accounts, tags and Roles, root mode, and a setup wizard.

**Architecture:** One Django program. `core` holds records, the change log, permissions and
policies, and imports nothing from the other parts. `people` holds accounts and sign-in. `first_run`
holds the setup wizard and Bootstrap Lock. A small database connector, `cipherdb`, sits under all of
them. Every change to a record goes through one function, `core.save.save`.

**Tech Stack:** Python 3.15, Django 6.1.4, sqlcipher3 0.7.0, uvicorn, WhiteNoise, argon2-cffi,
cryptography, PyOTP, segno. Django's own test runner.

**Spec:** [2026-12-27-site-and-laptop-design.md](../specs/2026-12-27-site-and-laptop-design.md)
("the design"). Requirements, cited as §:
[incoming-requirements.md](../../requirements/incoming-requirements.md).

**Issue:** #42

## How the work is divided

| Task | Piece | Pull request |
|---|---|---|
| 0 | T3 | None. Throwaway |
| 1 | 1 | Project, encrypted database, automated tests |
| 2 | 2 | Records, the change log and the single way to save |
| 3 | 2 | Deleting, restoring, purging and late changes |
| 4 | 3 | Awaiting Merge |
| 5 | 4 | Accounts, sign-in and lock-out |
| 6 | 4 | Sign-up and changing a password |
| 7 | 5 | Tags, Roles and grants |
| 8 | 5 | The permission function, and every page asking it |
| 9 | 6 | Authenticator codes |
| 10 | 6 | Root mode and the root log |
| 11 | 7 | Tag and Role screens, with the access-change warning |
| 12 | 7 | Accounts set up by staff |
| 13 | 8 | Policies and server settings |
| 14 | 8 | Setup wizard and Bootstrap Lock |

Each task needs the one before it. Do them in order, and start each from `main` after the previous
pull request is merged.

### Finishing a task

Every task from 1 to 14 starts and ends the same way. The tasks don't repeat this.

1. **Before the branch:** create an issue for the task, add it to project 9, and set it to In
   Progress. Make a worktree at `~/Github/.worktrees/bunnyarchives/<branch>`.
2. **Commit** after each passing test step, with the model's `Co-Authored-By:` line.
3. **Run everything** in a clean checkout: `python manage.py test`, then `python manage.py check`,
   then `python manage.py makemigrations --check`.
4. **Add a changelog entry** under `[Unreleased]`, in the same pull request.
5. **Open the pull request** with the `dcltdw:opening-a-pr` skill and `Closes #N`. Then stop and wait
   for dcltdw's approval. Never merge without it.

### Reading the test lists

Where a test's body is `...`, its name and comment say exactly what to check. Write those assertions,
and watch the test fail before writing the code. Tests with a body fix a value or a name that other
tasks rely on, so keep them as written.

## Global Constraints

- The MVP runs on Macs and iPhones. Avoid Mac-only features. Don't test on Windows.
- The server is ARM Linux. It needs glibc 2.34 or newer, because `cryptography` does.
- Every package is pinned to an exact version in `requirements.txt`, including the ones other
  packages bring in. Each must have a ready-made build for Python 3.15 on Mac (Intel and Apple) and
  Linux (ARM and Intel).
- Nothing is loaded from another site: no outside scripts, fonts or images.
- IDs are random GUIDs and are never reused.
- Times are stored in UTC and shown in the campaign's time zone. Money is stored in whole cents.
- An unencrypted copy of the database or a key is never written to disk, even for a moment.
- Credentials never appear in the change log, the root log, an error message or program output, not
  even as a hash. The one exception is a new temporary password or set-up code, shown once.
- No rule means no access.
- Invalid values are refused with an explanation, never changed silently.
- Meaning is never shown by colour alone. Everything works from a keyboard.
- `core` never imports from `people` or `first_run`.
- The repository is public. No real names, emails or keys, including in tests. Use
  `ada@example.org` and similar.
- Tag, Role and policy names match §15 and §22 exactly.

## Review Focus

Likely problems that the design doesn't spell out. Each has a test in the task named.

1. **A double-click on Save** sends the same edit twice. The second must not be reported as a
   conflict (Task 4).
2. **Text from a browser has different line endings** from the stored text. An untouched box must not
   count as an edit (Task 2).
3. **An email typed with capitals or a trailing space**, as iPhones do. It must reach the same
   account and the same lock-out count (Task 5).
4. **An authenticator code typed as "123 456"**, or just as it changes. Both must work (Task 9).
5. **Someone confirms an access change after another person has changed the same Role.** They must
   see a fresh warning, not apply the old one (Task 11).

## Decisions made while planning

The design left these open. dcltdw should check them while reviewing this plan.

| # | Decision | Why |
|---|---|---|
| 1 | One stale field refuses the whole click, and everything typed is kept as *Awaiting Merge* | The design says one click applies completely or not at all |
| 2 | The root log leaves out the values of medical and contact fields. The change log still has them | Nobody can delete root log rows. With the values there, the laptop could never remove medical data after an event (P24) |
| 3 | Bootstrap Lock counts only root holders who have set up their authenticator | Until then their root tag does nothing. The site could otherwise open with no working root holder |
| 4 | The wizard opens only with a one-time code printed by a command on the server | Otherwise the first stranger to find a new site could take it over |
| 5 | Root can't be removed if that would leave fewer holders than the P14 minimum, not just fewer than 2 | It matches how the design treats sync |
| 6 | Wrong authenticator codes and wrong root-mode passwords count towards the same five tries | Six digits can be guessed if tries are free |
| 7 | Accounts set up by staff, and temporary passwords, are Task 12 | §15 asks for them, but no piece in the design lists them |
| 8 | Only policies something already uses are defined now: P5, P12, P13, P14, P19 and P30. Later pieces add theirs | A settings page full of switches that do nothing would mislead |
| 9 | Mutually exclusive tag groups wait for step 3, with the AND rule | No tag that ships belongs to such a group |

## Files

```
manage.py  requirements.txt  .github/workflows/tests.yml
bunnyarchives/  settings.py  urls.py  asgi.py  keys.py
cipherdb/       base.py                      the Django-SQLCipher connector
core/           records.py  save.py  place.py  merge.py  testing.py
                tags.py  roles.py  grants.py  access.py  pages.py  access_change.py
                root_log.py  policies.py  ops.py  models.py  middleware.py  views/  urls.py
people/         models.py  sign_in.py  failures.py  second_step.py  middleware.py  views/  urls.py
first_run/      models.py  setup.py  middleware.py  views.py  urls.py
templates/  static/
```

Each app has a `tests/` folder with one file per module, named `test_<module>.py`.

## What later pieces rely on

Nothing here blocks these. Tasks must not remove what they need.

| Later piece | What it needs, and where it comes from |
|---|---|
| 9 Server setup | A second source of keys: add one to `keys.py`. A daily timer for `manage.py tidy` (Task 13). Caddy must replace `X-Forwarded-For`, so nobody can choose the address the lock-out sees |
| 11 Removal list | Every deletion, purge, and removed tag or Role is a `Change` with its own ID (Tasks 2, 3, 7). Password and authenticator changes are too |
| 12 Email | An email when an edit is refused, "notice plus link only" (§12). Task 4 stores the record but sends nothing |
| 15, 16 Bans, deletion | `end_sign_ins` (Task 5). The root-count check already covers deleting a person (Task 7). Piece 15 must add banned people to it, and piece 16 must stop a root holder deleting their own account |
| Any piece that adds a tag | §15 asks that `TagAdmin` holders are told which Role a new tag is suggested for. Nothing needs it until the first update after a real install |
| 29 Load test | Each password check uses about 100 MB of memory for a moment. Include many people signing in at once |
| 30 Laptop | How long a sign-in lasts is one setting, because it is 24 hours there. `get_key` is called at connection time, so a passphrase can supply the key after start. `place.here()` tells machines apart |
| 33 Sync | `Change` lines hold everything needed to repeat an action elsewhere under the same IDs. Versions are kept apart from the log, so clearing old lines loses none |
| 33 Sync, P12 off | `may_clear(change)` (Task 13) must start checking that the line has been synced |
| 34 Permission at sync | `tags_at(person_id, moment)` (Task 7) |
| 37 Clean-up | `Change` rows can be edited by the clean-up job. Root log rows can't, and hold no medical values |
| 42 Dashboards | Pages that refresh themselves must not keep root mode alive (Task 10) |

---

### Task 0: Trial T3, Django with SQLCipher (throwaway)

**If any check fails, stop and ask dcltdw.** Don't work around it, and don't start Task 1.

**Files:** everything goes on a branch named `trial-t3-sqlcipher`, in its own worktree. It is pushed
so GitHub can run it on ARM Linux, and is never merged.

**What is known already.** While this plan was written, a quick probe on the Intel Mac passed most of
these checks. It hasn't been run on ARM Linux. It found that:

- `sqlcipher3` connections have no `getlimit`, which Django 6.1 calls when saving. The connector must
  supply it: 250000 variables and 2000 columns, the limits this build reports.
- Django's `sqlite3` connector names Python's own `sqlite3` module directly. The date, time, boolean
  and decimal converters must be registered on `sqlcipher3` too, and the cursor class rebuilt on
  `sqlcipher3`'s cursor.
- `manage.py test --parallel` fails, because Django's worker set-up opens the database without a key.
- `INSERT OR REPLACE` gets past a trigger that forbids deleting (used in Task 10).

- [ ] **Step 1:** Create an issue "Trial T3: Django with SQLCipher", add it to project 9, and make the
  worktree.
- [ ] **Step 2:** Write the smallest Django project with a connector and one table that has text,
  decimal, date, date-time, JSON, boolean and GUID columns. Use a 64-digit hex key, `PRAGMA
  journal_mode=WAL` and `"transaction_mode": "IMMEDIATE"`.
- [ ] **Step 3:** Write one script or test for each check:

| Check | Passes when |
|---|---|
| Saving | Every column type comes back equal, and 3000 rows save in one call |
| Database changes | `migrate` works from nothing, and a second migration that changes a column's type keeps its rows |
| Unreadable without the key | Plain `sqlite3`, SQLCipher with no key, and SQLCipher with a wrong key all fail with "file is not a database". A known string saved in a row isn't found in the raw bytes of the database, its `-wal` file or the backup |
| Many at once | Two processes with four threads each add 200 rows in total, with no "database is locked" error |
| Backup while in use | `connection.backup()` into a keyed file finishes while another thread keeps saving. The copy passes `PRAGMA integrity_check` and `PRAGMA cipher_integrity_check` |
| Backup without a key | `connection.backup()` into a file with no key is refused |

- [ ] **Step 4:** Run it on the development Mac. Expected: every check passes.
- [ ] **Step 5:** Add a workflow that runs on pushes to this branch, on `ubuntu-24.04-arm` and
  `macos-15`. Push, then read the logs with `gh run view --log`. Expected: every check passes on both.
- [ ] **Step 6:** Post the results on the issue as a table: check, Intel Mac, Apple Mac, ARM Linux.
  Close it, and set its card to Done.
- [ ] **Step 7:** Tell dcltdw the result. If every check passed, ask before deleting the branch and
  worktree, then start Task 1. Write Task 1's connector afresh, using what the trial taught.

---

### Task 1: Project, encrypted database, automated tests

**Files:** Create `manage.py`, `requirements.txt`, `bunnyarchives/*`, `cipherdb/base.py`,
`core/testing.py`, `core/views/home.py`, `templates/base.html`, `static/site.css`,
`.github/workflows/tests.yml`. Modify `README.md` (how to run it) and `.gitignore` (the data folder).

**Interfaces — produces:**
- `bunnyarchives.keys.get_key(name: str) -> str`, `MissingKey`, `BadKey`. Names: `database`,
  `django-secret`, `authenticator`.
- `python -m bunnyarchives.keys make <path>` writes a new key file.
- `core.testing.Runner`, `BunnyTestCase`, `BunnyTransactionTestCase`. All later tests use these.
- Environment variables: `BUNNY_MODE` (`site` only, for now), `BUNNY_DATA_DIR`, `BUNNY_KEYS_FILE`,
  `BUNNY_HOSTS`, `BUNNY_DEBUG`.

- [ ] **Step 1: Write the failing key tests** in `bunnyarchives/tests/test_keys.py`

```python
def test_missing_key_names_the_key_only(self):
    with self.assertRaisesMessage(MissingKey, "database"): get_key("database")
def test_key_file_others_can_read_is_refused(self):      # file mode 0644
    with self.assertRaisesMessage(BadKey, "0600"): get_key("database")
def test_database_key_must_be_64_hex_digits(self):
    with self.assertRaises(BadKey) as e: get_key("database")   # value is "hunter2"
    self.assertNotIn("hunter2", str(e.exception))
def test_make_never_overwrites(self):
    make(path); self.assertRaises(FileExistsError, make, path)
```

- [ ] **Step 2:** Run `python manage.py test bunnyarchives`. Expected: FAIL, no `keys` module.
- [ ] **Step 3: Implement `keys.py`.** The key file is JSON, mode 0600, and holds the three names.
  `database` is 32 random bytes in hex, `authenticator` is a Fernet key, and `django-secret` is 50
  random characters. Read the file each time `get_key` is called, never at import.
- [ ] **Step 4: Write the failing connector tests** in `cipherdb/tests/test_base.py`: the "saving",
  "unreadable without the key", "many at once" and both "backup" checks from Task 0, plus:

```python
def test_settings_do_not_contain_the_key(self):
    self.assertNotIn(get_key("database"), repr(settings.DATABASES))
def test_no_key_means_no_database(self):        # get_key patched to raise MissingKey
    self.assertRaises(MissingKey, connection.connect)
    self.assertFalse(self.path.exists())
def test_wrong_key_says_so(self):
    with self.assertRaisesMessage(OperationalError, "key"): self.open_with("cd" * 32)
```

- [ ] **Step 5: Implement `cipherdb.base.DatabaseWrapper`**, a subclass of Django's `sqlite3` one.
  - `OPTIONS` holds `"key_name": "database"`, never the key. `get_new_connection` calls `get_key`.
  - `PRAGMA key` runs first, on the raw connection, so Django never logs it. Read `sqlite_master`
    straight after, to find out at once if the key is wrong.
  - After that come foreign keys on, `legacy_alter_table` off, WAL, and a 20 second wait for locks.
- [ ] **Step 6: Implement `settings.py` and the test runner.**
  - Transaction mode is `IMMEDIATE`, so two saves can't both read before either writes.
  - Install `contenttypes`, `auth` and `sessions`, but not `admin`.
  - Use Django's built-in Content Security Policy, with `default-src 'self'` and `data:` allowed for
    images only. Session and CSRF cookies are `Secure` and `HttpOnly` unless `BUNNY_DEBUG` is on.
  - The program refuses to start if `BUNNY_MODE` isn't `site`.
  - `Runner` uses a fast password hasher. It names the test database after its process ID, so several
    `manage.py test <app>` commands can run side by side. That replaces `--parallel`.
- [ ] **Step 7: Write the failing page tests**, then the home page and `base.html`.

```python
def test_home_page_loads(self): self.assertEqual(self.client.get("/").status_code, 200)
def test_only_our_own_files_may_load(self):
    self.assertIn("default-src 'self'", self.client.get("/")["Content-Security-Policy"])
```

- [ ] **Step 8:** Run `python manage.py test`. Expected: PASS. Start `uvicorn bunnyarchives.asgi:application`
  and open the page. Expected: it is styled, with no errors in the browser's console.
- [ ] **Step 9: Add the workflow.** It runs on pull requests and on `main`, on `ubuntu-24.04-arm` and
  `macos-15`, with the three commands from "Finishing a task". Give it read-only permissions.
  Expected: both pass on the pull request.

---

### Task 2: Records, the change log and the single way to save

**Files:** Create `core/records.py`, `core/save.py`, `core/place.py`. Modify `core/models.py`,
`core/testing.py`. Add test-only record types in `core/tests/models.py`.

**Interfaces — produces:**

```python
# core/records.py
class PartKind(Enum): CONTENT; STATE; CREDENTIAL
@dataclass(frozen=True)
class Part: kind: PartKind; medical: bool = False; contact: bool = False
class Record(models.Model):              # abstract
    id: UUID; created_at; created_by: UUID | None; deleted: bool; deleted_by_parent: bool
    kind: ClassVar[str]                  # its name in the log, e.g. "role". Never changes
    parts: ClassVar[dict[str, Part]]     # field name -> Part
    parent_field: ClassVar[str | None] = None
    always_logged: ClassVar[bool] = False
    def event_id_for_log(self) -> UUID | None      # None unless a type overrides it
    objects        # leaves out deleted records
    all_objects    # includes them
def all_kinds() -> dict[str, type[Record]]

# core/save.py
@dataclass(frozen=True)
class Actor: person_id: UUID | None; root_mode: bool = False
SYSTEM = Actor(None)
@dataclass(frozen=True)
class Create: record: Record
@dataclass(frozen=True)
class Update: record: Record; values: dict[str, Any]; based_on: dict[str, UUID | None] = {}
@dataclass(frozen=True)
class Saved: action_id: UUID; changes: tuple[Change, ...]; superseded: tuple[Change, ...]
def save(*ops, by: Actor, made_at: datetime | None = None) -> Saved
def versions(record: Record) -> dict[str, UUID | None]
def after_save(*kinds: str)              # decorator: check(ops, by) -> None, may raise Refusal
class StaleEdit(Exception)               # .parts: tuple[str, ...]
class Refusal(Exception)                 # a rule says no. Its text is shown to the person
class UseSave(Exception)                 # someone tried to save another way

# core/place.py
def here() -> str                        # "site". The laptop will return its own ID
```

`Change` columns: `seq` (the order, an automatic number), `id`, `action_id`, `actor_id`, `root_mode`,
`made_at`, `received_at`, `made_where`, `op`, `record_kind`, `record_id`, `part`, `event_id`,
`based_on`, `before`, `after`, `medical`, `always_logged`, `superseded`.
`PartVersion` columns: `record_kind`, `record_id`, `part`, `change_id`, `made_at`, unique on the first
three.

- [ ] **Step 1: Write the failing tests** in `core/tests/test_save.py`. `Note` is a test record with
  a CONTENT `title`, a CONTENT `body`, a STATE `status`, a medical `allergy` and a CREDENTIAL `secret`.

```python
def test_create_logs_one_line_for_the_record_and_one_per_part(self):
    done = save(Create(Note(title="A")), by=ada)
    self.assertEqual([c.part for c in done.changes], ["", "title", "body", "status", "allergy", "secret"])
    self.assertEqual({c.action_id for c in done.changes}, {done.action_id})
def test_version_is_the_id_of_the_last_change(self):
    done = save(Update(note, {"title": "B"}, versions(note)), by=ada)
    self.assertEqual(versions(note)["title"], done.changes[0].id)
def test_stale_edit_writes_nothing(self):
    old = versions(note); save(Update(note, {"title": "B"}, old), by=ada)
    with self.assertRaises(StaleEdit) as e:
        save(Update(note, {"title": "C", "status": "done"}, old), by=bea)
    self.assertEqual(e.exception.parts, ("title",)); self.assert_unchanged(note)
def test_edits_to_different_parts_do_not_conflict(self):
    old = versions(note)
    save(Update(note, {"title": "B"}, old), by=ada); save(Update(note, {"body": "x"}, old), by=bea)
def test_content_needs_the_version_it_was_based_on(self):
    self.assertRaises(ValueError, save, Update(note, {"title": "B"}), by=ada)
def test_unchanged_text_with_browser_line_endings_is_not_an_edit(self):     # Review Focus 2
    done = save(Update(note, {"body": "one\r\ntwo"}, versions(note)), by=ada)  # stored "one\ntwo"
    self.assertEqual(done.changes, ())
def test_credentials_are_logged_without_values(self):
    line = save(Update(note, {"secret": "s3cret"}), by=ada).changes[0]
    self.assertEqual((line.part, line.before, line.after), ("secret", None, None))
def test_medical_lines_are_marked(self): ...        # allergy line: medical is True
def test_a_failing_op_undoes_the_whole_action(self): ...   # record and log both unchanged
def test_after_save_check_can_refuse(self): ...     # Refusal raised, nothing written
def test_every_field_type_survives_the_log(self):   # text, cents, bool, UUID, date, date-time, JSON
    self.assertEqual(from_log(field, to_log(field, value)), value)
```

- [ ] **Step 2:** Run `python manage.py test core`. Expected: FAIL, no `core.save`.
- [ ] **Step 3: Implement** the records, the two tables and `save`.
  - Everything happens inside one `transaction.atomic()`: read versions, refuse if stale, write
    records, lines and versions, then run the `after_save` checks.
  - Every field a record type adds is listed in `parts`. Saving one that isn't raises `ValueError`.
    Fields that never change after creation, such as who a grant is for, are CONTENT.
  - `core/tests` is installed as an app called `core_tests` only when `manage.py test` runs, so its
    tables never reach a real database.
  - `based_on` is needed for CONTENT parts whose value really changes, and ignored for the others.
  - `root_mode` lines, and lines for kinds with `always_logged`, are marked `always_logged`.
  - `to_log(field, value)` and `from_log(field, value)` convert values to and from JSON.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5: Write the failing "no other way to save" tests** in `core/tests/test_one_way.py`

```python
def test_other_ways_are_refused(self):
    for attempt in (lambda: note.save(), lambda: note.delete(),
                    lambda: Note.objects.update(title="x"), lambda: Note.objects.all().delete(),
                    lambda: Note.objects.create(title="x"), lambda: Note.objects.bulk_create([Note()]),
                    lambda: Note.objects.bulk_update([note], ["title"])):
        self.assertRaises(UseSave, attempt)
def test_raw_sql_is_caught_in_tests(self):
    with self.assertRaises(UseSave), connection.cursor() as c:
        c.execute("UPDATE core_tests_note SET title = 'x'")
def test_every_table_is_a_record_or_listed(self):
    others = {m._meta.label for m in apps.get_models() if not issubclass(m, Record)}
    self.assertEqual(others, set(NOT_RECORDS))
```

- [ ] **Step 6: Implement.** `Record` and its query sets raise `UseSave` unless `save` is running.
  `core.testing.Runner` also watches every database connection and raises `UseSave` for an INSERT,
  UPDATE or DELETE on a record table outside `save`. This covers raw SQL. `NOT_RECORDS` in
  `core/records.py` maps each other table to a one-line reason. `BunnyTransactionTestCase` turns the
  watch off while it empties tables between tests.
- [ ] **Step 7:** Run `python manage.py test`. Expected: PASS.

---

### Task 3: Deleting, restoring, purging and late changes

**Files:** Modify `core/save.py`. Test in `core/tests/test_delete.py`, `core/tests/test_late.py`.

**Interfaces — produces:** `Delete(record)`, `Restore(record)`, `Purge(record, parts: tuple[str, ...])`,
all accepted by `save`.

- [ ] **Step 1: Write the failing tests**

```python
def test_deleting_a_parent_marks_its_children(self): ...    # child.deleted and child.deleted_by_parent
def test_restoring_leaves_a_child_deleted_separately(self):
    save(Delete(child_a), by=ada); save(Delete(parent), by=ada); save(Restore(parent), by=ada)
    self.assertEqual(self.deleted_ids(), {child_a.id})
def test_grandchildren_follow_too(self): ...
def test_deleting_is_one_action(self): ...                  # all lines share one action_id
def test_ordinary_lists_leave_deleted_out(self): ...        # objects does, all_objects doesn't
def test_purge_logs_names_only(self):
    line = save(Purge(note, ("allergy",)), by=SYSTEM).changes[0]
    self.assertEqual((line.op, line.part, line.before, line.after), ("purge", "allergy", None, None))
def test_purge_empties_the_field(self): ...                 # back to the field's default
def test_late_status_does_not_replace_a_newer_one(self):
    save(Update(note, {"status": "started"}), by=ada, made_at=ten_past)
    done = save(Update(note, {"status": "called"}), by=bea, made_at=ten_oclock)
    self.assertEqual(note_now().status, "started"); self.assertEqual(len(done.superseded), 1)
def test_same_moment_gives_the_same_winner_in_either_order(self): ...
```

- [ ] **Step 2:** Run `python manage.py test core`. Expected: FAIL, no `Delete`.
- [ ] **Step 3: Implement.** Find children through every `Record` type whose `parent_field` points at
  the parent's type. For STATE parts, the winner is the change with the later `(made_at, id)`. A late
  one is still logged, with `superseded` set, and the record and its version stay as they were.
  Deleted marks follow the same rule.
- [ ] **Step 4:** Run the tests. Expected: PASS.

---

### Task 4: Awaiting Merge

**Files:** Create `core/merge.py`. Modify `core/save.py`, `core/models.py`. Test in
`core/tests/test_merge.py`. The pages come in Task 8, once there is something to decide who may see them.

**Interfaces:**
- Consumes: `StaleEdit`, `versions`.
- Produces: record type `AwaitingMerge` (`owner_id`, `record_kind`, `record_id`, `part`, `based_on`,
  `submitted`, `refused_action_id`, `was_stale`, `settled` as STATE);
  `save_or_keep(*ops, by, made_at=None) -> Saved | Refused`;
  `Refused(action_id: UUID, awaiting: tuple[AwaitingMerge, ...])`;
  `diff(awaiting) -> list[DiffLine]`, where `DiffLine(kind: "same" | "yours" | "current", text: str)`;
  `settle(awaiting, by) -> Saved`.

- [ ] **Step 1: Write the failing tests**

```python
def test_refused_edit_is_kept_in_full(self):
    result = save_or_keep(Update(note, {"title": "C", "body": long_text}, old), by=bea)
    self.assertIsInstance(result, Refused); self.assertEqual(note_now().title, "B")
    kept = {a.part: a for a in result.awaiting}
    self.assertEqual(kept["body"].submitted, long_text); self.assertEqual(kept["title"].based_on, old["title"])
    self.assertEqual((kept["title"].was_stale, kept["body"].was_stale), (True, False))
    self.assertEqual({a.owner_id for a in result.awaiting}, {bea.person_id})
def test_double_click_is_not_a_conflict(self):                       # Review Focus 1
    for _ in range(2): result = save_or_keep(Update(note, {"title": "C"}, old), by=ada)
    self.assertIsInstance(result, Saved); self.assertEqual(AwaitingMerge.objects.count(), 0)
def test_two_people_at_the_same_moment(self):                        # threads, on a real file
    self.assertEqual(sorted(type(r).__name__ for r in results), ["Refused", "Saved"])
def test_diff_is_worked_out_against_the_current_text(self): ...      # changes when the record does
def test_diff_when_the_record_was_deleted(self): ...                 # shows the submitted text, no error
def test_settled_ones_leave_the_list_but_are_kept(self): ...
```

- [ ] **Step 2:** Run `python manage.py test core`. Expected: FAIL, no `core.merge`.
- [ ] **Step 3: Implement.** The refused action is undone completely. Then the `AwaitingMerge` records
  are saved in the same transaction, one for each part that really changed. Pages use `save_or_keep`.
  Code with no person waiting uses `save`. `diff` compares line by line with `difflib`, and nothing
  it works out is stored.
- [ ] **Step 4:** Run the tests. Expected: PASS.

---

### Task 5: Accounts, sign-in and lock-out

**Files:** Create `people/models.py`, `people/sign_in.py`, `people/failures.py`,
`people/middleware.py`, `people/views/sign_in.py`, `people/urls.py`, and templates. Set
`AUTH_USER_MODEL = "people.Person"`.

**Interfaces — produces:**
- `Person(Record, AbstractBaseUser)`: `kind = "person"`; `name` CONTENT; `email` CONTENT, contact,
  unique, may be empty; `password` CREDENTIAL; `must_change_password` STATE; `sign_in_stamp` CREDENTIAL.
- `tidy_email(text) -> str`; `tidy_password(text) -> str`
- `try_password(request, email, password) -> Person | None`, which raises `Locked`
- `finish_sign_in(request, person) -> None`; `end_sign_ins(person, by: Actor) -> None`;
  `set_password(person, raw, by: Actor, must_change=False) -> None`
- `failures.note(email, ip)`, `failures.is_locked(email, ip) -> bool`, `failures.clear(email, ip)`
- `manage.py dev_person <email>`, for development. It refuses to run unless `BUNNY_DEBUG` is on.

- [ ] **Step 1: Write the failing tests** in `people/tests/`

```python
def test_five_wrong_tries_lock_this_account_from_this_address(self):
    for _ in range(5): self.sign_in("ada@example.org", "wrong", ip="192.0.2.1")
    self.assertContains(self.sign_in("ada@example.org", RIGHT, ip="192.0.2.1"), "15 minutes")
    self.assertSignedIn(self.sign_in("ada@example.org", RIGHT, ip="192.0.2.2"))
    self.assertSignedIn(self.sign_in("bea@example.org", RIGHT, ip="192.0.2.1"))
def test_the_lock_ends_after_15_minutes(self): ...      # still locked at 14:59, open at 15:01
def test_unknown_email_looks_the_same(self): ...        # same page, same lock, and a hash is still worked out
def test_capitals_and_spaces_reach_the_same_account_and_count(self): ...  # Review Focus 3: " Ada@Example.org "
def test_ipv6_neighbours_count_as_one_address(self): ...                  # same /64
def test_stored_as_argon2id(self): self.assertTrue(person.password.startswith("argon2$argon2id$"))
def test_deleted_account_cannot_sign_in(self): ...
def test_sign_in_ends_after_28_days_even_if_used_daily(self): ...
def test_end_sign_ins_signs_out_every_device_at_once(self): ...
def test_changed_password_ends_other_sign_ins(self): ...
def test_stronger_hash_settings_upgrade_through_save(self): ...           # no UseSave error
def test_next_address_must_be_ours(self): ...           # ?next=https://example.com goes home instead
def test_log_never_holds_the_password_or_its_hash(self): ...
def test_core_imports_nothing_from_people(self): ...    # reads the import lines in core/*.py
```

- [ ] **Step 2:** Run `python manage.py test people`. Expected: FAIL, no `Person`.
- [ ] **Step 3: Implement.** Points that are easy to get wrong:
  - `last_login = None` on `Person`, or Django saves it at each sign-in and skips the change log.
  - Override `check_password`. Django's own version saves an upgraded hash directly.
  - Put Argon2 first in `PASSWORD_HASHERS`. Turn passwords into one standard form (NFKC), so accents
    match between devices, and refuse any over 200 characters.
  - `FailedSignIn` stores a keyed hash of the email, not the email, plus the address and time. Count
    the failures in the last 15 minutes. While locked, don't check the password or count the try.
  - Clear the count only when sign-in is complete. Task 9 adds a second step, and clearing after the
    password alone would allow endless code guesses.
  - The session stores when sign-in happened and the person's `sign_in_stamp`. Middleware compares
    both on every request. `end_sign_ins` changes the stamp.
  - The visitor's address is `REMOTE_ADDR`. Never read `X-Forwarded-For` in our own code.
- [ ] **Step 4:** Run the tests. Expected: PASS. Sign in and out by hand, using only the keyboard.

---

### Task 6: Sign-up and changing a password

**Files:** Create `people/views/sign_up.py`, `people/views/password.py`, `people/forms.py`, and
templates. Test in `people/tests/test_sign_up.py`, `people/tests/test_password.py`.

**Interfaces — produces:** `sign_up_is_open() -> bool` in `people/sign_up.py`. For now it reads the
setting `SIGN_UP_OPEN`, which is off by default. Task 13 changes it to use P30.

- [ ] **Step 1: Write the failing tests**

```python
def test_known_and_new_emails_get_the_same_answer(self):
    new, known = self.sign_up("new@example.org"), self.sign_up("ada@example.org")
    self.assertEqual((new.status_code, new.content), (known.status_code, known.content))
    self.assertEqual(Person.all_objects.filter(email="ada@example.org").count(), 1)
def test_known_email_does_not_change_the_account(self): ...    # name and password as before
def test_email_of_a_deleted_account_gets_the_same_answer(self): ...
def test_sign_up_does_not_sign_you_in(self): ...               # that would give the answer away
def test_closed_sign_up_creates_nothing(self): ...             # including a POST straight to the address
def test_short_and_common_passwords_are_refused_with_a_reason(self): ...  # 11 characters; "qwerty123456"
def test_changing_needs_the_current_password(self): ...        # wrong ones count towards the lock
def test_changing_keeps_this_sign_in_and_ends_the_others(self): ...
def test_must_change_password_blocks_every_other_page(self): ...  # except signing out
def test_new_password_must_differ_from_the_temporary_one(self): ...
```

- [ ] **Step 2:** Run `python manage.py test people`. Expected: FAIL.
- [ ] **Step 3: Implement.** Use Django's `MinimumLengthValidator` (12) and `CommonPasswordValidator`.
  Work out a password hash in both sign-up cases, so the timing matches too. The answer reads: "If this
  email is new here, your account is ready. Sign in to continue." The sign-up line in the log is in the
  new person's own name. Confirming an email address is piece 12. "Are you under 18?" is piece 14.
- [ ] **Step 4:** Run the tests. Expected: PASS.

---

### Task 7: Tags, Roles and grants

**Files:** Create `core/tags.py`, `core/roles.py`, `core/grants.py`. Modify `core/models.py`. Test in
`core/tests/test_tags.py`, `test_roles.py`, `test_grants.py`.

**Interfaces — produces:**

```python
# core/tags.py
@dataclass(frozen=True)
class Tag: name: str; gates: str
TAGS: dict[str, Tag]                                  # all 39 in §15's registry
NEEDS_SECOND_STEP = frozenset({"root", "TagAdmin", "MedicalReader"})
# core/roles.py
DEFAULT_ROLES: dict[str, frozenset[str]]              # the nine in §15. A key is the Role's name
def install_default_roles(by: Actor) -> None          # adds only missing ones
def put_back_default(role: Role, by: Actor) -> None
# core/grants.py
def give(person_id, *, role: Role | None = None, tag: str | None = None, by: Actor) -> Grant
def take_away(grant: Grant, by: Actor) -> None
def remove_all_staff_access(person_id, by: Actor) -> None       # leaves root
def tags_of(person_id) -> frozenset[str]
def tags_at(person_id, moment: datetime) -> frozenset[str]
def root_holder_ids() -> frozenset[UUID]
def root_limits() -> tuple[int, int]                  # (2, 4) until Task 13
```

Record types, both `always_logged`: `Role` (`name` and `tags`, both CONTENT; `default_key`, set on a
default Role), and `Grant` (`person`, a foreign key to `AUTH_USER_MODEL`; `role` or `tag`; and
`removed_by` and `removed_at`, both STATE). Who gave it and when are the record's own `created_by` and
`created_at`.

- [ ] **Step 1: Write the failing tests**

```python
def test_registry_matches_the_requirements(self):      # reads §15's table out of the document
    self.assertEqual(set(TAGS), tags_in_requirements()); self.assertEqual(len(TAGS), 39)
def test_default_roles_match_the_requirements(self):   # reads §15's table; Director has 34 tags
def test_every_default_role_but_two_includes_staff(self): ...     # Medical and Treasurer
def test_tags_come_from_roles_and_single_tags(self): ...
def test_losing_one_role_keeps_a_tag_the_other_gives(self): ...
def test_editing_a_role_changes_every_holder(self): ...
def test_deleting_a_role_removes_its_tags_from_holders(self): ...
def test_a_role_can_never_include_root(self): ...      # Refusal
def test_unknown_tags_are_refused(self): ...
def test_two_roles_cannot_share_a_name(self): ...      # capitals ignored
def test_giving_the_same_thing_twice_changes_nothing(self): ...
def test_old_grants_are_kept(self): ...                # removed_by and removed_at are set
def test_tags_at_a_past_moment(self): ...              # after a removal, and after the Role was edited
def test_root_is_given_only_from_root_mode_or_by_the_system(self): ...
def test_root_cannot_drop_below_the_minimum(self): ... # 2 holders: refused. 3: allowed
def test_root_cannot_go_above_the_maximum(self): ...   # a fifth holder is refused
def test_deleting_a_person_obeys_the_root_minimum(self): ...
def test_remove_all_staff_access_leaves_root(self): ...
def test_installing_defaults_again_leaves_edited_roles_alone(self): ...
```

- [ ] **Step 2:** Run `python manage.py test core`. Expected: FAIL, no `core.tags`.
- [ ] **Step 3: Implement.** The root rules are one `after_save("grant", "person")` check, so no screen
  or later piece can get round them. Going below the minimum is refused only when the action itself
  lowers the count, since a new site starts with none. `tags_at` reads grants by their dates, and a
  Role's tags from its `Change` lines up to that moment. An edited or deleted default Role is not
  "missing", so installing again doesn't bring it back.
- [ ] **Step 4:** Run the tests. Expected: PASS.

---

### Task 8: The permission function, and every page asking it

**Files:** Create `core/access.py`, `core/pages.py`, `core/middleware.py`, `core/views/awaiting.py`,
`templates/forbidden.html`, `templates/_why.html`. Modify every existing view, and `people/middleware.py`.

**Interfaces — produces:**

```python
# core/access.py
@dataclass(frozen=True)
class Viewer:
    person_id: UUID | None; held: frozenset[str]; active: frozenset[str]; root_mode: bool = False
    def actor(self) -> Actor
class Because(Enum): ROOT_MODE; TAGS; OWNER; SIGNED_IN; MISSING_TAGS; NOT_OWNER; NOT_SIGNED_IN; NO_RULE
@dataclass(frozen=True)
class Decision:
    action: str; allowed: bool; because: Because; needed: tuple[str, ...]
    contributions: tuple[tuple[str, bool], ...]; explanation: str
# Rules: NeedsTags(*tags) (every one), Owner(field="owner_id"), SignedIn(), RootMode(), AnyOf(*rules)
def declare(action: str, rule, what: str) -> None     # what: plain words, "change a Role"
def may(viewer: Viewer, action: str, record: Record | None = None) -> Decision
# core/pages.py
def page(action: str | None = None, *, per_record: bool = False)
def public_page(why: str)
def require(request, action, record=None) -> Decision # raises Forbidden, and notes the decision
```

`request.viewer` is set on every request. `request.decisions` lists what was asked. `held` and `active`
are the same until Task 9.

- [ ] **Step 1: Write the failing tests** in `core/tests/test_access.py` and `test_pages.py`

```python
def test_no_rule_means_no_access(self):
    self.assertEqual(may(everything_but_root, "nobody.declared.this").because, Because.NO_RULE)
def test_every_tag_a_rule_names_is_needed(self): ...    # one of two: refused, naming the missing one
def test_owner_rule(self): ...                          # owner yes; someone else, even staff, no
def test_root_mode_allows_everything_but_holding_root_does_not(self): ...
def test_staff_does_not_unlock_a_tag_gated_action(self): ...
def test_every_page_asks(self):
    for route in every_route():
        with self.subTest(route.name): self.assertTrue(is_marked(route.callback))
def test_per_record_page_that_never_asks_is_refused(self): ...       # 403, though the view returned 200
def test_unmarked_page_is_refused(self): ...
def test_tags_are_read_fresh_on_every_page(self): ...   # tag removed: the next POST is refused
def test_signed_out_goes_to_sign_in_and_comes_back(self): ...
def test_forbidden_page_lists_own_tags_and_what_is_needed(self): ...
def test_any_page_can_show_which_permissions_mattered(self): ...
def test_awaiting_merge_list_shows_only_mine(self): ... # another person's address gives 403
def test_diff_hides_current_text_i_may_no_longer_read(self): ...     # my own text still shows
```

- [ ] **Step 2:** Run `python manage.py test core`. Expected: FAIL, no `core.access`.
- [ ] **Step 3: Implement `access.py` and `pages.py`.** `may` is the only place that decides. An action
  name is `<kind>.<verb>`, such as `role.edit`. `page("x")` asks before the view runs. With
  `per_record=True`, the view calls `require` itself. Middleware refuses an unmarked page, and any
  marked page that finished without asking.
- [ ] **Step 4: Build the pages:** Forbidden; a "Why can I see this?" panel at the foot of every page
  (`<details>`, no JavaScript), built from `request.decisions`; and "My edits awaiting merge", as a list
  and a page showing the diff and a Settle button. In the diff, lines carry the words "yours" and
  "current" as well as a colour. A field's current value shows only if `may(viewer, "<kind>.read",
  record)` allows it.
- [ ] **Step 5:** Run `python manage.py test`. Expected: PASS. Remove the marker from one view and run
  `test_every_page_asks`. Expected: FAIL. Put it back.

---

### Task 9: Authenticator codes

**Files:** Create `people/second_step.py`, `people/views/second_step.py`, and templates. Modify
`people/models.py`, `people/sign_in.py`, `people/middleware.py`. Test in `people/tests/test_second_step.py`.

**Interfaces — produces:**
- Record type `Authenticator`: `person`, `secret` CREDENTIAL (encrypted), `confirmed_at` STATE.
- `start_setup(person) -> SetupSecret` (`.secret`, `.qr_svg`); `confirm_setup(request, code) -> bool`;
  `check_code(person, code) -> bool`; `reset(person, by) -> None`; `has_authenticator(person_id) -> bool`
- `Viewer.active` now leaves out `NEEDS_SECOND_STEP` tags unless this sign-in has entered a code.

- [ ] **Step 1: Write the failing tests**

```python
def test_holders_enter_a_code_after_their_password(self): ...    # root, TagAdmin, MedicalReader; also through a Role
def test_others_are_not_asked(self): ...
def test_new_holder_sets_up_the_app_at_their_next_page(self): ...
def test_the_new_tag_does_nothing_until_then(self): ...          # held has it, active doesn't
def test_already_signed_in_without_a_code_is_asked_for_one(self): ... # has the app, is given the tag again
def test_each_code_works_once(self): ...                         # and with two requests at the same moment
def test_code_with_a_space_or_from_the_last_half_minute(self):   # Review Focus 4
    self.assertTrue(check_code(ada, "123 456")); self.assertTrue(check_code(ada, code_30s_ago))
    self.assertFalse(check_code(ada, code_90s_ago))
def test_five_wrong_codes_lock(self): ...
def test_entering_the_password_again_does_not_reset_the_count(self): ...
def test_secret_is_encrypted_with_its_own_key(self): ...         # not readable with the database key alone
def test_set_up_is_not_saved_until_a_code_is_right(self): ...
def test_secret_page_is_never_stored_by_the_browser(self): ...   # Cache-Control: no-store
def test_reset_needs_root_mode_and_ends_their_sign_ins(self): ...
```

- [ ] **Step 2:** Run `python manage.py test people`. Expected: FAIL.
- [ ] **Step 3: Implement.** Use PyOTP for codes, segno for the QR code (drawn in the page as SVG), and
  Fernet with the `authenticator` key for the secret. Accept the current half-minute and one either
  side. `UsedCode(person_id, step)` is unique, so a second use fails even at the same moment. It is a
  housekeeping table, listed in `NOT_RECORDS`. Show the secret as text too, for typing by hand. While a
  second step is due, middleware allows only that page, changing a password and signing out.
- [ ] **Step 4:** Run the tests. Expected: PASS. Set up a real authenticator app on an iPhone from the QR
  code, and sign in with it.

---

### Task 10: Root mode and the root log

**Files:** Create `core/root_log.py`, `core/views/root_log.py`, `people/views/root_mode.py`, and
templates. Modify `core/save.py`, `core/models.py`, `people/middleware.py`, `templates/base.html`. Test
in `core/tests/test_root_log.py`, `people/tests/test_root_mode.py`.

**Interfaces — produces:** `RootLogEntry` (`id`, `at`, `actor_id`, `what`: `entered`, `left` or
`change`, `change_id`, `action_id`, `op`, `record_kind`, `record_id`, `part`, `before`, `after`);
`note_root(actor, what)`. Action `rootlog.read` = `AnyOf(NeedsTags("RootLogReader"), RootMode())`.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_database_refuses_to_change_the_log(self):
    for sql in ("UPDATE core_rootlogentry SET what = 'x'", "DELETE FROM core_rootlogentry",
                "INSERT OR REPLACE INTO core_rootlogentry SELECT * FROM core_rootlogentry"):
        with self.assertRaises(DatabaseError), transaction.atomic(): self.run_sql(sql)
def test_the_triggers_exist_after_every_migration(self): ...     # reads sqlite_master
def test_every_root_change_is_in_both_logs(self): ...
def test_medical_and_contact_values_are_left_out(self): ...      # before and after are None, part is named
def test_entering_needs_the_password_and_an_active_root_tag(self): ... # wrong ones count towards the lock
def test_root_mode_ends_after_an_hour_without_activity(self): ... # 59 minutes: on. 61: off
def test_a_background_request_is_not_activity(self): ...         # header X-Bunny-Background: 1
def test_losing_the_root_tag_ends_root_mode_at_once(self): ...
def test_every_page_looks_different_in_root_mode(self): ...      # banner text and page title, not only colour
def test_signing_out_and_timing_out_are_logged_as_left(self): ...
def test_root_mode_does_not_show_deleted_records(self): ...
def test_reading_the_log_with_the_tag_or_in_root_mode_only(self): ...
```

- [ ] **Step 2:** Run `python manage.py test core people`. Expected: FAIL.
- [ ] **Step 3: Implement.** The migration adds three triggers that call `RAISE(ABORT, ...)`: before
  UPDATE, before DELETE, and before an INSERT whose `id` or row number already exists. The third is
  needed because `INSERT OR REPLACE` deletes without setting off the DELETE trigger. `save` writes the
  root log lines in its own transaction. Give the session a new ID when root mode starts. Tests that
  write root log rows must use `BunnyTestCase`, which undoes them. `BunnyTransactionTestCase` empties
  tables, and the triggers would stop it.
- [ ] **Step 4:** Run the tests. Expected: PASS.

---

### Task 11: Tag and Role screens, with the access-change warning

**Files:** Create `core/access_change.py`, `core/views/roles.py`, `people/views/access.py`, and
templates. Test in `core/tests/test_access_change.py`, `people/tests/test_access_screens.py`.

**Interfaces — produces:**
- `preview(change: Callable[[], None]) -> tuple[AccessChange, ...]`, where
  `AccessChange(person_id, gained: tuple[Tag, ...], lost: tuple[Tag, ...])`
- Actions `role.read`, `role.create`, `role.edit`, `role.delete`, `grant.read`, `grant.create` and
  `grant.edit`, all `NeedsTags("TagAdmin")`

- [ ] **Step 1: Write the failing tests**

```python
def test_preview_saves_nothing(self): ...                        # record, log and versions unchanged
def test_role_edit_lists_every_holder_affected(self): ...
def test_a_tag_still_held_another_way_is_not_shown_as_lost(self): ...
def test_nothing_is_saved_until_confirmed(self): ...
def test_confirming_after_someone_else_changed_it_warns_again(self): ...   # Review Focus 5
def test_a_confirmation_cannot_be_altered_or_used_by_someone_else(self): ...
def test_losses_say_loses_in_words(self): ...
def test_refusals_are_shown_in_plain_words(self): ...            # e.g. too few root holders
def test_each_screen_needs_tagadmin(self): ...                   # allowed with it, refused without
def test_giving_root_needs_root_mode(self): ...                  # the choice isn't offered otherwise
def test_put_back_a_default_role(self): ...
def test_remove_all_staff_access_warns_then_removes(self): ...
```

- [ ] **Step 2:** Run `python manage.py test core people`. Expected: FAIL.
- [ ] **Step 3: Implement.** `preview` runs the real change in a transaction, compares everyone's tags
  before and after, then undoes it. The warning therefore always matches what would happen, including
  refusals. The confirm button carries a signed copy of the request, the person's ID, and a fingerprint
  of the Roles and grants it was based on. If the fingerprint no longer matches, show a new warning.
  Each tag shows its name and what it allows, from `TAGS`.
- [ ] **Step 4: Build the screens:** Roles (list, create, edit, delete, put back) and a person's access
  (Roles, single tags, "Remove all staff access"). Every change goes through the warning.
- [ ] **Step 5:** Run the tests. Expected: PASS. Make one change of each kind using only the keyboard.

---

### Task 12: Accounts set up by staff

**Files:** Create `people/views/people.py`, `people/temporary.py`, and templates. Test in
`people/tests/test_people.py`.

**Interfaces — produces:** `make_temporary_password() -> str`; `create_account(name, email, by) ->
tuple[Person, str]`; `set_temporary_password(person, by) -> str`. Actions: `person.list` and
`person.read` = `NeedsTags("Staff")`; `person.create` and `person.set_temporary_password` =
`NeedsTags("AccountManager")`.

- [ ] **Step 1: Write the failing tests**

```python
def test_temporary_password_must_be_changed_at_first_sign_in(self): ...
def test_it_ends_their_sign_ins(self): ...
def test_only_root_mode_can_set_one_for_root_or_tagadmin(self): ...  # also when TagAdmin comes from a Role
def test_it_is_shown_once_and_never_logged(self): ...
def test_reloading_the_result_page_does_not_make_another(self): ...
def test_creating_with_a_known_email_says_so(self): ...              # staff may already see emails
def test_staff_see_name_and_email_in_the_list(self): ...             # §15 Default Access
def test_a_player_cannot_see_the_list(self): ...
def test_each_action_needs_its_tag(self): ...
```

- [ ] **Step 2:** Run `python manage.py test people`. Expected: FAIL.
- [ ] **Step 3: Implement.** A temporary password is four groups of four letters and digits from
  `secrets`, leaving out characters that look alike (0/O, 1/l/I). The rule for root and `TagAdmin`
  holders is checked inside `set_temporary_password`, not only on the page.
- [ ] **Step 4:** Run the tests. Expected: PASS.

---

### Task 13: Policies and server settings

**Files:** Create `core/policies.py`, `core/ops.py`, `core/views/policies.py`, `core/views/ops.py`,
`core/management/commands/tidy.py`, and templates. Modify `core/models.py`, `core/grants.py`,
`core/save.py`, `people/sign_up.py`. Test in `core/tests/test_policies.py`, `test_ops.py`, `test_tidy.py`.

**Interfaces — produces:**
- `policies.get(key) -> Any`; `policies.change(key, value, by) -> Saved`, which raises `Refusal`
- `ops.get(name) -> str`; `ops.change(name, value, by) -> Saved`. Names: `site-name`, `time-zone`.
- `may_clear(change: Change) -> bool`
- Record types `PolicyValue` (`always_logged`) and `OpsParameter`. A row exists only once a value has
  been changed. Defaults stay in the code.
- Actions `policy.edit` = `NeedsTags("PolicyAdmin")`, `ops.edit` = `NeedsTags("OpsAdmin")`

| Key | # | Value | Default | Refused when |
|---|---|---|---|---|
| `required-waivers` | P5 | list of `{id, name, version}` | empty | A name or version is blank, or two share a name |
| `audit-logging` | P12 | boolean | on | |
| `audit-retention` | P13 | whole years, or `forever` | 3 | Under 1 |
| `root-holders` | P14 | `{min, max}` | 2, 4 | `min` under 2 ("minimum must be ≥ 2"), `max` under `min`, or either would put today's holders outside the limits once setup is finished |
| `rulebook-edition` | P19 | text | none | Blank |
| `new-registration` | P30 | boolean | off | |

- [ ] **Step 1: Write the failing tests**

```python
def test_numbers_match_the_requirements(self): ...   # each P-number exists in §22 and isn't struck out
def test_bad_values_are_refused_with_the_reason(self):
    with self.assertRaisesMessage(Refusal, "minimum must be ≥ 2"):
        change("root-holders", {"min": 1, "max": 5}, by=ada)
    self.assertEqual(get("root-holders"), {"min": 2, "max": 4})
def test_root_limits_follow_the_policy(self): ...    # max 3: a fourth holder is refused
def test_sign_up_follows_p30(self): ...
def test_policy_changes_are_logged_even_with_logging_off(self): ...
def test_tidy_with_logging_off(self): ...            # ordinary lines go; always-logged ones stay
def test_tidy_after_the_retention_period(self): ...  # 3 years and a day: gone. The root log stays
def test_versions_survive_tidy(self): ...            # a stale edit is still refused
def test_tidy_clears_old_failures_codes_and_sessions(self): ...
def test_unknown_time_zone_is_refused(self): ...
def test_pages_show_times_in_the_campaign_time_zone(self): ...
def test_each_screen_needs_its_own_tag(self): ...    # PolicyAdmin can't edit ops, nor the reverse
```

- [ ] **Step 2:** Run `python manage.py test core people`. Expected: FAIL.
- [ ] **Step 3: Implement.** With P12 off, `save` still writes every line, because sync will need them.
  `tidy` then deletes the ones `may_clear` allows. `may_clear` returns true for any line that isn't
  `always_logged`; its docstring says the sync piece must also check that the line was synced. The ops
  page says that passwords and keys don't belong there.
- [ ] **Step 4:** Run the tests. Expected: PASS.

---

### Task 14: Setup wizard and Bootstrap Lock

**Files:** Create `first_run/*`, `first_run/management/commands/start_setup.py`,
`docs/setup-file.example.toml`, and templates. Modify `core/pages.py`, `README.md`. Test in
`first_run/tests/`.

**Interfaces — produces:**
- Record type `SetupState`: `code_hash` CREDENTIAL, `code_expires_at` STATE, `finished_at` STATE
- `is_locked() -> bool`; `missing() -> tuple[str, ...]`, in plain words; `finish_if_ready() -> bool`
- `page(..., during_setup=False)` and `public_page(..., during_setup=False)`
- `manage.py start_setup` prints a one-time code that lasts 24 hours

**The setup file** (`BUNNY_SETUP_FILE`, TOML, optional) fills in the wizard's answers in advance:
`site-name`, `time-zone`, `root-min`, `root-max`, `rulebook-edition`, `[[waiver]]` with `name` and
`version`, and `[[root-holder]]` with `name` and `email`. The example uses made-up people.

- [ ] **Step 1: Write the failing tests**

```python
def test_new_site_is_locked_with_a_banner_on_every_page(self): ...
def test_pages_are_closed_unless_marked_for_setup(self): ...     # sign-up and home say "not open yet"
def test_sign_up_is_closed_even_if_p30_is_on(self): ...
def test_the_wizard_needs_the_code(self): ...                    # wrong ones lock after five; expired is refused
def test_start_setup_again_replaces_the_code(self): ...
def test_a_bad_setup_file_is_refused_with_the_reason(self): ...  # root-min 1: "minimum must be ≥ 2"
def test_the_wizard_needs_a_waiver_an_edition_and_enough_root_holders(self): ...
def test_the_wizard_makes_accounts_with_temporary_passwords_shown_once(self): ...
def test_the_wizard_can_be_stopped_and_continued(self): ...      # nothing is made twice
def test_the_lock_lifts_when_enough_root_holders_have_set_up_their_app(self): ...  # not before
def test_with_a_minimum_of_three_two_are_not_enough(self): ...
def test_once_lifted_it_never_comes_back(self): ...              # e.g. after an authenticator reset
def test_afterwards_the_wizard_is_gone_and_the_file_is_ignored(self): ...  # 404; start_setup refuses
```

- [ ] **Step 2:** Run `python manage.py test first_run`. Expected: FAIL.
- [ ] **Step 3: Implement.** The wizard's steps are: code; site name and time zone; root limits;
  rulebook edition; required waivers; root holders; done. The first step also calls
  `install_default_roles(SYSTEM)`. Everything it saves is in the `SYSTEM` name. Pages open during setup
  are the wizard, sign-in and sign-out, changing a password, authenticator pages, root mode, and the
  tag, Role, people, policy and server settings screens. Call `finish_if_ready` after an authenticator
  is confirmed, a grant is saved and a policy is changed. The banner lists `missing()`.
- [ ] **Step 4:** Run `python manage.py test`. Expected: PASS.
- [ ] **Step 5: Try the whole thing from nothing**, in a clean checkout with an empty data folder: make
  keys, `migrate`, `start_setup`, go through the wizard, then sign in as two root holders with real
  authenticator apps. Expected: the banner disappears when the second one finishes. Then give someone a
  Role, enter root mode, and find it in the root log. Write the commands you used in `README.md`.
- [ ] **Step 6:** In the pull request, say that pieces 1 to 8 are complete, and that piece 9 needs its
  own plan.
