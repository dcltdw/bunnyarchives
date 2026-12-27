# Staff and player wikis (design)

**Date:** 2026-12-27
**Status:** approved 2026-12-27; not yet built
**Issue:** #10

Section numbers (§) refer to
[incoming-requirements.md](../../requirements/incoming-requirements.md).
Points marked **(call)** were filled in while writing this up. They were approved
with the design as a whole, not discussed one by one.

## Why

Players need somewhere to write their own notes. Staff need somewhere to write
freely, and a safe way to share selected parts of it with players. Existing wiki
software does both, so bunnyarchives should connect to it rather than rebuild it.

This is a requirement for bunnyarchives 1.0. "Optional" below means a campaign can
leave the wikis switched off, not that 1.0 can ship without them.

## Goals

- A **staff wiki** and a **player wiki**, clearly different to look at.
- Staff publish from the staff wiki to the player wiki, one page or many at once,
  as new pages or updates to existing ones.
- Secrets on a staff page stay off the player wiki.
- Players write notes, and create private groups for shared notes.
- One sign-in for bunnyarchives and both wikis.
- Wiki admins never need to work with a database.

**Non-goals**

- MediaWiki support. It isn't designed to hide individual pages, which player
  groups need.
- Writing our own wiki.
- Moving Documents (§4), plots or encounters into a wiki.
- Copying player notes back to the staff wiki. Staff read them on the player wiki.

**This has failed if** bunnyarchives stops working when a wiki does, or if players
can see a secret because of an easy mistake.

## Approaches considered

| Approach | For | Against |
|---|---|---|
| Build Documents on a wiki | Free editor and history | bunnyarchives breaks when the wiki does. Per-character issuing, permanence and offline check-in still need building. |
| **Optional wikis alongside bunnyarchives (chosen)** | bunnyarchives has no dependency, and we don't write a wiki | Two places to look, so each needs a clear purpose |
| Write our own wiki | One system | Slowest, and it rebuilds something that already exists |

## Overview

```
                    bunnyarchives
        people, sign-in, names, groups, publishing
              |                         |
        reads |                         | writes published pages,
              |                         | sets group access
              v                         v
         STAFF WIKI                PLAYER WIKI
         staff only                published pages (players read only)
                                   player notes
                                   private group pages
```

- The wikis are two separate DokuWiki installs. Each has its own admin and its own
  root login. Neither holds a login to the other.
- Each wiki is switched on separately, and both are off by default **(call)**.
  With both off, bunnyarchives shows no wiki features. Publishing needs both.
- If a wiki is down, publishing to it waits and nothing else in bunnyarchives is
  affected.
- All wiki access goes through one part of bunnyarchives (the seam in §14).

**What goes where:** bunnyarchives keeps Documents, plots and encounters. The wikis
hold free-form, linked pages such as setting information, news and player notes.

## Who can do what

| | Staff wiki | Player wiki: published pages | Player wiki: notes | Player wiki: group pages |
|---|---|---|---|---|
| Players | No access | Read | Read all; write | Group members only: read and write |
| Staff | Read and write | Read | Read | Read |
| Not signed in | No access | No access | No access | No access |

Someone who is both staff and a player (a normal case, see Cross-Cutting
Principles) can also write notes and join groups as a player **(call)**.

## Publishing

### Marking what is public

Staff wrap blocks of a page in markers. A policy setting decides how **unmarked**
text is treated:

- **Secret (default):** only blocks marked public are published.
- **Public:** everything is published except blocks marked secret.

Both markers always work, whichever way the setting is. The Wrap plugin for
DokuWiki provides the blocks.

On the staff wiki, secret and public text have different background colours and
text labels, so the difference doesn't rely on colour alone:

```
+- STAFF WIKI: players can't see this ----------+
|:: Duke Harrow ::::::::::::::::::::::::::::::::|
| +- PUBLIC ----------------------------------+ |
| | Duke Harrow has ruled the north for       | |
| | thirty years.                             | |
| +-------------------------------------------+ |
|:: SECRET: He's a vampire. ::::::::::::::::::::|
+-----------------------------------------------+
```

The markers decide what is published; the colours only show it. The colours must
follow the policy setting. If the staff wiki and bunnyarchives disagree about the
setting, publishing stops.

**Accepted risk (R13):** switching the setting from *secret* to *public* makes every
unmarked secret on the staff wiki publishable at once. Nothing forces pages to be
reviewed again. The preview still shows what each publish would send.

### The publish screen

This is in bunnyarchives. It lists staff pages whose public text has changed since
they were last published:

```
Publish to player wiki                as: [Amy Chen       v]
 [x] Duke Harrow          updated     as: [Captain Voss   v]  [preview]
 [x] Event 12: The Siege  new page    as: [Amy Chen       v]  [preview]
 [x] News                 3 new items as: [Amy Chen       v]  [preview]
 [ ] Northern Trade       BLOCKED: links to a staff-only page
                                             [Publish 3 pages]
```

- **Who:** holders of the `WikiPublisher`† tag. There is no second approver.
- **Preview:** shows exactly what players will see and what changed since last
  time. What was previewed is what gets sent, even if the staff page has been edited
  since; the newer edit then shows up as a new change **(call)**.
- **Results are per page.** One blocked or failed page doesn't hold up the rest,
  and a failed page can be retried **(call)**.

### What blocks a page

- **Broken markers:** one is missing its other half, or public and secret blocks are
  nested **(call)**. The message says where the problem is.
- **Links to pages players don't have.** The link name alone can give something away.
  Links to pages in the same batch are fine **(call)**.
- **Content pulled in from another page** inside a public block, because the preview
  can't vouch for it **(call)**.

A page's own name is visible to players once it is published, so the preview shows
the name too. Images in public blocks are copied across and appear in the preview
**(call)**.

### On the player wiki

- One staff page becomes one player page: its public blocks, in order, with no sign
  that anything was left out.
- **News** is the exception. Staff point several items at one page and they appear
  newest first. Correcting an item later updates it in place **(call)**.
- Players can't edit published pages, so an update never overwrites a player's
  writing.
- **Old versions of published pages are deleted, not just hidden.** DokuWiki keeps
  every old version readable, so otherwise fixing a leaked secret would leave it in
  the page history. Each time an update goes out, our plugin deletes the page's
  earlier versions, their entries in the change log, and any replaced images. This
  can't help if a player already saw the secret.
- **This applies only to published pages on the player wiki.** Player notes, group
  pages and everything on the staff wiki keep their full history, including the staff
  page that a published page came from.
- Staff can take down a published page, which deletes its old versions too **(call)**.

### Names on published pages

The publisher picks a name for the batch, and can change it page by page: their own
real name or an NPC (§13). The page then shows, for example, "By Captain Voss".

The player wiki records every publish under one shared "Staff" account, so players
can't find out who is behind an NPC. bunnyarchives records the real publisher in its
audit trail (§15).

## Players

### Wiki names

- Everyone has a permanent, meaningless wiki ID. Access, groups and email
  subscriptions are tied to it.
- The name people see is separate. Players pick it on first use, either one of their
  characters or another name, and can change it at any time. A name someone else is
  using is refused **(call)**.
- **Signatures and page history both keep the name used at the time.** If a player
  writes as Rowan in May and as Mira in August, the page history shows Rowan for the
  May edit and Mira for the August one. A signature is just text on the page, so it
  never changes. For page history, our plugin records the name with each edit.
- DokuWiki's signature button normally inserts an email address. It is changed to
  name and date only.

### Groups

- Any player can create a group in bunnyarchives and choose its members.
  bunnyarchives then sets the access on the player wiki.
- The creator manages members, and anyone can leave **(call)**.
- Group pages say plainly that staff can read them.

### When an account is deleted

The person can no longer sign in and gets no more email. Their notes stay up, with the
wiki names they were written under, and staff can remove them **(call)**. This differs
from §5, which hides a deleted player's other writing, because notes on a shared wiki
may have been edited or relied on by others.

## Signing in

- Someone signed in to bunnyarchives can follow a link to a wiki and be signed in
  automatically. Going to a wiki directly, they click "Log in with bunnyarchives".
- bunnyarchives acts as the sign-in provider (OAuth 2). The wikis use the existing
  `oauth` and `oauthgeneric` DokuWiki plugins.
- bunnyarchives refuses to sign anyone who isn't staff in to the staff wiki.
- **Bans and deleted accounts:** a new sign-in is refused at once. Someone already
  on a wiki can stay until it re-checks them, which is every 15 minutes by default
  and can be made shorter.
- Each wiki's root login is local to that wiki, so its admin can still get in when
  bunnyarchives is down. Everyone else can't sign in during that time.

## Email

People can still ask DokuWiki to email them when a page changes.

- The wikis never hold real email addresses, only a permanent made-up one per
  person. When an email is about to be sent, the wiki asks bunnyarchives for the
  real address. Changed addresses work immediately, and deleted or banned people get
  nothing.
- Emails sent while bunnyarchives is down are skipped.
- The text is a simple template that each wiki's admin edits on a settings page. The
  default is a notice and a link: "Duke Harrow changed", and where to read it. By
  default it leaves out the changed text, following the rule for refused edits in
  §12.
- DokuWiki already checks that a subscriber can read a page before emailing them.

## Our DokuWiki plugin

One small plugin, installed on both wikis, does what DokuWiki and existing plugins
don't:

- looks up the real email address at sending time
- records the wiki name used for each edit, and shows it in page history
- provides the email template settings
- deletes old versions of published pages when an update goes out
- sets group access when bunnyarchives asks. DokuWiki's own API needs full admin
  rights for this, and bunnyarchives shouldn't hold an admin login **(call)**.
- keeps the staff wiki's colours in step with the policy setting

It has to be checked against each new DokuWiki release.

## Running it

- DokuWiki stores its pages, history and settings as files. Backing up means copying
  its folder, and recovery means putting that copy on a fresh install.
- bunnyarchives uses one account per wiki: read-only on the staff wiki, and limited
  to published pages on the player wiki. Their credentials live in the secret layer
  (§22).
- The two wikis have different colour schemes, and the staff wiki has a permanent
  "STAFF WIKI: players can't see this" banner.

## Test before building

These come from reading the code of DokuWiki and its plugins. Nothing has been run
yet:

1. Local root logins work alongside SSO.
2. An email's address can be swapped just before it is sent.
3. The sign-in re-check locks out a banned person as described.
4. A plugin can delete a published page's old versions, leaving nothing readable and
   not affecting any other page.
5. A plugin can record a name with each edit and show it in page history.
6. The Wrap plugin can show our colours and labels, including for unmarked text.

## Changes to the requirements doc

These still need to go into `incoming-requirements.md`:

- A new **Wikis** section holding the requirements above, which §14 points to.
- **Tag registry (§15):** `WikiPublisher`†, publishing to the player wiki.
- **Policy registry (§22):** staff wiki enabled (off), player wiki enabled (off), and
  how unmarked text is treated (secret or public; default secret).
- **Known & Accepted Risks:** R13, as described above.
- **§23:** a note that wiki pages are outside the content lifecycle. "Only Documents
  reach Issued" and "Issued is immutable forever" don't apply to them.
- **§5:** the exception for a deleted player's wiki notes.

## Left to the builder

Page and folder names on the wikis, marker spelling, how bunnyarchives detects
changed pages, colours, and the exact wording of messages.
