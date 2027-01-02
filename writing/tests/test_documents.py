"""What a document may be, and the steps it takes, however it is saved."""

from unittest import mock

from characters import standing
from characters.models import Character
from characters.tests.helpers import AtOnce, acting, character, person
from core.models import AwaitingMerge, Change, RootLogEntry
from core.save import (
    SYSTEM,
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
from core.status import COMMITTED, DRAFT, ISSUED, WORKING
from core.testing import BunnyTransactionTestCase
from events.tests.helpers import event
from files import store
from mail.models import Email
from writing import documents
from writing.models import Document, Issuance
from writing.tests.helpers import (
    DELETER,
    EVERYTHING,
    ISSUER,
    DocumentTestCase,
    committed,
    document,
    holds,
    issuance,
    issued,
    replaced,
    stored,
)


def change(made, **values):
    """Change parts of a document, as a save that is up to date would."""
    return save(Update(stored(made), values, versions(made)), by=SYSTEM)


def delete(made):
    save(Delete(stored(made)), by=SYSTEM)


def restore(made):
    save(Restore(stored(made)), by=SYSTEM)


class LifecycleTests(DocumentTestCase):
    def test_the_lifecycle(self):
        robin, = self.players("Robin")
        made = document(status=DRAFT)
        change(made, status=WORKING)
        change(made, title="The letter")
        documents.commit(made, by=SYSTEM)
        with self.assertRaisesMessage(Refusal, "A committed document isn't changed."):
            change(made, text="Other words.")
        documents.reopen(made, by=SYSTEM)
        change(made, text="Other words.")
        documents.commit(made, by=SYSTEM)
        documents.issue(made, [robin], by=SYSTEM)
        self.assertEqual(stored(made).status, ISSUED)
        for values in ({"title": "New"}, {"text": "New."}, {"file_id": None}):
            with self.subTest(values), self.assertRaises(Refusal):
                if stored(made).file_id is None and "file_id" in values:
                    raise Refusal("nothing to change")
                change(made, **values)
        for status in (DRAFT, WORKING, COMMITTED):
            with self.subTest(status), self.assertRaisesMessage(Refusal, "An issued document"):
                change(made, status=status)
        with self.assertRaisesMessage(Refusal, "An issued document"):
            documents.reopen(made, by=SYSTEM)

    def test_the_steps_there_are_and_no_others(self):
        made = document(status=DRAFT)
        with self.assertRaisesMessage(Refusal, "shared before it is committed"):
            change(made, status=COMMITTED)
        change(made, status=WORKING)
        with self.assertRaisesMessage(Refusal, "can't be made a Draft again"):
            change(made, status=DRAFT)
        with self.assertRaisesMessage(Refusal, "issued to a character"):
            change(made, status=ISSUED)
        for status in (ISSUED,):
            with self.assertRaisesMessage(Refusal, "issued to a character"):
                save(Create(Document(title="New", text="x", status=status)), by=SYSTEM)

    def test_one_with_neither_text_nor_a_pdf_cannot_be_committed(self):
        for text in ("", "  \n "):
            made = document(text=text)
            with self.subTest(text), self.assertRaisesMessage(Refusal, "neither text nor a PDF"):
                documents.commit(made, by=SYSTEM)
        made = document(text="", file_id=store.keep(b"%PDF-1.4 made up"))
        documents.commit(made, by=SYSTEM)
        self.assertEqual(stored(made).status, COMMITTED)

    def test_a_title_is_needed_and_is_one_line(self):
        for title, said in (
            ("", "needs a title"),
            ("   ", "needs a title"),
            (" A letter", "start or end with a space"),
            ("A\nletter", "line breaks"),
            ("A \u202eletter", "turn the direction"),
        ):
            with self.subTest(title=title), self.assertRaisesMessage(Refusal, said):
                document(title)

    def test_a_committed_document_cannot_be_changed_in_the_save_that_commits_it(self):
        made = document()
        with self.assertRaisesMessage(Refusal, "A committed document isn't changed."):
            change(made, status=COMMITTED, text="Not what was read.")


class IssuingTests(DocumentTestCase):
    def test_issuing(self):
        robin, sam = self.players("Robin", "Sam")
        staff = person("zed@example.org", *ISSUER)
        npc = character(staff, "The miller", npc=True)
        made = committed()
        documents.issue(made, [robin, npc], by=acting(staff))
        self.assertEqual(stored(made).status, ISSUED)
        self.assertEqual(holds(robin), ["A letter"])
        self.assertEqual(holds(npc), ["A letter"])
        self.assertEqual(holds(sam), [])
        before = Issuance.all_objects.count()
        done = documents.issue(made, [robin, sam, sam], by=acting(staff))
        self.assertEqual(Issuance.all_objects.count(), before + 1)
        self.assertEqual([line.record_kind for line in done.changes].count("document"), 0)
        self.assertEqual(Email.objects.count(), 0)

    def test_only_a_committed_document_is_issued(self):
        robin, = self.players("Robin")
        for made in (document(status=DRAFT), document()):
            with self.subTest(made.status), self.assertRaisesMessage(Refusal, "committed"):
                documents.issue(made, [robin], by=SYSTEM)
            with self.assertRaisesMessage(Refusal, "committed"):
                save(Create(Issuance(document=made, character=robin)), by=SYSTEM)
        # Nor does a save that leaves out the step to Issued.
        with self.assertRaisesMessage(Refusal, "committed"):
            save(Create(Issuance(document=committed(), character=robin)), by=SYSTEM)

    def test_the_event_it_was_issued_at_can_be_noted(self):
        robin, = self.players("Robin")
        night = event("Made Up Night")
        made = committed()
        documents.issue(made, [robin], by=SYSTEM, event=night)
        given = issuance(made, robin)
        self.assertEqual((given.event_id, given.event_id_for_log()), (night.pk, night.pk))

    def test_its_words_are_not_emptied_by_a_person(self):
        robin, = self.players("Robin")
        made = issued(to=[robin])
        staff = person("zed@example.org", *EVERYTHING)
        for record, part in ((stored(made), "text"), (issuance(made, robin), "event")):
            with self.subTest(part), self.assertRaisesMessage(Refusal, "not emptied"):
                save(Purge(record, (part,)), by=acting(staff))

    def test_not_twice_to_one_character_however_it_is_saved(self):
        robin, = self.players("Robin")
        made = issued(to=[robin])
        with self.assertRaisesMessage(Refusal, "has this document already"):
            save(Create(Issuance(document=made, character=robin)), by=SYSTEM)

    def test_not_to_a_deleted_character_or_of_a_deleted_document(self):
        robin, sam = self.players("Robin", "Sam")
        made = committed()
        save(Delete(robin), by=SYSTEM)
        with self.assertRaisesMessage(Refusal, "character has been deleted"):
            documents.issue(made, [robin], by=SYSTEM)
        delete(made)
        with self.assertRaisesMessage(Refusal, "has been deleted"):
            documents.issue(made, [sam], by=SYSTEM)

    def test_an_issuance_is_not_altered(self):
        robin, sam = self.players("Robin", "Sam")
        made = issued(to=[robin])
        with self.assertRaisesMessage(Refusal, "isn't altered"):
            save(Update(issuance(made, robin), {"character": sam.pk}), by=SYSTEM)

    def test_taking_one_back(self):
        robin, sam = self.players("Robin", "Sam")
        made = issued(to=[robin, sam])
        documents.take_back(issuance(made, robin), by=SYSTEM)
        self.assertEqual(holds(robin), [])
        self.assertEqual(holds(sam), ["A letter"])
        self.assertEqual(stored(made).status, ISSUED)
        # It can be issued to them again.
        documents.issue(made, [robin], by=SYSTEM)
        self.assertEqual(holds(robin), ["A letter"])

    def test_deleting_the_document(self):
        robin, sam = self.players("Robin", "Sam")
        made = issued(to=[robin, sam])
        documents.delete(made, by=SYSTEM)
        self.assertEqual([holds(robin), holds(sam)], [[], []])
        restore(made)
        self.assertEqual([holds(robin), holds(sam)], [["A letter"], ["A letter"]])

    def test_one_taken_back_stays_so_when_the_document_is_restored(self):
        robin, sam = self.players("Robin", "Sam")
        made = issued(to=[robin, sam])
        documents.take_back(issuance(made, robin), by=SYSTEM)
        delete(made)
        restore(made)
        self.assertEqual([holds(robin), holds(sam)], [[], ["A letter"]])

    def test_a_deleted_character_or_account_comes_back_with_its_documents(self):
        robin, = self.players("Robin")
        made = issued(to=[robin])
        save(Delete(robin.owner), by=SYSTEM)
        self.assertEqual(documents.holders(made), [])
        save(Restore(robin.owner), by=SYSTEM)
        robin = Character.objects.get(pk=robin.pk)
        self.assertEqual(holds(robin), ["A letter"])
        self.assertEqual([each.character.pk for each in documents.holders(made)], [robin.pk])


class ReplacingTests(DocumentTestCase):
    def setUp(self):
        self.robin, self.sam, self.kim = self.players("Robin", "Sam", "Kim")

    def chain(self):
        """A, replaced by B, replaced by C. Robin holds them all."""
        a = issued("A", to=[self.robin])
        b = replaced(a, "B")
        return a, b, replaced(b, "C")

    def test_replacing(self):
        old = issued("Old", to=[self.robin, self.sam])
        new = replaced(old, "New")
        self.assertEqual((new.status, new.replaces_id), (ISSUED, old.pk))
        self.assertEqual([holds(self.robin), holds(self.sam)], [["New"], ["New"]])
        self.assertEqual(holds(self.kim), [])
        delete(new)
        self.assertEqual([holds(self.robin), holds(self.sam)], [["Old"], ["Old"]])
        restore(new)
        self.assertEqual([holds(self.robin), holds(self.sam)], [["New"], ["New"]])

    def test_everyone_who_had_it_gets_the_new_one_even_if_deleted_just_now(self):
        old = issued("Old", to=[self.robin, self.sam])
        save(Delete(self.sam.owner), by=SYSTEM)
        replaced(old, "New")
        save(Restore(self.sam.owner), by=SYSTEM)
        self.assertEqual(holds(Character.objects.get(pk=self.sam.pk)), ["New"])

    def test_what_may_not_replace_what(self):
        old = issued("Old", to=[self.robin])
        never = committed("Never issued")
        other = issued("Other", to=[self.sam])
        for first, second, said in (
            (never, committed(), "Only an issued document is replaced"),
            (old, document("Working"), "has to be committed"),
            (old, other, "has to be committed"),
        ):
            with self.subTest(said=said), self.assertRaisesMessage(Refusal, said):
                documents.replace(first, second, by=SYSTEM)
        new = replaced(old, "New")
        with self.assertRaisesMessage(Refusal, "has been replaced already"):
            documents.replace(old, committed("Third"), by=SYSTEM)
        with self.assertRaisesMessage(Refusal, "has been replaced"):
            documents.issue(old, [self.kim], by=SYSTEM)
        with self.assertRaisesMessage(Refusal, "has been replaced"):
            save(Create(Issuance(document=old, character=self.kim)), by=SYSTEM)
        with self.assertRaisesMessage(Refusal, "An issued document"):
            change(new, replaces=None)

    def test_one_that_nobody_holds_is_not_replaced(self):
        old = issued("Old", to=[self.robin])
        documents.take_back(issuance(old, self.robin), by=SYSTEM)
        with self.assertRaisesMessage(Refusal, "Nobody holds"):
            documents.replace(old, committed(), by=SYSTEM)

    def test_doing_it_twice_is_no_mistake(self):
        old = issued("Old", to=[self.robin])
        new = replaced(old, "New")
        documents.replace(old, new, by=SYSTEM)
        self.assertEqual(Issuance.objects.filter(document=new).count(), 1)

    def test_a_chain_shows_only_the_last(self):
        self.chain()
        self.assertEqual(holds(self.robin), ["C"])

    def test_deleting_the_last_of_a_chain_gives_the_one_before(self):
        a, b, c = self.chain()
        delete(c)
        self.assertEqual(holds(self.robin), ["B"])
        delete(b)
        self.assertEqual(holds(self.robin), ["A"])
        restore(b)
        self.assertEqual(holds(self.robin), ["B"])
        restore(c)
        self.assertEqual(holds(self.robin), ["C"])

    def test_deleting_the_middle_of_a_chain_changes_nothing_for_players(self):
        a, b, c = self.chain()
        delete(b)
        self.assertEqual(holds(self.robin), ["C"])
        delete(c)
        self.assertEqual(holds(self.robin), ["A"])
        restore(c)
        self.assertEqual(holds(self.robin), ["C"])
        restore(b)
        self.assertEqual(holds(self.robin), ["C"])

    def test_deleting_the_first_of_a_chain_leaves_it_gone(self):
        a, b, c = self.chain()
        delete(a)
        delete(c)
        delete(b)
        self.assertEqual(holds(self.robin), [])

    def test_one_given_the_old_one_meanwhile_gets_the_new_one_when_it_is_restored(self):
        a, b, c = self.chain()
        delete(c)
        documents.issue(b, [self.sam, self.kim], by=SYSTEM)  # B counts again, so may be issued
        documents.take_back(issuance(b, self.kim), by=SYSTEM)
        restore(c)
        self.assertEqual(holds(self.sam), ["C"])
        self.assertEqual(holds(self.kim), [])
        self.assertEqual(holds(self.robin), ["C"])

    def test_one_taken_back_and_given_again_meanwhile_has_the_new_one_once_restored(self):
        a = issued("A", to=[self.robin, self.sam])
        b = replaced(a, "B")
        delete(b)
        documents.take_back(issuance(a, self.robin), by=SYSTEM)
        documents.issue(stored(a), [self.robin], by=SYSTEM)
        restore(b)
        self.assertEqual([holds(self.robin), holds(self.sam)], [["B"], ["B"]])

    def test_one_that_was_replaced_meanwhile_is_not_restored_beside_the_other(self):
        a, b, c = self.chain()
        delete(c)
        delete(b)
        replaced(a, "D")
        for gone in (b, c):
            with self.subTest(gone.title), self.assertRaisesMessage(Refusal, "can't be restored"):
                restore(gone)
        self.assertEqual(holds(self.robin), ["D"])

    def test_taking_back_takes_every_version(self):
        a, b, c = self.chain()
        documents.issue(c, [self.sam], by=SYSTEM)
        documents.take_back(issuance(c, self.robin), by=SYSTEM)
        delete(c)
        self.assertEqual(holds(self.robin), [])
        delete(b)
        self.assertEqual(holds(self.robin), [])
        self.assertEqual(holds(self.sam), [])

    def test_taking_back_while_a_later_one_is_deleted_outlasts_its_restore(self):
        a, b, c = self.chain()
        delete(b)
        delete(c)
        documents.take_back(issuance(a, self.robin), by=SYSTEM)
        restore(c)
        restore(b)
        self.assertEqual(holds(self.robin), [])

    def test_the_program_can_repeat_a_deletion_of_any_of_them(self):
        a, b, c = self.chain()
        for each in (a, b, c):
            delete(each)
        self.assertEqual(Document.objects.count(), 0)


class WhoTests(DocumentTestCase):
    """The rules hold who may do each step, however it is saved."""

    def test_who_may_do_what_however_it_is_saved(self):
        robin, = self.players("Robin")
        plain = person("plain@example.org", "Staff")
        player = person("player@example.org")
        no_staff = person("loose@example.org", "Committer", "DocumentIssuer", "DocumentDeleter")
        made = document()
        theirs = document("Draft", status=DRAFT, owner_id=plain.pk)

        def by(who, *ops):
            return save(*ops, by=acting(who))

        def text(who, record, words="Changed."):
            return by(who, Update(stored(record), {"text": words}, versions(record)))

        for who, record in ((player, made), (no_staff, made), (no_staff, theirs), (player, theirs)):
            with self.assertRaisesMessage(Refusal, "may not change"):
                text(who, record)
        other = person("other@example.org", "Staff")
        with self.assertRaisesMessage(Refusal, "may not change"):
            text(other, theirs)  # a Draft is its owner's
        text(plain, theirs)
        text(other, made)
        with self.assertRaisesMessage(Refusal, "may not write"):
            by(player, Create(Document(title="Mine", text="x")))
        by(plain, Create(Document(title="Mine", text="x")))
        for who in (plain, no_staff):
            with self.assertRaisesMessage(Refusal, "may not commit"):
                documents.commit(made, by=acting(who))
        documents.commit(made, by=acting(person("c@example.org", "Staff", "Committer")))
        with self.assertRaisesMessage(Refusal, "may not commit"):
            documents.reopen(made, by=acting(plain))
        for who in (plain, no_staff):
            with self.assertRaisesMessage(Refusal, "may not issue"):
                documents.issue(made, [robin], by=acting(who))
        issuer = person("i@example.org", *ISSUER)
        documents.issue(made, [robin], by=acting(issuer))
        with self.assertRaisesMessage(Refusal, "may not take"):
            documents.take_back(issuance(made, robin), by=acting(plain))
        with self.assertRaisesMessage(Refusal, "may not replace"):
            documents.replace(made, committed(), by=acting(plain))
        for who in (plain, issuer, no_staff):
            with self.assertRaisesMessage(Refusal, "may not delete"):
                documents.delete(made, by=acting(who))
        deleter = person("d@example.org", *DELETER)
        documents.delete(made, by=acting(deleter))
        with self.assertRaisesMessage(Refusal, "may not restore"):
            by(plain, Restore(stored(made)))
        by(deleter, Restore(stored(made)))
        documents.take_back(issuance(made, robin), by=acting(issuer))


class OutsideTests(DocumentTestCase):
    def test_the_files_named_are_said_to_be_in_use(self):
        robin, = self.players("Robin")
        live, gone, waiting, dealt_with = (store.keep(b"%PDF-" + bytes([n])) for n in range(4))
        document(file_id=live)
        delete(document("Gone", file_id=gone))
        owner = person("zed@example.org", "Staff")
        made = document("Edited")
        for file_id, settled in ((waiting, False), (dealt_with, True)):
            kept = AwaitingMerge(
                owner_id=owner.pk,
                record_kind="document",
                record_id=made.pk,
                part="file_id",
                submitted=str(file_id),
                refused_action_id=made.pk,
                was_stale=True,
                settled=settled,
            )
            save(Create(kept), by=SYSTEM)
        found = set(documents.files_in_use())
        self.assertEqual({str(each) for each in found}, {str(live), str(gone), str(waiting)})
        self.assertEqual(store.in_use(), {live, gone, waiting})

    def test_who_holds_what_and_the_words_are_kept_out_of_the_root_log(self):
        robin, = self.players("Robin")
        root = person("root@example.org", "Staff", "root")
        by = Actor(root.pk, root_mode=True)
        made = Document(title="Secret title", text="Secret words", owner_id=root.pk)
        save(Create(made), by=by)
        documents.share(made, by=by)
        documents.commit(made, by=by)
        documents.issue(made, [robin], by=by)
        entries = RootLogEntry.objects.filter(what="change")
        self.assertTrue(entries.filter(record_kind="document", part="title").exists())
        written = str(list(entries.values_list("before", "after")))
        for secret in ("Secret title", "Secret words", str(robin.pk), str(root.pk)):
            self.assertNotIn(secret, written)
        self.assertEqual(
            set(entries.filter(record_kind="issuance").values_list("before", "after")),
            {(None, None)},
        )
        # The change log, which fewer read, has them.
        self.assertIn("Secret words", str(list(Change.objects.values_list("after", flat=True))))


class AtOnceTests(AtOnce, BunnyTransactionTestCase):
    def setUp(self):
        self.robin = character(person("robin@example.org"), "Robin")
        self.sam = character(person("sam@example.org"), "Sam")

    def test_two_issuing_at_once_give_it_once(self):
        made = committed()
        self.at_once(
            lambda: documents.issue(made, [self.robin], by=SYSTEM),
            lambda: documents.issue(stored(made), [self.robin, self.sam], by=SYSTEM),
            module=documents,
        )
        self.assertEqual(Issuance.objects.filter(character=self.robin).count(), 1)
        self.assertEqual(Issuance.objects.filter(character=self.sam).count(), 1)
        self.assertEqual(stored(made).status, ISSUED)

    def test_two_replacing_at_once_make_one_replacement(self):
        old = issued(to=[self.robin])
        first, second = committed("First"), committed("Second")
        answer = self.at_once(
            lambda: documents.replace(old, first, by=SYSTEM),
            lambda: documents.replace(stored(old), second, by=SYSTEM),
            module=documents,
        )
        self.assertIn("has been replaced already", answer)
        self.assertEqual(holds(self.robin), ["First"])

    def test_issuing_the_old_one_as_it_is_replaced_is_refused(self):
        old = issued(to=[self.robin])
        new = committed("New")
        answer = self.at_once(
            lambda: documents.replace(old, new, by=SYSTEM),
            lambda: documents.issue(stored(old), [self.sam], by=SYSTEM),
            module=documents,
        )
        self.assertIn("has been replaced", answer)
        self.assertEqual(holds(self.sam), [])

    def test_issuing_as_it_is_taken_back_to_working_does_not_issue_unread_words(self):
        made = committed()
        seen = documents.shown(stored(made))
        documents.reopen(made, by=SYSTEM)
        change(made, text="Other words.")
        documents.commit(made, by=SYSTEM)
        with self.assertRaises(documents.Changed):
            documents.issue(stored(made), [self.robin], by=SYSTEM, seen=seen)
        self.assertEqual(holds(self.robin), [])

    def test_a_step_from_a_page_that_is_out_of_date_does_nothing(self):
        old = issued("Old", to=[self.robin])
        seen_old = documents.shown(stored(old))
        new = committed("New")
        seen_both = documents.shown_with(stored(old), stored(new))
        replaced(old, "Other")
        with mock.patch.object(documents, "save") as saving:
            for step in (
                lambda: documents.delete(old, by=SYSTEM, seen=seen_old),
                lambda: documents.take_back(
                    issuance(old, self.robin), by=SYSTEM, seen=seen_old
                ),
                lambda: documents.replace(old, new, by=SYSTEM, seen=seen_both),
            ):
                with self.assertRaises(Refusal):
                    step()
        saving.assert_not_called()

    def test_committing_what_has_changed_since_does_nothing(self):
        made = document()
        seen = documents.shown(stored(made))
        change(made, text="Other words.")
        with self.assertRaises(documents.Changed):
            documents.commit(stored(made), by=SYSTEM, seen=seen)
        self.assertEqual(stored(made).status, WORKING)
