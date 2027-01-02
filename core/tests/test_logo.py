"""An installation's own logo (§22): uploading it, what becomes of it, how it is kept and sent."""

import base64
import io
import struct
import warnings
import zlib
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext
from PIL import Image, ImageFile, ImageOps, PngImagePlugin

from bunnyarchives.keys import BadKey, MissingKey
from core import logo
from core.models import Change, RootLogEntry, SiteLogo
from core.save import Actor, Create, Delete, Refusal, save
from core.testing import BunnyTestCase
from core.tests.helpers import ada, logo_address, root_mode
from core.tests.test_pages import PASSWORD
from core.tests.test_policies import ScreenTestCase, make_user

NOT_A_PICTURE = "That isn't a PNG, JPEG or WebP picture."
DAMAGED = "That picture is damaged and can't be opened."
TOO_MANY = "That picture is too large: 40 million dots (pixels) at most."
GREY_16 = "That kind of grey picture can't be used. Save it as a JPEG and try again."

RED, BLUE = (200, 0, 0), (0, 0, 200)
DEFAULT = "/static/logo.webp"
PAGE, UPLOAD = "/server-settings/", "/server-settings/logo/"
NO_PICTURE = "Choose a picture smaller than 2 MB."
# What the storing tests keep: they are not looked at, so they needn't be pictures.
ONE, OTHER = b"a made-up logo", b"another made-up logo"


def picture(size=(100, 100), kind="PNG", mode="RGB", colour=RED, **options) -> bytes:
    """A made-up picture's file."""
    out = io.BytesIO()
    Image.new(mode, size, colour).save(out, kind, **options)
    return out.getvalue()


def a_png_claiming(width, height) -> bytes:
    """A PNG of a few bytes that says it is this big."""

    def chunk(name, data):
        checksum = struct.pack(">I", zlib.crc32(name + data))
        return struct.pack(">I", len(data)) + name + data + checksum

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"\0\0\0\0"))
        + chunk(b"IEND", b"")
    )


def opened(data: bytes) -> Image.Image:
    found = Image.open(io.BytesIO(data))
    found.load()
    return found


class PrepareTests(SimpleTestCase):
    def assert_refused(self, data, message):
        with self.assertRaises(Refusal) as refused:
            logo.prepare(data)
        self.assertEqual(str(refused.exception), message)

    def test_each_kind_comes_out_as_a_small_webp(self):
        for kind in ("PNG", "JPEG", "WEBP"):
            with self.subTest(kind):
                made = opened(logo.prepare(picture((1000, 1000), kind)))
                self.assertEqual((made.format, made.size), ("WEBP", (256, 256)))

    def test_the_shape_is_kept_and_nothing_is_enlarged(self):
        for size, expected in (
            ((2000, 500), (512, 128)),
            ((500, 2000), (64, 256)),
            ((10, 10), (10, 10)),
            ((9000, 2), (512, 1)),
        ):
            with self.subTest(size):
                self.assertEqual(opened(logo.prepare(picture(size))).size, expected)

    def test_a_sideways_photo_is_turned(self):
        exif = Image.Exif()
        exif[0x0112] = 6  # orientation: turn it a quarter to the right to see it
        made = opened(logo.prepare(picture((800, 400), "JPEG", exif=exif)))
        self.assertEqual(made.size, (128, 256))

    def test_each_orientation_is_honoured(self):
        corners = Image.new("RGB", (64, 32), RED)
        corners.paste(BLUE, (0, 0, 16, 8))  # one corner only, so every turn looks different
        for orientation in range(1, 9):
            with self.subTest(orientation):
                exif = Image.Exif()
                exif[0x0112] = orientation
                out = io.BytesIO()
                corners.save(out, "PNG", exif=exif)
                upright = ImageOps.exif_transpose(opened(out.getvalue()))
                made = opened(logo.prepare(out.getvalue()))
                self.assertEqual(made.size, upright.size)
                for x, y in ((4, 2), (-5, 2), (4, -3), (-5, -3)):
                    at = (x % made.width, y % made.height)
                    seen, meant = made.getpixel(at), upright.getpixel(at)
                    self.assertEqual(seen[0] > seen[2], meant[0] > meant[2], at)

    def test_an_orientation_that_cannot_be_read_turns_nothing(self):
        for kind in ("PNG", "JPEG", "WEBP"):
            with self.subTest(kind):
                data = picture((800, 400), kind, exif=b"Exif\x00\x00" + b"rubbish!" * 4)
                self.assertEqual(opened(logo.prepare(data)).size, (512, 256))

    def test_hidden_details_are_dropped(self):
        maker = "Madeup Camera Works"
        exif = Image.Exif()
        exif[0x010F] = maker  # the camera's maker
        exif[0x8825] = {1: "N", 2: (51.0, 30.0, 0.0)}  # where it was taken
        note = PngImagePlugin.PngInfo()
        note.add_text("Comment", maker)
        profile = b"made-up colour profile by " + maker.encode()
        for name, data in (
            ("JPEG", picture(kind="JPEG", exif=exif, icc_profile=profile)),
            ("PNG", picture(pnginfo=note, exif=exif, icc_profile=profile)),
            ("WebP", picture(kind="WEBP", exif=exif, xmp=maker.encode(), icc_profile=profile)),
        ):
            with self.subTest(name):
                made = logo.prepare(data)
                for key in ("exif", "xmp", "icc_profile"):
                    self.assertNotIn(key, opened(made).info)
                self.assertEqual(dict(opened(made).getexif()), {})
                self.assertNotIn(maker.encode(), made)

    def test_see_through_parts_stay_see_through(self):
        half = Image.new("RGBA", (20, 20), (*RED, 255))
        half.paste((*BLUE, 0), (0, 0, 10, 20))
        paletted = Image.new("P", (20, 20), 1)
        paletted.putpalette([*BLUE, *RED])
        paletted.paste(0, (0, 0, 10, 20))
        for name, source, options in (
            ("RGBA", half, {}),
            ("a palette PNG", paletted, {"transparency": 0}),
        ):
            with self.subTest(name):
                out = io.BytesIO()
                source.save(out, "PNG", **options)
                made = opened(logo.prepare(out.getvalue()))
                self.assertEqual(made.mode, "RGBA")
                self.assertEqual(
                    (made.getpixel((2, 10))[3], made.getpixel((17, 10))[3]), (0, 255)
                )

    def test_see_through_parts_of_a_picture_that_is_shrunk_stay_see_through(self):
        # Fine stripes on the left, half of them see-through: shrunk, the left is half see-through.
        paletted = Image.new("P", (2000, 1000), 1)
        paletted.putpalette([*BLUE, *RED])
        keyed = Image.new("RGB", (2000, 1000), RED)
        for x in range(0, 1000, 2):
            paletted.paste(0, (x, 0, x + 1, 1000))
            keyed.paste(BLUE, (x, 0, x + 1, 1000))
        for name, source, transparency in (
            ("a palette", paletted, 0),
            ("one colour named as see-through", keyed, BLUE),
        ):
            with self.subTest(name):
                out = io.BytesIO()
                source.save(out, "PNG", transparency=transparency)
                made = opened(logo.prepare(out.getvalue()))
                self.assertEqual((made.mode, made.size), ("RGBA", (512, 256)))
                self.assertAlmostEqual(made.getpixel((128, 128))[3], 128, delta=32)
                self.assertEqual(made.getpixel((400, 128))[3], 255)

    def test_only_the_first_picture_of_a_moving_one_is_kept(self):
        for kind in ("PNG", "WEBP"):
            with self.subTest(kind):
                data = picture(
                    kind=kind,
                    save_all=True,
                    append_images=[Image.new("RGB", (100, 100), BLUE)],
                    duration=100,
                )
                self.assertEqual(opened(data).n_frames, 2)
                made = opened(logo.prepare(data))
                self.assertEqual(getattr(made, "n_frames", 1), 1)
                red, _, blue = made.convert("RGB").getpixel((50, 50))
                self.assertGreater(red, 150)
                self.assertLess(blue, 50)

    def test_what_is_not_a_picture_we_take_is_refused(self):
        for name, data in (
            ("a GIF", picture(kind="GIF")),
            ("an SVG", b'<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>'),
            ("plain text", b"a made-up note"),
            ("nothing", b""),
        ):
            with self.subTest(name):
                self.assert_refused(data, NOT_A_PICTURE)

    def test_a_damaged_picture_is_refused(self):
        for kind in ("PNG", "JPEG", "WEBP"):
            with self.subTest(kind):
                noise = Image.effect_noise((200, 200), 100)  # which doesn't pack small
                out = io.BytesIO()
                noise.save(out, kind)
                data = out.getvalue()
                self.assert_refused(data[: len(data) // 2], DAMAGED)

    def test_a_picture_with_too_many_dots_is_refused_before_it_is_unpacked(self):
        unpack = mock.patch.object(
            ImageFile.ImageFile, "load", side_effect=AssertionError("it was unpacked")
        )
        real = picture((7000, 6000), mode="1", colour=0)
        with unpack, warnings.catch_warnings(record=True) as warned:
            warnings.simplefilter("always")
            for name, data in (
                ("42 million", real),
                ("one Pillow would warn of", a_png_claiming(10_000, 10_000)),
                ("one Pillow would refuse", a_png_claiming(60_000, 60_000)),
            ):
                with self.subTest(name):
                    self.assert_refused(data, TOO_MANY)
        self.assertEqual([str(each.message) for each in warned], [])

    def test_a_grey_scan_of_16_bits_is_refused(self):
        data = picture(mode="I;16", colour=40_000)
        self.assert_refused(data, GREY_16)


class StoringTests(BunnyTestCase):
    def test_there_is_never_more_than_one(self):
        logo.change(ONE, by=ada)
        first = logo.version()
        logo.change(OTHER, by=ada)
        row = SiteLogo.all_objects.get()
        self.assertEqual(base64.b64decode(row.picture), OTHER)
        self.assertNotEqual(logo.version(), first)
        self.assertIsNotNone(first)
        for op in (Create(SiteLogo(picture="")), Delete(row)):
            with self.subTest(type(op).__name__), self.assertRaises(Refusal):
                save(op, by=ada)
        self.assertEqual(SiteLogo.objects.get().picture, row.picture)

    def test_the_last_upload_wins(self):
        logo.change(ONE, by=ada)
        logo.change(OTHER, by=Actor(make_user("bea@example.org").pk))
        self.assertEqual(base64.b64decode(SiteLogo.objects.get().picture), OTHER)

    def test_there_is_no_row_until_a_logo_is_uploaded(self):
        self.assertEqual(logo.change(None, by=ada).changes, ())
        self.assertEqual(SiteLogo.all_objects.count(), 0)
        self.assertEqual((logo.version(), logo.address()), (None, DEFAULT))

    def test_finding_it_does_not_read_the_picture(self):
        logo.change(ONE, by=ada)
        with CaptureQueriesContext(connection) as queries:
            self.assertIsNotNone(logo.version())
        (query,) = queries.captured_queries
        # The picture is only compared with "", after WHERE.
        self.assertNotIn('"picture"', query["sql"].split(" WHERE ")[0])


class SendingTests(BunnyTestCase):
    def setUp(self):
        logo.change(ONE, by=ada)
        self.address = logo.address()

    def test_it_is_sent_as_a_picture_that_may_be_kept(self):
        self.assertRegex(self.address, r"^/logo/[0-9a-f-]{36}\.webp$")
        make_user("bea@example.org")
        signed_in = self.client_class()
        signed_in.post("/sign-in/", {"email": "bea@example.org", "password": PASSWORD})
        self.assertTrue(signed_in.cookies)
        for who, client in (("signed out", self.client), ("signed in", signed_in)):
            for method, body in (("get", ONE), ("head", b"")):
                # One query, for the logo: nobody's sign-in is looked at.
                with self.subTest(who, method=method), self.assertNumQueries(1):
                    response = getattr(client, method)(self.address)
                    self.assertEqual((response.status_code, response.content), (200, body))
                    self.assertEqual(
                        {
                            name: response[name]
                            for name in (
                                "Content-Type",
                                "Content-Length",
                                "X-Content-Type-Options",
                                "Cache-Control",
                            )
                        },
                        {
                            "Content-Type": "image/webp",
                            "Content-Length": str(len(ONE)),
                            "X-Content-Type-Options": "nosniff",
                            "Cache-Control": "public, max-age=31536000, immutable",
                        },
                    )
                    self.assertEqual(response.cookies, {})
                    self.assertNotIn("Vary", response)

    def test_only_the_present_logos_address_answers(self):
        for address in (
            "/logo/00000000-0000-4000-8000-000000000000.webp",
            "/logo/latest.webp",
            "/logo/",
            self.address.removesuffix(".webp"),
            self.address + "/",
        ):
            with self.subTest(address):
                self.assertEqual(self.client.get(address).status_code, 404)
        self.assertEqual(self.client.post(self.address).status_code, 404)
        self.assertEqual(logo.address(), self.address)
        self.assertEqual(self.client.get(self.address).content, ONE)

    def test_pages_show_the_address_which_changes_with_each_upload(self):
        self.assertEqual(logo_address(self.client.get("/")), self.address)
        logo.change(OTHER, by=ada)
        shown = logo_address(self.client.get("/"))
        self.assertNotEqual(shown, self.address)
        self.assertEqual(self.client.get(shown).content, OTHER)
        self.assertEqual(self.client.get(self.address).status_code, 404)

    def test_going_back_to_the_default(self):
        logo.change(None, by=ada)
        self.assertIsNone(logo.version())
        self.assertEqual(logo_address(self.client.get("/")), DEFAULT)
        self.assertEqual(self.client.get(self.address).status_code, 404)
        self.assertEqual(SiteLogo.objects.get().picture, "")

    def test_pages_show_the_default_if_the_database_cannot_be_read(self):
        for error in (DatabaseError("malformed"), MissingKey("database"), BadKey("database")):
            broken = mock.patch.object(SiteLogo.objects, "exclude", side_effect=error)
            with self.subTest(type(error).__name__), broken:
                response = self.client.get("/nowhere/")
                self.assertEqual(response.status_code, 404)
                self.assertEqual(logo_address(response), DEFAULT)
                self.assertEqual(self.client.get(self.address).status_code, 404)


class LogTests(ScreenTestCase):
    def test_neither_log_holds_the_picture(self):
        make_user("bea@example.org", "RootLogReader")
        logo.change(ONE, by=root_mode)
        logo.change(OTHER, by=root_mode)
        for log in (Change, RootLogEntry):
            with self.subTest(log.__name__):
                lines = log.objects.filter(record_kind="site_logo", part="picture")
                self.assertEqual([(line.before, line.after) for line in lines], [(None, None)] * 2)
        for line in Change.objects.filter(record_kind="site_logo"):
            self.assertEqual(line.actor_id, root_mode.person_id)
            self.assertIsNotNone(line.made_at)
        for line in RootLogEntry.objects.filter(record_kind="site_logo"):
            self.assertEqual(line.actor_id, root_mode.person_id)
            self.assertIsNotNone(line.at)
        self.sign_in("bea@example.org")
        response = self.client.get("/root-log/")
        self.assertContains(response, "site logo")
        self.assertContains(response, "Values not kept in this log.", count=2)
        named = "Passwords, logos, medical and contact details, and confidential notes,"
        self.assertContains(response, named)
        for value in (ONE, OTHER):
            self.assertNotContains(response, base64.b64encode(value).decode())


def a_file(data: bytes) -> SimpleUploadedFile:
    """As a browser sends it. The name is no guide to what is in it."""
    return SimpleUploadedFile("logo.png", data, content_type="image/png")


class UploadTests(ScreenTestCase):
    def setUp(self):
        super().setUp()
        self.ops = make_user("bea@example.org", "OpsAdmin")
        self.sign_in("bea@example.org")

    def upload(self, data, client=None):
        return (client or self.client).post(UPLOAD, {"picture": a_file(data)})

    def assert_kept(self, address, response, message):
        """The page says why not, and the logo that was there still is."""
        self.assertContains(response, f'<p class="error" role="alert">{message}</p>', html=True)
        self.assertEqual(logo.address(), address)

    def test_uploading_a_logo(self):
        page = self.client.get(PAGE)
        self.assertContains(page, '<form method="post" action="/server-settings/logo/" ')
        self.assertContains(page, 'enctype="multipart/form-data"')
        self.assertContains(page, 'accept="image/png,image/jpeg,image/webp"')
        self.assertRedirects(self.upload(picture()), PAGE, fetch_redirect_response=False)
        page = self.client.get(PAGE)
        self.assertContains(page, "The change was saved.")
        self.assertEqual(logo_address(page), logo.address())
        sent = self.client.get(logo_address(page))
        self.assertEqual(opened(sent.content).size, (100, 100))
        line = Change.objects.filter(record_kind="site_logo").last()
        self.assertEqual(line.actor_id, self.ops.pk)

    def test_who_may_change_it(self):
        signed_out, policy_admin = self.client_class(), self.client_class()
        self.sign_in("ada@example.org", policy_admin)
        response = self.upload(picture(), policy_admin)
        self.assertEqual(response.status_code, 403)
        response = self.upload(picture(), signed_out)
        self.assertRedirects(
            response, f"/sign-in/?next={UPLOAD}", fetch_redirect_response=False
        )
        self.assertEqual(SiteLogo.all_objects.count(), 0)

    def test_asking_for_its_address_goes_to_the_settings_and_changes_nothing(self):
        # Someone who has to sign in again part way through an upload is sent back here.
        self.upload(picture())
        address = logo.address()
        for method in ("get", "head"):
            with self.subTest(method):
                response = getattr(self.client, method)(UPLOAD)
                self.assertRedirects(response, PAGE, fetch_redirect_response=False)
        self.assertEqual(logo.address(), address)

    def test_two_people_may_change_it_one_after_the_other(self):
        other = self.client_class()
        make_user("cat@example.org", "OpsAdmin")
        self.sign_in("cat@example.org", other)
        for client, colour in ((self.client, RED), (other, BLUE)):  # both had the page open
            response = self.upload(picture(colour=colour), client)
            self.assertRedirects(response, PAGE, fetch_redirect_response=False)
        self.assertEqual(SiteLogo.all_objects.count(), 1)
        red, _, blue = opened(self.client.get(logo.address()).content).getpixel((50, 50))
        self.assertGreater(blue, red)

    def test_a_refused_upload_changes_nothing_and_says_why(self):
        self.upload(picture())
        address = logo.address()
        for data, message in (
            (picture(kind="GIF"), NOT_A_PICTURE),
            (b"", NOT_A_PICTURE),
            (a_png_claiming(60_000, 60_000), TOO_MANY),
        ):
            with self.subTest(message, size=len(data)):
                # As a template writes it.
                self.assert_kept(address, self.upload(data), message.replace("'", "&#x27;"))

    def test_no_file_chosen(self):
        self.upload(picture())
        self.assert_kept(logo.address(), self.client.post(UPLOAD, {}), NO_PICTURE)

    def test_no_upload_handler_writes_a_file(self):
        # The test client doesn't pass through asgi.py, which refuses a form this big, so this
        # is what would happen under another server. Django has its own name for the function.
        writes = mock.patch(
            "django.core.files.temp.NamedTemporaryFile",
            side_effect=AssertionError("it was written to a file"),
        )
        with writes:
            self.assertContains(self.upload(b"\0" * 3_000_000), NO_PICTURE)

    def test_use_the_default_logo(self):
        button = '<button type="submit">Use the default logo</button>'
        self.assertNotContains(self.client.get(PAGE), button)
        self.upload(picture())
        self.assertContains(self.client.get(PAGE), button)
        response = self.client.post(UPLOAD, {"default": "1"})
        self.assertRedirects(response, PAGE, fetch_redirect_response=False)
        page = self.client.get(PAGE)
        self.assertContains(page, "The change was saved.")
        self.assertEqual(logo_address(page), DEFAULT)
        self.assertNotContains(page, button)
