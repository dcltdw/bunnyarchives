"""Every colour has a name, and every set of colours can be read, in light and in dark."""

import re

from django.conf import settings
from django.test import SimpleTestCase

from core import ops

_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
# The dark colours: one block, of rules.
_DARK = re.compile(r"@media \(prefers-color-scheme: dark\) \{((?:[^{}]*\{[^{}]*\})*)\s*\}")
# The plain set is :root's own. Any other is chosen by an attribute.
_SET = re.compile(r':root(?:\[data-colours="([a-z-]+)"\])?\s*\{([^{}]*)\}')
_COLOUR = re.compile(r"--([a-z-]+):\s*(#[0-9a-f]{6});")
_TINT = re.compile(r"--(tint-[a-z]+):\s*rgb\((\d+) (\d+) (\d+) / ([\d.]+)\);")
# A declaration of a property that can paint.
_PAINTS = re.compile(
    r"[{;]\s*([a-z-]*(?:color|background|border|outline|shadow|decoration|fill|stroke|rule|filter)"
    r"[a-z-]*)\s*:([^;{}]*)"
)
# All that may be written there: our names, sizes, and words that are no colour of their own.
_NO_COLOUR = re.compile(
    r"var\(--[a-z-]+\)|-?[\d.]+(?:px|rem|em|%)?"
    r"|\b(?:solid|double|none|underline|collapse|light|dark|inherit|currentColor|transparent"
    r"|clone)\b"
)


def stylesheet() -> str:
    return _COMMENT.sub("", (settings.BASE_DIR / "static" / "site.css").read_text())


def sets() -> dict[str, dict[str, dict[str, str]]]:
    """{set: {"light" or "dark": {name: "#rrggbb"}}}, as the stylesheet has them."""
    css = stylesheet()
    found = {}
    for mode, rules in (("light", _DARK.sub("", css)), ("dark", "".join(_DARK.findall(css)))):
        for name, body in _SET.findall(rules):
            if colours := dict(_COLOUR.findall(body)):
                found.setdefault(name or "plain", {}).setdefault(mode, {}).update(colours)
    return found


def tints() -> dict[str, tuple[tuple[int, int, int], float]]:
    """{name: (the colour, how much of it)}, laid over the page in every set."""
    return {
        name: ((int(red), int(green), int(blue)), float(alpha))
        for name, red, green, blue, alpha in _TINT.findall(stylesheet())
    }


def _parts(colour: str) -> tuple[int, int, int]:
    return tuple(int(colour[at : at + 2], 16) for at in (1, 3, 5))


def laid_over(tint, ground: str) -> str:
    """The colour a see-through tint makes on `ground`."""
    colour, alpha = tint
    mixed = (round(alpha * top + (1 - alpha) * under) for top, under in zip(colour, _parts(ground)))
    return "#" + "".join(f"{part:02x}" for part in mixed)


def _luminance(colour: str) -> float:
    parts = (part / 255 for part in _parts(colour))
    red, green, blue = (
        part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4 for part in parts
    )
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(one: str, other: str) -> float:
    """WCAG's contrast of two colours, from 1 to 21."""
    low, high = sorted((_luminance(one), _luminance(other)))
    return (high + 0.05) / (low + 0.05)


class ColourTests(SimpleTestCase):
    def test_plain_is_what_the_design_says(self):
        self.assertEqual(
            sets()["plain"],
            {
                "light": {
                    "bg": "#ffffff",
                    "text": "#000000",
                    "soft": "#595959",
                    "line": "#767676",
                    "panel": "#f2f2f2",
                    "link": "#0000ee",
                },
                "dark": {
                    "bg": "#121212",
                    "text": "#ffffff",
                    "soft": "#b8b8b8",
                    "line": "#8a8a8a",
                    "panel": "#262626",
                    "link": "#4ade80",
                },
            },
        )

    def test_library_is_what_the_design_says(self):
        self.assertEqual(
            sets()["library"],
            {
                "light": {
                    "bg": "#f6ecd9",
                    "text": "#2b1d12",
                    "soft": "#5f4a35",
                    "line": "#8a5a2b",
                    "panel": "#ebdcc0",
                    "link": "#0a5a1c",
                },
                "dark": {
                    "bg": "#1d1612",
                    "text": "#f1e6d2",
                    "soft": "#c9b596",
                    "line": "#a8743a",
                    "panel": "#2b201a",
                    "link": "#6fdc8c",
                },
            },
        )

    def test_the_stylesheet_and_the_setting_have_the_same_sets(self):
        self.assertEqual(set(sets()), set(ops.COLOUR_SETS))

    def test_dark_colours_come_after_light_ones(self):
        # A set's two rules have the same selector, so the later one wins in the dark.
        css = stylesheet()
        after = _DARK.sub("", css[_DARK.search(css).start() :])
        self.assertEqual([body for _, body in _SET.findall(after) if _COLOUR.search(body)], [])

    def test_every_set_can_be_read(self):
        laid = tints()
        self.assertEqual(
            set(laid),
            {"tint-root", "tint-setup", "tint-loses", "tint-yours", "tint-current"},
        )
        for name, found in sets().items():
            for mode in ("light", "dark"):
                colours = found[mode]  # a set has both
                page = {ground: colours[ground] for ground in ("bg", "panel")}
                tinted = {tint: laid_over(laid[tint], colours["bg"]) for tint in laid}
                for foreground, grounds, least in (
                    ("text", page | tinted, 4.5),
                    ("link", page | tinted, 4.5),
                    ("soft", page, 4.5),
                    ("line", page, 3),
                ):
                    for ground, colour in grounds.items():
                        with self.subTest(set=name, mode=mode, colour=foreground, on=ground):
                            self.assertGreaterEqual(contrast(colours[foreground], colour), least)

    def test_the_contrast_sum_is_right(self):
        self.assertAlmostEqual(contrast("#000000", "#ffffff"), 21)
        self.assertLess(contrast("#777777", "#ffffff"), 4.5)
        self.assertGreater(contrast("#767676", "#ffffff"), 4.5)
        self.assertEqual(laid_over(((0, 0, 0), 0.5), "#ffffff"), "#808080")

    def test_every_colour_has_a_name(self):
        css = stylesheet()
        rest = re.sub(r"(?m)^\s*--[a-z-]+:.*$", "", css)
        self.assertNotRegex(rest, r"#[0-9a-fA-F]{3,8}\b")
        self.assertNotIn("rgb(", rest)
        # Nor any other way of writing one, such as "red" or "hsl()".
        painted = _PAINTS.findall(rest)
        self.assertTrue(painted)
        for name, value in painted:
            self.assertEqual(_NO_COLOUR.sub("", value).strip(), "", f"{name}:{value}")
        # And no name is used that was never given a colour, which a browser passes over.
        used = set(re.findall(r"var\(--([a-z-]+)\)", css))
        self.assertLessEqual(used, set(re.findall(r"--([a-z-]+):", css)))
