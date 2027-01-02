"""What a character sheet may be, which of its skills are locked, and the cap (§6)."""

import datetime
import os
import subprocess
import sys
import tempfile
import threading
import uuid
from unittest import mock

from django.conf import settings
from django.db import connection
from django.utils import timezone

from characters import catalog, sheets, standing
from characters.models import Character, HeldSkill, Skill, StaffNotes
from characters.sheet_rules import approval_locks
from characters.tests.helpers import (
    acting,
    activated,
    approved,
    character,
    committed,
    holding,
    names,
    person,
    skill,
    skill_cap,
    submitted,
)
from core.policies import change
from core.save import (
    SYSTEM,
    WHEN_MADE,
    Actor,
    Create,
    Delete,
    Purge,
    Refusal,
    Restore,
    Update,
    save,
    versions,
)
from core.status import DRAFT, WORKING
from core.testing import BunnyTestCase, BunnyTransactionTestCase
from events.tests.helpers import HOUR, published_event
from operations import removals
from operations.models import Removal

CHECK_IN = "characters.sheet_rules.checked_in_since"
NOT_ON_LIST = "That skill isn't on the list, so it wasn't added."
HELD_ALREADY = "That skill is on this sheet already."
LOCKED = "That skill is locked, so only staff can change it."
GONE = "That skill isn't on this sheet any more."
DAY = datetime.timedelta(days=1)


def over(cap):
    return f"The skill cap is {cap}, so that skill wasn't added."


def update(record, **values):
    return Update(record, values, versions(record))


class CheckIns:
    """Stands for check-in, which isn't built: who was checked in, to play, and when."""

    def __init__(self):
        self.made = []

    def __call__(self, person_id, when):
        return any(who == person_id and at > when for who, at in self.made)

    def check_in(self, person):
        made = (person.pk, timezone.now())
        self.made.append(made)
        return made


class Sheet:
    """A player with one character, the staff around them, and skills to pick."""

    def setUp(self):
        super().setUp()
        self.player = person("cat@example.org")
        self.staff = person("sam@example.org", "Staff")
        self.giver = person("gil@example.org", "Staff", "CustomSkillCreator")
        self.approver = person("abe@example.org", "Staff", "CharacterApprover")
        self.mine = character(self.player)
        self.swimming = committed("Swimming")
        self.climbing = committed("Climbing")
        self.juggling = committed("Juggling")
        self.archery = committed("Archery")
        self.riding = committed("Riding")
        self.firewalking = committed("Firewalking", custom=True)

    def pick(self, *skills, on=None, by=None):
        on = on or self.mine
        for each in skills:
            sheets.pick(on, each, by=acting(by or self.player))

    def locked(self, skill, on=None):
        return sheets.is_locked(holding(on or self.mine, skill))

    def assert_refused(self, message, step, *args, **kwargs):
        before = self.everything()
        with self.assertRaises(Refusal) as refused:
            step(*args, **kwargs)
        self.assertEqual(str(refused.exception), message)
        self.assertEqual(self.everything(), before)

    def everything(self):
        """Every sheet as it is stored."""
        return [
            list(kind.all_objects.order_by("pk").values_list())
            for kind in (Character, HeldSkill, StaffNotes)
        ]


class LockTests(Sheet, BunnyTestCase):
    def setUp(self):
        super().setUp()
        skill_cap(4)
        self.check_ins = CheckIns()
        self.enterContext(mock.patch(CHECK_IN, self.check_ins))

    def test_the_lock(self):
        self.pick(self.swimming)
        # Not approved, whatever the approval says: free, checked in or not.
        self.check_ins.check_in(self.player)
        self.assertIs(self.locked(self.swimming), False)
        submitted(self.mine)
        self.assertIs(self.locked(self.swimming), False)
        sheets.ask_for_changes(
            self.mine, "More, please.", sheets.fingerprint(self.mine), by=acting(self.approver)
        )
        self.assertIs(self.locked(self.swimming), False)
        # Approved: the skills it had are locked.
        submitted(self.mine)
        sheets.approve(self.mine, sheets.fingerprint(self.mine), by=acting(self.approver))
        self.assertIs(self.locked(self.swimming), True)
        # Picked after approval: free, and a check-in from before the pick leaves it so.
        self.pick(self.climbing)
        self.assertIs(self.locked(self.climbing), False)
        # An event that starts and ends locks nothing: only being checked in does.
        starts = (timezone.now() + HOUR).replace(second=0, microsecond=0)
        published_event(starts=starts)
        with mock.patch("django.utils.timezone.now", return_value=starts + DAY):
            self.assertIs(self.locked(self.climbing), False)
        # Someone else's check-in is nothing to do with it.
        self.check_ins.check_in(self.staff)
        self.assertIs(self.locked(self.climbing), False)
        made = self.check_ins.check_in(self.player)
        self.assertIs(self.locked(self.climbing), True)
        # One made by mistake and undone unlocks what it locked, as nothing is stored.
        self.check_ins.made.remove(made)
        self.assertIs(self.locked(self.climbing), False)

    def test_a_later_pick_can_be_swapped_until_a_check_in(self):
        approved(self.mine, self.approver)
        self.pick(self.swimming)
        for old, new in ((self.swimming, self.climbing), (self.climbing, self.juggling)):
            sheets.swap(holding(self.mine, old), new, by=acting(self.player))
        self.check_ins.check_in(self.player)
        self.assertIs(self.locked(self.juggling), True)
        self.assert_refused(
            LOCKED, sheets.swap, holding(self.mine, self.juggling), self.archery,
            by=acting(self.player),
        )

    def test_with_players_allowed_to_change_skills_nothing_but_a_custom_one_is_locked(self):
        self.pick(self.swimming)
        approved(self.mine, self.approver)
        self.pick(self.firewalking, by=self.giver)
        self.check_ins.check_in(self.player)
        change("players-change-skills", True, by=SYSTEM)
        self.assertIs(self.locked(self.swimming), False)
        self.assertIs(self.locked(self.firewalking), True)
        sheets.drop(holding(self.mine, self.swimming), by=acting(self.player))
        change("players-change-skills", False, by=SYSTEM)

    def test_a_custom_skill_is_always_locked(self):
        self.pick(self.firewalking, by=self.giver)
        self.assertIs(self.locked(self.firewalking), True)  # before approval too
        self.assert_refused(
            LOCKED, sheets.drop, holding(self.mine, self.firewalking), by=acting(self.player)
        )
        # Staff take it away, with or without the tag that gives it.
        sheets.drop(holding(self.mine, self.firewalking), by=acting(self.staff))
        self.assertEqual(names(self.mine), [])

    def test_an_npc_has_nothing_locked(self):
        npc = character(self.staff, "The Miller", npc=True)
        sheets.pick(npc, self.firewalking, by=acting(self.giver))
        self.assertIs(self.locked(self.firewalking, on=npc), False)

    def fast_clock(self):
        """As a clock 10 minutes fast would be, until the block ends."""
        real = timezone.now
        ahead = datetime.timedelta(minutes=10)
        return mock.patch("django.utils.timezone.now", lambda: real() + ahead)

    def test_a_skill_picked_while_the_clock_was_fast_is_locked_by_approval(self):
        with self.fast_clock():
            self.pick(self.swimming)
        approved(self.mine, self.approver)  # by a clock that has been put right
        self.assertIs(self.locked(self.swimming), True)

    def test_a_skill_picked_after_an_approval_made_by_a_fast_clock_is_free(self):
        with self.fast_clock():
            approved(self.mine, self.approver)
        self.pick(self.swimming)
        self.assertIs(self.locked(self.swimming), False)

    def test_approval_keeps_which_skills_it_locked(self):
        self.pick(self.swimming, self.climbing)
        save(Delete(self.climbing), by=SYSTEM)  # gone from the list, but still on the sheet
        approved(self.mine, self.approver)
        save(Restore(self.climbing), by=SYSTEM)
        self.assertIs(self.locked(self.swimming), True)
        self.assertIs(self.locked(self.climbing), True)
        # One that staff take off and put back is a later pick.
        sheets.drop(holding(self.mine, self.swimming), by=acting(self.staff))
        self.pick(self.swimming)
        self.assertIs(self.locked(self.swimming), False)

    def test_someone_who_joins_after_event_3(self):
        for month in (1, 4, 7):
            starts = datetime.datetime(2020, month, 3, tzinfo=datetime.UTC)
            published_event(f"Event {month}", starts=starts)
        picked = (self.swimming, self.climbing, self.juggling, self.archery)
        self.pick(*picked)
        approved(self.mine, self.approver)
        for each in picked:
            with self.subTest(each.name):
                self.assertIs(self.locked(each), True)

    def test_staff_can_change_a_locked_skill(self):
        self.pick(self.swimming, self.climbing)
        approved(self.mine, self.approver)
        held = holding(self.mine, self.swimming)
        self.assert_refused(LOCKED, sheets.drop, held, by=acting(self.player))
        self.assert_refused(LOCKED, sheets.swap, held, self.juggling, by=acting(self.player))
        sheets.swap(held, self.juggling, by=acting(self.staff))
        sheets.drop(holding(self.mine, self.climbing), by=acting(self.staff))
        self.assertEqual(names(self.mine), ["Juggling"])
        # Their own character too: the tag is what unlocks, not whose it is.
        theirs = character(self.staff, "Ash")
        self.pick(self.swimming, on=theirs, by=self.staff)
        approved(theirs, self.approver)
        sheets.drop(holding(theirs, self.swimming), by=acting(self.staff))
        self.assertEqual(names(theirs), [])

    def test_a_lock_is_looked_at_as_the_change_is_saved(self):
        """A page shown before approval, or before a check-in, doesn't get round the lock."""
        self.pick(self.swimming)
        seen_before = holding(self.mine, self.swimming)
        self.assertIs(sheets.is_locked(seen_before), False)
        approved(Character.objects.get(pk=self.mine.pk), self.approver)
        self.assert_refused(LOCKED, sheets.drop, seen_before, by=acting(self.player))


class CapTests(Sheet, BunnyTestCase):
    def test_the_cap(self):
        self.pick(self.swimming, self.climbing)  # the cap is 2 to begin with
        for by in (self.player, self.staff, self.giver):
            with self.subTest(by.name):
                self.assert_refused(
                    over(2), sheets.pick, self.mine, self.juggling, by=acting(by)
                )
        # Nor however else it is saved.
        self.assert_refused(
            over(2), save, Create(HeldSkill(character=self.mine, skill=self.juggling)), by=SYSTEM
        )
        skill_cap(3)
        self.pick(self.juggling)
        other = character(person("dee@example.org"), "Wren")  # and everyone else too
        for each in (self.swimming, self.climbing, self.juggling):
            sheets.pick(other, each, by=SYSTEM)

    def test_a_cap_of_nought_lets_nobody_pick(self):
        skill_cap(0)
        self.assert_refused(over(0), self.pick, self.swimming)

    def test_npcs_have_no_cap(self):
        npc = character(self.staff, "The Miller", npc=True)
        self.pick(self.swimming, self.climbing, self.juggling, on=npc, by=self.staff)
        self.assertEqual(len(names(npc)), 3)

    def test_custom_skills_and_the_cap(self):
        glassblowing = committed("Glassblowing", custom=True)
        self.pick(self.swimming)
        self.pick(self.firewalking, by=self.giver)
        self.assertEqual(sheets.counted(self.mine), 2)
        # While custom skills count, none is given to a character at the cap.
        self.assert_refused(over(2), self.pick, glassblowing, by=self.giver)
        self.assert_refused(over(2), self.pick, self.climbing)
        change("custom-skills-count", False, by=SYSTEM)
        self.assertEqual(sheets.counted(self.mine), 1)
        self.pick(glassblowing, by=self.giver)
        self.pick(self.climbing)
        self.assert_refused(over(2), self.pick, self.juggling)
        # Swapping one that doesn't count for one that does is one more.
        self.assert_refused(
            over(2), sheets.swap, holding(self.mine, glassblowing), self.juggling,
            by=acting(self.staff),
        )
        change("custom-skills-count", True, by=SYSTEM)  # over it now, and nothing is taken
        self.assertEqual(sheets.counted(self.mine), 4)
        self.assertEqual(len(names(self.mine)), 4)

    def test_over_the_cap(self):
        skill_cap(3)
        self.pick(self.swimming, self.climbing, self.juggling)
        skill_cap(1)
        self.assertEqual(names(self.mine), ["Climbing", "Juggling", "Swimming"])
        self.assertEqual(sheets.counted(self.mine), 3)
        sheets.swap(holding(self.mine, self.swimming), self.archery, by=acting(self.player))
        self.assert_refused(over(1), self.pick, self.riding)
        sheets.drop(holding(self.mine, self.archery), by=acting(self.player))
        self.assert_refused(over(1), self.pick, self.riding)  # still over it

    def test_a_skill_is_held_once(self):
        self.pick(self.swimming, self.climbing)
        skill_cap(9)
        self.assert_refused(HELD_ALREADY, self.pick, self.swimming)
        self.assert_refused(
            HELD_ALREADY, sheets.swap, holding(self.mine, self.climbing), self.swimming,
            by=acting(self.player),
        )
        # Nor for itself, which would make a locked one a later pick.
        self.assert_refused(
            HELD_ALREADY, sheets.swap, holding(self.mine, self.swimming), self.swimming,
            by=acting(self.staff),
        )
        self.assert_refused(
            HELD_ALREADY, save, Create(HeldSkill(character=self.mine, skill=self.swimming)),
            by=SYSTEM,
        )
        gone = holding(self.mine, self.swimming)
        sheets.drop(gone, by=acting(self.player))
        self.pick(self.swimming)
        self.assert_refused(HELD_ALREADY, save, Restore(gone), by=SYSTEM)

    def test_a_held_skill_is_never_altered(self):
        self.pick(self.swimming)
        held = holding(self.mine, self.swimming)
        other = character(person("dee@example.org"), "Wren")
        message = "A skill on a sheet isn't altered: take it off and add the other."
        self.assert_refused(message, save, update(held, skill=self.climbing), by=SYSTEM)
        self.assert_refused(message, save, update(held, character=other), by=SYSTEM)

    def test_what_has_gone_from_a_sheet_cannot_be_dropped_again(self):
        self.pick(self.swimming)
        held = holding(self.mine, self.swimming)
        sheets.drop(held, by=acting(self.player))
        self.assert_refused(GONE, sheets.drop, held, by=acting(self.player))
        self.assert_refused(GONE, sheets.swap, held, self.climbing, by=acting(self.player))

    def test_a_deleted_skill_leaves_every_sheet_and_comes_back_when_put_back(self):
        other = character(person("dee@example.org"), "Wren")
        self.pick(self.swimming, self.climbing)
        sheets.pick(other, self.swimming, by=SYSTEM)
        held = holding(self.mine, self.swimming)
        save(Delete(self.swimming), by=SYSTEM)
        self.assertEqual((names(self.mine), names(other)), (["Climbing"], []))
        self.assertEqual(sheets.counted(self.mine), 1)
        self.assert_refused(GONE, sheets.drop, held, by=acting(self.player))
        self.pick(self.juggling)  # the place it left is free
        save(Restore(self.swimming), by=SYSTEM)  # over the cap, which takes nothing
        self.assertEqual(names(self.mine), ["Climbing", "Juggling", "Swimming"])
        self.assertEqual(names(other), ["Swimming"])

    def test_a_player_cannot_pick_what_is_not_on_the_list(self):
        working = skill("Rope Making")
        draft = skill("Half Written", status=DRAFT, owner_id=self.player.pk)
        deleted = committed("Gone Art")
        save(Delete(deleted), by=SYSTEM)
        copy = catalog.revise(self.riding, acting(self.staff))
        missing = Skill(pk=uuid.uuid4(), name="Nothing")
        for wrong in (self.firewalking, working, draft, deleted, copy, missing):
            with self.subTest(wrong.name):
                self.assert_refused(NOT_ON_LIST, self.pick, wrong)
        # Nor staff, but that a custom one is for CustomSkillCreator to give.
        self.assert_refused(NOT_ON_LIST, self.pick, self.firewalking, by=self.staff)
        for wrong in (working, draft, deleted, copy):
            with self.subTest(wrong.name, by="giver"):
                self.assert_refused(NOT_ON_LIST, self.pick, wrong, by=self.giver)
        self.pick(self.swimming)
        self.assert_refused(
            NOT_ON_LIST, sheets.swap, holding(self.mine, self.swimming), self.firewalking,
            by=acting(self.player),
        )
        self.assert_refused(
            NOT_ON_LIST, save, Create(HeldSkill(character=self.mine, skill=working)), by=SYSTEM
        )


class HoweverSavedTests(Sheet, BunnyTestCase):
    """Who may do what with a lock, a custom skill and approval holds of any save, not only
    of characters.sheets.
    """

    NOT_APPROVER = "Only a character approver can approve a character or ask for changes."
    WHEN = "The time of approval is when it is approved, and no other."

    def setUp(self):
        super().setUp()
        skill_cap(4)

    def approving(self, **values):
        found = Character.all_objects.get(pk=self.mine.pk)
        values = {
            "approval": "approved",
            "approved_at": WHEN_MADE,
            "approved_skills": approval_locks(found.pk),
        } | values
        return update(found, **values)

    def root(self):
        return Actor(self.player.pk, root_mode=True)

    def test_a_locked_skill_is_not_dropped_by_its_player(self):
        self.pick(self.swimming, self.climbing)
        self.pick(self.firewalking, by=self.giver)
        custom = holding(self.mine, self.firewalking)
        self.assert_refused(LOCKED, save, Delete(custom), by=acting(self.player))
        approved(self.mine, self.approver)
        swimming = holding(self.mine, self.swimming)
        self.assert_refused(LOCKED, save, Delete(swimming), by=acting(self.player))
        # Along with one that may go, in one save, neither goes.
        self.pick(self.juggling)
        both = (Delete(holding(self.mine, self.juggling)), Delete(swimming))
        self.assert_refused(LOCKED, save, *both, by=acting(self.player))
        sheets.drop(holding(self.mine, self.juggling), by=acting(self.player))
        save(Delete(swimming), by=acting(self.staff))
        save(Delete(holding(self.mine, self.climbing)), by=self.root())
        save(Delete(custom), by=SYSTEM)  # a removal repeated after a restore
        self.assertEqual(names(self.mine), [])

    def test_a_skill_that_is_not_locked_is_dropped_however_it_is_saved(self):
        self.pick(self.swimming)
        save(Delete(holding(self.mine, self.swimming)), by=acting(self.player))
        self.assertEqual(names(self.mine), [])

    def test_a_character_with_locked_skills_is_still_deleted_by_its_player(self):
        self.pick(self.firewalking, by=self.giver)
        approved(self.mine, self.approver)
        sheets.delete(self.mine, by=acting(self.player))  # its skills go with it
        self.assertFalse(HeldSkill.objects.filter(character=self.mine).exists())

    def test_a_custom_skill_is_given_by_who_may_give_it(self):
        given = HeldSkill(character=self.mine, skill=self.firewalking)
        for by in (self.player, self.staff, self.approver):
            with self.subTest(by.name):
                self.assert_refused(NOT_ON_LIST, save, Create(given), by=acting(by))
        save(Create(given), by=acting(self.giver))
        save(Delete(given), by=acting(self.staff))
        # Nor is one put back by someone who couldn't give it.
        self.assert_refused(NOT_ON_LIST, save, Restore(given), by=acting(self.staff))
        save(Restore(given), by=acting(self.giver))
        for by in (SYSTEM, self.root()):
            other = character(person(f"{uuid.uuid4()}@example.org"), "Wren")
            save(Create(HeldSkill(character=other, skill=self.firewalking)), by=by)

    def test_only_an_approver_answers(self):
        submitted(self.mine)
        for by in (self.player, self.staff):
            with self.subTest(by.name):
                self.assert_refused(
                    self.NOT_APPROVER, save, self.approving(), by=acting(by)
                )
                self.assert_refused(
                    self.NOT_APPROVER, save,
                    update(
                        Character.objects.get(pk=self.mine.pk),
                        approval="changes_requested",
                        changes_wanted="Nothing.",
                    ),
                    by=acting(by),
                )
        save(
            update(
                Character.objects.get(pk=self.mine.pk),
                approval="changes_requested",
                changes_wanted="Say which river.",
            ),
            by=acting(self.approver),
        )
        # Nor is what is asked reworded by someone who couldn't ask it.
        reworded = update(Character.objects.get(pk=self.mine.pk), changes_wanted="Nothing.")
        self.assert_refused(self.NOT_APPROVER, save, reworded, by=acting(self.player))
        # Submitting clears it, which is the player's to do.
        submitted(self.mine)
        save(self.approving(), by=self.root())
        self.assertEqual(Character.objects.get(pk=self.mine.pk).approval, "approved")

    def test_a_deleted_character_is_not_approved_behind_its_back(self):
        submitted(self.mine)
        save(Delete(self.mine), by=SYSTEM)
        self.assert_refused(self.NOT_APPROVER, save, self.approving(), by=acting(self.player))

    def deleted(self, character=None):
        return Character.all_objects.get(pk=(character or self.mine).pk)

    def test_a_character_is_not_made_approved_and_deleted_in_one_save(self):
        made = Character(
            owner=self.player, name="Ash", approval="approved", approved_at=timezone.now()
        )
        ops = (Create(made), Create(StaffNotes(character=made)), Delete(made))
        self.assert_refused(self.NOT_APPROVER, save, *ops, by=acting(self.player))
        for by in (acting(self.approver), SYSTEM):
            with self.subTest(by=by):
                self.assert_refused("A new character hasn't been submitted yet.", save, *ops, by=by)

    def test_a_person_cannot_purge_the_approval_of_a_deleted_character(self):
        self.pick(self.swimming)
        approved(self.mine, self.approver)
        sheets.delete(self.mine, by=acting(self.player))
        for part in ("approved_skills", "approved_at", "approval"):
            for by in (self.player, self.staff):
                with self.subTest(part, by=by.name):
                    self.assert_refused(
                        "An approved character stays approved.",
                        save, Purge(self.deleted(), (part,)), by=acting(by),
                    )
        save(Restore(self.mine), by=SYSTEM)
        self.assertIs(self.locked(self.swimming), True)

    def test_what_is_written_on_a_deleted_character_is_still_erased(self):
        typed = ("pronouns", "background", "notes", "changes_wanted")  # a name has no empty value
        self.pick(self.swimming)
        approved(self.mine, self.approver)
        sent_back = character(self.player, "Wren")
        submitted(sent_back)
        sheets.ask_for_changes(
            sent_back, "Say where.", sheets.fingerprint(sent_back), by=acting(self.approver)
        )
        for each in (self.mine, sent_back):
            sheets.delete(each, by=acting(self.player))
            save(Purge(self.deleted(each), typed), by=acting(self.staff))
            found = self.deleted(each)
            self.assertEqual((found.background, found.changes_wanted), ("", ""))
        # And the program's, as a purge repeated after a restore.
        entry = Removal(
            what="purged", record_kind="character", record_id=self.mine.pk,
            names=["approved_skills", "pronouns"],
        )
        self.assertIs(removals.repeat(entry), True)
        self.assertEqual(self.deleted().approved_skills, [])

    def test_the_time_of_approval_is_the_time_of_the_save(self):
        submitted(self.mine)
        for at in (timezone.now() - DAY, timezone.now() + DAY):
            for by in (acting(self.approver), SYSTEM):
                with self.subTest(at=at, by=by):
                    self.assert_refused(
                        self.WHEN, save, self.approving(approved_at=at), by=by
                    )
        save(self.approving(), by=acting(self.approver))

    def test_a_removal_repeated_after_a_restore_takes_a_locked_skill(self):
        self.pick(self.firewalking, by=self.giver)
        approved(self.mine, self.approver)
        held = holding(self.mine, self.firewalking)
        entry = Removal(what="deleted", record_kind="held_skill", record_id=held.pk)
        self.assertIs(removals.repeat(entry), True)
        self.assertEqual(names(self.mine), [])


# Run on its own, in a new Python, so that nothing but start-up can have declared who may what.
NO_PAGE_LOADED = """
import django
django.setup()
from django.core.management import call_command
from characters import sheets
from characters.models import Character
from core.grants import give
from core.save import SYSTEM, Actor, Create, save
from people.models import Person

call_command("migrate", verbosity=0)
player, approver = Person(email="cat@example.org"), Person(email="abe@example.org")
save(Create(player), Create(approver), by=SYSTEM)
give(approver.pk, tag="CharacterApprover", by=SYSTEM)
mine = Character(owner=player, name="Robin")
sheets.create(mine, by=SYSTEM)
sheets.submit(mine, sheets.submission(mine), by=Actor(player.pk))
sheets.approve(mine, sheets.fingerprint(mine), by=Actor(approver.pk))
print(Character.objects.get(pk=mine.pk).approval)
"""


class NoPageLoadedTests(BunnyTestCase):
    def test_an_approver_may_approve_where_no_page_has_been_loaded(self):
        """As in a shell or a command: the rules ask who may, so start-up has to say."""
        with tempfile.TemporaryDirectory() as folder:
            done = subprocess.run(
                [sys.executable, "-c", NO_PAGE_LOADED],
                cwd=settings.BASE_DIR,
                env={
                    **os.environ,
                    "DJANGO_SETTINGS_MODULE": "bunnyarchives.settings",
                    "BUNNY_DATA_DIR": folder,
                },
                capture_output=True,
                text=True,
            )
        self.assertEqual((done.stdout, done.stderr[-200:]), ("approved\n", ""))


class TwoAtOnceTests(Sheet, BunnyTransactionTestCase):
    def at_once(self, first, second, module=sheets):
        """Do `first`, and start `second` just as `first` is about to save, as when two people
        press at once. Returns the answer to `second`: what it returned, or its refusal.
        """
        answers = []

        def in_its_turn():
            try:
                answers.append(second())
            except Refusal as refusal:
                answers.append(str(refusal))
            finally:
                connection.close()

        thread = threading.Thread(target=in_its_turn)
        real = module.save

        def then_the_other(*ops, **kwargs):
            if threading.current_thread() is not thread and not thread.ident:
                thread.start()
                thread.join(timeout=1)  # it gets as far as waiting for the write lock
            return real(*ops, **kwargs)

        with mock.patch.object(module, "save", then_the_other):
            first()
        thread.join(timeout=20)
        return answers[0]

    def test_two_picks_at_once_cannot_pass_the_cap(self):
        """As from two tabs. The second waits for the first, and is then told why."""
        skill_cap(1)
        answer = self.at_once(
            lambda: self.pick(self.swimming), lambda: self.pick(self.climbing)
        )
        self.assertEqual(answer, over(1))
        self.assertEqual(names(self.mine), ["Swimming"])

    def approval_and_drop(self):
        """A submitted character with one skill, and the two steps: approval of what the
        approver has read, and its player taking the skill off.
        """
        self.pick(self.swimming)
        submitted(self.mine)
        seen = sheets.fingerprint(self.mine)
        held = holding(self.mine, self.swimming)
        stored = Character.objects.get(pk=self.mine.pk)
        return (
            lambda: sheets.approve(stored, seen, by=acting(self.approver)),
            lambda: sheets.drop(held, by=acting(self.player)),
        )

    def test_a_skill_dropped_as_the_character_is_approved_stays(self):
        approve, drop = self.approval_and_drop()
        self.assertEqual(self.at_once(approve, drop), LOCKED)
        self.assertEqual(names(self.mine), ["Swimming"])
        self.assertEqual(Character.objects.get(pk=self.mine.pk).approval, "approved")

    def test_a_character_is_not_approved_as_a_skill_the_approver_read_is_dropped(self):
        approve, drop = self.approval_and_drop()
        self.assertEqual(
            self.at_once(drop, approve), "This character has changed since you were shown it."
        )
        self.assertEqual(names(self.mine), [])
        self.assertEqual(Character.objects.get(pk=self.mine.pk).approval, "awaiting")

    def test_one_form_sent_twice_at_once_makes_one_character(self):
        """As from a double click that gets through. The second waits for the first."""
        new = uuid.uuid4()
        answers = []

        def make():
            made = Character(pk=new, owner=self.player, name="Ash")
            answers.append(sheets.create_once(made, by=acting(self.player)))

        self.at_once(make, make)
        # The first made it, and the second was handed what the first made.
        self.assertEqual([found and found.pk for found in answers], [None, new])
        self.assertEqual(Character.objects.filter(name="Ash").count(), 1)


class CharacterTests(Sheet, BunnyTestCase):
    def test_what_a_character_may_be(self):
        control = "tabs, line breaks or other control characters in it."
        turned = "characters that turn the direction of writing round."
        for wrong, message in (
            ({"name": ""}, "The character needs a name."),
            ({"name": "   "}, "The character needs a name."),
            ({"name": " Ash"}, "The character's name can't start or end with a space."),
            ({"name": "Ash\nOak"}, f"A name can't have {control}"),
            ({"name": "Ash\u202e"}, f"A name can't have {turned}"),
            ({"pronouns": "they\tthem"}, f"The pronouns can't have {control}"),
        ):
            with self.subTest(wrong):
                made = Character(owner=self.player, **{"name": "Ash"} | wrong)
                self.assert_refused(message, sheets.create, made, by=SYSTEM)
                self.assert_refused(message, save, update(self.mine, **wrong), by=SYSTEM)

    def test_a_character_is_made_with_its_staff_notes(self):
        self.assertEqual(StaffNotes.objects.get(character=self.mine).text, "")
        alone = Create(Character(owner=self.player, name="Ash"))
        self.assert_refused("A character is made with its staff notes.", save, alone, by=SYSTEM)

    def test_kind_never_changes(self):
        message = "A PC can't become an NPC, nor an NPC a PC. Make a new character instead."
        npc = character(self.staff, "The Miller", npc=True)
        self.assert_refused(message, save, update(self.mine, npc=True), by=SYSTEM)
        self.assert_refused(message, save, update(npc, npc=False), by=SYSTEM)

    def test_only_a_speculative_character_is_deleted(self):
        # The retired one first, as a player has one active character at a time.
        for where in ("retired", "active"):
            made = activated(character(self.player, where.title()), self.approver)
            if where == "retired":
                standing.retire(made, by=acting(self.player))
            with self.subTest(where):
                for by in (self.player, self.staff):
                    self.assert_refused(
                        "Only a speculative character can be deleted.",
                        sheets.delete, made, by=acting(by),
                    )
                self.assert_refused(
                    "Only a speculative character can be deleted.",
                    save, Delete(made), by=acting(self.staff),
                )
        self.pick(self.swimming)
        sheets.delete(self.mine, by=acting(self.player))
        self.assertTrue(Character.all_objects.get(pk=self.mine.pk).deleted)
        # Its skills and staff notes go with it, as its children.
        for kind in (HeldSkill, StaffNotes):
            found = kind.all_objects.get(character=self.mine)
            self.assertEqual((found.deleted, found.deleted_by_parent), (True, True))
        self.assert_refused(
            "This character has been deleted.", sheets.delete, self.mine, by=acting(self.player)
        )
        self.assert_refused("This character has been deleted.", self.pick, self.climbing)

    def test_deleting_a_person_takes_their_characters_and_restoring_brings_them_back(self):
        """§5: the sheets stay, marked deleted. Also of one that is Active."""
        self.pick(self.swimming)
        activated(self.mine, self.approver)
        save(Delete(self.player), by=SYSTEM)
        for kind in (Character, HeldSkill, StaffNotes):
            self.assertFalse(kind.objects.exists(), kind)
            self.assertTrue(kind.all_objects.exists(), kind)
        save(Restore(self.player), by=SYSTEM)
        self.assertEqual(names(Character.objects.get(pk=self.mine.pk)), ["Swimming"])
        self.assertTrue(StaffNotes.objects.filter(character=self.mine).exists())

    def test_no_more_speculative_characters_than_the_policy_allows(self):
        def make(name, **values):
            made = Character(owner=self.player, name=name, **values)
            sheets.create(made, by=acting(self.player))
            return made

        message = (
            "A player can have 3 speculative characters at most, so no new one was made."
        )
        second, third = make("Second"), make("Third")  # with the one from the start, 3
        self.assert_refused(message, make, "Fourth")
        # However it is saved: the rule is the save's, not sheets.create's.
        fourth = Character(owner=self.player, name="Fourth")
        self.assert_refused(
            message, save, Create(fourth), Create(StaffNotes(character=fourth)), by=SYSTEM
        )
        sheets.delete(second, by=acting(self.player))  # a deleted one doesn't count
        make("Fourth")
        activated(self.mine, self.approver)  # nor an Active one
        make("Fifth")
        standing.retire(self.mine, by=acting(self.player))  # nor a retired one
        activated(third, self.approver)
        standing.retire(third, by=acting(self.player))
        make("Sixth")
        self.assert_refused(message, make, "Seventh")
        make("An NPC", npc=True)  # NPCs neither count nor are counted against
        # It is checked only as one is made: lowering it touches nobody.
        change("speculative-cap", 1, by=SYSTEM)
        save(update(Character.objects.get(name="Sixth"), pronouns="they/them"), by=SYSTEM)
        with self.assertRaisesMessage(Refusal, "1 speculative character at most"):
            make("Seventh")
        save(Delete(self.player), by=SYSTEM)
        save(Restore(self.player), by=SYSTEM)  # three come back, and stay
        self.assertEqual(Character.objects.filter(standing="speculative", npc=False).count(), 3)
        # Another player has places of their own.
        character(person("dee@example.org"), "Wren")


class ApprovalTests(Sheet, BunnyTestCase):
    def stored(self):
        return Character.objects.get(pk=self.mine.pk)

    def approval(self):
        found = self.stored()
        return found.approval, found.approved_at is not None, found.changes_wanted

    def as_approver(self, step, *args, seen=None):
        seen = sheets.fingerprint(self.stored()) if seen is None else seen
        return step(self.stored(), *args, seen, by=acting(self.approver))

    def test_approval_from_start_to_finish(self):
        self.assertEqual(self.approval(), ("not_submitted", False, ""))
        submitted(self.mine)
        self.assertEqual(self.approval(), ("awaiting", False, ""))
        submitted(self.mine)  # pressed twice, which is no mistake
        self.as_approver(sheets.ask_for_changes, "Say where you were born.")
        self.assertEqual(
            self.approval(), ("changes_requested", False, "Say where you were born.")
        )
        submitted(self.mine)
        self.assertEqual(self.approval(), ("awaiting", False, ""))
        before = timezone.now()
        self.as_approver(sheets.approve)
        self.assertEqual(self.approval(), ("approved", True, ""))
        self.assertTrue(before <= self.stored().approved_at <= timezone.now())

    def test_changes_have_to_be_said(self):
        submitted(self.mine)
        for wanted in ("", "  \n "):
            with self.subTest(wanted):
                self.assert_refused(
                    "Say what should be changed.",
                    self.as_approver, sheets.ask_for_changes, wanted,
                )

    def test_only_what_is_waiting_is_answered(self):
        message = "This character isn't waiting for approval."
        for step, args in ((sheets.approve, ()), (sheets.ask_for_changes, ("More.",))):
            with self.subTest(step.__name__):
                self.assert_refused(message, self.as_approver, step, *args)
        submitted(self.mine)
        self.as_approver(sheets.ask_for_changes, "More.")
        self.assert_refused(message, self.as_approver, sheets.approve)

    def test_approval_cannot_be_undone_or_repeated(self):
        self.pick(self.swimming)
        approved(self.mine, self.approver)
        at = self.stored().approved_at
        already = "This character has been approved already."
        self.assert_refused(already, self.as_approver, sheets.approve)
        self.assert_refused(already, self.as_approver, sheets.ask_for_changes, "More.")
        self.assert_refused(already, submitted, self.mine)
        stays = "An approved character stays approved."
        for values in (
            {"approval": "awaiting"},
            {"approval": "not_submitted", "approved_at": None},
            {"approved_at": at + DAY},
        ):
            with self.subTest(values):
                self.assert_refused(
                    stays, save, update(self.stored(), **values), by=SYSTEM
                )

    def test_what_approval_locked_is_what_was_held(self):
        """However it is saved: all of it, at approval and never after."""
        self.pick(self.swimming)
        held = [str(holding(self.mine, self.swimming).pk)]
        wrong = "Approval locks the skills a character has then, and only those."
        self.assert_refused(
            wrong, save, update(self.stored(), approved_skills=held), by=SYSTEM
        )
        submitted(self.mine)
        for claimed in ([], held + [str(uuid.uuid4())]):
            with self.subTest(claimed):
                values = {"approval": "approved", "approved_at": WHEN_MADE}
                self.assert_refused(
                    wrong,
                    save,
                    update(self.stored(), approved_skills=claimed, **values),
                    by=SYSTEM,
                )
        self.as_approver(sheets.approve)
        self.assertEqual(self.stored().approved_skills, held)
        self.assert_refused(
            "An approved character stays approved.",
            save, update(self.stored(), approved_skills=[]), by=SYSTEM,
        )

    def test_nothing_else_makes_a_character_approved(self):
        """However it is saved: submitted first, with the time, and never an NPC."""
        now = timezone.now()
        self.assert_refused(
            "A character is submitted, and only then approved or sent back.",
            save, update(self.mine, approval="approved", approved_at=now), by=SYSTEM,
        )
        self.assert_refused(
            "A new character hasn't been submitted yet.",
            sheets.create,
            Character(owner=self.player, name="Ash", approval="approved", approved_at=now),
            by=SYSTEM,
        )
        self.assert_refused(
            "A character has a time of approval once it is approved, and only then.",
            save, update(self.mine, approved_at=now), by=SYSTEM,
        )
        submitted(self.mine)
        self.assert_refused(
            "A character has a time of approval once it is approved, and only then.",
            save, update(self.stored(), approval="approved"), by=SYSTEM,
        )
        self.assert_refused(
            "Only a character that has been sent back says what should be changed.",
            save, update(self.stored(), changes_wanted="More."), by=SYSTEM,
        )
        npc = character(self.staff, "The Miller", npc=True)
        self.assert_refused("An NPC isn't approved.", sheets.submit, npc, "", by=acting(self.staff))
        self.assert_refused(
            "An NPC isn't approved.", save, update(npc, approval="awaiting"), by=SYSTEM
        )

    def test_nothing_goes_back_for_approval(self):
        """After approval its player changes the name and every text, and picks a skill."""
        self.pick(self.swimming)
        approved(self.mine, self.approver)
        at = self.stored().approved_at
        values = {name: f"New {name}" for name in sheets.SHEET}
        save(update(self.stored(), **values), by=acting(self.player))
        self.pick(self.climbing)
        sheets.swap(holding(self.mine, self.climbing), self.juggling, by=acting(self.player))
        self.assertEqual((self.stored().approval, self.stored().approved_at), ("approved", at))
        self.assertEqual(self.stored().name, "New name")

    def test_what_is_approved_is_what_was_read(self):
        self.pick(self.swimming, self.climbing)
        submitted(self.mine)
        changes = {
            "the background": lambda: save(
                update(self.stored(), background="A miller."), by=SYSTEM
            ),
            "the name": lambda: save(update(self.stored(), name="Rowan"), by=SYSTEM),
            "the player's name": lambda: save(
                update(self.player, name="Catherine"), by=SYSTEM
            ),
            "a skill taken off": lambda: sheets.drop(
                holding(self.mine, self.swimming), by=acting(self.player)
            ),
            "a skill put on": lambda: self.pick(self.juggling),
            "a skill swapped": lambda: sheets.swap(
                holding(self.mine, self.climbing), self.archery, by=acting(self.player)
            ),
            "a skill renamed": lambda: self.revised(self.juggling, name="Tumbling"),
            "a skill said otherwise": lambda: self.revised(
                self.juggling, description="Three balls."
            ),
            "a skill deleted from the list": lambda: save(Delete(self.archery), by=SYSTEM),
        }
        for what, change_it in changes.items():
            seen = sheets.fingerprint(self.stored())
            change_it()
            for step, args in ((sheets.approve, ()), (sheets.ask_for_changes, ("More.",))):
                with self.subTest(what, step=step.__name__):
                    with self.assertRaises(sheets.Changed):
                        self.as_approver(step, *args, seen=seen)
                    self.assertEqual(self.stored().approval, "awaiting")

    def test_what_the_approver_is_not_shown_is_no_change(self):
        """Staff notes, above all, and changes to other characters."""
        submitted(self.mine)
        seen = sheets.fingerprint(self.stored())
        notes = StaffNotes.objects.get(character=self.mine)
        save(update(notes, text="Watch this one."), by=SYSTEM)
        self.pick(self.swimming, on=character(person("dee@example.org"), "Wren"), by=self.staff)
        self.as_approver(sheets.approve, seen=seen)
        self.assertEqual(self.stored().approval, "approved")

    def revised(self, made, **values):
        """A change to a committed skill, as it is made: by committing a working copy."""
        made = Skill.objects.get(pk=made.pk)
        copy = catalog.revise(made, acting(self.staff))
        save(update(copy, **values), by=SYSTEM)
        catalog.commit([copy], acting(self.staff))
