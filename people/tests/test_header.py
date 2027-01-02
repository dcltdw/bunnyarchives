"""The top of every page: the logo, the site's name, and the menus of links."""

import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

from django.template.loader import render_to_string
from django.test import Client, RequestFactory
from django.utils.html import strip_tags

from core import logo
from core.access import Viewer
from core.grants import give
from core.save import SYSTEM
from core.testing import BunnyTestCase
from core.tests.helpers import logo_address
from operations import closed
from people.models import Person
from people.sign_in import set_password
from people.tests.helpers import RIGHT, make_person

ADA = "ada@example.org"
TAGS = (
    "Staff",
    "AccountManager",
    "TagAdmin",
    "PolicyAdmin",
    "OpsAdmin",
    "RootLogReader",
    "root",
)
LOGO = 'src="/static/logo.webp" alt=""'


@dataclass(frozen=True)
class Drawn:
    """What a page is drawn for, as far as its links go."""

    tags: frozenset
    root_mode: bool
    setting_up: bool


def _holds(tag):
    return lambda drawn: drawn.root_mode or tag in drawn.tags


def _always(drawn):
    return True


ACCOUNT = "Signed in as Ada"
# Every link the menus can hold, in the order they are drawn, each with who sees it. A new link
# is a new line here, and a new menu is a new entry.
MENUS = {
    ACCOUNT: (
        ("/awaiting-merge/", "My edits awaiting merge", lambda drawn: not drawn.setting_up),
        ("/change-password/", "Change password", _always),
        (
            "/root-mode/",
            "Switch to root mode",
            lambda drawn: not drawn.root_mode and "root" in drawn.tags,
        ),
    ),
    "Campaign": (
        ("/events/", "Events", lambda drawn: not drawn.setting_up),
        ("/characters/", "Characters", lambda drawn: not drawn.setting_up),
        (
            "/characters/npcs/",
            "NPCs",
            lambda drawn: not drawn.setting_up and _holds("Staff")(drawn),
        ),
        ("/documents/", "Documents", lambda drawn: not drawn.setting_up),
        ("/skills/", "Skills", lambda drawn: not drawn.setting_up),
    ),
    "People": (
        ("/people/", "People", _holds("Staff")),
        ("/people/new/", "Add an account", _holds("AccountManager")),
        ("/roles/", "Roles", _holds("TagAdmin")),
        ("/access/", "People's access", _holds("TagAdmin")),
    ),
    "Site": (
        ("/policies/", "Policies", _holds("PolicyAdmin")),
        ("/server-settings/", "Server settings", _holds("OpsAdmin")),
        ("/email/", "Email", lambda drawn: not drawn.setting_up and _holds("Staff")(drawn)),
        (
            "/root-log/",
            "Root log",
            lambda drawn: not drawn.setting_up and _holds("RootLogReader")(drawn),
        ),
    ),
}


def header_of(html):
    return html[html.index("<header>") : html.index("</header>")]


def _menus_in(header):
    return re.findall(r"<details\b.*?</details>", header, re.DOTALL)


def menus(html):
    """[(what its summary says, [(address, words) of each link])] of the header's menus."""
    found = []
    for menu in _menus_in(header_of(html)):
        summary = strip_tags(re.search(r"<summary>(.*?)</summary>", menu, re.DOTALL)[1])
        links = re.findall(r'<a href="([^"]*)">([^<]*)</a>', menu)
        assert len(links) == menu.count("<a "), f"a link is written another way: {menu}"
        found.append((summary, links))
    return found


def links_outside_menus(html):
    header = header_of(html)
    for menu in _menus_in(header):
        header = header.replace(menu, "")
    return re.findall(r"<a\b.*?</a>", header, re.DOTALL)


class HeaderTests(BunnyTestCase):
    def assert_sign_out_is_last(self, html):
        """The last thing in the menu under the visitor's name."""
        last = re.findall(r"<li>.*?</li>", _menus_in(header_of(html))[0], re.DOTALL)[-1]
        self.assertIn('<form method="post" action="/sign-out/">', last)
        self.assertIn('<button type="submit">Sign out</button>', last)

    def draw(self, drawn):
        """The landing page, for a made-up viewer, without anyone signing in."""
        request = RequestFactory().get("/")
        request.user = Person(email=ADA, name="Ada")
        request.viewer = Viewer(request.user.pk, drawn.tags, drawn.tags, drawn.root_mode)
        request.code_due = False
        request.site_closed = False
        request.decisions, request.public_why = [], "it is the front page"
        banner = {"missing": ["a root holder"]} if drawn.setting_up else None
        return render_to_string("home.html", {"setup_banner": banner}, request)

    def test_who_sees_each_link_and_no_menu_is_empty(self):
        for bits in range(2 ** len(TAGS)):
            tags = frozenset(tag for place, tag in enumerate(TAGS) if bits >> place & 1)
            for root_mode in (False, True):
                for setting_up in (False, True):
                    drawn = Drawn(tags, root_mode, setting_up)
                    expected = [
                        (menu, seen)
                        for menu, links in MENUS.items()
                        if (seen := [(to, words) for to, words, who in links if who(drawn)])
                    ]
                    with self.subTest(tags=sorted(tags), root=root_mode, setup=setting_up):
                        html = self.draw(drawn)
                        self.assertEqual(menus(html), expected)
                        for menu in _menus_in(header_of(html)):  # so that one closes the rest
                            self.assertRegex(menu, r'^<details[^>]* name="menu">')
                        self.assertEqual(len(links_outside_menus(html)), 2)  # logo and name
                        others = [menu for menu, _ in expected if menu != ACCOUNT]
                        self.assertEqual("<nav" in header_of(html), bool(others))
                        self.assert_sign_out_is_last(html)

    def test_a_member_sees_their_own_menu_and_the_campaigns(self):
        make_person(ADA, name="Ada")
        self.client.post("/sign-in/", {"email": ADA, "password": RIGHT})
        html = self.client.get("/").content.decode()
        self.assertIn('<summary><span class="unseen">Signed in as </span>Ada</summary>', html)
        self.assertEqual(
            menus(html),
            [
                (
                    ACCOUNT,
                    [
                        ("/awaiting-merge/", "My edits awaiting merge"),
                        ("/change-password/", "Change password"),
                    ],
                ),
                (
                    "Campaign",
                    [
                        ("/events/", "Events"),
                        ("/characters/", "Characters"),
                        ("/documents/", "Documents"),
                        ("/skills/", "Skills"),
                    ],
                ),
            ],
        )
        self.assert_sign_out_is_last(html)
        # The order a keyboard goes through them.
        header = header_of(html)
        self.assertLess(header.index('class="logo"'), header.index('class="name"'))
        self.assertLess(header.index('class="name"'), header.index('class="account"'))
        self.assertLess(header.index('class="account"'), header.index("<nav"))

    def test_while_a_code_is_due_only_sign_out_is_offered(self):
        ada = make_person(ADA, name="Ada")
        for tag in ("Staff", "OpsAdmin", "TagAdmin"):  # only the last needs the code
            give(ada.pk, tag=tag, by=SYSTEM)
        self.client.post("/sign-in/", {"email": ADA, "password": RIGHT})
        response = self.client.get("/code/set-up/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertEqual(menus(html), [(ACCOUNT, [])])
        self.assert_sign_out_is_last(html)
        self.assertNotIn("<nav", header_of(html))

    def test_signed_out_there_is_a_link_to_sign_in_and_no_menu(self):
        html = self.client.get("/").content.decode()
        self.assertIn('<p class="account"><a href="/sign-in/">Sign in</a></p>', header_of(html))
        self.assertNotIn("<details", header_of(html))
        self.assertNotIn("<nav", header_of(html))

    def every_kind_of_page(self):
        """(which, the response, its status, its heading) of pages drawn in different ways."""
        yield "front", self.client.get("/"), 200, "Welcome"
        yield "sign in", self.client.get("/sign-in/"), 200, "Sign in"
        yield "no such page", self.client.get("/nowhere/"), 404, "Not found"
        strict = Client(enforce_csrf_checks=True)
        yield "no token", strict.post("/sign-in/", {}), 403, "Not sent"
        with mock.patch("first_run.middleware.is_locked", return_value=True):
            yield "not open yet", self.client.get("/awaiting-merge/"), 403, "Not open yet"
        with tempfile.TemporaryDirectory() as folder, self.settings(DATA_DIR=Path(folder)):
            closed.close()
            yield "closed", self.client.get("/"), 403, "Closed while it is restored"
        make_person(ADA)
        self.client.post("/sign-in/", {"email": ADA, "password": RIGHT})
        yield "not allowed", self.client.get("/people/"), 403, "Not allowed"

    def test_the_logo_is_on_every_kind_of_page(self):
        for which, response, status, heading in self.every_kind_of_page():
            with self.subTest(which):
                self.assertContains(response, f"<h1>{heading}</h1>", status_code=status)
                self.assertContains(response, LOGO, count=1, status_code=status)

    def test_only_the_name_is_a_link_to_a_keyboard(self):
        header = header_of(self.client.get("/").content.decode())
        self.assertIn(
            f'<a class="logo" href="/" aria-hidden="true" tabindex="-1"><img {LOGO}></a>', header
        )
        self.assertIn('<p class="name"><a href="/">bunnyarchives</a></p>', header)

    def assert_uploaded_logo_is_sent(self, response):
        """Where the page gets its logo from answers with the uploaded one, to its visitor."""
        address = logo_address(response)
        self.assertTrue(address.startswith("/logo/"), address)
        self.assertEqual(self.client.get(address).content, b"a made-up logo")

    def test_an_uploaded_logo_shows_with_a_temporary_password(self):
        ada = make_person(ADA, name="Ada")
        set_password(ada, RIGHT, by=SYSTEM, must_change=True)
        logo.change(b"a made-up logo", by=SYSTEM)
        self.client.post("/sign-in/", {"email": ADA, "password": RIGHT})
        response = self.client.get("/change-password/")
        self.assertContains(response, "temporary")
        self.assert_uploaded_logo_is_sent(response)

    def test_an_uploaded_logo_shows_while_a_code_is_due(self):
        ada = make_person(ADA, name="Ada")
        give(ada.pk, tag="TagAdmin", by=SYSTEM)
        logo.change(b"a made-up logo", by=SYSTEM)
        self.client.post("/sign-in/", {"email": ADA, "password": RIGHT})
        response = self.client.get("/code/set-up/")
        self.assertTrue(response.wsgi_request.code_due)
        self.assert_uploaded_logo_is_sent(response)
