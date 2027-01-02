"""Characters in play (§6, §13): active and retired, NPCs and handing one over."""

import re
import uuid

from characters import sheets, standing
from characters.models import Character, HeldSkill, StaffNotes
from characters.tests.helpers import (
    AtOnce,
    acting,
    activated,
    approved,
    boxes,
    character,
    holding,
    names,
    person,
    submitted,
)
from characters.tests.test_sheet_pages import (
    LIST,
    NOTE,
    UNDER,
    SheetPageTestCase,
    address,
    notes_of,
    page_of,
    set_,
    words,
)
from characters.tests.test_sheets import Sheet, update
from core import grants
from core.grants import give, take_away
from core.models import AwaitingMerge, Grant, RootLogEntry
from core.save import SYSTEM, Actor, Delete, Restore, save, versions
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
ONLY_STAFF_MAKE = "Only staff can make an NPC."
ONLY_STAFF_HAND = "Only staff can hand over an NPC."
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

    def test_one_that_is_gone_is_not_made_active_beside_another(self):
        """Restoring would then leave two, whether it went with its account or by itself."""
        other = approved(character(self.player, "Ash"), self.approver)
        self.activate()
        save(Delete(self.player), by=SYSTEM)
        self.assert_refused(
            theirs("Robin"), save, update(stored(other), standing="active"), by=SYSTEM
        )
        save(Restore(self.player), by=SYSTEM)
        self.assertEqual((standing_of(self.mine)[0], standing_of(other)[0]),
                         ("active", "speculative"))
        sheets.delete(other, by=acting(self.player))
        self.assert_refused(
            theirs("Robin"), save, update(stored(other), standing="active"), by=SYSTEM
        )
        save(Restore(other), by=SYSTEM)
        self.assertEqual(standing_of(other), ("speculative", False))
        # One deleted while active, as only the program can: whoever restores it can still
        # get there, by retiring one of the two.
        save(Delete(stored(self.mine)), by=SYSTEM)
        self.activate(other)
        self.assert_refused(theirs("Ash"), save, Restore(stored(self.mine)), by=SYSTEM)
        save(update(stored(self.mine), standing="retired"), by=SYSTEM)
        save(Restore(stored(self.mine)), by=SYSTEM)
        self.assertEqual(standing_of(self.mine), ("retired", False))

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

    def test_only_staff_make_or_hand_over_an_npc_however_it_is_saved(self):
        mill = self.npc()
        for by in (self.player, person("eve@example.org", "CharacterApprover")):
            with self.subTest(by.name):
                self.assert_refused(
                    ONLY_STAFF_HAND,
                    standing.hand_over, stored(mill), self.giver, by=acting(by),
                )
                self.assert_refused(
                    ONLY_STAFF_HAND,
                    save, update(stored(mill), owner=self.giver.pk), by=acting(by),
                )
                made = Character(owner=self.staff, name="The Reeve", npc=True)
                self.assert_refused(ONLY_STAFF_MAKE, sheets.create, made, by=acting(by))
        # Nor is one made for someone who isn't staff, whoever saves it.
        for by in (acting(self.staff), SYSTEM):
            made = Character(owner=self.player, name="The Reeve", npc=True)
            self.assert_refused(OWNER_NOT_STAFF, sheets.create, made, by=by)
        made = Character(owner=self.giver, name="The Reeve", npc=True)
        sheets.create(made, by=acting(self.staff))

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


class PlayTwoAtOnceTests(AtOnce, Play, BunnyTransactionTestCase):
    def test_two_made_active_at_once_leaves_one(self):
        other = approved(character(self.player, "Ash"), self.approver)
        answer = self.at_once(self.activate, lambda: self.activate(other), module=standing)
        self.assertEqual(answer, yours("Robin"))
        active = Character.objects.filter(owner=self.player, standing="active")
        self.assertEqual([each.name for each in active], ["Robin"])

    def test_an_npc_is_not_handed_to_someone_losing_staff(self):
        mill = self.npc()
        grant = Grant.objects.get(person_id=self.giver.pk, tag="Staff")
        answer = self.at_once(
            lambda: take_away(grant, by=SYSTEM),
            lambda: standing.hand_over(stored(mill), self.giver, by=acting(self.staff)),
            module=grants,
        )
        self.assertEqual(answer, OWNER_NOT_STAFF)
        self.assertEqual(stored(mill).owner_id, self.staff.pk)

    def test_staff_are_not_lost_in_the_middle_of_a_hand_over(self):
        """The other way round: it is handed over first, and they keep it as former staff do."""
        mill = self.npc()
        grant = Grant.objects.get(person_id=self.giver.pk, tag="Staff")
        self.at_once(
            lambda: standing.hand_over(stored(mill), self.giver, by=acting(self.staff)),
            lambda: take_away(grant, by=SYSTEM),
            module=standing,
        )
        self.assertEqual(stored(mill).owner_id, self.giver.pk)
        self.assertNotIn("Staff", grants.tags_of(self.giver.pk))

    def test_a_player_cannot_bring_back_one_that_is_being_retired_by_staff(self):
        self.activate()
        answer = self.at_once(
            lambda: self.retire(by=self.approver), self.bring_back, module=standing
        )
        self.assertEqual(answer, STAFF_RETIRED)
        self.assertEqual(standing_of(self.mine), ("retired", True))

    def test_retiring_waits_for_a_bringing_back(self):
        """The approver's is then of an active character, and stands."""
        self.activate()
        self.retire()
        self.at_once(self.bring_back, lambda: self.retire(by=self.approver), module=standing)
        self.assertEqual(standing_of(self.mine), ("retired", True))


NPCS = "/characters/npcs/"
NEW_NPC = "/characters/npcs/new/"
MOVES = ("activate/", "retire/", "bring-back/", "standing/", "hand-over/")


def section(response, heading):
    """What the page says under this heading, up to the next."""
    page = page_of(response)
    found = page.split(f"<h2>{heading}</h2>", 1)
    return found[1].split("<h2>", 1)[0] if len(found) > 1 else ""


def sent_by(response, url):
    """What the form on this page that goes to `url` sends, hidden boxes only."""
    form = page_of(response).split(f'action="{url}"', 1)[1].split("</form>", 1)[0]
    return dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', form))


class StandingPageTestCase(SheetPageTestCase):
    def setUp(self):
        super().setUp()
        approved(self.mine, self.approver.person)
        Email.objects.all().delete()

    def press(self, client, then, on=None, **more):
        """Press the button on the sheet that goes to `then`."""
        on = on or self.mine
        url = address(on, then)
        shown = client.get(address(on))
        return client.post(url, sent_by(shown, url) | more)

    def offered(self, client, then, on=None):
        on = on or self.mine
        return f'action="{address(on, then)}"' in page_of(client.get(address(on)))


class PcPageTests(StandingPageTestCase):
    def test_a_player_makes_it_active_retires_it_and_brings_it_back(self):
        self.assertTrue(self.offered(self.player, "activate/"))
        self.assertIn("Make active", section(self.player.get(address(self.mine)), "Standing"))
        for client in (self.staff, self.approver):
            self.assertFalse(self.offered(client, "activate/"))
            self.assertEqual(client.post(address(self.mine, "activate/")).status_code, 403)
        # Opening the address changes nothing.
        for then in ("activate/", "retire/", "bring-back/"):
            self.assertRedirects(self.player.get(address(self.mine, then)), address(self.mine))
        self.assertEqual(standing_of(self.mine), ("speculative", False))

        self.assertRedirects(self.press(self.player, "activate/"), address(self.mine))
        shown = self.player.get(address(self.mine))
        self.assertIn("Standing: Active", words(shown))
        self.assertFalse(self.offered(self.player, "activate/"))
        self.assertTrue(self.offered(self.player, "retire/"))
        self.assertFalse(self.offered(self.staff, "retire/"))

        self.assertRedirects(self.press(self.player, "retire/"), address(self.mine))
        self.assertIn("Standing: Retired", words(self.player.get(address(self.mine))))
        self.assertTrue(self.offered(self.player, "bring-back/"))
        self.assertFalse(self.offered(self.approver, "bring-back/"))
        self.assertContains(self.approver.get(address(self.mine)), "only they can bring it back")
        self.assertContains(
            self.approver.post(address(self.mine, "bring-back/"), {"seen": ""}),
            "This page couldn&#x27;t be read",
        )
        self.assertRedirects(self.press(self.player, "bring-back/"), address(self.mine))
        self.assertEqual(standing_of(self.mine), ("active", False))
        self.assertFalse(Email.objects.exists())

    def test_one_not_yet_approved_has_no_button(self):
        fresh = character(self.player.person, "Ash")
        self.assertFalse(self.offered(self.player, "activate/", fresh))
        response = self.player.post(
            address(fresh, "activate/"), {"seen": standing.shown(stored(fresh))}
        )
        self.assertContains(response, "has to be approved before")
        self.assertEqual(standing_of(fresh), ("speculative", False))

    def test_an_approver_retires_it(self):
        self.press(self.player, "activate/")
        self.assertTrue(self.offered(self.approver, "retire/"))
        self.assertIn("player is emailed", words(self.approver.get(address(self.mine))))
        self.assertRedirects(self.press(self.approver, "retire/"), address(self.mine))
        self.assertEqual(standing_of(self.mine), ("retired", True))
        self.assertEqual(Email.objects.get().kind, "character-retired")
        shown = self.player.get(address(self.mine))
        self.assertIn(STAFF_RETIRED, words(shown))
        self.assertFalse(self.offered(self.player, "bring-back/"))
        response = self.player.post(
            address(self.mine, "bring-back/"), {"seen": standing.shown(stored(self.mine))}
        )
        self.assertContains(response, "only a character approver can bring it back")
        self.assertEqual(standing_of(self.mine), ("retired", True))
        self.assertEqual(
            self.staff.post(address(self.mine, "bring-back/")).status_code, 403
        )
        self.assertRedirects(self.press(self.approver, "bring-back/"), address(self.mine))
        self.assertEqual(standing_of(self.mine), ("active", False))

    def test_the_other_active_character_is_named(self):
        other = approved(character(self.player.person, "Ash"), self.approver.person)
        url = address(other, "activate/")
        before = sent_by(self.player.get(address(other)), url)
        self.press(self.player, "activate/")
        shown = self.player.get(address(other))
        self.assertIn("“Robin” is your active character already.", words(shown))
        self.assertFalse(self.offered(self.player, "activate/", other))
        response = self.player.post(url, before)
        self.assertContains(response, "“Robin” is your active character already.")
        self.assertEqual(standing_of(other), ("speculative", False))

    def test_a_page_out_of_date_or_altered_does_nothing(self):
        url = address(self.mine, "activate/")
        before = sent_by(self.player.get(address(self.mine)), url)
        self.assertRedirects(self.player.post(url, before), address(self.mine))
        self.assertRedirects(self.player.post(url, before), address(self.mine))  # twice
        self.press(self.approver, "retire/")
        self.assertContains(self.player.post(url, before), CHANGED)
        for sent in ({}, {"seen": before["seen"] + "x"}):
            response = self.approver.post(address(self.mine, "bring-back/"), sent)
            self.assertContains(response, "This page couldn&#x27;t be read")
        self.assertEqual(standing_of(self.mine), ("retired", True))

    def test_the_npc_forms_are_not_for_a_pc(self):
        for client in (self.player, self.staff):
            self.assertFalse(self.offered(client, "standing/"))
            self.assertFalse(self.offered(client, "hand-over/"))
            for then in ("standing/", "hand-over/"):
                sent = {"standing": "active", "owner": str(self.staff.person.pk)}
                response = client.post(address(self.mine, then), sent)
                self.assertEqual(response.status_code, 403)
        self.assertEqual(standing_of(self.mine), ("speculative", False))
        self.assertEqual(stored(self.mine).owner_id, self.player.person.pk)


class NpcPageTests(StandingPageTestCase):
    def setUp(self):
        super().setUp()
        self.mill = character(self.giver.person, "The Miller", npc=True)

    def make(self, client, name="The Reeve"):
        form = boxes(client.get(NEW_NPC))
        return client.post(NEW_NPC, form | {"name": name}), form

    def test_only_staff_have_the_list_and_make_npcs(self):
        shown = self.staff.get(NPCS)
        self.assertContains(shown, "The Miller")
        self.assertContains(shown, address(self.mill))
        self.assertContains(shown, f'href="{NEW_NPC}"')
        self.assertNotIn("Robin", words(shown))
        self.assertContains(self.staff.get(LIST), f'href="{NPCS}"')
        self.assertNotContains(self.player.get(LIST), NPCS)
        tagged = self.holding("CharacterApprover", email="eve@example.org")
        count = Character.all_objects.count()
        for client in (self.player, tagged):
            for response in (
                client.get(NPCS),
                client.get(NEW_NPC),
                client.post(NEW_NPC, {"name": "Mine"}),
            ):
                self.assertEqual(response.status_code, 403)
                self.assertNotIn("Miller", page_of(response))
        self.assertEqual(Character.all_objects.count(), count)

    def test_staff_make_one_and_change_it(self):
        response, form = self.make(self.staff)
        made = Character.objects.get(name="The Reeve")
        self.assertRedirects(response, address(made))
        self.assertEqual(
            (made.npc, made.owner_id, made.standing), (True, self.staff.person.pk, "speculative")
        )
        self.assertTrue(StaffNotes.objects.filter(character=made).exists())
        # Sent twice, it makes one.
        self.staff.post(NEW_NPC, form | {"name": "The Reeve"})
        self.assertEqual(Character.objects.filter(name="The Reeve").count(), 1)
        shown = self.staff.get(address(made))
        self.assertIn("This is an NPC. Only staff see it.", words(shown))
        self.assertIn("Owner: Sam", words(shown))
        self.assertNotIn("Approval", words(shown))
        self.assertContains(shown, f'href="{NPCS}"')
        edit = address(made, "edit/")
        typed = boxes(self.giver.get(edit)) | {"background": "Counts the sheaves."}
        self.assertRedirects(self.giver.post(edit, typed), address(made))
        # And one too many for a PC: no cap.
        for each in (self.swimming, self.climbing, self.juggling):
            self.pick(self.staff, each, on=made)
        self.assertEqual(len(names(made)), 3)

    def test_the_form_for_an_npc_is_no_use_for_a_pc_and_the_other_way(self):
        npc_state = boxes(self.staff.get(NEW_NPC))["state"]
        pc_state = boxes(self.staff.get(f"{LIST}new/"))["state"]
        for url, state in ((f"{LIST}new/", npc_state), (NEW_NPC, pc_state)):
            response = self.staff.post(url, {"state": state, "name": "Crossed"})
            self.assertContains(response, "This form couldn&#x27;t be read")
        self.assertFalse(Character.all_objects.filter(name="Crossed").exists())

    def test_any_standing_and_handing_over(self):
        for to in ("active", "retired", "speculative"):
            response = self.press(self.staff, "standing/", self.mill, standing=to)
            self.assertRedirects(response, address(self.mill))
            self.assertEqual(standing_of(self.mill), (to, False))
        self.assertContains(
            self.press(self.staff, "standing/", self.mill, standing="dead"), "Choose a standing."
        )
        shown = self.staff.get(address(self.mill))
        offered = section(shown, "Hand over")
        self.assertIn("sam@example.org", offered)
        self.assertNotIn("cat@example.org", offered)  # not staff
        for owner, message in (
            ("", "Choose a staff member."),
            (str(uuid.uuid4()), "Choose a staff member."),
            (str(self.player.person.pk), "Only someone who holds the Staff tag"),
        ):
            response = self.press(self.staff, "hand-over/", self.mill, owner=owner)
            self.assertContains(response, message)
        self.assertEqual(stored(self.mill).owner_id, self.giver.person.pk)
        url = address(self.mill, "hand-over/")
        before = sent_by(shown, url)
        response = self.staff.post(url, before | {"owner": str(self.staff.person.pk)})
        self.assertRedirects(response, address(self.mill))
        self.assertEqual(stored(self.mill).owner_id, self.staff.person.pk)
        # Handed on since that page was shown.
        response = self.staff.post(url, before | {"owner": str(self.approver.person.pk)})
        self.assertContains(response, CHANGED)
        self.assertRedirects(self.staff.get(url), address(self.mill))

    def test_the_npc_of_a_deleted_account_is_rescued_from_the_list(self):
        left = person("lee@example.org", "Staff")
        lost = character(left, "The Ferryman", npc=True)
        own = character(left, "The Toll Keeper", npc=True)
        sheets.delete(own, by=acting(left))
        save(Delete(left), by=SYSTEM)
        shown = self.staff.get(NPCS)
        orphans = section(shown, "NPCs whose owner's account was deleted")
        self.assertIn("The Ferryman", orphans)
        self.assertNotIn("Toll Keeper", page_of(shown))
        # As elsewhere, nothing is said of who a deleted account was.
        self.assertTrue(left.name)
        self.assertNotIn(left.name, page_of(shown))
        self.assertEqual(self.staff.get(address(lost)).status_code, 404)
        url = address(lost, "hand-over/")
        self.assertEqual(self.staff.get(url).status_code, 404)
        sent = sent_by(shown, url) | {"owner": str(self.staff.person.pk)}
        self.assertEqual(self.player.post(url, sent).status_code, 404)
        self.assertRedirects(self.staff.post(url, sent), address(lost))
        self.assertFalse(stored(lost).deleted)
        self.assertNotIn("account was deleted", page_of(self.staff.get(NPCS)))
        response = self.staff.post(
            address(own, "hand-over/"), {"owner": str(self.staff.person.pk), "seen": ""}
        )
        self.assertContains(response, "This character has been deleted.")
        self.assertTrue(stored(own).deleted)

    def test_what_says_it_is_deleted_leads_back_to_the_npcs(self):
        edit, notes = address(self.mill, "edit/"), address(self.mill, "staff-notes/")
        skills = address(self.mill, "skills/")
        sheet_form, notes_form = boxes(self.staff.get(edit)), boxes(self.staff.get(notes))
        sheets.delete(self.mill, by=acting(self.staff.person))
        for what, url, sent in (
            ("the sheet, unchanged", edit, sheet_form),
            ("the sheet, unreadable", edit, sheet_form | {"state": "x", "name": "Wren"}),
            ("the sheet, kept", edit, sheet_form | {"background": "Mine."}),
            ("the notes, unchanged", notes, notes_form),
            ("the notes, kept", notes, notes_form | {"text": "Mine."}),
            ("a skill", skills, {"action": "add", "skill": str(self.swimming.pk)}),
        ):
            with self.subTest(what):
                page = page_of(self.staff.post(url, sent))
                main = page[page.find("<main") : page.find("</main>")]
                self.assertIn(f'href="{NPCS}"', main)
                self.assertNotIn(f'href="{LIST}"', main)

    def test_deleting_one_goes_back_to_the_list_of_npcs(self):
        url = address(self.mill, "delete/")
        self.assertContains(self.staff.post(url), "Delete “<bdi>The Miller</bdi>”?")
        self.assertRedirects(self.staff.post(url, {"confirm": "1"}), NPCS)
        self.assertTrue(stored(self.mill).deleted)


class RootLogTests(StandingPageTestCase):
    """Its reading tag may be a player's own, who mustn't tell an NPC from a PC by it."""

    def setUp(self):
        super().setUp()
        self.root = Actor(self.staff.person.pk, root_mode=True)
        self.reader = self.holding("RootLogReader", email="ros@example.org")

    def written(self, step):
        """What `step` adds to the root log, as the reader sees it, times and IDs aside."""
        before = RootLogEntry.objects.count()
        step()
        added = RootLogEntry.objects.count() - before
        self.assertLessEqual(added, 50)  # one page of it
        page = page_of(self.reader.get("/root-log/"))
        log = page.split('<ul class="log">')[1].split("</ul>")[0]
        found = re.findall(r"<li>(.*?)</li>", log, re.S)[:added]
        found = [re.sub(r"<time.*?</time>", "", each) for each in found]
        found = [re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27}", "ID", each) for each in found]
        # Sorted: lines written together are in no order that means anything.
        return sorted(" ".join(re.sub(r"<[^>]*>", " ", each).split()) for each in found)

    def story(self, npc):
        """The same things done in root mode to a PC or to an NPC, as {what: lines}."""
        root, owner = self.root, self.staff.person
        made = Character(owner=owner, name="Zebedee", background="Grinds.", npc=npc)
        seen = {"create": self.written(lambda: sheets.create(made, by=root))}
        seen["edit"] = self.written(lambda: save(
            update(stored(made), name="Zillah", background="Spins."), by=root
        ))
        if not npc:
            approved(made, self.approver.person)  # not in root mode, so not in this log

        def move(to, as_pc):
            if npc:
                return standing.set_standing(stored(made), to, by=root)
            return as_pc(stored(made), by=root)

        seen["activate"] = self.written(lambda: move("active", standing.activate))
        seen["retire"] = self.written(lambda: move("retired", standing.retire))
        seen["give a skill"] = self.written(
            lambda: sheets.pick(stored(made), self.swimming, by=root)
        )
        seen["take a skill"] = self.written(
            lambda: sheets.drop(holding(made, self.swimming), by=root)
        )
        other = Character(owner=owner, name="Zuri", npc=npc)
        sheets.create(other, by=SYSTEM)
        sheets.pick(other, self.climbing, by=SYSTEM)
        seen["delete"] = self.written(lambda: save(Delete(stored(other)), by=root))
        seen["restore"] = self.written(lambda: save(Restore(stored(other)), by=root))
        return made, seen

    def test_an_npc_reads_as_a_pc_does(self):
        pc, of_pc = self.story(npc=False)
        mill, of_npc = self.story(npc=True)
        for what, lines in of_pc.items():
            with self.subTest(what):
                self.assertTrue(lines)
                self.assertEqual(of_npc[what], lines)
                about = [each for each in lines if "staff notes" not in each]
                for line in about:
                    self.assertIn("Values not kept in this log.", line)
                    self.assertNotIn("Before", line)
                    self.assertNotIn("After", line)
        # A change of owner, which only an NPC has, reads as a change of any one thing.
        changed = self.written(
            lambda: save(update(stored(pc), pronouns="they/them"), by=self.root)
        )
        handed = self.written(
            lambda: standing.hand_over(stored(mill), self.giver.person, by=self.root)
        )
        self.assertEqual(handed, changed)
        shown = words(self.reader.get("/root-log/"))
        self.assertIn("nor is anything about a character", shown)
        for word in ("NPC", "Zebedee", "Zillah", "Zuri", "Grinds", "Spins"):
            self.assertNotIn(word, shown)

    def test_nothing_of_a_character_is_kept(self):
        """Not only unshown: the lines are never deleted, so nothing is written on them."""
        self.story(npc=False)
        found = RootLogEntry.objects.filter(record_kind__in=("character", "held_skill"))
        self.assertTrue(found)
        for line in found:
            self.assertEqual((line.before, line.after), (None, None), line.part)
            if line.record_kind == "character":
                self.assertEqual(line.part, "")


class HiddenNpcTests(StandingPageTestCase):
    """A player learns nothing of an NPC, not even that there is one."""

    UNDER = (*UNDER, "print/", *MOVES)

    def setUp(self):
        super().setUp()
        # One who made an NPC while staff, and has since stopped being staff.
        self.former = self.holding(email="fay@example.org")
        grant = give(self.former.person.pk, tag="Staff", by=SYSTEM)
        self.mill = character(self.former.person, "The Miller", npc=True)
        standing.set_standing(self.mill, "active", by=acting(self.former.person))
        set_(notes_of(self.mill), text=NOTE)
        take_away(grant, by=SYSTEM)
        self.tagged = self.holding("CharacterApprover", email="eve@example.org")

    def test_every_address_answers_as_one_that_never_was(self):
        missing = Character(pk=uuid.uuid4())
        sent = {
            "confirm": "1", "action": "add", "skill": str(self.swimming.pk), "name": "Mine",
            "standing": "retired", "owner": str(self.player.person.pk),
            "seen": standing.shown(stored(self.mill)), "text": "Mine.", "answer": "approve",
        }
        before = (versions(self.mill), HeldSkill.all_objects.count(), Email.objects.count())
        for client in (self.former, self.player, self.tagged):
            nothing = client.get(address(missing))
            self.assertContains(nothing, "There is nothing at this address.", status_code=404)
            for then in self.UNDER:
                for method in (client.get, lambda url: client.post(url, sent)):
                    for record in (self.mill, missing):
                        with self.subTest(who=client.person.name, then=then, pk=record.pk):
                            response = method(address(record, then))
                            self.assertEqual(response.status_code, 404)
                            self.assertEqual(page_of(response), page_of(nothing))
        after = (versions(self.mill), HeldSkill.all_objects.count(), Email.objects.count())
        self.assertEqual(after, before)
        self.assertFalse(stored(self.mill).deleted)

    def test_no_list_or_count_has_it(self):
        for client in (self.former, self.player, self.tagged):
            for url in (LIST, f"{LIST}new/", "/", "/skills/"):
                with self.subTest(who=client.person.name, url=url):
                    shown = client.get(url)
                    self.assertEqual(shown.status_code, 200)
                    self.assertNotIn("Miller", page_of(shown))
                    self.assertNotIn("NPC", page_of(shown))
        # An active NPC is no bar to an active character, nor is it counted as speculative.
        own = approved(character(self.former.person, "Fern"), self.approver.person)
        self.assertRedirects(self.press(self.former, "activate/", own), address(own))
        self.assertContains(self.former.get(LIST), "You have no characters yet.", count=0)

    def test_an_edit_of_theirs_awaiting_merge_shows_nothing_stored(self):
        grant = give(self.former.person.pk, tag="Staff", by=SYSTEM)
        url = address(self.mill, "edit/")
        before = boxes(self.former.get(url))
        set_(self.mill, background="Poisons the flour.", name="The Poisoner")
        self.former.post(url, before | {"background": "Typed while still staff."})
        item = AwaitingMerge.objects.get()
        take_away(grant, by=SYSTEM)
        shown = self.former.get(f"/awaiting-merge/{item.pk}/")
        self.assertContains(shown, "Typed while still staff.")  # theirs to copy
        for page in (shown, self.former.get("/awaiting-merge/")):
            for secret in ("Poisons", "Poisoner", "Miller", "NPC"):
                self.assertNotContains(page, secret)

    def test_once_staff_again_they_see_it(self):
        give(self.former.person.pk, tag="Staff", by=SYSTEM)
        self.assertContains(self.former.get(address(self.mill)), "The Miller")

    def test_an_approver_without_staff_sees_their_own_pc_and_no_npc(self):
        self.assertEqual(self.tagged.get(address(self.mill)).status_code, 404)
        own = character(self.tagged.person, "Ash")
        self.assertEqual(self.tagged.get(address(own)).status_code, 200)
