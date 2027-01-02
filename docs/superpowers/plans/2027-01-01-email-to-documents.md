# Email, Events, Skills, Characters and Documents Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Staff can publish events, keep the skill list, approve characters and hand documents to
them; players keep their own character sheets; and the site can send email safely.

**Architecture:** Four new Django apps, each using `core` and none used by it: `mail` (the queue and
sending), `events`, `characters` (the skill list and sheets) and `writing` (documents). Uploaded
files go in a second encrypted database, looked after by a fifth, `files`. Status (§23) and the
forms that catch conflicting edits are shared, in `core`.

**Tech Stack:** As before (Django 6.1.4, Python 3.15, boto3), plus Pillow (Task 3) and
zxcvbn 4.5.0 (Task 11).

**Spec:** [2026-12-27-site-and-laptop-design.md](../specs/2026-12-27-site-and-laptop-design.md),
pieces 12, 17, 22, 23 and 24. Requirements, cited as §:
[incoming-requirements.md](../../requirements/incoming-requirements.md), which now holds dcltdw's
answers of 2027-01-01.

**Issue:** #129

## How the work is divided

| Task | Piece | Pull request |
|---|---|---|
| 1, 2, 3 | #96, #95, #94 | The look. Their steps are in [2026-12-31-site-look.md](2026-12-31-site-look.md) |
| 4 | 12 | The email queue |
| 5 | 17, 22 | Events, with Status and the shared edit form |
| 6 | 22 | The skill list |
| 7 | 23 | Character sheets: skills, the cap, locking and approval |
| 8 | 23 | Characters in play: active and retired, NPCs, printing |
| 9 | 24 | The second encrypted database, for uploaded files |
| 10 | 24 | Documents and issuing them |
| 11 | 12 | Stronger passwords |
| 12 | 12 | Confirming an email address, and safe sign-up |
| 13 | 12 | Forgotten passwords |

**The pull requests are a stack**, which dcltdw allowed for this run: each branch starts from the one
before, and its pull request has that branch as its base. If a lower one changes, merge it upward;
never rebase. Don't open a pull request until the one before last has passed CI. Tasks 11 to 13
need only Task 4, and come last because they matter least until real people sign up.

**Every task starts and ends the same way.** The tasks don't repeat this.

1. **Before the branch:** an issue on project 9, set to In Progress, and a worktree at
   `~/Github/.worktrees/bunnyarchives/<branch>`.
2. **Tests first.** Watch each fail before writing the code. Commit after each passing step, with the
   model's `Co-Authored-By:` line.
3. **In a clean checkout:** `python manage.py test`, `python manage.py check`,
   `python manage.py makemigrations --check`. Run apps side by side as separate commands, never with
   `--parallel`, using at most half the computer.
4. **Screenshots** in Chrome of every new page, at 1280 and 375 pixels wide, with made-up people.
5. **A changelog entry**, and the README where it says what the site does.
6. **The pull request**, with `dcltdw:opening-a-pr`. Never merge.

Where a test's body is `...`, its name and comment say what to check.

## Global Constraints

- Everything in the first plan's [Global Constraints](2026-12-28-foundations.md#global-constraints)
  and [the look's](2026-12-31-site-look.md#global-constraints) still holds.
- **No AWS command is run, nothing is changed in AWS or on the real server, and no real email is
  sent.** What those need later is listed under "After the last merge".
- `core` imports none of the new apps. `mail` and `files` import only `core`. `people`, `events`,
  `characters` and `writing` may import `mail`. `characters` may import `events`. `writing` may
  import `characters` and `files`.
- Every save goes through `core.save.save`, and edits by a person through `core.merge.save_or_keep`.
  Rules are `after_save` checks, so they hold however a save is made.
- Every new kind of record gets a line in `operations.removals.WHOSE`, and every other new table a
  line in `core.records.NOT_RECORDS`, with the reason.
- Every page is marked with `page`. Every action is tested both ways: allowed with the tag, refused
  without it. New pages stay closed during setup.
- A page that can't show a record answers the same whether it is hidden or doesn't exist.
- New links go in the header's menus, and in the table in `people/tests/test_header.py`.
- No secret link, password or hash in a log, an error, the change log, or a page for staff.

## Review Focus

Likely problems that the design doesn't spell out. Each has a test in the task named.

1. **A backup is restored while emails were waiting.** They may have been sent since the backup was
   made, so they must not all go out again (Task 4).
2. **A player picks a skill at the same moment that the last slot fills**, or in two tabs. The cap
   holds, and the second is told why (Task 7).
3. **An approver opens a character, and the player changes it before they press Approve.** What is
   approved must be what the approver read (Task 7).
4. **A check-in made by mistake is undone.** What it locked unlocks again: nothing about the lock
   is stored (Task 7, and check-in when it is built).
5. **An email scanner opens every link in a message.** That alone must not use up a link, confirm an
   address or change a password (Tasks 12 and 13).

## Decisions made while planning

For dcltdw to check while reviewing.

| # | Decision | Why |
|---|---|---|
| 1 | Staff notes are a record of their own, not a field of the sheet | No code that shows, prints or compares a sheet can then leak them |
| 2 | Staff notes are one box for now. Headings (P11) wait for the working notes, piece 45 | That is what was asked for |
| 3 | A skill picked after approval locks at its player's check-in, to play, not when an event starts | Decided by dcltdw: a no-show's pick doesn't lock. Staff-only check-in locks nothing |
| 4 | Staff who own a PC can read its staff notes | §15 lets all staff read them. Hiding them from one person would need a rule of its own |
| 5 | If the cap is lowered, characters over it keep their skills and staff see a flag | §6: violations are flagged, never resolved automatically |
| 6 | Planned issuances come with check-in, piece 25 | Nothing uses them before that |
| 7 | The files database uses the same key as the main one | SQLCipher salts each file separately, and a new key would have to be added in AWS first |
| 8 | Emails aren't records, and aren't in the change log | They are deleted after 30 days, and some hold a secret link |
| 9 | A forgotten password can be replaced by email even by someone who holds root | They still need the code from their app. Without an app their tags do nothing until they set one up |

## Files

| Path | Task | What it is for |
|---|---|---|
| `mail/` | 4 | `models.py`, `queue.py`, `sending.py`, `views.py`, `manage.py send_mail` |
| `core/status.py`, `core/editing.py` | 5 | The lifecycle in §23; forms that notice a conflicting edit |
| `events/` | 5 | `models.py`, `rules.py`, `views.py` |
| `characters/` | 6, 7, 8 | `models.py`, `catalog.py`, `sheets.py`, `standing.py`, `views/` |
| `files/` | 9 | `models.py`, `store.py`, `router.py`, `uploads.py` |
| `writing/` | 10 | `models.py`, `documents.py`, `rules.py`, `access.py`, `versions.py`, `uploading.py`, `views.py` |
| `files/held.py` | 10 | A file being sent is held once |
| `people/links.py`, `people/asking.py` | 12, 13 | Single-use links; limits on asking for email |
| `deploy/` | 4, 9 | A timer for sending; the 20 MB limit for one address |

---

### Tasks 1 to 3: The look (#96, #95, #94)

Follow [2026-12-31-site-look.md](2026-12-31-site-look.md), with two changes for this run: each starts
from the branch before it instead of from `main`, and the screenshots are shown when dcltdw reviews.

---

### Task 4: The email queue

**Interfaces:**
- Produces, in `mail/models.py`: `Email` (not a record): `id`, `person_id` (null), `to`, `kind`,
  `subject`, `body`, `link` (the secret, `""` if none), `made_at`, `useless_after` (null), `tries`,
  `next_try_at`, `being_sent_since` (null), `sent_at` (null), `given_up_at` (null), `trouble`.
- Produces, in `mail/queue.py`:

  ```python
  LINK = "{link}"           # where the secret goes in a body; a body without one has no secret
  KEEP = timedelta(days=30)
  def add_kind(key: str, label: str) -> None: ...      # "approved", "A character was approved"
  def put(kind: str, to: Person | str, subject: str, body: str, *, link: str = "",
          useless_after: datetime | None = None) -> Email | None: ...  # in the caller's transaction
  def hold_all(why: str) -> int: ...                   # gives up everything waiting
  def forget_old(now: datetime) -> int: ...            # a tidy job
  ```

- Produces, in `mail/sending.py`: `is_set_up() -> bool`; `address(path: str) -> str`, a full address on
  this site; `send_due(now=None) -> tuple[int, int]` (sent, waiting); `class Undeliverable(Exception)`.
- Produces: the settings `email-address` ("Address emails come from", default `""`) and `email-name`
  ("Name emails come from", default `""`, meaning the site's name); the tag `EmailReader` ("Reading whole
  emails, except links that let someone in"), in the Director Role.

- [ ] **Step 1: Write the failing queue tests** in `mail/tests/test_queue.py`.

  ```python
  def test_an_email_is_queued_with_the_change_it_is_about_or_not_at_all(self): ...  # roll back
  def test_someone_deleted_or_with_no_email_gets_none(self): ...                    # put is None
  def test_a_subject_or_address_with_a_line_break_is_refused(self): ...
  def test_old_ones_are_deleted(self): ...
      # 30 days after sending or giving up, not a moment before. One still waiting is never deleted
  def test_a_refused_edit_emails_its_owner_once(self): ...
      # two parts refused in one action: one email. It has the address of the list, and neither the
      # record's name nor anything that was typed
  ```

- [ ] **Step 2: Write the failing sending tests** in `mail/tests/test_sending.py`, with a stand-in for the
  SES client. Nothing in any test reaches the network.

  ```python
  def test_nothing_is_sent_until_it_is_set_up(self): ...
      # no BUNNY_MAIL, or no sender's address: everything waits and no try is counted
  def test_it_is_sent_as_text_from_the_address_set(self): ...
      # FromEmailAddress '"Name" <address>', UTF-8 text body, one recipient, the link filled in
  def test_the_link_is_forgotten_once_sent_or_given_up(self): ...
  def test_trouble_is_tried_again_later(self): ...
      # after 1, 5, 15 and 60 minutes, then every 6 hours; given up 3 days after it was made
  def test_one_that_is_useless_by_now_is_given_up(self): ...
  def test_an_address_ses_refuses_is_given_up_at_once(self): ...   # Undeliverable
  def test_two_senders_at_once_send_it_once(self): ...
  def test_one_cut_off_while_sending_is_tried_again_after_10_minutes(self): ...
  def test_no_error_or_log_line_holds_the_address_the_body_or_the_link(self): ...
  def test_nothing_is_sent_while_the_site_is_closed_after_a_restore(self): ...
  def test_after_a_restore_nothing_that_was_waiting_is_sent(self): ...
      # trouble: "The site was restored from a backup, so this was not sent. It may have been sent before."
  def test_a_practice_server_sends_nothing(self): ...
  ```

- [ ] **Step 3:** Run `python manage.py test mail`. Expected: FAIL.
- [ ] **Step 4: Implement.** `BUNNY_MAIL` says where email goes: unset sends nothing, `ses:<region>` uses
  boto3's `sesv2` `send_email` with the server's own AWS role, and `print`, allowed only with `BUNNY_DEBUG`,
  prints it. Claim an email in a transaction, send it outside one, then record the result. `mail` can't
  import `operations`: a check set from `operations.apps` says whether sending is allowed now, and
  restoring calls `hold_all`. The refused-edit email uses `core.save.on_saved`. `address()` uses the
  server's own web address, never a request's `Host`.
- [ ] **Step 5: Write the failing page tests**, then the pages: `/email/` and `/email/<id>/`.

  ```python
  def test_staff_see_who_what_and_how_long_but_no_subject_or_body(self): ...
      # email.list takes Staff. Waiting ones first, then those given up with why, then sent
  def test_reading_one_takes_emailreader(self): ...
  def test_the_link_is_never_shown(self): ...   # EmailReader and root mode: "[a private link]"
  def test_it_says_if_sending_is_not_set_up(self): ...
  def test_a_new_tag_that_no_role_has_is_suggested(self): ...
      # /roles/ says EmailReader is new and suggested for Director, until some Role includes it
  ```

- [ ] **Step 6: The settings and the tag.** Add `EmailReader` to the Tag Registry and to the Director row of
  Default Roles in the requirements, in this pull request, as tests compare them with the code.
- [ ] **Step 7: The timer.** `bunnyarchives-mail.timer` and `.service` run `bunny send-mail` every minute,
  made as the removals pair is, with the same care for an update by an older `bunny`. Extend
  `deploy/tests/test_bunny.py` and `test_server.sh` as they cover the removals timer.
- [ ] **Step 8:** Run everything. Expected: PASS. Finish the task.

---

### Task 5: Events, with Status and the shared edit form

**Interfaces:**
- Produces, in `core/status.py`: `DRAFT, WORKING, COMMITTED, ISSUED = "draft", "working", "committed",
  "issued"`; `status_field()`, a `CharField` starting at Draft, to be declared `Part(PartKind.STATE)`;
  `move(record, to, by, *, allowed: dict[str, set[str]]) -> Saved`, which raises `Refusal` for a step not in
  `allowed`, and does nothing if it is there already.
- Produces, in `core/access.py`: `InStatus(*statuses)`, a rule that looks at `record.status`; and
  `AllOf(*rules)`, beside `AnyOf`.
- Produces, in `core/editing.py`:

  ```python
  def loaded(record: Record, parts: tuple[str, ...]) -> str: ...      # signed: the values and versions shown
  def changed(state: str, record: Record, typed: dict) -> Update | None: ...
      # only the parts that differ from what was shown, based on those versions. None: nothing
      # changed. Raises Unreadable if `state` was altered or is for another record
  ```

- Produces, in `events/models.py`: `Event(Record)`, kind `event`: `name` (200), `starts_at`, `ends_at`, `place`
  (200, optional), `description` (2000, optional), `capacity` (null: no limit), `status`.
  `event_id_for_log` is its own ID.
- Produces, in `events/rules.py`: `published() -> QuerySet[Event]`, by start; `next_event(now) -> Event |
  None`, the first published one not yet over; `started_between(after, until) -> bool`, whether a published
  event began after `after` and no later than `until`.

- [ ] **Step 1: Write the failing tests** in `core/tests/test_status.py`, `core/tests/test_editing.py` and
  `core/tests/test_access.py`.

  ```python
  def test_only_the_steps_allowed_are_taken(self): ...
  def test_two_people_editing_different_boxes_both_save(self): ...
  def test_two_people_editing_one_box_keeps_the_second_as_awaiting_merge(self): ...
  def test_an_untouched_box_changes_nothing_though_someone_else_changed_it(self): ...
  def test_a_form_sent_twice_is_no_conflict(self): ...
  def test_all_of_needs_every_rule(self): ...
  ```

- [ ] **Step 2: Write the failing event tests** in `events/tests/`.

  ```python
  def test_who_may_do_what(self): ...
      # create, edit, publish, delete: EventCreator. Staff read Drafts and capacity. A player reads
      # published ones with no capacity. A Draft is a 404 to a player. Signed out: sent to sign in
  def test_what_an_event_may_be(self): ...
      # a name; ends after it starts; capacity blank or 1 to 10,000. Also when saved without the form
  def test_times_are_typed_and_shown_in_the_campaigns_zone(self): ...
      # stored in UTC. A time that a clock change skips or repeats is refused, asking for another
  def test_only_a_draft_can_be_deleted(self): ...
  def test_a_published_event_can_be_edited_but_not_made_a_draft_again(self): ...
  def test_next_event_and_started_between(self): ...   # the edges; a Draft never counts
  ```

- [ ] **Step 3:** Run them. Expected: FAIL. Then implement.
- [ ] **Step 4: Pages:** `/events/` (coming, then past), `/events/new/`, `/events/<id>/`, `/events/<id>/edit/`, and
  POST-only `publish/` and `delete/`. Publishing asks first, as players see it at once. The header gets a
  **Campaign** menu, for everyone signed in, starting with Events.
- [ ] **Step 5:** Run everything. Expected: PASS. Finish the task.

---

### Task 6: The skill list

**Interfaces:**
- Consumes: `core.status`, `core.editing`, `InStatus`, `AllOf`.
- Produces, in `characters/models.py`: `Skill(Record)`, kind `skill`: `name` (100), `description` (2000,
  optional), `needs_prep`, `custom` (never changes), `owner_id`, `status`, `revises` (null, the skill this is a
  working copy of).
- Produces, in `characters/catalog.py`: `pickable() -> QuerySet[Skill]` (committed, not custom, not a working
  copy, by name); `grantable_custom()`, the same for custom ones; `add_many(text, by) -> Saved`;
  `revise(skill, by) -> Skill`; `commit(skills, by) -> Saved`.

- [ ] **Step 1: Write the failing tests** in `characters/tests/test_catalog.py`.

  ```python
  def test_who_may_do_what(self): ...
      # create, edit, delete: CatalogEditor, and CustomSkillCreator for custom ones, never the other.
      # Commit: Committer. Staff read all but other people's Drafts. No page lists custom skills to players
  def test_two_skills_cannot_share_a_name(self): ...
      # by core.names.folded, custom ones too. A deleted skill and a working copy's own original don't count
  def test_renaming_keeps_the_same_skill(self): ...
  def test_a_committed_skill_stays_in_use_while_it_is_revised(self): ...
      # revise; pickable() is unchanged; commit; the original has the new text and the same ID
  def test_there_is_one_working_copy_at_a_time(self): ...
  def test_a_committed_skill_is_not_edited_directly(self): ...
  def test_custom_never_changes(self): ...
  def test_adding_a_list(self): ...
      # one name a line, blank lines skipped, added as Working. One bad or repeated line: nothing is
      # added, and the message says which lines
  def test_several_are_committed_at_once(self): ...
  def test_deleting_and_putting_back(self): ...
      # only DeletedContentReader sees deleted ones, with a box that isn't remembered
  ```

- [ ] **Step 2:** Run them. Expected: FAIL. Then implement, with the pages `/skills/`, `/skills/new/`,
  `/skills/add-list/`, `/skills/<id>/`, and POST-only `revise/`, `commit/`, `share/` (Draft to Working),
  `delete/` and `put-back/`. Players get `/skills/` too, with only what `pickable()` gives.
- [ ] **Step 3:** Run everything. Expected: PASS. Finish the task.

Categories (P20) wait with the complex prerequisites, which alone use them.

---

### Task 7: Character sheets

**Interfaces:**
- Consumes: `catalog.pickable`, `catalog.grantable_custom`, `events.rules.checked_in_since`, `mail.queue.put`.
- Produces, in `characters/models.py`:
  - `Character(Record)`, kind `character`: `owner` (a person), `npc` (never changes), `name` (200), `pronouns`
    (100), `background` (20,000), `long_term_goals` and `short_term_goals` (5,000), `notes` (20,000), all but the
    name optional; `approval` (`not_submitted`, `awaiting`, `changes_requested`, `approved`); `approved_at`;
    `approved_skills` (the held skills it had when approved);
    `changes_wanted` (2,000); `standing` (`speculative`, `active`, `retired`); `retired_by_staff`.
  - `StaffNotes(Record)`, kind `staff_notes`, `character` as its parent, `text` (20,000).
  - `HeldSkill(Record)`, kind `held_skill`, `character` as its parent, `skill`. Changing a skill is a Delete and
    a Create in one save.
- Produces, in `characters/sheets.py`:

  ```python
  def held(character) -> list[HeldSkill]: ...          # leaves out skills deleted from the list
  def counted(character) -> int: ...                   # custom ones only if P34 is on
  def is_locked(held_skill, players_change=None) -> bool: ...
  def pick(character, skill, by) -> Saved: ...
  def drop(held_skill, by) -> Saved: ...
  def swap(held_skill, skill, by) -> Saved: ...
  def create_once(character, by) -> Character | None: ...   # for a form sent twice
  def submit(character, seen: str, by) -> Saved: ...       # seen: submission(character)
  def approve(character, seen: str, by) -> Saved: ...
  def ask_for_changes(character, wanted: str, seen: str, by) -> Saved: ...
  def fingerprint(character) -> str: ...               # every part of the sheet and its skills
  ```

- Produces the policies `skill-cap` (P6, 2, from 0 to 100), `speculative-cap` (P8, 3, from 1 to 100),
  `players-change-skills` (P33, off) and `custom-skills-count` (P34, on), on the Policies page. Each app
  adds its own to `core.policies.POLICIES` through `core.policies.add`, as `core` can't name them.

**The lock, exactly.** A held skill of a PC is locked for its player if P33 is off, the character is
approved, and either the character had it when it was approved (its ID is in `approved_skills`), or
its player has been checked in, to play, since it was picked (`checked_in_since(owner,
picked_at)`, where `picked_at` is the `created_at` of the `HeldSkill`). A custom skill is always
locked for the player. What approval locked is written down because comparing times gets it wrong
after a wrong clock; the check-in half is worked out each time, so a check-in that is undone unlocks
what it locked. Check-in is a later piece, so until then `checked_in_since` answers no. The lock,
who may give a custom skill and who may approve are checked as anything is saved.

- [ ] **Step 1: Write the failing lock and cap tests** in `characters/tests/test_sheets.py`.

  ```python
  def test_the_lock(self): ...
      # not approved, whatever the approval says: free. Approved: those skills are locked. Picked after
      # approval: free, also after an event has started and ended. Free until a check-in, and locked
      # from it; one from before the pick doesn't lock it, and an undone one unlocks. P33 on: free
  def test_someone_who_joins_after_event_3(self): ...
      # cap 4: picks four, is approved, and those four are locked though nobody has been checked in
  def test_staff_can_change_a_locked_skill(self): ...
  def test_the_cap(self): ...
      # refused at the cap, for the player and for staff, with the cap in the message. Raising it lets
      # everyone add. No way to give one character more. NPCs have none
  def test_two_picks_at_once_cannot_pass_the_cap(self): ...        # a transaction test, two threads
  def test_custom_skills_and_the_cap(self): ...                    # P34 on, and off
  def test_over_the_cap(self): ...
      # cap lowered: nothing is taken, staff see a flag, a swap is allowed and a pick isn't
  def test_a_skill_is_held_once(self): ...
  def test_a_deleted_skill_leaves_every_sheet_and_comes_back_when_put_back(self): ...
  def test_a_player_cannot_pick_what_is_not_on_the_list(self): ...  # custom, uncommitted, deleted
  ```

- [ ] **Step 2: Write the failing approval and privacy tests.**

  ```python
  def test_who_may_do_what(self): ...
      # read and edit: its player, and Staff. Another player: 404. Approve: CharacterApprover.
      # Staff notes: Staff. Give a custom skill: CustomSkillCreator. An approver's own PC: another
      # approver is not required, as §6 doesn't ask for one
  def test_approval_from_start_to_finish(self): ...
      # submit, changes requested with a reason, submit again, approved. Each answer emails the player,
      # with the character's name and a link, and not the reason
  def test_what_is_approved_is_what_was_read(self): ...
      # the sheet or a skill changes after the approver's page was opened: refused, and shown again
  def test_nothing_goes_back_for_approval(self): ...
      # after approval the player changes the name and every text, and picks a skill: still approved
  def test_approval_cannot_be_undone_or_repeated(self): ...
  def test_a_player_never_learns_of_staff_notes(self): ...
      # the sheet, edit page, print, lists, an edit awaiting merge and its email: nothing differs
      # between a character with notes and one without
  def test_no_more_speculative_characters_than_the_policy_allows(self): ...
      # refused at creation only. Deleted, approved-and-active, retired and NPCs don't count
  ```

- [ ] **Step 3:** Run them. Expected: FAIL. Then implement. The cap is an `after_save("held_skill")` check:
  refuse if the count is over the cap **and** higher than it was before the save.
- [ ] **Step 4: Pages:** `/characters/` (your own; staff get a second list of everyone's, with those awaiting
  approval first), `/characters/new/`, `/characters/<id>/`, `edit/`, `skills/`, `staff-notes/`, `approval/`, and
  POST-only `submit/` and `delete/` (speculative ones only). Each skill says in words whether it is locked, or
  "You can change this until you are checked in at an event."
- [ ] **Step 5:** Run everything. Expected: PASS. Finish the task.

---

### Task 8: Characters in play

**Interfaces:**
- Consumes: Task 7's models; `events.rules.next_event`.
- Produces, in `characters/standing.py`: `activate(character, by)`, `retire(character, by)`,
  `bring_back(character, by)`, `hand_over(npc, to_person, by)`, each returning `Saved`.
- Produces the policy `character-print-fields` (P7): a list from `pronouns`, `background`, `long_term_goals`,
  `short_term_goals` and `notes`. Default: none of them. The four fixed ones are always printed.

- [ ] **Step 1: Write the failing tests** in `characters/tests/test_standing.py` and `test_print.py`.

  ```python
  def test_a_player_makes_an_approved_character_active(self): ...   # not before approval, and not staff
  def test_one_active_pc_each(self): ...
      # the second is refused, naming the first. Two requests at once: one wins. NPCs don't count
  def test_retiring_and_bringing_back(self): ...
      # by the player, who can undo it; by CharacterApprover, who alone can, and the player is emailed
  def test_npcs(self): ...
      # made and edited by Staff; no approval, cap or one-active rule; any standing at any time; hidden
      # from every player, even the one who owns it once they are no longer staff
  def test_handing_over_an_npc(self): ...   # by any Staff, to someone who holds Staff
  def test_a_pc_cannot_become_an_npc(self): ...
  def test_the_printed_sheet(self): ...
      # player's name, character's name, the next event's date, skills. Another event can be chosen. No
      # event: no date line. P7's fields if chosen. Never staff notes, for staff either
  ```

- [ ] **Step 2:** Run them. Expected: FAIL. Then implement, with POST-only `activate/`, `retire/`,
  `bring-back/` and `hand-over/`, and the page `print/`, which has its own print styles in `site.css` and no
  header or footer on paper.
- [ ] **Step 3:** Run everything. Print the sheet to PDF from Chrome and look at it. Finish the task.

---

### Task 9: The second encrypted database

**Interfaces:**
- Produces, in `files/models.py`, two tables in the database `files`, neither a record: `StoredFile` (`id`,
  `size`, `sha256`, `stored_at`, `unused_since`, `lost_at`) and `FileBytes` (`file`, `data`), one to a file,
  saved and deleted together in one transaction. The bytes are apart so that the tidy never reads them. The
  migrations may only ever add, as an update that goes back doesn't undo them.
- Produces, in `files/store.py`: `keep(data: bytes) -> UUID`, refused inside a transaction on the main
  database; `read(file_id) -> bytes`, raising `Missing` (`Damaged` if not as kept, `Lost` if given up);
  `give_up(file_id)`;
  `add_user(find: Callable[[], Iterable[UUID]])`, to say which are in use; `forget_unused(now) -> int`, a tidy
  job for those that it has seen unused for more than a day (and never one under a day old). Not merely a day
  old: a file can stop being used just after the main database is copied, for a backup or for an update that
  goes back, and that copy still names it. `unused_since` is set when the tidy first finds a file unused, and
  cleared when it is in use again. With nothing registered, or if one that is fails, nothing is forgotten.
- Produces, in `files/uploads.py`: `InMemory`, the only upload handler, with `LIMITS`: 2 MB, and 20 MB for the
  address of Task 10's upload. A request takes one of the two places for large ones only if it says it is over
  2 MB, or, saying no size, once more than that has arrived: a `GET` says none.
- Produces `manage.py accept_lost_file <id>`, for someone at the server: it gives up one damaged or missing
  file, after a typed `yes`, and refuses a sound one. `StoredFile`'s row is left, or made, with `lost_at` set,
  and neither a backup nor the guard below minds that file again.

- [ ] **Step 1: Write the failing tests** in `files/tests/`.

  ```python
  def test_it_cannot_be_read_without_the_key(self): ...    # no plain header, nor the text put in
  def test_migrate_makes_it(self): ...
      # plain "manage.py migrate", as the bunny already on a server runs, makes and updates both
  def test_a_lost_file_database_is_not_quietly_replaced(self): ...
      # files are in use, or nothing can say and the site is set up: migrate refuses. One without its
      # tables counts as gone, and an install or update that was cut off can still finish
  def test_only_unused_files_are_forgotten(self): ...      # and never one under a day old
  def test_a_file_that_stops_being_used_is_kept_for_a_day_so_a_backup_still_has_it(self): ...
  def test_a_file_over_the_limit_is_dropped_and_nothing_touches_the_disk(self): ...
  ```

- [ ] **Step 2: Write the failing backup and restore tests**, extending `operations/tests/`.

  ```python
  def test_a_backup_holds_both(self): ...
      # the main one is copied first, so that every file it names is in the other
  def test_restoring_puts_both_back(self): ...             # and sets both of the old ones aside
  def test_a_backup_from_before_files_still_restores(self): ...
  def test_a_damaged_file_database_makes_the_backup_bad(self): ...
  def test_a_file_in_use_that_the_copy_lacks_makes_the_backup_bad(self): ...
      # which are in use is asked before the main database is copied
  def test_a_restore_cut_off_between_the_two_can_be_finished(self): ...
  ```

- [ ] **Step 3:** Run them. Expected: FAIL. Then implement:
  - `DATABASES["files"]` is `DATA_DIR / "bunnyarchives-files.sqlite3"`, with the key `database`. A router sends
    the `files` app there and nothing else. This one is migrated along with the main database: by a
    `pre_migrate` step if the main one doesn't yet record it, and by a `post_migrate` step, which is where a
    lost one is refused.
  - `BACKED_UP` names both. `copy_database` and the checks take which one. Go through every use of
    `BACKED_UP`, `connections["default"]` and the database's file name in `operations/` and `deploy/`.
  - The copy made before an update stays the main database only: an update that goes back leaves the files
    as they are, which is safe because its migrations only add.
  - `core.testing.Runner` gives each run a file database of its own too.
- [ ] **Step 4:** Update the design's "How records are stored", `docs/running/server.md` and `restore.md`.
- [ ] **Step 5:** Run everything. Both the `server` and the `upgrade` jobs must pass on GitHub before Task 10's
  pull request is opened. Finish the task.

---

### Task 10: Documents

**Interfaces:**
- Consumes: `files.store`, `core.status`, `core.editing`, Task 7's `Character`.
- Produces, in `writing/models.py`: `Document(Record)`, kind `document`: `title` (200), `text` (100,000), `file_id`
  (null), `owner_id`, `status`, `replaces` (null, a document). `Issuance(Record)`, kind `issuance`, `document` as
  its parent, `character`, `event` (null).
- Produces, in `writing/documents.py`: `issue(document, characters, by, event=None)`, `take_back(issuance, by)`,
  `replace(old, new, by)`, each returning `Saved`; `for_character(character) -> list[Issuance]`, the live ones
  whose document isn't replaced.

- [ ] **Step 1: Write the failing tests** in `writing/tests/`.

  ```python
  def test_who_may_do_what(self): ...
      # write and edit: Staff, and only its owner while a Draft. Commit, and back to Working: Committer.
      # Issue, take back, replace: DocumentIssuer. Delete: DocumentDeleter
  def test_the_lifecycle(self): ...
      # committed can't be edited; issued can't be edited or moved, ever; the first issue makes it
      # Issued; one with neither text nor a PDF can't be committed
  def test_what_a_player_sees(self): ...
      # /documents/ groups what each of their characters holds, retired ones too. Not who else has it, how
      # many do, or who wrote it. Someone else's document or PDF is a 404, by guessed address as well
  def test_issuing(self): ...
      # to several at once, NPCs too; twice to one character changes nothing; no email is sent
  def test_taking_one_back(self): ...            # that character loses it, the others don't
  def test_deleting_the_document(self): ...      # everyone loses it
  def test_replacing(self): ...
      # everyone who had the old one has the new one and not the old. Staff reach the old one past a
      # warning, marked SUPERSEDED. Deleting the new one gives the old one back, and the page says so
  def test_a_pdf(self): ...
      # 20,000,000 bytes is taken and one more refused, in words. Not a PDF, by its first bytes: refused.
      # Sent as application/pdf, nosniff, no-store, under a name made from the title
  def test_a_big_upload_elsewhere_is_still_refused(self): ...
  ```

- [ ] **Step 2:** Run them. Expected: FAIL. Then implement. Uploading has an address of its own,
  `/documents/<id>/file/`. `deploy/Caddyfile` lets that one take 21 MB, in `max_size` and `request_buffers`
  alike, and every other still 2 MB. Extend `deploy/tests/test_proxy.py` for both.
- [ ] **Step 3: Pages:** `/documents/`, `/documents/new/`, `/documents/<id>/`, `edit/`, `file/`, `issue/`,
  `replace/`, and POST-only `share/`, `commit/`, `reopen/`, `take-back/` and `delete/`. Issue picks characters
  from a list, those who are Active first.
- [ ] **Step 4:** Run everything. Open a PDF on a page 375 pixels wide. Finish the task.

**Decided while building:**

- Every step on a document takes `Staff` as well as its own tag, and a Draft is its owner's only while
  they are staff.
- `writing/rules.py` checks who makes each change, however it is saved, as well as what a document and an
  issuance may be.
- Only an Issued document that hasn't been replaced is replaced, by a Committed one, and only if someone
  holds it. A replaced document is not issued again while its replacement stands.
- Taking a document back takes every earlier version the character was given too, so that none comes back
  if the later one is deleted.
- If a deleted replacement is restored, whoever was issued the old one meanwhile is issued the new one by
  the program. It can't be restored once another document has replaced the same one.
- A file is read only from signed-in staff or a holder of root: `bunnyarchives/asgi.py` asks before the
  body is read.
- Of the upload address's 21 MB, `deploy/Caddyfile` collects only the first 64 KB (`limits.COLLECTED`), not
  all of it as step 2 says: collected whole, anyone could fill the server's memory. The program answers one who
  may not send a file as its headers arrive, and Caddy then gives up that connection. Only a `POST` to the
  address as written takes more than 2 MB: one with `//` or `/../` in it doesn't.
- A page shown again after an error says if the PDF or the words have changed since it was opened.
- The PDF of a superseded document is saved under a name that starts with `SUPERSEDED`.
- A form may have 5,000 fields, not Django's 1,000, as the page that issues has a box for every character.
- `files/held.py` holds a PDF that is being sent once for all who are being sent it, and no more than
  200 MB of different ones, past which a reader is told to wait.
- Caddy's limit on how long a request may take to arrive is for the whole server, so the upload address has
  no longer one. The page says that a slow connection may fail.
- An edit awaiting merge that holds a PDF offers it as a download (`core.merge.add_file_part`).

---

### Task 11: Stronger passwords

**Interfaces:**
- Produces, in `people/forms.py`: `check_new_password(password, person: Person | None)`, where `person` may
  be unsaved and holds the name and email to compare with.

- [ ] **Step 1: Write the failing tests** in `people/tests/test_passwords.py`.

  ```python
  def test_weak_ones_are_refused(self): ...
      # "aaaaaaaaaaaa", "qwertyuiop123", "password12345"; "correct horse battery" is taken
  def test_one_built_from_their_name_or_email_is_refused(self): ...
      # at sign-up, when changing it, and after a temporary one
  def test_72_characters_is_the_most(self): ...  # 73 is refused in words, and never reaches zxcvbn
  def test_an_older_longer_password_still_signs_in(self): ...   # 150 characters; and can be changed
  def test_temporary_passwords_always_pass(self): ...            # 200 of them
  def test_no_message_quotes_the_password(self): ...
  ```

- [ ] **Step 2:** Run them. Expected: FAIL. Then implement: pin zxcvbn with its checksum; add
  `UserAttributeSimilarityValidator` (name and email) and a validator on zxcvbn with a minimum strength of 3.
  The help text becomes "12 to 72 characters. Ones that are easy to guess are refused."
- [ ] **Step 3:** Run everything. Expected: PASS. Finish the task.

**As built**, where that differs:

- The plan first named django-zxcvbn-password-validator too. It was dropped: the validator in
  `people/strength.py` overrode nearly all of it, including a private method (the package reads
  `user.__dict__`, which holds neither name nor email for `request.user`), so it was one more package
  to trust for about ten lines that call zxcvbn.
- zxcvbn passes any three patterns together, such as a name, a surname and a year, or "Summer2027!!".
  So the validator first takes out the words of the name and email address, the site's name and any
  year from 1900 to 2099, and judges what is left. Letters are compared without accents, with
  look-alikes such as "3" for "e", and with the parts of a name run together or apart. The site's
  name is found however its letters are spaced, so that "bunny-archives" is found too.
- The similarity validator's `max_similarity` is 0.85: at Django's 0.7 it refused good passphrases
  for people with long names.
- zxcvbn's own messages aren't shown, as some quote `"aaa"` or `"abc"`.
- zxcvbn took about two seconds over 72 look-alike characters, so it is held to 16 ways of reading
  them. It keeps the words it is given in a global, so one check runs at a time.

---

### Task 12: Confirming an email address, and safe sign-up

**Interfaces:**
- Consumes: `mail.queue.put`, `mail.sending.is_set_up`, `mail.sending.address`.
- Produces, on `Person`: `email_unconfirmed` (default False, a STATE part). So every account there is counts
  as confirmed.
- Produces, in `people/links.py`: `SecretLink` (not a record), holding only a hash of its secret:
  `purpose`, `person` (null), `email`, `ends_at`, `used_at`, and for a sign-up the name and password hash.

  ```python
  CONFIRM, SIGN_UP, RESET = "confirm", "sign-up", "reset"
  LASTS = {CONFIRM: timedelta(days=7), SIGN_UP: timedelta(days=1), RESET: timedelta(hours=1)}
  def make(purpose, *, email, person=None, name="", password_hash="") -> tuple[SecretLink, str]: ...
  def find(purpose, secret) -> SecretLink | None: ...   # None: unknown, used, or out of date
  def use(link) -> bool: ...                            # False if another request got there first
  ```

- Produces, in `people/asking.py`: `may_ask(email, ip, purpose) -> Answer`, one of `YES`,
  `TOO_MANY_HERE` (10 an hour from one internet address, for every purpose together) and
  `QUIETLY_NO` (3 an hour for one email address, for each purpose by itself).

- [ ] **Step 1: Write the failing tests** in `people/tests/test_confirming.py`, `test_links.py`, `test_sign_up.py`.

  ```python
  def test_an_account_staff_make_has_to_be_confirmed(self): ...
      # the right password says to open the emailed link, signs nobody in, and can send another. After
      # the link: signs in. The wrong password says only what it says today
  def test_accounts_from_before_email_was_set_up_just_sign_in(self): ...
      # so do those made by the setup wizard, and by staff while sending isn't set up
  def test_an_account_manager_can_correct_an_address_until_it_is_confirmed(self): ...
      # the old link stops working. Refused once confirmed, and wherever why_not_temporary refuses
  def test_opening_a_link_changes_nothing_until_the_button_is_pressed(self): ...   # GET and HEAD, twice
  def test_a_link_works_once_and_not_after_it_ends(self): ...
      # one page for used, old, and made up. no-store, and Referrer-Policy: strict-origin
  def test_signing_up_makes_no_account_until_the_link_is_opened(self): ...
  def test_signing_up_says_the_same_for_a_known_address(self): ...
      # same page and status, one email queued either way, and the same work done, a hash included
  def test_a_known_address_is_told_it_has_an_account(self): ...
  def test_two_sign_ups_with_one_address(self): ...   # the first link opened wins; the other is told
  def test_asking_is_limited(self): ...
      # the 11th from one address is told to wait an hour. The 4th for one email gets the usual page
      # and no email. Both counts hold when asked at the same moment
  def test_sign_up_stays_closed_until_email_is_set_up(self): ...    # whatever P30 says
  ```

- [ ] **Step 2:** Run them. Expected: FAIL. Then implement, with pages `/confirm/<secret>/`,
  `/sign-up/<secret>/` and `/people/<id>/email/`. Tidy clears links a day after they end.
- [ ] **Step 3:** Rewrite the warnings about sign-up in `people/sign_up.py` and the README: the three leaks are
  closed, and P30 stays off until the site opens. Run everything. Finish the task.

**As built**, where it differs from or adds to the above:

- The sign-up link's page asks for the password chosen on the form before it makes the account.
  With a button alone, anyone could sign up with another person's address and, once that person
  pressed it, hold the password of their account.
- The confirm page asks for the account's password too, the temporary one that the staff gave, with
  signing in's lock and count of wrong tries. With a button alone, a stranger at a mistyped address
  could confirm it: nobody could then correct the address, and with forgotten passwords the stranger
  could take the account. So a confirmed address means that the person had both. An account that is
  confirmed some other way, as by a password reset, needs no password there.
- The confirm page and **Correct their email address** are open during setup, against "New pages stay
  closed during setup" above: staff accounts can be made during setup, and such an account has to be
  able to confirm its address, and have it corrected.
- `reset_sign_in` has `--confirm-email`, for an account that can't be sent a link or can't receive one.
- Where the site can't send, as on a practice server or a closed site, accounts are made confirmed,
  as before email is set up. `mail.sending.can_send` answers for both.
- The counts for an email address use the domain as it is sent to, so that look-alike letters don't
  get more.
- `Referrer-Policy` is `strict-origin` on every answer at an address with a secret, errors and
  redirects included (`people.private_paths.OnlyTheSiteAsReferrer`). With `no-referrer` a browser
  sends `Origin: null` with the page's own form, which the check against forged requests refuses.
- `SecretLink.person` is a foreign key. The counts of requests are in a model, `people.Asked`.
- The secrets are kept out of logs: `people/private_paths.py` for the program's, and the
  Caddyfile's `log default` for the web server's, which leaves the `Referer` header out too. Both
  already name `/new-password/`.

---

### Task 13: Forgotten passwords

**Interfaces:**
- Consumes: `people.links` and `people.asking` from Task 12, `people.sign_in.store_password`.
  The pages take `never_cache` and `people.views.secret.no_good`; `templates/link_no_good.html`
  has to say how to get a new reset link too. Ask with `may_ask(email, ip, links.RESET)`.
  **Don't send a reset link to an account whose address is still unconfirmed** without deciding
  otherwise: staff may have typed it wrongly, and a reset counts the address as confirmed, so a
  stranger there would own the account.

- [ ] **Step 1: Write the failing tests** in `people/tests/test_forgotten.py`.

  ```python
  def test_asking_says_the_same_for_everyone(self): ...
      # known, unknown, deleted, no password yet: same page, status and work. Only a live account is
      # sent a link
  def test_the_link_sets_a_new_password_once(self): ...
      # an hour, one use, a GET does nothing. Every sign-in ends, the temporary mark goes, the address
      # counts as confirmed, and nobody is signed in by it
  def test_the_code_from_the_app_is_still_asked_for(self): ...
  def test_a_newer_link_ends_the_older_ones(self): ...      # and so does any change of password
  def test_the_new_password_is_checked_like_any_other(self): ...   # and a refused one leaves the link good
  def test_asking_is_limited_together_with_sign_up(self): ...
  def test_the_link_to_it_is_shown_only_while_email_is_set_up(self): ...
  ```

- [ ] **Step 2:** Run them. Expected: FAIL. Then implement, with pages `/forgotten-password/` and
  `/new-password/<secret>/`, both open to everyone.
- [ ] **Step 3:** Run everything. Expected: PASS. Finish the task.

---

## After the last merge

These need dcltdw, and get an issue of their own:

1. **In AWS:** permission to send from SES in both regions, the sending address confirmed there, and the
   server's role allowed to send from it.
2. **On the server:** `sudo bunny update <commit>`, then `BUNNY_MAIL` in its settings, and the sender's
   address and name in Server settings.
3. **On the site:** add `EmailReader` to the Director Role. An update never changes a campaign's Roles.
