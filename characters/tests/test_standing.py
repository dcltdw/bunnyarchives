"""Characters in play (§6, §13): active and retired, NPCs and handing one over."""

from characters import sheets, standing
from characters.models import Character, HeldSkill, StaffNotes
from characters.tests.helpers import (
    acting,
    activated,
    approved,
    character,
    holding,
    names,
    person,
    submitted,
)
from characters.tests.test_sheets import Sheet, TwoAtOnceTests, update
from core.models import RootLogEntry
from core.save import SYSTEM, Actor, Delete, Restore, save
from core.testing import BunnyTestCase, BunnyTransactionTestCase
from mail.models import Email
from operations.models import Removal

NOT_APPROVED = "A character has to be approved before it can be made active."
ONLY_PLAYER_ACTIVATES = "Only its player can make a character active."
ONLY_ACTIVE = "Only an active character can be retired."
NOT_RETIRED = "This character isn't retired."
IS_RETIRED = "This character is retired, so bring it back instead."
STAFF_RETIRED = (
    "A character approver retired this character, so only a character approver can bring it "
    "back."
)
PLAYER_RETIRED = "Its player retired this character, so only they can bring it back."
ONLY_RETIRERS = "Only its player or a character approver can retire a character."
NOT_THAT_WAY = "A character goes from Speculative to Active, and then between Active and Retired."
WHO_RETIRED = "Who retired a character is written down when it is retired, and not changed."
ONLY_STAFF = "Only staff can change an NPC's standing."
PC_KEPT = "A PC stays with its player. Only an NPC can be handed over."
OWNER_NOT_STAFF = "Only someone who holds the Staff tag can own an NPC."
DELETED = "This character has been deleted."
CHANGED = "This character has changed since you were shown it, so nothing was done."


def yours(name):
    return f"“{name}” is your active character already. Retire it first: you have one at a time."


def theirs(name):
    return (
        f"“{name}” is this player's active character already. Retire it first: a player has "
        "one at a time."
    )


def stored(made):
    return Character.all_objects.get(pk=made.pk)


def standing_of(made):
    found = stored(made)
    return found.standing, found.retired_by_staff


class Play(Sheet):
    """As Sheet, with `mine` approved, and the link its emails carry."""

    def setUp(self):
        super().setUp()
        approved(self.mine, self.approver)
        Email.objects.all().delete()

    def activate(self, made=None, by=None):
        made = made or self.mine
        return standing.activate(stored(made), by=acting(by or made.owner))

    def retire(self, made=None, by=None):
        made = made or self.mine
        return standing.retire(stored(made), by=acting(by or made.owner))

    def bring_back(self, made=None, by=None):
        made = made or self.mine
        return standing.bring_back(stored(made), by=acting(by or made.owner))

    def npc(self, name="The Miller", owner=None):
        return character(owner or self.staff, name, npc=True)


class ActiveTests(Play, BunnyTestCase):
    def test_a_player_makes_an_approved_character_active(self):
        fresh = character(self.player, "Ash")
        for step in (lambda: None, lambda: submitted(fresh)):
            step()
            self.assert_refused(NOT_APPROVED, self.activate, fresh)
            # However it is saved, the program included.
            self.assert_refused(
                NOT_APPROVED, save, update(stored(fresh), standing="active"), by=SYSTEM
            )
        sheets.ask_for_changes(
            fresh, "More.", sheets.fingerprint(fresh), by=acting(self.approver)
        )
        self.assert_refused(NOT_APPROVED, self.activate, fresh)
        for other in (self.staff, self.approver):
            with self.subTest(other.name):
                self.assert_refused(ONLY_PLAYER_ACTIVATES, self.activate, by=other)
                self.assert_refused(
                    ONLY_PLAYER_ACTIVATES,
                    save, update(stored(self.mine), standing="active"), by=acting(other),
                )
        before = stored(self.mine)
        Email.objects.all().delete()  # those of Ash's approval
        self.activate()
        found = stored(self.mine)
        self.assertEqual(standing_of(self.mine), ("active", False))
        self.assertEqual(
            (found.approval, found.approved_at, found.approved_skills),
            (before.approval, before.approved_at, before.approved_skills),
        )
        self.assert_refused("This character is active already.", self.activate)
        self.assertFalse(Email.objects.exists())

    def test_one_active_pc_each(self):
        other = approved(character(self.player, "Ash"), self.approver)
        self.activate()
        self.assert_refused(yours("Robin"), self.activate, other)
        self.assert_refused(
            theirs("Robin"), save, update(stored(other), standing="active"), by=SYSTEM
        )
        # NPCs don't count, either way round.
        mill = self.npc(owner=self.staff)
        own = approved(character(self.staff, "Sam's own"), self.approver)
        standing.set_standing(mill, "active", by=acting(self.staff))
        self.activate(own)
        second = self.npc("The Reeve")
        standing.set_standing(second, "active", by=acting(self.staff))
        self.assertEqual(standing_of(second), ("active", False))
        # Another player has a place of their own.
        activated(character(person("dee@example.org"), "Wren"), self.approver)
        self.retire()
        self.activate(other)
        self.assertEqual(standing_of(other), ("active", False))

    def test_retiring_and_bringing_back(self):
        self.assert_refused(ONLY_ACTIVE, self.retire)  # it is speculative
        self.assert_refused(NOT_RETIRED, self.bring_back)
        self.activate()
        for other in (self.staff, self.giver):
            self.assert_refused(ONLY_RETIRERS, self.retire, by=other)
        self.retire()
        self.assertEqual(standing_of(self.mine), ("retired", False))
        self.assert_refused(ONLY_ACTIVE, self.retire)
        self.assertFalse(Email.objects.exists())
        self.assert_refused(IS_RETIRED, self.activate)
        for other in (self.staff, self.approver):
            with self.subTest(other.name):
                self.assert_refused(PLAYER_RETIRED, self.bring_back, by=other)
        self.bring_back()
        self.assertEqual(standing_of(self.mine), ("active", False))
        self.assert_refused(NOT_RETIRED, self.bring_back, by=self.approver)

    def test_retired_by_a_character_approver(self):
        self.activate()
        notes = StaffNotes.objects.get(character=self.mine)
        save(update(notes, text="Secretly the miller's heir."), by=SYSTEM)
        before = stored(self.mine)
        self.retire(by=self.approver)
        self.assertEqual(standing_of(self.mine), ("retired", True))
        email = Email.objects.get()
        self.assertEqual(
            (email.kind, email.to, email.person_id),
            ("character-retired", "cat@example.org", self.player.pk),
        )
        link = f"http://localhost:8000/characters/{self.mine.pk}/"
        self.assertIn("Robin", email.body)
        self.assertIn(link, email.body)
        self.assertNotIn("heir", email.subject + email.body)
        for other in (self.player, self.staff):
            with self.subTest(other.name):
                self.assert_refused(STAFF_RETIRED, self.bring_back, by=other)
                self.assert_refused(
                    STAFF_RETIRED,
                    save,
                    update(stored(self.mine), standing="active", retired_by_staff=False),
                    by=acting(other),
                )
                # Nor is the way opened first by saying that the player did it.
                self.assert_refused(
                    WHO_RETIRED,
                    save, update(stored(self.mine), retired_by_staff=False), by=acting(other),
                )
        self.bring_back(by=self.approver)
        self.assertEqual(standing_of(self.mine), ("active", False))
        after = stored(self.mine)
        self.assertEqual(
            (after.approval, after.approved_at, after.approved_skills),
            (before.approval, before.approved_at, before.approved_skills),
        )
        self.assertEqual(Email.objects.count(), 1)

    def test_who_retired_it_is_said_truly(self):
        self.activate()
        for by, claimed in ((self.approver, False), (self.player, True)):
            with self.subTest(by.name):
                self.assert_refused(
                    WHO_RETIRED,
                    save,
                    update(stored(self.mine), standing="retired", retired_by_staff=claimed),
                    by=acting(by),
                )
        self.assert_refused(
            WHO_RETIRED, save, update(stored(self.mine), retired_by_staff=True), by=SYSTEM
        )

    def test_an_approver_retiring_their_own_is_sent_no_email(self):
        own = activated(character(self.approver, "Ash"), self.approver)
        Email.objects.all().delete()
        self.retire(own, by=self.approver)
        self.assertEqual(standing_of(own), ("retired", False))
        self.bring_back(own, by=self.approver)
        self.assertFalse(Email.objects.exists())

    def test_bringing_back_when_another_is_active(self):
        other = approved(character(self.player, "Ash"), self.approver)
        self.activate()
        self.retire(by=self.approver)
        self.activate(other)
        self.assert_refused(theirs("Ash"), self.bring_back, by=self.approver)
        self.retire(other)
        self.bring_back(by=self.approver)
        self.assert_refused(yours("Robin"), self.bring_back, other)

    def test_nothing_goes_back_to_speculative(self):
        self.activate()
        for made_so in (lambda: None, self.retire):
            made_so()
            self.assert_refused(
                NOT_THAT_WAY,
                save,
                update(stored(self.mine), standing="speculative", retired_by_staff=False),
                by=SYSTEM,
            )
        fresh = approved(character(self.player, "Ash"), self.approver)
        self.assert_refused(
            NOT_THAT_WAY, save, update(stored(fresh), standing="retired"), by=SYSTEM
        )

    def test_a_step_from_a_page_that_is_out_of_date_does_nothing(self):
        seen = standing.shown(stored(self.mine))
        self.activate()
        self.retire()
        self.assert_refused(
            CHANGED, standing.activate, stored(self.mine), by=acting(self.player), seen=seen
        )
        retired = standing.shown(stored(self.mine))
        self.bring_back()
        self.retire(by=self.approver)
        self.assert_refused(
            CHANGED, standing.bring_back, stored(self.mine), by=acting(self.player),
            seen=retired,
        )
        self.bring_back(by=self.approver)
        active = standing.shown(stored(self.mine))
        self.retire(by=self.approver)
        # The player's tab from before the approver retired it: not taken as their own.
        self.assert_refused(
            CHANGED, standing.retire, stored(self.mine), by=acting(self.player), seen=active
        )
        # Sent twice from one page is no mistake.
        seen = standing.shown(stored(self.mine))
        for _ in range(2):
            standing.bring_back(stored(self.mine), by=acting(self.approver), seen=seen)
        self.assertEqual(standing_of(self.mine), ("active", False))
        seen = standing.shown(stored(self.mine))
        for _ in range(2):
            standing.retire(stored(self.mine), by=acting(self.approver), seen=seen)
        self.assertEqual(standing_of(self.mine), ("retired", True))
        self.assertEqual(Email.objects.filter(kind="character-retired").count(), 3)

    def test_deleted_characters_are_not_moved(self):
        fresh = approved(character(self.player, "Ash"), self.approver)
        sheets.delete(fresh, by=acting(self.player))
        self.assert_refused(DELETED, self.activate, fresh)


class NpcTests(Play, BunnyTestCase):
    def test_npcs(self):
        mill = self.npc()
        # Any standing at any time, by any staff, with no approval and no one-active rule.
        for to in ("active", "retired", "speculative", "retired", "active", "speculative"):
            standing.set_standing(stored(mill), to, by=acting(self.giver))
            self.assertEqual(standing_of(mill), (to, False))
        standing.activate(stored(mill), by=acting(self.staff))
        standing.retire(stored(mill), by=acting(self.staff))
        standing.bring_back(stored(mill), by=acting(self.staff))
        self.assertEqual(standing_of(mill), ("active", False))
        self.assertEqual(stored(mill).approval, "not_submitted")
        self.assertFalse(Email.objects.exists())
        self.assert_refused(
            ONLY_STAFF, standing.set_standing, stored(mill), "retired", by=acting(self.player)
        )
        self.assert_refused(
            ONLY_STAFF, save, update(stored(mill), standing="retired"), by=acting(self.player)
        )
        self.assert_refused(
            "Choose a standing.", standing.set_standing, stored(mill), "dead",
            by=acting(self.staff),
        )
        self.assert_refused(
            "Only an NPC's standing is chosen like this.",
            standing.set_standing, stored(self.mine), "active", by=acting(self.player),
        )

    def test_handing_over_an_npc(self):
        mill = self.npc()
        for to in (self.player, person("new@example.org")):
            self.assert_refused(
                OWNER_NOT_STAFF, standing.hand_over, stored(mill), to, by=acting(self.staff)
            )
            self.assert_refused(
                OWNER_NOT_STAFF, save, update(stored(mill), owner=to.pk), by=SYSTEM
            )
        gone = person("gone@example.org", "Staff")
        save(Delete(gone), by=SYSTEM)
        self.assert_refused(
            OWNER_NOT_STAFF, standing.hand_over, stored(mill), gone, by=acting(self.staff)
        )
        # By any staff, whoever owns it.
        standing.hand_over(stored(mill), self.giver, by=acting(self.approver))
        self.assertEqual(stored(mill).owner_id, self.giver.pk)
        seen = standing.shown_owner(stored(mill))
        standing.hand_over(stored(mill), self.staff, by=acting(self.staff), seen=seen)
        self.assert_refused(
            CHANGED,
            standing.hand_over, stored(mill), self.approver, by=acting(self.staff), seen=seen,
        )
        standing.hand_over(stored(mill), self.staff, by=acting(self.staff), seen=seen)  # twice

    def test_a_pc_cannot_be_handed_over(self):
        self.assert_refused(
            PC_KEPT, standing.hand_over, stored(self.mine), self.staff, by=acting(self.staff)
        )
        self.assert_refused(
            PC_KEPT, save, update(stored(self.mine), owner=self.staff.pk), by=SYSTEM
        )

    def test_a_pc_cannot_become_an_npc(self):
        message = "A PC can't become an NPC, nor an NPC a PC. Make a new character instead."
        for made in (self.mine, self.npc()):
            self.assert_refused(
                message, save, update(stored(made), npc=not made.npc), by=acting(self.staff)
            )

    def test_handing_over_rescues_the_npc_of_a_deleted_account(self):
        left = person("lee@example.org", "Staff")
        mill = self.npc(owner=left)
        dropped_alone = self.npc("The Reeve", owner=left)
        self.pick(self.swimming, self.climbing, on=mill, by=self.staff)
        sheets.drop(holding(mill, self.climbing), by=acting(self.staff))
        sheets.delete(dropped_alone, by=acting(self.staff))
        save(Delete(left), by=SYSTEM)
        self.assertTrue(stored(mill).deleted)
        removals = Removal.objects.count()
        self.assert_refused(
            OWNER_NOT_STAFF, standing.hand_over, stored(mill), left, by=acting(self.staff)
        )
        self.assert_refused(
            DELETED, standing.hand_over, stored(dropped_alone), self.staff, by=acting(self.staff)
        )
        standing.hand_over(stored(mill), self.staff, by=acting(self.staff))
        found = stored(mill)
        self.assertEqual(
            (found.deleted, found.deleted_by_parent, found.owner_id),
            (False, False, self.staff.pk),
        )
        self.assertEqual(names(found), ["Swimming"])  # what was taken off stays off
        self.assertTrue(StaffNotes.objects.filter(character=mill).exists())
        self.assertTrue(stored(dropped_alone).deleted)
        self.assertEqual(Removal.objects.count(), removals)  # nothing for a restore to repeat
        # Restoring the account brings back what is still theirs, and not this one.
        save(Restore(left), by=SYSTEM)
        self.assertEqual(stored(mill).owner_id, self.staff.pk)

    def test_the_root_log_holds_no_value_of_an_npc(self):
        root = Actor(self.staff.pk, root_mode=True)
        mill = Character(owner=self.staff, name="The Miller", npc=True)
        sheets.create(mill, by=root)
        sheets.pick(mill, self.swimming, by=root)
        save(update(stored(mill), name="The Mill Wife", background="Grinds."), by=root)
        standing.set_standing(stored(mill), "active", by=root)
        pc = Character(owner=self.staff, name="Ash")
        sheets.create(pc, by=root)
        ids = [mill.pk, *HeldSkill.objects.filter(character=mill).values_list("pk", flat=True)]
        lines = RootLogEntry.objects.filter(record_id__in=ids)
        self.assertGreater(lines.count(), 5)
        kept = [(each.part, each.before, each.after) for each in lines.exclude(part="")]
        self.assertEqual([found for found in kept if found[1:] != (None, None)], [])
        said = str(list(RootLogEntry.objects.values_list("before", "after")))
        for word in ("Miller", "Mill Wife", "Grinds", str(mill.pk)):
            self.assertNotIn(word, said)
        self.assertIn("Ash", said)  # a PC's values are kept as before


class PlayTwoAtOnceTests(Play, BunnyTransactionTestCase):
    at_once = TwoAtOnceTests.at_once

    def test_two_made_active_at_once_leaves_one(self):
        other = approved(character(self.player, "Ash"), self.approver)
        answer = self.at_once(self.activate, lambda: self.activate(other), module=standing)
        self.assertEqual(answer, yours("Robin"))
        active = Character.objects.filter(owner=self.player, standing="active")
        self.assertEqual([each.name for each in active], ["Robin"])
