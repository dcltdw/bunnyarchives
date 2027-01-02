"""A document's PDF: sending it, getting it, and who may do either."""

import datetime
import hashlib
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError
from django.test import SimpleTestCase
from django.utils import timezone

from bunnyarchives import limits
from bunnyarchives.asgi import application
from bunnyarchives.tests.test_bodies import watching
from characters.tests.helpers import boxes, character, person
from core.models import AwaitingMerge
from core.save import SYSTEM, Delete, Update, save, versions
from core.testing import BunnyTransactionTestCase
from events.tests.helpers import signed_in
from files import held, store
from files.models import StoredFile
from files.tests.test_store import wrote_something
from files.tests.test_uploads import ask
from writing import documents
from writing.models import Document
from writing.tests.helpers import (
    EVERYTHING,
    STAFF,
    DocumentTestCase,
    address,
    committed,
    document,
    issued,
    replaced,
    sent_by,
    stored,
    words,
)
from writing.uploading import file_name

PDF = b"%PDF-1.4\nmade up\n%%EOF\n"
BIG = 20_000_000
NOT_A_SENDER = b"You aren't signed in as someone who can send a file here."


def a_pdf(size=len(PDF), name="made-up.pdf"):
    return SimpleUploadedFile(name, (PDF + b" " * size)[:size], content_type="application/pdf")


def upload_form(client, made):
    """What the form to send a PDF carries."""
    page = client.get(address(made, "edit/")).content.decode()
    return {"file_state": page.split('name="file_state" value="', 1)[1].split('"', 1)[0]}


def send(client, made, file, form=None):
    form = upload_form(client, made) if form is None else form
    return client.post(address(made, "file/"), form | ({"pdf": file} if file else {}))


class PdfTests(DocumentTestCase):
    def setUp(self):
        self.ada = self.holding(*STAFF)

    def test_a_pdf(self):
        made = document("The Mill: a plan")
        response = send(self.ada, made, a_pdf(BIG))
        self.assertRedirects(response, address(made), fetch_redirect_response=False)
        kept = stored(made).file_id
        self.assertEqual(StoredFile.objects.get(pk=kept).size, BIG)
        response = self.ada.get(address(made, "file/"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            hashlib.sha256(response.content).digest(),
            hashlib.sha256(a_pdf(BIG).read()).digest(),
        )
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(
            response["Content-Disposition"], 'inline; filename="The Mill- a plan.pdf"'
        )
        self.assertIn("default-src 'self'", response["Content-Security-Policy"])
        self.assertEqual(response["Content-Length"], str(BIG))
        # Let go as it was sent, and not only once Python gets to collecting the answer.
        self.assertEqual(held.held_bytes(), 0)

    def test_one_byte_more_is_refused_in_words(self):
        made = document()
        with watching() as written:
            response = send(self.ada, made, a_pdf(BIG + 1))
        self.assertContains(response, "over 20 MB")
        self.assertIsNone(stored(made).file_id)
        self.assertEqual(StoredFile.objects.count(), 0)
        self.assertEqual([path for path in written if "sqlite3" not in str(path)], [])

    def test_what_is_not_a_pdf_is_refused_by_its_first_bytes(self):
        made = document()
        for data in (b"", b"<html>", b" %PDF-1.4", b"%PD", b"PK\x03\x04"):
            with self.subTest(data):
                response = send(
                    self.ada, made, SimpleUploadedFile("x.pdf", data, "application/pdf")
                )
                self.assertContains(response, "isn&#x27;t a PDF")
        self.assertIsNone(stored(made).file_id)
        self.assertEqual(StoredFile.objects.count(), 0)
        self.assertContains(send(self.ada, made, None), "Choose a PDF")

    def test_removing_it_and_replacing_it(self):
        made = document()
        send(self.ada, made, a_pdf(name="one.pdf"))
        first = stored(made).file_id
        send(self.ada, made, a_pdf(100))
        second = stored(made).file_id
        self.assertNotEqual(first, second)
        form = upload_form(self.ada, made) | {"remove": "1"}
        self.ada.post(address(made, "file/"), form)
        self.assertIsNone(stored(made).file_id)
        self.assertEqual(self.ada.get(address(made, "file/")).status_code, 404)

    def test_the_page_says_that_one_taken_off_is_soon_gone_for_good(self):
        made = document()
        said = "deletes this one for good about a day later"
        self.assertNotIn(said, words(self.ada.get(address(made, "edit/"))))
        send(self.ada, made, a_pdf())
        self.assertIn(said, words(self.ada.get(address(made, "edit/"))))

    def test_a_committed_or_issued_document_takes_no_pdf(self):
        made = document()
        form = upload_form(self.ada, made)
        documents.commit(made, by=SYSTEM)
        response = send(self.ada, made, a_pdf(), form)
        self.assertContains(response, "committed")
        robin, = self.players("Robin")
        documents.issue(made, [robin], by=SYSTEM)
        self.assertContains(send(self.ada, made, a_pdf(), form), "issued document")
        self.assertEqual(StoredFile.objects.count(), 0)
        self.assertNotContains(self.ada.get(address(made)), "multipart")

    def test_one_sent_after_someone_elses_is_kept_for_its_sender(self):
        made = document()
        bea = self.holding(*STAFF, email="bea@example.org")
        form = upload_form(self.ada, made)
        send(bea, made, a_pdf(50))
        theirs = stored(made).file_id
        response = send(self.ada, made, a_pdf(60), form)
        self.assertContains(response, "kept for you")
        self.assertEqual(stored(made).file_id, theirs)
        item = AwaitingMerge.objects.get()
        self.assertIn(item.submitted, [str(each) for each in documents.files_in_use()])
        mine = f"{address(made, 'file/')}?kept={item.pk}"
        self.assertContains(response, mine)
        self.assertEqual(len(self.ada.get(mine).content), 60)
        self.assertEqual(bea.get(mine).status_code, 404)
        page = self.ada.get(f"/awaiting-merge/{item.pk}/")
        self.assertContains(page, mine)
        self.assertNotContains(page, item.submitted)
        self.ada.post(f"/awaiting-merge/{item.pk}/settle/")
        self.assertEqual(self.ada.get(mine).status_code, 404)
        page = self.ada.get(f"/awaiting-merge/{item.pk}/")
        self.assertNotContains(page, mine)
        self.assertNotIn("took the file off", words(page))
        self.assertIn("You have dealt with this.", words(page))
        self.assertEqual(
            self.ada.get(f"{address(made, 'file/')}?kept=nonsense").status_code, 404
        )

    def test_who_gets_it(self):
        ada_player = self.holding(email="player@example.org")
        robin = character(ada_player.person, "Robin")
        made = document("Notes")
        send(self.ada, made, a_pdf())
        self.assertEqual(ada_player.get(address(made, "file/")).status_code, 404)
        documents.commit(stored(made), by=SYSTEM)
        documents.issue(made, [robin], by=SYSTEM)
        self.assertEqual(ada_player.get(address(made, "file/")).content, PDF)
        self.assertContains(ada_player.get(address(made)), address(made, "file/"))
        other = self.holding(email="other@example.org")
        self.assertEqual(other.get(address(made, "file/")).status_code, 404)
        documents.take_back(documents.holders(stored(made))[0], by=SYSTEM)
        self.assertEqual(ada_player.get(address(made, "file/")).status_code, 404)

    def test_a_superseded_pdf_is_reached_past_the_warning(self):
        robin, = self.players("Robin")
        made = document("Old")
        send(self.ada, made, a_pdf())
        documents.commit(stored(made), by=SYSTEM)
        documents.issue(made, [robin], by=SYSTEM)
        replaced(stored(made))
        response = self.ada.get(address(made, "file/"))
        self.assertRedirects(response, address(made), fetch_redirect_response=False)
        response = self.ada.get(address(made, "file/") + "?old=1")
        self.assertEqual(response.content, PDF)
        self.assertEqual(
            response["Content-Disposition"], 'inline; filename="SUPERSEDED Old.pdf"'
        )

    def test_one_that_is_not_superseded_keeps_its_name_however_it_is_asked_for(self):
        made = document("New", file_id=store.keep(PDF))
        response = self.ada.get(address(made, "file/") + "?old=1")
        self.assertEqual(response["Content-Disposition"], 'inline; filename="New.pdf"')

    def test_a_lost_file_is_said_to_be_and_nothing_breaks(self):
        robin = character(self.ada.person, "Robin")
        made = document(text="", file_id=store.keep(PDF))
        store.give_up(stored(made).file_id)
        page = self.ada.get(address(made))
        self.assertIn("has been lost", words(page))
        self.assertNotIn(address(made, "file/"), page.content.decode().split("multipart")[0])
        self.assertIn("has been lost", words(self.ada.get(address(made, "file/"))))
        # There is nothing left that sending another would delete.
        self.assertNotIn("deletes this one", words(self.ada.get(address(made, "edit/"))))
        documents.commit(stored(made), by=SYSTEM)
        documents.issue(made, [robin], by=SYSTEM)
        player = self.holding(email="p@example.org")
        documents.issue(made, [character(player.person, "Pip")], by=SYSTEM)
        page = player.get(address(made))
        self.assertIn("has been lost", words(page))
        self.assertNotContains(page, address(made, "file/"))

    def test_a_damaged_file_does_not_break_its_page(self):
        made = document(file_id=store.keep(PDF))
        with self.assertLogs("files.store", "ERROR"):
            with mock.patch.object(store, "_as_kept", return_value=False):
                response = self.ada.get(address(made, "file/"))
        self.assertContains(response, "couldn&#x27;t be read")

    def test_if_it_cannot_be_kept_the_page_says_so(self):
        made = document()
        form = upload_form(self.ada, made)
        with mock.patch.object(store, "keep", side_effect=DatabaseError("made up")):
            response = send(self.ada, made, a_pdf(), form)
        self.assertContains(response, "couldn&#x27;t be saved just now")

    def test_when_too_many_large_files_are_being_sent_it_says_to_wait(self):
        made = document(file_id=store.keep(PDF))
        with mock.patch.object(held, "MOST_HELD", len(PDF) - 1):
            response = self.ada.get(address(made, "file/"))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response["Retry-After"], "60")
        self.assertIn("Wait a minute", words(response))
        self.assertNotIn("Nothing was changed", words(response))

    def test_a_deleted_one_is_gone(self):
        made = document(file_id=store.keep(PDF))
        save(Delete(made), by=SYSTEM)
        self.assertEqual(self.ada.get(address(made, "file/")).status_code, 404)

    def test_the_files_in_use_are_not_forgotten(self):
        made = document(file_id=store.keep(PDF))
        spare = store.keep(PDF)
        # Seen unused, and then again two days on, with something saved just before each.
        for days in (2, 4):
            later = timezone.now() + datetime.timedelta(days=days)
            wrote_something(later)
            store.forget_unused(later)
        self.assertTrue(StoredFile.objects.filter(pk=made.file_id).exists())
        self.assertFalse(StoredFile.objects.filter(pk=spare).exists())


class ChangedMeanwhileTests(DocumentTestCase):
    """A page shown again after an error says so if the PDF changed since it was opened, as
    the next one sent would otherwise take the place of one never seen.
    """

    CHANGED = "The PDF has changed since you opened this form."
    GONE = "The PDF has been taken off since you opened this form"

    def setUp(self):
        self.ada = self.holding(*STAFF)
        self.bea = self.holding(*STAFF, email="bea@example.org")

    def refusals(self, made, form):
        """Every way the upload comes back with nothing saved: (name, the answer)."""
        yield "too big", send(self.ada, made, a_pdf(BIG + 1), form)
        yield "no file", send(self.ada, made, None, form)
        yield "not a PDF", send(self.ada, made, SimpleUploadedFile("x.pdf", b"<html>"), form)
        with mock.patch.object(store, "keep", side_effect=DatabaseError("made up")):
            yield "couldn't be saved", send(self.ada, made, a_pdf(), form)

    def test_one_sent_meanwhile_is_said_to_be_there(self):
        made = document()
        form = upload_form(self.ada, made)
        send(self.bea, made, a_pdf(50))
        theirs = stored(made).file_id
        for name, response in self.refusals(made, form):
            with self.subTest(name):
                self.assertIn(self.CHANGED, words(response))
                self.assertContains(response, f'href="{address(made, "file/")}"')
        self.assertEqual(stored(made).file_id, theirs)
        # Having been told, they may send theirs from that page.
        told = send(self.ada, made, None, form)
        again = {"file_state": sent_by(told)["file_state"][0]}
        send(self.ada, made, a_pdf(60), again)
        self.assertNotEqual(stored(made).file_id, theirs)

    def test_one_taken_off_meanwhile_is_said_to_be_gone(self):
        made = document()
        send(self.ada, made, a_pdf(50))
        form = upload_form(self.ada, made)
        self.bea.post(address(made, "file/"), upload_form(self.bea, made) | {"remove": "1"})
        for name, response in self.refusals(made, form):
            with self.subTest(name):
                self.assertIn(self.GONE, words(response))

    def test_nothing_is_said_when_nothing_has_changed(self):
        made = document()
        send(self.ada, made, a_pdf(50))
        for name, response in self.refusals(made, upload_form(self.ada, made)):
            with self.subTest(name):
                self.assertNotIn("since you opened this form", words(response))

    def test_an_edit_of_the_words_that_is_refused_says_so_too(self):
        made = document()
        form = boxes(self.ada.get(address(made, "edit/")))
        send(self.bea, made, a_pdf(50))
        theirs = stored(made).file_id
        for name, typed in (("no title", {"title": ""}), ("two lines", {"title": "a\u2028b"})):
            with self.subTest(name):
                response = self.ada.post(address(made, "edit/"), form | typed)
                self.assertIn(self.CHANGED, words(response))
        self.assertEqual(stored(made).file_id, theirs)


class ElsewhereTests(DocumentTestCase):
    def test_a_big_upload_elsewhere_is_still_refused(self):
        made = document()
        ada = self.holding(*EVERYTHING)
        self.assertEqual(limits.most_bytes(address(made, "edit/")), 2_000_000)
        response = ada.post(
            "/server-settings/logo/", {"picture": SimpleUploadedFile("x.png", b"x" * 2_000_001)}
        )
        self.assertNotEqual(response.status_code, 302)
        for url in (address(made), address(made, "edit/"), "/documents/new/"):
            with self.subTest(url):
                status, body = ask(url, b"a" * 2_000_001)
                self.assertEqual(status, 413)
                self.assertIn(b"The most is 2 MB", body)


class BeforeReadingTests(BunnyTransactionTestCase):
    """A large file is only read from someone who is signed in and staff."""

    def headers(self, *tags, email):
        client = self.client_class()
        signed_in(client, email, *tags)
        return client

    def sent(self, client, path, size=3_000_000, **how):
        cookie = (
            "" if client is None else f"sessionid={client.cookies['sessionid'].value}"
        )
        return ask(path, b"a" * size, cookie=cookie, **how)

    def test_the_rest_is_not_taken(self):
        made = document()
        url = address(made, "file/")
        player = self.headers(email="player@example.org")
        staff = self.headers(*STAFF, email="zed@example.org")
        for client in (None, player):
            for announced in (True, False):
                with self.subTest(client=bool(client), announced=announced):
                    status, body = self.sent(client, url, announced=announced)
                    self.assertEqual(status, 403)
                    self.assertIn(NOT_A_SENDER, body)
        # Staff get as far as the page, which wants its token.
        status, body = self.sent(staff, url)
        self.assertEqual(status, 403)
        self.assertIn(b"<html", body)

    def test_root_is_let_through_for_the_page_to_decide(self):
        root = self.headers("root", email="r@example.org")
        status, body = self.sent(root, address(document(), "file/"))
        self.assertEqual(status, 403)
        self.assertIn(b"<html", body)  # the page's, which wants its token

    def test_what_caddy_has_not_collected_is_not_read_from_anyone_else(self):
        # Caddy hands on a larger one as it comes in: reading it would be waiting for it.
        url = address(document(), "file/")
        player = self.headers(email="player@example.org")
        for client in (None, player):
            with self.subTest(client=bool(client)):
                status, body = self.sent(client, url, size=limits.COLLECTED + 1)
                self.assertEqual(status, 403)
                self.assertIn(NOT_A_SENDER, body)

    def test_a_small_one_and_a_download_go_to_the_page(self):
        made = document()
        url = address(made, "file/")
        status, body = self.sent(None, url, size=1000)
        self.assertIn(b"<html", body)
        status, body = ask(url, b"", announced=False, method="GET")
        self.assertEqual(status, 302)

    def test_a_deleted_or_signed_out_account_is_not_read_from(self):
        staff = self.headers(*STAFF, email="zed@example.org")
        cookie = staff.cookies["sessionid"].value
        url = address(document(), "file/")
        staff.post("/sign-out/")
        status, body = ask(url, b"a" * 3_000_000, cookie=f"sessionid={cookie}")
        self.assertIn(NOT_A_SENDER, body)

    def test_the_program_as_it_is_run_asks(self):
        self.assertIsNotNone(application.may_send_large)


class FileNameTests(SimpleTestCase):
    def test_a_safe_name_from_any_title(self):
        for title, name in (
            ("A letter", "A letter.pdf"),
            ('The "Mill"', "The -Mill-.pdf"),
            ("../../etc/passwd", "-..-etc-passwd.pdf"),
            ("a\\b:c*d?e<f>g|h", "a-b-c-d-e-f-g-h.pdf"),
            ("line one\nline two\r\t.", "line one line two.pdf"),
            ("\u202egnp.exe\u200f", "gnp.exe.pdf"),
            ("Moon 🌙 rising", "Moon 🌙 rising.pdf"),
            ("Écrit à la main", "Écrit à la main.pdf"),
            ("...", "document.pdf"),
            ("\u200b", "document.pdf"),
            ("\ud800", "document.pdf"),
            ("x" * 200, "x" * 100 + ".pdf"),
            ("🌙" * 200, "🌙" * 50 + ".pdf"),
        ):
            with self.subTest(title=ascii(title)):
                self.assertEqual(file_name(title), name)
                self.assertLessEqual(len(file_name(title).encode()), 204)
