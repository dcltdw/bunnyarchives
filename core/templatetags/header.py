"""The header's menus of links, and who is offered each: written here once.

core can't import the apps whose pages these are, so it names their addresses. Which pages
may really be seen is for each page to ask.
"""

from django import template
from django.urls import reverse
from django.utils.safestring import mark_safe

register = template.Library()

# (what the menu is called, its links). A link is (the page's name, its words, the tag it
# takes or None for anyone signed in, whether it is offered while the site is being set up).
MENUS = (
    (
        "Campaign",
        (
            ("event_list", "Events", None, False),
            ("character_list", "Characters", None, False),
            ("npc_list", "NPCs", "Staff", False),
            ("document_list", "Documents", None, False),
            ("skill_list", "Skills", None, False),
        ),
    ),
    (
        "People",
        (
            ("people_list", "People", "Staff", True),
            ("add_account", "Add an account", "AccountManager", True),
            ("role_list", "Roles", "TagAdmin", True),
            ("access_list", mark_safe("People's access"), "TagAdmin", True),  # our own words
        ),
    ),
    (
        "Site",
        (
            ("policy_list", "Policies", "PolicyAdmin", True),
            ("server_settings", "Server settings", "OpsAdmin", True),
            ("email_list", "Email", "Staff", False),
            ("root_log", "Root log", "RootLogReader", False),
        ),
    ),
)


@register.simple_tag(takes_context=True)
def header_menus(context) -> list:
    """[(menu, [(address, words)])] for whoever is signed in. A menu with no link is left out."""
    viewer = getattr(context["request"], "viewer", None)
    setting_up = bool(context.get("setup_banner"))

    def offered(tag, during_setup):
        if setting_up and not during_setup:
            return False
        return tag is None or (viewer is not None and (viewer.root_mode or tag in viewer.active))

    menus = []
    for summary, links in MENUS:
        seen = [
            (reverse(name), words)
            for name, words, tag, during_setup in links
            if offered(tag, during_setup)
        ]
        if seen:
            menus.append((summary, seen))
    return menus
