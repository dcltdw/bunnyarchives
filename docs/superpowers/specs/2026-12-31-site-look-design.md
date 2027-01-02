# The site's look: logo, header and colours (design)

**Date:** 2026-12-31
**Status:** approved 2026-12-31; not yet built
**Issues:** #96, #95, #94, #125. Left for later: #124
**Requirements:** §22 (server settings)

Points marked **(call)** were filled in while writing this up, and weren't discussed one by one.
They were approved with the design as a whole.

## Why

The site has no picture of its own, its header is a long row of links, and its pages use a narrow
strip of a wide screen. Each campaign that installs bunnyarchives should also be able to make it
look like its own, without changing the program.

## Goals

1. **#96:** a default logo in every page's header, pages that use 95% of the tab, and a header that
   stays tidy however many links someone has.
2. **#95:** an installation chooses from ready-made sets of colours.
3. **#94:** an installation uploads its own logo in place of the default one.

They are built in that order, with one pull request each.

**Non-goals**

- Colours of an installation's own (#124), its own fonts, or its own stylesheet.
- A choice of light or dark on the site. It follows the visitor's device, as now.
- A picture for the browser tab. It stays empty, as now.
- Anything in the setup wizard or the setup file. Someone in root mode can open Server settings
  during setup already.

**This has failed if** a page can't be read or used with some choice of colours or logo, if the
root mode or setup banner becomes easy to miss, or if an uploaded file reaches a visitor as it was
sent.

## Approaches considered

| Question | Chosen | Why not the others |
|---|---|---|
| Links in the header | Menus made of `<details>`, which need no script | A flat row is the clutter this is meant to remove. Menus run by a script stop working without it. |
| Choosing colours | Ready-made sets | Free choice needs checks on whatever is typed and a stylesheet made on request (#124). Sets plus one accent colour need the same for one colour. |
| Keeping the uploaded logo | In the site's encrypted database | A file of its own would have to be added to backups, restores and updates. The second encrypted database file planned for waivers doesn't exist yet. |
| What is shown of an upload | A fresh, smaller copy, made with Pillow | Showing the file as sent would pass on hidden details, such as where a photo was taken, and whatever else is in it. |
| Sending the uploaded logo | Before the site asks who is visiting, like the stylesheet | An ordinary page would be blocked during setup, after a restore, and for anyone with a temporary password or a code still to enter. Signed-in people would also download it again on every page. |

dcltdw chose the ready-made sets. The menus, the database and Pillow were proposed to them, with no
objection. The last one is a **(call)**.

## 1. The default logo, the width and the header (#96)

### Logo

A painting of a rabbit in a library, cropped in by 10%. `static/logo.webp` is 256 by 256 pixels and
about 23 KB. It is made once, by hand, from the 1920 by 1920 original:

```sh
magick final.png -crop 1728x1728+96+192 +repage -resize 256x256 -quality 82 logo.webp
```

The original (5.6 MB) stays out of the repo **(call)**. The logo is shown 7rem (112 px) square, on
every page, signed in or not, error pages too.

The logo and the site's name both lead to the landing page. A keyboard or screen reader meets only
the name, so that the same link isn't there twice **(call)**.

### Width

Every page is `min(95%, 100% - 2rem)` wide, with no padding at the sides. That is 95% of the tab,
and on a phone it keeps today's margins. Text boxes keep their present width.

### Header

```
+--------+  Site name                                   [ Robin Example v ]
|  logo  |
+--------+  [ People v ]  [ Site v ]
---------------------------------------------------------------------------
```

| Menu | Links, in order |
|---|---|
| The visitor's name | My edits awaiting merge, Change password, Switch to root mode, Sign out |
| People | People, Add an account, Roles, People's access |
| Site | Policies, Server settings, Root log |

- **Who sees each link doesn't change.** A menu with no links for someone isn't shown, so an
  ordinary member sees only the menu with their name.
- The menu under the visitor's name is there whenever they are signed in. While a code is still to
  be entered it holds only Sign out.
- Someone signed out sees "Sign in" where the name would be.
- Screen readers still hear "Signed in as" before the name.
- Opening one menu closes the others, in browsers that support that. Without a script, clicking
  elsewhere on the page doesn't close one.
- Everything works from a keyboard, and what has the focus is easy to see.
- On a phone (up to 40rem wide) the name sits beside the logo and the menus go below. An open menu
  spans the header, so it can't run off the screen. Long names wrap.
- The banners stay above the header, as now.
- The landing page's heading becomes "Welcome", as the site's name is already in the header. The
  title in the browser tab stays the site's name.

### Style and colours

The style is "Plain": black and white, thin lines, slightly rounded buttons. Every colour gets a
name, set once at the top of `static/site.css`:

| Name | Used for | Light | Dark |
|---|---|---|---|
| `bg` | The page | `#ffffff` | `#121212` |
| `text` | Text, and the frames of banners and messages | `#000000` | `#ffffff` |
| `soft` | Less important text | `#595959` | `#b8b8b8` |
| `line` | Lines, and the edges of buttons and boxes | `#767676` | `#8a8a8a` |
| `panel` | Menus, buttons and boxes to type in | `#f2f2f2` | `#262626` |
| `link` | Links in the text, visited or not | `#0000ee` | `#4ade80` |

Light and dark are chosen with `prefers-color-scheme`, not `light-dark()`, which older phones don't
know **(call)**.

The tints of the banners, of "Loses" and of the lines compared in an edit awaiting merge are not
part of a set. They stay as they are, laid over the page's colour. Words and frames still say what
each means.

## 2. Ready-made colours (#95)

A new server setting, **Colours**, on the Server settings page: a list of the sets, by name. It
works like the site's name: the same people may change it, the change is logged in the same way,
and an edit of something changed since is kept as Awaiting Merge.

Two sets to start with. **Plain** is the default. **Library** is dark wood, parchment and amber.
dcltdw chose green links for it, and for Plain in dark, so that they stand out from the text:

| Name | Light | Dark |
|---|---|---|
| `bg` | `#f6ecd9` | `#1d1612` |
| `text` | `#2b1d12` | `#f1e6d2` |
| `soft` | `#5f4a35` | `#c9b596` |
| `line` | `#8a5a2b` | `#a8743a` |
| `panel` | `#ebdcc0` | `#2b201a` |
| `link` | `#0a5a1c` | `#6fdc8c` |

- Every set is in `static/site.css`. The page says which one is in use with an attribute on
  `<html>`, so no style is written into a page, and the content security policy stays as it is.
- Only a set the program has can be saved. If the stored one isn't there any more, as after an
  update that drops it, pages use Plain. They also do if the database can't be read.
- **A test reads the colours from the stylesheet and checks every set, light and dark.** Text and
  links need a contrast of at least 4.5 to 1 on the page, on panels and on every tint, and `soft`
  the same on the page and on panels. The `line` colour needs 3 to 1 on those two.
  All the colours above pass: the lowest is 5.6 for words, and 3.9 for lines. #96 brings this test
  in for Plain, so that a set added later can't skip it.

## 3. An installation's own logo (#94)

### On the Server settings page

A new part, **Logo**: a file box, "Save the logo", and, once there is an uploaded one, "Use the
default logo". The header above shows the result. It is for the same people as the other settings
(`OpsAdmin`, and root mode).

What it says next to the box: PNG, JPEG or WebP, smaller than 2 MB; it is shown on every page, to
visitors who aren't signed in too; check it in both light and dark.

### What happens to an upload

1. The file is only ever held in memory. The whole site stops using Django's temporary files, which
   aren't encrypted. The web server already refuses anything over 2 MB, and the program itself
   does too, in the same words, for when there is no web server in front.
2. It is opened as PNG, JPEG or WebP, going by what is in it and not by its name. Anything else is
   refused, SVG too, as that can hold scripts. So is a picture of more than 40 million pixels
   **(call)**, before it is unpacked, as a small file can unpack into a huge one.
3. It is turned the right way up, shrunk to fit 512 by 256 pixels, and saved as a new WebP. It is
   never enlarged or cropped. See-through parts stay see-through, only the first picture of a moving
   one is kept, and hidden details are dropped.
4. Only that copy is stored. An upload that fails changes nothing, and the page says why in plain
   words.

A logo that isn't square keeps its shape, within 14rem by 7rem, and 7rem wide at most on a phone
**(call)**.

### How it is kept

- **In the encrypted database**, as a record of its own, of which there is never more than one.
  Backups, restores and an update that goes back all cover it with no change to them.
- It goes through the one way to save, as everything does. The picture is marked, as passwords are,
  as **a value that never goes in a log**. So the change log says who changed the logo and when, the
  root log does too for root mode, and neither holds the picture. The root log page's note about
  what it leaves out must mention logos.
- The last upload wins. Nothing is kept as Awaiting Merge, as pictures can't be merged.
- Replaced pictures aren't kept on the site. Backups hold them until those are deleted.

This is an exception to the site design, which puts uploaded files in a second encrypted database
file. #94 adds a line there saying so. Waivers still go in that second file.

### How it is sent

- It has an address of its own that changes with each upload, so browsers can keep it and still
  show a new one at once.
- It is answered straight after the site's own files are, before anyone's sign-in is looked at. So
  it shows on every page: signed out, during setup, while the site is closed after a restore, with
  a temporary password, and while a code is due. That one address gives the logo and nothing else,
  and an address that isn't the present logo's is "not found".
- If the logo can't be read, pages show the default one, so that error pages still work.

### New package

Pillow 13.0.0, pinned with its checksums like the others. It has ready-made builds for Python 3.15
on every platform `requirements.txt` promises. One vulnerability is listed against it, in ImageMath
with TIFF pictures, with no fixed version yet. We use no ImageMath and open no TIFF. The builder
checks this again before pinning it.

## Testing

Tests come first, as everywhere in this repo. Beyond the ones named above:

- **#96:** every combination of tags sees the same links as before, and no empty menu. The logo is
  on error, setup and closed pages.
- **#95:** the choice shows on every page, a set the program doesn't have is refused, and one that
  has gone falls back to Plain.
- **#94:** each accepted kind; a wrong kind under a right name; a broken file; one that unpacks into
  too much; a sideways photo; hidden details gone; nothing written outside the database; no picture
  in either log; the logo sent in each of the states listed above; and a backup and restore that
  bring it back.

Before each pull request is called done, dcltdw gets screenshots at desktop and phone widths, in
light and dark.

**Documents:** a CHANGELOG entry with each. The README's "Policies and server settings" covers
colours and the logo.

## Left to the builder

How the code is split up, the wording of messages, exact spacing, and how the one-record rule is
kept.
