# The online site and the main event laptop (design)

**Date:** 2026-12-27
**Status:** approved on 2026-12-27 (PR #41); not yet built
**Issue:** #40
**Covers:** build steps 1 and 2 in "Build Order for 1.0"

Section numbers (§) refer to
[incoming-requirements.md](../../requirements/incoming-requirements.md).
Points marked **(call)** were filled in while writing this up. They were not
discussed one by one, so check them while reading.

## Why

The campaign needs one place for registration, waivers, characters and event work.
The door also has to keep working when the internet fails. The first real event needs
the online site and the laptop, so they are designed together.

## Goals

- One made-up event can run from sign-up to post-event letters, online and on the laptop.
- The laptop does everything §18 lists, with no internet.
- Nothing that was removed comes back, whether through a sync or a restore.
- One technical volunteer can run it, and a stand-in can rebuild it from written steps.

**Non-goals**

- The build plan, which comes next.
- The design of step 3, including the wikis. [Room for step 3](#room-for-step-3) lists what is
  left open for it.
- Windows and Android. See [After the MVP](#after-the-mvp).
- Bringing in old records. The campaign is new, so there are none.

**This has failed if** the door stops when the internet does, if staff learn to tap past a
security warning, or if only one person can keep it running.

## Limits it must fit

- The MVP is all three build steps, on **Macs and iPhones**.
- The main laptop and its replacement each have the current Python (3.15 today).
- One small server: about $50 a month, never more than $100.
- At most an hour of lost work, and a rebuild by the end of the next day.
- There is one event router and no spare.

## Approaches considered

| Approach | For | Against |
|---|---|---|
| **One Django program with SQLite, on the server and the laptop (chosen)** | One thing to learn, test and restore. Anything built for the site also works on the laptop | SQLite handles one save at a time, so the load test has to prove it is fast enough |
| The same, with PostgreSQL online | Handles many saves at once | Two kinds of database. Everything is tested twice, and a difference might first show at an event |
| CouchDB, with most of the program in the browser | Copying between machines is ready-made. Phones could work without wifi | Its sync doesn't know our rules, so we would still write them. Mostly JavaScript, and personal data on everyone's phone |

If the load test fails even on a bigger server, Django makes a move to PostgreSQL possible,
but not free.

## How it fits together

```
   ONLINE SERVER (AWS, Ohio)               MAIN EVENT LAPTOP (Mac)
   +------------------------+              +------------------------+
   | bunnyarchives          |  <-- sync -> | bunnyarchives          | <-wifi-> phones,
   | database + change log  |   when the   | database + change log  |          tablets
   +------------------------+  internet    +------------------------+
        |            |          is up            |             |
     hourly       removal                    USB stick     personal copies
     backups      list                       every 5 min   (full or light)
     (Oregon)     (Oregon)
```

It is one program with three ways to run:

| Mode | Runs on | Who opens it |
|---|---|---|
| **Site** | The server | Everyone |
| **Laptop** | The main event laptop | People who hold a tag, over wifi |
| **Personal** | One person's own Mac | Only that person, on that Mac |

### Built with

| Part | Choice | Why |
|---|---|---|
| Language | Python 3.15 | It is on the laptops already |
| Web framework | Django 6.1 | Sign-in, forms, database changes and security basics are included. It supports Python 3.15 |
| Database | SQLite with SQLCipher (the `sqlcipher3` package) | One encrypted file, with no database server to run. It is ready-made for Python 3.15 on Mac, Linux and Windows |
| Pages | Built on the server, with a little JavaScript for live parts **(call)** | Works on any phone, and is simple to look after |
| Web server | `uvicorn` in every mode; Caddy in front of it online **(call)** | `uvicorn` can serve encrypted pages by itself on the laptop. Caddy looks after the site's own certificate |
| Printing | Print-ready pages, saved as PDF from the browser **(call)** | PDF programs are hard to install on some computers |
| Payments | Stripe | Players pay on Stripe's own page. The door uses its app or card reader |

- **Nobody maintains a connector between Django and SQLCipher**, so we write a small one. It is
  tried out before anything is built on it.
- Every script, font and image is part of the program. Nothing is loaded from another site,
  because the laptop may have no internet.
- Mac-only features are avoided, so Windows can be added later.

### Main parts

| Part | Holds |
|---|---|
| **Core** | Records, the change log, permissions, policies |
| **People** | Accounts, sign-in, profiles, minors, waivers, bans |
| **Events** | Events, registration, payments, check-in |
| **Characters** | Sheets, the skill list, approval |
| **Writing** | Documents, post-event letters, plots |
| **Running an event** | Activities, schedule, dashboards, closeouts, items and inventory |
| **Laptop** | Set-up, hand-over, sync, the stick, personal copies |
| **Operations** | Email queue, backups, the removal list, alerts |

Other parts use Core. Core uses none of them.

## How records are stored

- **Each kind of record has its own table**, with ordinary columns. Its ID is a random GUID.
- **Every record carries**: when it was made and by whom, a deleted mark, and whether that mark
  came from its parent. That is what lets restoring a parent leave alone a child that was
  deleted separately (§5).
- **Written content also has a Status** (§23). Revising a committed skill or item makes a working
  copy, which replaces the original when it is committed.
- **Uploaded files are kept in a second encrypted database file (call)**, so they get the same
  encryption and backups as everything else, and the main one stays small. Unencrypted copies are
  never written to disk, even for a moment: an upload is held in memory. The site's logo isn't kept
  in that second file: it is in the main encrypted database, with the server settings (#94).
  - A file is its bytes, their size and their hash, and is never changed. It isn't a record: what
    names it is one, in the main database. Reading a file checks it against its size and hash. The
    bytes are in a table of their own, so that the daily job never reads them.
  - The two databases can't be written in one transaction, so **the file is kept first, and then the
    record that names it**. A failure between the two leaves a file that nothing uses.
  - A daily job forgets a file once it **has been seen unused for over a day**, so that a copy of the
    main database made just before it stopped being used still finds it in the other one.
  - Backups copy the main database first and then the file one, and hold both. A restore puts both
    back. An update copies the main one only: **changes to the file database may only ever add**, so
    an older version can go on using it.
  - A lost file database is never replaced by an empty one while any file is in use, or, on a site
    that is set up, while nothing can tell whether one is.
  - A backup that lacks a file in use, or holds a damaged one, doesn't count as good. Someone at the
    server can give that one file up for good (`accept_lost_file`); it is noted as lost, and no
    longer counts against a backup.
  - A request with a large body takes one of two places, and is refused if neither is free. It is
    large if it says it is over 2 MB, or, saying no size, once more than that has arrived.
- Times are stored in UTC and shown in the campaign's time zone, chosen at install **(call)**.
- Money is stored in whole cents.

### The change log

**Every save goes through one piece of code**, which updates the record and adds a line to the
change log together. Neither can happen without the other. An automated test fails if any part of
the program saves another way.

Each line holds:

| Field | Used for |
|---|---|
| Its own random ID | Applying it only once, however often it is sent |
| Who did it, and whether in root mode | Audit, and putting a refused edit in the right person's name |
| When it was made, and when it was received | "Most recent wins" for statuses (§12) |
| Where it was made | Telling the site from a laptop |
| Which record, and which part of it | Conflicts between edits to the same section or field |
| The version it was based on | First-one-in-wins for written content |
| Before and after | Audit, undo, and showing a refused edit |
| Which action it belongs to | Applying everything from one click together, or none of it |

So one log serves as the audit trail, the list of things to sync, and the source for refused edits.

- **The version of a section or field is the ID of the last change to it.** An edit based on an
  older version is refused and kept as *Awaiting Merge* (§12), with the complete text submitted.
- **Each kind of record declares** its parts, whether each part is *content* or *state* (§12), and
  whether it belongs to an event.
- **Credentials never go in the log.** It says only that a password or authenticator changed.
- **A personal-data purge logs field names only.** Medical values are marked, so that only
  medical-tag holders see them.
- **If audit logging is turned off (P12)**, the line is still written, because sync needs it. It is
  deleted once synced, unless §15 says that kind of action is always logged **(call)**.
- **Root actions go into a table of their own as well.** The database refuses to change or delete
  its rows.

### Tags, Roles and permissions

- **Tags are a fixed list in the code**, matching the registry in §15.
- **Roles are records.** Each one lists its tags.
- **Giving someone a Role or tag creates a grant**: who, what, given by whom and when, and later
  removed by whom and when. Old grants are kept, so the program can work out what someone was
  allowed to do at a past moment. Sync needs that.
- **A person's tags** are the ones in their Roles plus the ones given directly.
- **One function answers every permission question**: may this person do this to this record? It
  also returns the reason. The Forbidden page, "what permissions are relevant here?" and the
  access-change warning all use it.
- **Default access is in the code.** A campaign's changes to it are records. The screens for making
  those changes, and the AND rule they bring in, come in step 3. The function has room for them
  from the start.
- **No rule means no access.** An automated test lists every page and fails if one never asks.

### Deleting and purging

- Deleting sets a mark. Ordinary lists leave marked records out unless they are asked for.
- Seven days after an account is deleted, a daily job empties the personal-data fields listed in §5.
- Deletions, purges, bans, and removed tags and Roles also go on the
  [removal list](#the-removal-list).

## Signing in

### Online

- **Email and password.** Passwords are stored as Argon2id hashes, which are slow to guess.
  They must be at least 12 characters, and common ones are refused **(call)**.
- **Holders of root, `TagAdmin` or the medical tag also enter a code** from an authenticator app.
  Each code works once.
- **Someone newly given one of those tags sets up the app at their next page.** Until then the
  new tag does nothing.
- The secret behind the codes is encrypted with its own key, separate from the database's.
- **Repeated failures cause a lock**: five wrong tries stop that account from that internet address
  for 15 minutes **(call)**. Counting both means a stranger can't lock a Director out from
  somewhere else.
- **Sign-up and password reset answer the same way** whether or not the email is known.
- Sign-ins last 28 days online and 24 hours on the laptop. A ban, a deletion or a
  temporary password ends them at once. Tags are checked on every page, so losing one takes
  effect at once too.
- **Root mode** asks for the password again, changes the look of every page, and ends after an
  hour without activity.

### On the laptop

- **Staff use the same email, password and authenticator app.** The laptop holds the hashes and
  code secrets of tag holders only, so no other player can sign in.
- **The codes need no internet, but they do need the right time.** Hand-over is refused if the
  laptop's clock is more than 30 seconds off the server's. The staff page shows the laptop's clock,
  so anyone can compare it with a phone **(call)**.
- **There is no "forgot password" email.** Someone with `AccountManager` sets a temporary password,
  within the limits in §15.
- **An authenticator can be reset on the laptop by a root holder.** Like a password, the reset works
  only there and is dropped at hand-back.
- If a password was changed both online and on the laptop, the laptop uses the later one until
  hand-back **(call)**.

## Reaching the laptop over wifi

This is the riskiest part, and **it is not proven**. On 2026-12-27 an iPhone saved a check-in on a
page served from a Mac, but with internet on and a warning tapped past. Both parts below are
[tested](#tests-before-building) before any laptop code is written.

```
 phone --wifi--> event router --cable--> main laptop
                 "event.<site address> is the laptop"
```

The router belongs to the campaign. It must allow custom address entries and a fixed address for
the laptop. If the venue has internet, it plugs into this router. The settings are written down,
and a copy of them is kept with the restore steps.

### No security warning

- **The laptop has a real web address**, `event.<site address>`, with a normal certificate from
  Let's Encrypt.
- **The server gets the certificate, not the laptop.** Let's Encrypt checks the address through a
  DNS record, so the laptop doesn't have to be reachable from the internet. The laptop receives
  the certificate and its key when it syncs.
- **A daily job renews it** once a third of its life is left, and tells both volunteers if that
  fails. Let's Encrypt is [shortening certificates](https://letsencrypt.org/2025/12/02/from-90-to-45.html)
  to 64 days in February 2027 and 45 days in February 2028, so nothing may assume a fixed number.
- **Hand-over needs a certificate that lasts until 14 days after the event.** If it doesn't, the
  server renews it on the spot.
- **The router sends the address to the laptop**, which works without internet. The public record
  also points to the laptop's local address, for phones that ignore the router's answer while the
  internet is up **(call)**.

**If this can't be made to work:** the door uses the laptop's own screen, plus campaign-owned
devices set up in advance to trust a certificate of our own. Personal phones aren't used, and
nobody is told to continue past a warning.

### Staying connected without internet

- **Phones check for internet by loading a known page.** The router sends the names used for that
  check to the laptop, which gives the answer the phone expects. Apple doesn't promise that this
  will keep working, so it is tested again after big iPhone updates.

**If phones still leave the wifi:**

1. Staff turn off mobile data while on the event wifi. A printed card at the door shows how.
2. If that isn't enough, the door uses laptops or wifi-only tablets, which have no mobile data to
   switch to. **Bring at least two such devices to every event.**

**If the router dies**, the door carries on using the laptop's own screen, and paper.

## The main laptop, start to finish

```
 set up --> hand over --> event runs --> hand back --> clean up
 (online)   (online)      syncs when     (online)      wipe stick, remove
                          internet is up               personal data
```

### Setting up

1. Install the program from the written steps.
2. Someone with `EventHost` and the medical tag signs in to the site and approves this laptop. It
   gets its own key for talking to the site.
3. Choose an **event passphrase**. The program suggests five random words **(call)**, because a
   stolen stick could be guessed at for as long as someone likes. The event lead and both medical
   holders know it.
4. The laptop downloads its data.

The passphrase unlocks a random key, and that key opens the database. It is typed in each time
the program starts. If everyone forgets it, the event is taken back online.

**What the laptop holds:**

- the event, its registrations, waiver status, planned documents and prepare-lists
- profiles, medical data and characters of everyone registered, staff included
- sign-in details of tag holders, all Roles and grants, and the ban list
- all plots and activities from every event, with comments and closeouts
- the skill list, items, inventory and policies
- the staff wiki export, once the wikis exist

No link sent by email still works on the laptop: whatever makes its copy of the database ends them
all there, with `people.links.end_all`, as a restore does.

**What stays online (call):** waiver scans, except those waiting for review; post-event letters;
the audit trail from before hand-over; donor details; and contact and medical details of anyone not
at the event. Characters of people who aren't at the event are included without contact details,
because old plots mention them.

### Handing over

It needs `EventHost`, and is refused unless all of these are true:

- the stick holds a checked copy less than 10 minutes old
- the certificate lasts long enough
- the clock is right
- the laptop runs the same version of the program as the site
- a full sync has just finished

The event is then read-only online, under a banner that says where it is being run and since when.
**Online registration and payment stay open**, and new ones reach the laptop at each sync.

**While an event is handed over, the site isn't updated to a version that changes how data is
stored (call).** Otherwise the laptop could no longer sync.

### Who is in charge

- **Each hand-over creates an "in charge" token**, a random ID that points to the token before it.
  Restoring from the stick, taking the event back online and handing back each create a new one
  the same way.
- **The site accepts event changes only from the newest token.** A new token is accepted only if it
  points to the one the site has now.

| What happens | Result |
|---|---|
| A replacement laptop syncs | Its token points to the old laptop's, so it takes over |
| The old laptop turns up afterwards | Its token is no longer the newest, so its unsynced changes go on the refused list |
| The event was taken back online, and then a replacement syncs | The site's token is newer, so the replacement's changes go on the refused list |
| Two replacements are made from one stick | The first to sync wins, and the other's changes go on the refused list |

### Syncing

The laptop tries every minute while it can reach the site **(call)**.

1. **Send up.** The laptop sends log lines that the site hasn't confirmed, tags and Roles first,
   then everything else in order. The site applies each action completely or not at all.
2. **Check.** For each change, the site asks whether that person was allowed to make it **when they
   made it**, using grants from both places.
3. **Send down.** The site sends every record the laptop should hold that has changed since last time.
   This includes deletions and purges, and everything about people who have just registered.

- **A section or field with unsent changes on the laptop isn't overwritten** by what comes down. It is
  settled at the next sync.
- **Removals made on the laptop** go on the [removal list](#the-removal-list) when they reach the site.
- **An interrupted sync just runs again.** Changes that have already been applied are recognised by
  their ID and skipped.
- **Content and state follow §12.** Refused edits become *Awaiting Merge* records in the author's
  name.
- **A change made without permission goes on the refused list.** Someone who may make that change can
  approve the whole list in one step, online **(call)**.
- **If a Role or tag was given in one place and removed in the other**, it stays removed until
  someone who may grant it chooses. The rest of the sync carries on.
- **If removals together leave too few root holders**, none of those is applied until a root holder
  chooses.
- **Accounts made on the laptop** are matched by email. If there is no match, one is created, and the
  person is emailed to choose a password.
- **Passwords and authenticator secrets are never sent up.**
- Emails written on the laptop are sent by the site once they reach it.
- If the two clocks have drifted apart, the sync says so. Times aren't corrected in 1.0.

### The USB stick

- **Every 5 minutes the laptop writes a complete encrypted copy**, opens it to check it, and only
  then removes older ones. It keeps the last three, plus one for each hour of the event **(call)**.
- **The stick also holds** the program with everything it needs, the certificate and the restore
  steps. Nothing has to be downloaded.
- **If a copy fails or the stick is missing**, every staff page shows a banner.

**Restoring onto another Mac:**

1. Plug in the stick and start the installer on it. The Mac needs only Python 3.15.
2. Enter the event passphrase.
3. Someone with `EventHost` and the medical tag signs in, with an authenticator code.
4. Move the network cable over, and give the new Mac the laptop's fixed address.
5. Plug in a new stick, or carry on with this one.

At most 5 minutes of work is lost, plus the time since the last good copy if copies were failing.

### Handing back and cleaning up

- **Hand-back needs `EventHost`, the internet and a full sync.** It lists the personal copies that
  haven't been sent in, then makes the event live online.
- Passwords and authenticator resets made on the laptop are dropped, the laptop becomes read-only,
  and the stick is wiped.
- **P24 days after the event, medical data and contact details are removed**, including from the
  laptop's own change log. This needs no internet. Work that hasn't synced is kept, with a warning.

**Taking an event back online without the laptop** needs `EventHost`. A warning shows when the
laptop last synced, and says that anything later will be missing.

## Personal copies

There are two kinds. Both need `OfflineCopy`, and both accept only activity comments and closeout
writeups.

| | Full copy | Light copy |
|---|---|---|
| **For** | Holders of the medical tag | Everyone else |
| **What it is** | bunnyarchives installed on their own Mac | One locked file that opens in a browser |
| **Holds** | What the person may see, medical details included | Plots, activities, schedule and severe-allergy flags. No emails or phone numbers |
| **After the event** | Deletes medical and contact details by itself | Refuses to open. The data is still inside, locked, until the person deletes the file (R19) |
| **Works on** | Macs | Laptops with a current browser. Tested on Macs only; it should also work on Windows |

- **A medical-tag holder can choose the light copy instead (call).** A medical holder (§5) without a Mac
  relies on the main laptop and the printed medical sheet until Windows is supported.
- **Each copy opens with the person's own passphrase**, and shows when it was made.
- **Severe-allergy flags are in both.** Missing an allergy out of wifi range is worse than a locked
  file left behind.
- **In the light copy**, drafts are kept in the browser, locked. *Save* writes a new locked file with
  the notes inside, so clearing the browser doesn't lose saved work.
- **Sending notes in:** the person signs in to the main laptop, or to the site after hand-back. The
  full copy then sends its notes, and a light copy is uploaded as a file. Each note has its own ID, so
  sending a copy twice is safe.
- The light copy uses the encryption built into browsers. Whether that works for a file opened from
  disk is [tested first](#tests-before-building).

## Hosting

- **AWS, in us-east-2 (Ohio)**: one server with 4 GB of memory (`t4g.medium`). It suits a
  Boston-based game.
- **The server gets its keys from AWS Systems Manager Parameter Store**, AWS's encrypted store for
  settings. It is the "or equivalent" of Secrets Manager that §22 allows, and costs nothing at this
  size. The server has its own AWS identity, so no AWS password is stored on it.
- **A second copy of every key is in the two volunteers' shared password manager (call)**, and in the
  backup region.
- **A setup script builds the server** from nothing. Updating it is one command, which makes a backup
  first **(call)**.
- **Email goes through Amazon SES.** Permission to send is requested in both regions in advance.
- **Alerts go to both volunteers** if the site stops answering, or if 90 minutes pass without a good
  backup.

**Why not something cheaper?** Amazon Lightsail would save about $9 a month, but an AWS key would
have to be stored on the server, and moving to a bigger size takes more steps.

### Monthly cost

Server, disk and address prices are from AWS's public price list on 2026-12-27. The rest are
estimates.

| Item | Cost |
|---|---|
| Server, `t4g.medium` ($0.0336 an hour) | $24.53 |
| Disk, 60 GB | $4.80 |
| Public address | $3.65 |
| Backups in us-west-2, including copying | about $3 |
| Web address, uptime check, email | about $3 |
| **Total** | **about $40** |

Doubling the server's memory brings this to about $65. Stripe's fees are separate, as §20 says.

## Backups and restoring

- **Backups go to us-west-2 (Oregon), using `restic`**, which encrypts before sending.
- **Each day starts a new set**: one full copy, then hourly copies of what changed. A damaged file can
  therefore spoil one day at most.
- **AWS locks every file for 30 days**, in the mode that even the account owner can't undo. Files are
  deleted automatically after that.
- **They hold** both database files and the server's settings. The wikis' folders are added in step 3.
- **A backup is a consistent copy** of the encrypted file, made while saving is paused for a moment.
  SQLite's own backup feature encrypts everything afresh, so every hourly copy would be full size.

### The removal list

- **It is separate from the database.** Each removal is written straight to storage in us-west-2 as
  its own small file, with IDs only: what was removed, from whom, when, and which change did it.
- **It covers** deletions, purges, bans, and removals of tags and Roles. Step 3 adds the wiki kinds.
- **Password and authenticator changes are on it too.** A restore could otherwise bring back an old,
  stolen password.
- **If the storage can't be reached**, the removal still takes effect. The entry waits, is retried,
  and both volunteers are told.
- Entries are kept for good **(call)**. They hold no names or content.

### Restoring the site

1. Run the setup script, in Ohio or Oregon.
2. Restore the latest good backup. **The site stays closed to everyone but root.**
3. Repeat every entry on the removal list that the restored database has no record of. Someone whose
   password or authenticator changed since the backup has to set it up again.
4. End all sign-ins.
5. Fetch payments from Stripe that the restored database doesn't know about.
6. If an event is handed over, the laptop sends its changes again from the point the site has.
7. Check the result against the written list, then open the site.

The stand-in practises this in Oregon before the site opens, and once a year after that. The practice
server costs about a dollar if it is deleted the same day.

## Payments and email

- **Players pay on Stripe's page.** Stripe tells the site when a payment succeeds. An hourly check
  catches any message that was missed **(call)**.
- The site keeps Stripe's reference, the amount, the date and what it was for.
- If Stripe is down, people still register and stay unpaid.
- **Every email goes into a queue** and is sent from there. If sending fails, it is retried, and staff
  can see what is waiting.
- Stripe stays in test mode until the site opens.

## Build order

Each piece is meant to be one pull request. The plan may split one that turns out too big. Every piece
includes its own automated tests.

### Trials first

These are throwaway, and nothing from them is kept.

- **T1.** The laptop's address and certificate, over the router, with no security warning.
- **T2.** An iPhone stays on the wifi with no internet.
- **T3.** Django with SQLCipher: saving, database changes, and a backup made while in use, on a Mac and
  on the server's type of Linux.
- **T4.** `restic` with locked files in AWS, using the lock mode that can still be undone.
- **T5.** A locked file opens from disk in Safari, Chrome and Firefox on a Mac, and can save a new copy.

### Step 1: one event, online

| # | Piece | Needs |
|---|---|---|
| 1 | Empty project, automated tests on Mac and Linux, encrypted database | T3 |
| 2 | Records, the change log and the single way to save | 1 |
| 3 | Refused edits and *Awaiting Merge* | 2 |
| 4 | Accounts, sign-in and lock-out | 2 |
| 5 | Tags, Roles and the permission function | 4 |
| 6 | Authenticator codes, root mode and the root log | 5 |
| 7 | Screens for tags and Roles, with the access-change warning | 5 |
| 8 | Policies, server settings, the setup wizard and Bootstrap Lock | 6 |
| 9 | Server setup script, updates and keys | 1 |
| 10 | Hourly backups and alerts | 9, T4 |
| 11 | The removal list, and restoring from written steps | 5, 10 |
| 12 | Email queue, confirming an email address, forgotten passwords | 4, 9 |
| 13 | Profiles and medical data | 5 |
| 14 | Minors and guardian consent | 13 |
| 15 | Bans, blocked addresses and approving new accounts | 5, 12 |
| 16 | Deleting, purging and restoring accounts | 11, 13 |
| 17 | Events | 5 |
| 18 | Registration, its states, capacity and the waitlist | 13, 17 |
| 19 | Paying online with Stripe | 18 |
| 20 | Recording refunds and credits; cancelling an event | 19 |
| 21 | Uploading and accepting waivers | 14, 18 |
| 22 | Status (§23) and the skill list | 5 |
| 23 | Characters, approval and printing | 22 |
| 24 | Documents and issuing them | 22, 23 |
| 25 | Check-in, attendance and door payments | 19, 21, 24 |
| 26 | Paper forms, the door list and the medical sheet | 15, 25 |
| 27 | Post-event letters | 25 |
| 28 | Pre-event reports and the audit trail page | 25 |
| 29 | Load test with 100 people at once | 28 |

**Left for step 3 (call where not already agreed):** season passes, the community fund, transfers,
paying for someone else, the player list, the character wizard, complex skill prerequisites, and
screens for changing default access.

### Step 2a: laptop core

| # | Piece | Needs |
|---|---|---|
| 30 | Laptop mode, set-up, the passphrase and the certificate | 25, **T1, T2** |
| 31 | The smallest full cycle: hand over, check in, sync, hand back | 30 |
| 32 | The stick, and restoring onto another Mac | 31 |
| | **Stop here until 31 and 32 have passed on two real Macs and an iPhone** | |
| 33 | Everything else the door needs, in both directions | 32 |
| 34 | Checking permissions at sync, and the refused list | 33 |
| 35 | Changing tags, accounts and passwords on site | 34 |
| 36 | Taking an event back, and an old laptop turning up | 32, 34 |
| 37 | Cleaning up after the event | 33 |

### Step 2b: the rest of §18

Each piece works online and on the laptop from the start.

| # | Piece | Needs |
|---|---|---|
| 38 | Plots | 34 |
| 39 | Activities, Runs and Spaces | 38 |
| 40 | Phases, start times and rescheduling | 39 |
| 41 | Cast Groups and assignments | 40 |
| 42 | Alerts and the live-event dashboard | 41 |
| 43 | Staff status, and locking the dashboard | 42 |
| 44 | Clash warnings | 41 |
| 45 | Comments and working notes | 39 |
| 46 | Items and collections | 39 |
| 47 | Inventory, and warnings when two Runs need the same things | 44, 46 |
| 48 | Activity closeouts | 45, 47 |
| 49 | Event closeouts | 48 |
| 50 | Printing encounters, and the encounter reports | 41 |
| 51 | Full personal copies | 37, 48 |
| 52 | Light personal copies | 51, **T5** |

## Testing

### Tests before building

| Test | Passes when | Before | If it fails |
|---|---|---|---|
| **T1** No warning | An iPhone opens the laptop's address with the router's internet unplugged and sees no warning. Repeat with iCloud Private Relay on | 30 | Laptop screen and campaign-owned devices at the door |
| **T2** No internet | An iPhone with mobile data **on** stays on the wifi for 30 minutes, through locking and unlocking, and saves a check-in at the end | 30 | Turn off mobile data; then wifi-only devices |
| **T3** Encrypted database | It works on both systems, and the file can't be read without the key | 1 | Ordinary SQLite, relying on the computer's own disk encryption. The stick would then need another way to be encrypted, so stop and ask |
| **T4** Locked backups | A set can be restored, and its files can't be deleted | 10 | Upload plain encrypted copies without `restic` |
| **T5** Light copy | It opens, saves a new copy and refuses to open after its date, in all three browsers | 52 | Only the browsers that pass are supported |

**T1 and T2 come before any laptop code.** T2 has been put off for now. It doesn't hold up this design
or step 1.

### Along the way

- **The full cycle and the stick restore are pieces 31 and 32.** §18 asked for them before planning
  step 2, but they can't be tried until something exists to try.
- **Automated sync tests** cover interruption at every point, sending everything twice, two laptops
  claiming one event, and every row of the "in charge" table.
- **Every permission is tested both ways**: allowed with the tag, refused without it.

### Before the site opens to real people

1. A made-up event runs from sign-up to closeout, with part of it offline.
2. The load test passes.
3. The stand-in restores the site in Oregon from the written steps alone.
4. The main laptop is restored from the stick by someone who didn't build it.

## After the MVP

**Windows.** Each package has a Windows version today. Still to do: run the automated tests on Windows;
write the installer; and test the Windows firewall, sleep settings, T1, T2, and restoring from the stick.
Until then the main laptop, its replacement and full copies must be Macs.

**Android.** Repeat T1 and T2. Android checks for internet in its own way, so passing on an iPhone
proves nothing about it. Until then, staff with Android phones may be able to use the laptop, but
nobody should count on it.

## Room for step 3

- **Wikis:** people can be given a wiki ID and name later. The removal list accepts new kinds. Backups
  take extra folders. Hand-over already has a place for the nightly export and says when it is missing.
  The server has to run DokuWiki as well, so check its memory again then.
- **Meals:** a registration payment can cover more than one thing.
- **Permission settings:** the permission function already gives reasons and accepts a campaign's own
  rules.

## What this changes in the requirements

Changed in the same pull request:

- **§18:** no spare router; two kinds of personal copy; Macs only for now; and the full cycle and stick
  restore are tested as the first laptop pieces.
- **Accepted risks:** R19, the light copy that can't delete its own data.
- **Build order:** what steps 1 and 2 contain, and that 1.0 is built for Macs and iPhones first.

## Left to the builder

Screen layout and wording, names of tables and files, how often dashboards refresh, how the log is
compressed, the exact router model, and the tools used for automated tests and the load test.
