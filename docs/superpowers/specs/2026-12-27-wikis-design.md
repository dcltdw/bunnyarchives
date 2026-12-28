# Staff and player wikis (design)

**Date:** 2026-12-27
**Status:** approved 2026-12-27, then revised after two design reviews; not yet built
**Issues:** #10, #16, #18, #31
**Requirements:** §25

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
- If a wiki is down, nothing else in bunnyarchives is affected. Every change meant for
  that wiki waits and is retried, **removals first**. It shows as "not yet applied"
  until the wiki confirms it.
- The wikis are online only. An event with no internet uses the nightly export of the
  staff wiki described in [At an event](#at-an-event).
- All wiki access goes through one part of bunnyarchives (the seam in §25).

**What goes where:** bunnyarchives keeps Documents, plots and encounters. The wikis
hold free-form, linked pages such as setting information and player notes.

## Who can do what

| | Staff wiki | Player wiki: published pages | Player wiki: notes | Player wiki: group pages |
|---|---|---|---|---|
| Players who have attended an event | No access | Read | Read all; write | Group members only: read and write |
| Players who haven't attended yet | No access | Read | No access | No access |
| Staff | Read and write | Read | Read | Read |
| Not signed in | No access | No access | No access | No access |

- **"Attended" means the same as in §7**: staff have marked the person as having
  attended at least one event. Without this rule, anyone could register just to read
  player notes, which §7 prevents for the player list.
- **Staff** means holders of the `Staff` tag (§15). Someone who is both staff and a
  player (a normal case, see Cross-Cutting Principles) can also write notes and join
  groups as a player **(call)**.
- **Attending as staff counts as attending** (§9) **(call)**.
- **A minor (§5) needs a guardian's recorded consent** before choosing a wiki name,
  writing notes, or creating or joining a group.
- **Removing pages:** any staff member can take down a published page. Removing player
  notes and group pages needs its own tag; see [Moderation](#moderation).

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

There is one spelling for each marker. The markers decide what is published; the
colours only show it. The colours must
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

 PLAYERS CAN STILL SEE TEXT YOU REMOVED
 [ ] Old Mill             Bob, 2 days ago   as: [Amy Chen     v]  [take down]

 [ ] Duke Harrow          Amy, 1 hour ago   as: [Captain Voss v]  updated
 [ ] Event 12: The Siege  Amy, today        as: [Amy Chen     v]  new page
     Northern Trade       BLOCKED: links to a staff-only page
                                          [Preview selected]  [Publish]
```

- **Who:** holders of the `WikiPublisher`† tag. There is no second approver.
- **Nothing starts ticked.** Each row shows who last edited the page and when, so a
  publisher can spot someone else's unfinished work.
- **Preview:** shows exactly what players will see and what changed since last time.
  **Publish stays off until the publisher has viewed the preview of every ticked
  page.** The previews are one continuous scroll, so a large batch stays quick. What
  was previewed is what gets sent, even if the staff page has been edited since; the
  newer edit then shows up as a new change **(call)**.
- **Pages where public text was removed come first.** Marking a leaked paragraph
  secret changes only the staff wiki. Players keep seeing it until someone publishes
  or takes the page down, so the screen says so.
- **Results are per page.** One blocked or failed page doesn't hold up the rest,
  and a failed page can be retried **(call)**. The exception is links: a page that
  links to another page in the batch is sent after it, and is held back if that page
  fails.

### What blocks a page

- **Broken markers:** one is missing its other half, or public and secret blocks are
  nested **(call)**. The message says where the problem is.
- **Unknown block names.** A misspelt marker such as `secert` would otherwise be
  published as ordinary text. Ordinary layout blocks, such as boxes and centred text,
  are on an allowed list.
- **Links to pages players don't have.** The link name alone can give something away.
  This includes full web addresses that point to the staff wiki. Links to pages in the
  same batch are fine **(call)**.
- **Content pulled in from another page**, in text that would be published, because the
  preview can't vouch for it **(call)**.
- **Attached files other than images and PDFs**, in text that would be published
  **(call)**.

A block never stops a page from being taken down.

### Page addresses

A published page's address is a short phrase plus a random ID, for example
`https://gamedomain.org/wiki/gilded-lantern-<guid>`. The phrase lets a person see which
page they are on. The random ID means nobody can guess the address of another page.

- The publisher chooses the phrase the first time a page is published. **Players can
  see it, so it must not give anything away.** The preview shows the phrase and the
  page title.
- The address stays the same when the page is updated, so links keep working
  **(call)**. Links between published pages are changed to use these addresses.
- The address is not a lock. The access rules above still apply to anyone who has it.

### Images and PDFs

- Images and PDFs in text that would be published are copied across. Images appear in
  the preview **(call)**, and PDFs can be opened from it.
- Each copy gets a random name, because a file name can give away a secret.
- Hidden details inside an image, such as captions, dates and location, are removed.
- **PDFs are published exactly as they are.** They can hold hidden details, such as the
  author's name, and bunnyarchives doesn't check or remove them. The preview says so.
  The checks for links and pulled-in content don't look inside PDFs either, so a PDF can
  carry a link to a staff wiki page. **Accepted risk (R15):** checking a PDF is the
  publisher's responsibility.
- After each publish or take-down, images and PDFs that no published page uses are
  deleted from the player wiki, including DokuWiki's stored old copies.

### On the player wiki

- One staff page becomes one player page: its public blocks, in order, with no sign
  that anything was left out.
- Players can't edit published pages, so an update never overwrites a player's
  writing.
- **Old versions of published pages are deleted, not just hidden.** DokuWiki keeps
  every old version readable, so otherwise fixing a leaked secret would leave it in
  the page history. Each time an update goes out, the page's earlier versions and
  their entries in the change log are deleted. This can't help if a player already saw
  the secret.
- **A publish counts as done only when the wiki confirms that no old versions are
  left.** This is a separate step after saving, and it can be repeated safely. If our
  plugin is missing or the step fails, the page shows as failed.
- **This applies only to published pages on the player wiki.** Player notes and group
  pages keep their history unless a moderator removes it. Everything on the staff wiki
  keeps its full history, including the staff page that a published page came from.
- **Any staff member can take down a published page**, from bunnyarchives. This deletes
  its old versions too, and lists any published pages that still link to it.
- Each staff page has a "See what players see" link, which opens that page's status in
  bunnyarchives.

### Names on published pages

The publisher picks a name for the batch, and can change it page by page: their own
real name or an NPC (§6). The page then shows, for example, "By Captain Voss".

If a page was last published under an NPC's name, that name stays selected when it is
updated. Replacing it with a real name asks for confirmation first, because the change
could hint at who is behind the NPC.

The player wiki records every publish under one shared "Staff" account, so players
can't find out who is behind an NPC. bunnyarchives records the real publisher in its
audit trail (§15).

## Players

### Wiki names

- Everyone has a permanent random wiki ID (a GUID), which is never reused. Access,
  groups and email subscriptions are tied to it. **Players never see it**, because it
  would link all the names one person has used.
- The name people see is separate. Players pick it on first use, either one of their
  characters or another name, and can change it at any time. bunnyarchives sends the
  new name to the wiki, where it shows within about 15 minutes.
- **A used name is never given to someone else**, even after its owner changes it. Its
  first owner can take it back. "Staff" is refused too, and so is any NPC or other
  person's name already shown as the author of a published page. NPC names that haven't
  been shown are not refused, because that would tell a player that a secret NPC exists.
- If a player picks a character name they have hidden from the player list (§7), they
  are warned that it can identify them.
- **Page history shows a person's current wiki name; signatures keep the old one.** If a
  player signs as Rowan in May and becomes Mira in August, the history of the May edit
  then shows Mira, beside a signature that says Rowan. **So changing a name doesn't hide
  who wrote earlier notes**, and the name-change screen says so. Recording the name used
  for each edit is a later phase.
- **Holders of `WikiModerator`† can reset someone's wiki name**, for example when it is
  another player's character or a staff member's real name. The person then picks a new
  one.
- DokuWiki's signature button normally inserts an email address. It is changed to
  name and date only.

### Groups

- **People join by invitation.** Any player who has attended an event can create a group
  in bunnyarchives and invite others. Nobody is added until they accept.
- **There are two ways to invite someone:**
  - *An invite link*, which works for one person. It works for everyone, including
    people who are hidden.
  - *A search by wiki name.* It shows the wiki name and nothing else. It gives the same
    answer for "hidden", "hasn't attended yet" and "no such person".
- **Each player has two separate settings**: "show me in the player list" (§7), and "let
  people find me when inviting to a group". The second is on by default **(call)**. For
  a minor it is off until a guardian consents, recorded as in §5.
- Someone who hasn't attended an event can accept an invitation, but sees the group's
  pages only after their first event **(call)**.
- The creator manages members, and anyone can leave **(call)**. If the creator leaves,
  is banned or deletes their account, the longest-standing member takes over. When the
  last member leaves, the group closes. Its pages stay readable by staff, and a moderator
  can remove them **(call)**.
- **Each person can have only a few invitations open at once** **(call)**, and holders of
  `WikiModerator`† can cancel any invitation. Otherwise an offensive group name could be
  sent to someone again and again.
- **A group page's address** is a phrase chosen by the creator plus a random ID, as for
  published pages. Group names don't appear in the wiki's page index, so members open
  their groups from bunnyarchives.
- **Group pages say plainly: "Staff can read this, including staff who also play."**

### Moderation

- **Holders of `WikiModerator`† can remove player notes and group pages**, either whole
  pages or single old versions. This is for safety and privacy, for example when
  someone has posted another person's address.
- **Removal is permanent and includes the page's history.** Deleting a page in DokuWiki
  itself leaves its old text readable. Our plugin does the removal on request from
  bunnyarchives, so moderators don't need to be able to edit players' writing.
- bunnyarchives records who removed what, when and why, but not the removed text.
- **Every player wiki page shows how to contact at least two named people**, so there is
  always someone who isn't involved in the problem. The player wiki can't be switched on
  until two are named **(call)**.

### When an account is deleted

The person can no longer sign in and gets no more email. Their notes stay up under their
last wiki name, and a moderator can remove them, history included
**(call)**. This differs from §5, which hides a deleted player's other writing, because
notes on a shared wiki may have been edited or relied on by others.

## Signing in

- Someone signed in to bunnyarchives can follow a link to a wiki and be signed in
  automatically. Going to a wiki directly, they click "Log in with bunnyarchives".
- bunnyarchives acts as the sign-in provider (OAuth 2). The wikis use the existing
  `oauth` and `oauthgeneric` DokuWiki plugins.
- **Every sign-in, every re-check and every email lookup asks bunnyarchives the same
  question: may this person use this wiki now, and with which groups?** bunnyarchives
  answers with the complete list of groups each time, and the wiki replaces its old
  list.
- **So losing access works the same way for everyone**: a ban, a deleted account, leaving
  the staff, or leaving a group. A new sign-in is refused at once. Someone already on a
  wiki keeps their access until it re-checks them, which is every 15 minutes by default
  and can be made shorter (P32). Changes made on the main event laptop wait for its next
  sync first (§18).
- **People can't have a separate wiki password.** The wikis' own password, token,
  registration and profile pages are switched off. Otherwise someone could save a
  password, be banned, and sign back in with it.
- Each wiki's root login is local to that wiki, so its admin can still get in when
  bunnyarchives is down. **Two named people hold it for each wiki**, and it is changed
  whenever one of them leaves. It can read every private group and edit published pages,
  and what it does is not in the audit trail (§15).
- **bunnyarchives compares each published page with what it last sent**, and tells
  publishers if they differ. That shows when someone has changed a page directly.
- **If bunnyarchives is down, nobody else can sign in, and people already on a wiki are
  signed out at their next re-check.** DokuWiki saves drafts as people type, so most
  unsaved writing should still be there when they return.

### Required DokuWiki settings

Found by reading the code of DokuWiki and its plugins; see
[Test before building](#test-before-building).

| Setting | Value | Why |
|---|---|---|
| `disableactions` | `profile,profile_delete,authtoken,resendpwd,register` | Stops people creating a separate password or token |
| `mailEnforcement` | the domain used for the made-up addresses | A second lock: refuses password sign-in for those accounts. Root and the bunnyarchives accounts use another domain |
| `register-on-auth` (oauth) | on | Lets a person's first sign-in create their wiki account |
| `overwrite-groups` (oauth) | on | Lets the wiki remove groups; by default it only adds them |
| `singleService` (oauth) | empty | Turning it on would also lock out the local root login |
| `needs-state` (oauthgeneric) | on | Stops someone being tricked into signing in as another person |
| `sneaky_index` | on | Keeps group names out of the page index |
| `showuseras` | `username` (the person's name) | The default shows the wiki ID |

- The `oauth` plugin must be the 2026-10-29 version or later. Until shortly before it,
  someone who knew a user's address could sign in as them.
- bunnyarchives must refuse with an error status. If it answers "200 OK" with some other
  page, such as a maintenance notice, the wiki crashes instead of refusing.

## Email

People can still ask DokuWiki to email them when a page changes.

- The wikis never hold real email addresses, only a permanent made-up one per person,
  built from their random wiki ID. When an email is about to be sent, the wiki asks
  bunnyarchives for the real address. Changed addresses work immediately.
- **bunnyarchives gives the address only if that person may use that wiki now.** Deleted
  people, banned people and former staff get nothing from it.
- Emails sent while bunnyarchives is down are skipped.
- The text is a simple template that each wiki's admin edits on a settings page. The
  default is a notice and a link: "Duke Harrow changed", and where to read it. By
  default it leaves out the changed text, following the rule for refused edits in
  §12.
- DokuWiki already checks that a subscriber can read a page before emailing them.

## At an event

- **Every night the staff wiki's pages are exported as plain files**, and the main event
  laptop (§18) carries the latest export, so staff can look up setting information without
  internet. The files show the text as typed, not as DokuWiki would display it. Personal
  offline copies don't include it.
- Only staff can open it. It is encrypted like the rest of the laptop's data.
- If the staff wiki is off or the export failed, hand-over still works and says that the
  wiki part is missing or out of date.
- Publishing, notes and groups need the internet. Tag changes made on the main laptop reach
  the wikis after the next sync.

## Our DokuWiki plugin

One plugin, installed on both wikis, does what DokuWiki and existing plugins don't.

**For publishing**
- reads a staff page with DokuWiki's own parser, and returns its public text, links,
  images, PDFs and any errors. A home-made reader could disagree with DokuWiki about
  where a secret block ends, and publish part of it
- shows a preview of unsaved text as the player wiki would display it
- deletes old versions of published pages, and unused images and PDFs, when asked, and
  reports how many are left
- keeps the staff wiki's colours in step with the policy setting

**For people**
- looks up the real email address at sending time
- receives name changes from bunnyarchives
- refuses every sign-in except root after a restore, until bunnyarchives confirms that the
  wiki is up to date
- sets group access when bunnyarchives asks. DokuWiki's own API needs full admin
  rights for this, and bunnyarchives shouldn't hold an admin login **(call)**
- permanently removes notes, group pages or single versions when a moderator asks

**For the admin**
- provides the email template settings

It has to be checked against each new DokuWiki release. **So every DokuWiki security
update waits for a volunteer to re-check it. Accepted risk (R18).**

## Running it

- DokuWiki stores its pages, history and settings as files. Backing up means copying
  its folder, on the same schedule as the rest of the site (§20).
- **Treat wiki backups as secrets.** They hold sign-in keys and password hashes.
- bunnyarchives uses one account per wiki: read-only on the staff wiki, and limited
  to published pages on the player wiki. Their credentials live in the secret layer
  (§22).
- **Each wiki also holds two credentials of its own** in its settings files: one for
  sign-in and one for the email lookup. DokuWiki can't read them from the secret layer,
  so §22 lists them as exceptions.
- **Someone must install security updates** for DokuWiki and its plugins, on both wikis.
- The two wikis have different colour schemes, and the staff wiki has a permanent
  "STAFF WIKI: players can't see this" banner.

### Restoring a wiki from a backup

A backup can hold text that has since been taken down, and access that has since been
removed. So:

1. Put the copy on a fresh install. **The wiki refuses every sign-in except root until
   bunnyarchives confirms that it is up to date**, so nobody has to remember to close it.
2. Replace the wiki's sign-in key, so old sign-ins stop working.
3. In bunnyarchives, choose **Resync**. It sends the current groups and names. On the
   player wiki it also sends every published page again, and repeats **every take-down and
   moderator removal ever made**, so nobody has to know the date of the backup.
4. bunnyarchives checks the result and opens the wiki.

If bunnyarchives was restored as well, its own removals and page updates are repeated
first (§5).

bunnyarchives keeps the exact text last published for each page so that it can do this.
Notes that players wrote after the backup was made are lost.

## Test before building

These come from reading the code of DokuWiki and its plugins. **Nothing has been run
yet.** Test them on a throwaway install, with the settings above:

1. A normal sign-in through `oauth` and `oauthgeneric` works on the current DokuWiki.
2. Local root logins work alongside it.
3. A banned person is locked out at the re-check, including one with a saved password,
   token or old cookie.
4. Someone who leaves the staff or a group loses that access at the re-check.
5. When bunnyarchives is down, people are signed out as described, and their drafts
   survive.
6. An email's address can be swapped just before it is sent.
7. A plugin can delete a published page's old versions, and unused images and PDFs,
   leaving nothing readable and not affecting any other page. Repeating it is safe, and
   the number left is reported correctly.
8. A changed name reaches the wiki and shows in page history. The wiki ID shows nowhere.
9. DokuWiki's parser can pick out public and secret blocks, including nested and misspelt
   ones, and unsaved text can be previewed.
10. The Wrap plugin can show our colours and labels, including for unmarked text.
11. Group names don't show to people outside the group.
12. A restored backup refuses sign-ins until a resync has brought it up to date.
13. A plugin can take over sending email, so the wiki hands each message to bunnyarchives
    and never sees a real address. **If this works, it replaces the address lookup**
    described under [Email](#email). A wiki that has been broken into could then no longer
    collect everyone's address, and would need no mail settings of its own.
14. Each wiki's root login can require a second sign-in step.

## Left to the builder

Folder names on the wikis, marker spelling, how bunnyarchives detects changed pages,
colours, and the exact wording of messages.
