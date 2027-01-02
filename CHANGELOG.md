# Changelog

Notable changes to bunnyarchives, in the format of
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). This project
follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html); while
the major version is `0`, breaking changes arrive in minor bumps.

Entries land under `[Unreleased]` in the same PR as the change they
record; the release PR renames that section to the version it ships and
starts a fresh one.

## [Unreleased]

### Added

- **Email addresses are confirmed.** Once the site can send email, an account that staff make
  can't be signed in to until the link sent to its address has been opened, the temporary
  password typed there and the button pressed. Accounts made before that, and by the setup wizard,
  count as confirmed. Until it is, someone with `AccountManager` can correct a mistyped address.
  Where the site can't send the link, `sudo bunny manage reset_sign_in` has `--confirm-email`.
- **Safe sign-up.** Signing up now makes no account until the emailed link is opened and the
  chosen password typed, says the same whether or not the address has an account, and is limited
  for each internet address and email address. The sign-up page stays closed until the site can
  send email. Keep the **New player registration enabled** policy off until the site is open to
  players. The secrets in emailed links are kept out of the server's logs. Run `sudo bunny
  update` as usual; on your own computer, run `python manage.py migrate`.
- **Documents**, in the **Campaign** menu: in-game letters and rumours, as text, a PDF of up to
  20 MB, or both. Staff write them, a `Committer` commits them, and a `DocumentIssuer` issues them
  to characters, whose players can read them from then on, without any email. One can be taken back
  from a character, or replaced: everyone who had the old one has the new one in its place. An
  issued document is never changed, and a `DocumentDeleter` can delete it. A file sent to a
  document is read only from signed-in staff or a holder of root, and the web server takes in no
  more than its first 64 KB before that is checked. Everyone opening the same PDF at once shares
  one copy of it in the server's memory. Run `sudo bunny update` as usual; on your own computer,
  run `python manage.py migrate`.
- A second encrypted database, for uploaded files, so that the main one stays small:
  `bunnyarchives-files.sqlite3`, beside it. Backups hold
  both and a restore puts both back; a backup from before still restores. A file that isn't as it
  was uploaded, or that the site uses and hasn't got, keeps a backup from counting as good; once
  nobody can get it back, `sudo bunny manage accept_lost_file <id>` gives it up. A file is deleted
  once nothing has used it for a day. The one address that will take a file, 20 MB at most, is let
  through; everything else is still 2 MB at most, and the server deals with no more than two large
  uploads at once. Run `sudo bunny update` as usual, which makes the new database; on your own
  computer, run `python manage.py migrate`.
- Characters in play. A player makes an approved character **active**, one at a time, retires it
  and brings it back. A `CharacterApprover` can retire one too: the player is emailed, and then
  only an approver brings it back. Staff make **NPCs**, listed under **NPCs** in the **Campaign**
  menu, move them to any standing and hand them to other staff. Only staff see an NPC. The root
  log keeps no value of a character, its skills or its staff notes. **Print this sheet** gives a
  sheet for paper, with the next event's date or another you choose, and never the staff notes. A
  new policy, **Character-print extra fields**, adds pronouns, background, goals or open notes to it.
- Character sheets. **Characters** in the **Campaign** menu lists your characters, and for staff
  everyone's. A sheet holds the character's name and pronouns, skills, background, goals and open
  notes, beside the player's name from the account, and staff notes on a page that only staff
  have. The root log holds neither their text nor a value naming the character. You pick its
  skills from the list, up to the **Skill cap**; staff with `CustomSkillCreator` give custom
  ones. The player submits the character, and a
  `CharacterApprover` approves it or says what to change, with an email to the player either way.
  Once approved, its skills are locked for the player, and one picked later locks when they are
  checked in to play at an event, which is a later piece. Four new policies: **Skill cap**,
  **Speculative PC cap**, **Players can change skills once picked** and **Custom skills count
  toward the skill cap**. Run `sudo bunny update` as usual; on your own computer, run
  `python manage.py migrate`.
- Skills. **Skills** in the **Campaign** menu is the campaign's skill list. Anyone signed in sees
  the skills a player may pick, with what each is and whether it needs preparation. With
  `CatalogEditor` you add them, one at a time or a list of up to 200 names at once; custom
  skills, which players can't pick or see, take `CustomSkillCreator` instead. A new skill is a
  Draft only you see until you share it, and `Committer` brings it into use, several at once if
  you like. A committed skill is revised in a working copy, and stays as it was until the copy is
  committed. If a skill changes while you are being asked about committing or deleting it, you
  are shown it again and asked again. Deleted skills can be put back with
  `DeletedContentReader`. Run `sudo bunny update` as usual; on your own computer, run
  `python manage.py migrate`.
- Events. **Events** in a new **Campaign** menu lists those coming up and those past, for anyone
  signed in. With `EventCreator` you add one (name, start, end, place, a short description and a
  capacity), change it, publish it and, while it is still a Draft, delete it. Players see an event
  only once it is published, and never its capacity; staff see Drafts and the capacity too. Times
  are typed and shown in the campaign's time zone. If someone else changes the same box while you
  have the form open, yours is kept under **My edits awaiting merge** and theirs stays. Run
  `sudo bunny update` as usual; on your own computer, run `python manage.py migrate`.
- An email queue. Nothing the site does needs email yet, apart from telling someone that an edit
  of theirs wasn't saved; approvals of characters and forgotten passwords will. Emails wait in a queue that the server works through each minute, and **Email** in the
  **Site** menu shows staff who each is for, what kind it is and how long it has waited. Reading
  one takes a new tag, `EmailReader`, and links that let someone in are shown to nobody. The
  **Roles** screen says the tag is new and suggested for the Director Role: an update never
  changes your Roles. Nothing is sent until there is an address on **Server settings** and the
  server is set to send, which also needs a permission it doesn't have yet (issue #141), so for
  now everything waits. What has waited more than 3 days by then is not sent. An email is deleted
  30 days after it is sent or given up on, and a removed person's emails go with them. A restored
  backup doesn't send what was waiting in it. Run `sudo bunny update` as usual; on your own
  computer, run `python manage.py migrate`.
- A logo of your own. **Logo** on **Server settings** uploads a PNG, JPEG or WebP picture smaller
  than 2 MB, shown at the top of every page in place of the default one, to visitors who aren't
  signed in too. Only a fresh, small copy is kept, in the database, with hidden details such as
  where a photo was taken dropped. It needs a new package, Pillow, which `sudo bunny update`
  installs; on your own computer, install the packages again and run `python manage.py migrate`.
- A form over 2 MB, such as a photo straight from a phone, is now refused with the reason in
  plain words instead of an empty page, with or without a web server in front. Nothing sent to the
  site is written to an unencrypted file on the way.
- Ready-made colours. **Colours** on **Server settings** picks the set that every page is drawn
  with: **Plain**, black and white, or **Library**, dark wood, parchment and amber, each in light
  or dark as the visitor's device asks. Plain is used until you choose.
- Going back to an earlier time, for when the newest backups already hold the damage.
  `python3 -m deploy.backups_as_of`, run in AWS CloudShell with your own sign-in, copies the
  backups as they were at a chosen time, up to 30 days ago, into a new folder of the backups
  bucket, and `sudo bunny restore --from NAME` restores from it. It shows what it will copy and
  asks first, as the copy can't be removed for 30 days; it removes nothing, and a copy that stops
  part way is not restored from. Removals made since that time are still carried out, ones made by
  mistake too. `docs/running/restore.md` says more.
- A guard for the backups. A server writes nothing to storage that holds backups it neither made
  nor restored from, so that a server built again, empty or set up as new, can't put its backups
  ahead of the real ones. It says what it found and how to go on: restore them, after which
  backups carry on by themselves, or confirm with `sudo bunny backup --confirm`, which asks for
  typed words. Nothing confirms by itself. A server that is already backing up carries on after
  `sudo bunny update` with nothing to do. Once a backup has been turned down,
  `sudo bunny status` says why and what to run. `docs/running/server.md` says more.
- Restoring. `sudo bunny restore` puts the newest good backup back, moving the database that was
  there aside, removes again whatever the removal list says was removed since, signs everyone out,
  and starts the site closed to all but root mode. `sudo bunny open` lets everyone back in. A
  damaged backup is passed over, and said; one that can't be fetched or listed is tried again, and
  an older one is used only after a separate typed word. A restore that is cut off keeps the site
  stopped until it is run again. The databases that restores set aside are deleted after 30 days,
  like backups. What was removed again is also kept in a file for root, and
  `sudo bunny manage who_is <id>` says who an id is, deleted or not. No backup is made while the
  site is closed. A removal that can't be repeated keeps the site closed until it is put right, or
  skipped by its ID after a typed confirmation (`sudo bunny manage repeat_removals --skip <ID>`). A
  server already built gets all this with `sudo bunny update`. `docs/running/restore.md` says how,
  including a practice restore in Oregon that writes nothing. Before anything is removed, it says
  how many removals the backup lacks, by kind, lists them, in a file for root too, and has the
  number typed, as a server that has been broken into could add to the list; `sudo bunny open` asks
  the same about anything that has come onto the list since. No restore is begun while the removal
  list can't be read.
- The removal list, so that restoring a backup can't bring back what was removed. Deletions,
  purges of personal data (a reset authenticator app among them), Roles and tags taken away from
  people, tags taken out of a Role, and changed passwords are added to the removals bucket as they
  are saved, as IDs only, where nothing can delete them. One that can't be sent takes effect all
  the same, and is sent by the minute until it gets there; a new alert,
  `bunnyarchives-removals-waiting`, emails 25 to 30 minutes after a removal that is still waiting.
  On a server already built the list starts by itself with `sudo bunny update`, and alerts already
  on need their stack updated: `docs/running/server.md` says how. Removals made before this version
  aren't on the list.
- Alerts by email. Both volunteers are told when the site doesn't answer for 3 minutes, when the
  last good backup is more than 90 minutes old, when the certificate has less than 14 days left,
  or when less than 15% of the disk is free, and again when it is over. The server measures the
  last three every 5 minutes and sends them to AWS, and a figure that stops arriving counts as
  bad, so a dead server can't look healthy. A practice server sends nothing.
  `deploy/aws/alerts.yaml` is a new stack, and `deploy/aws/server.yaml` now lets the server send
  its figures. A server already built starts measuring with `sudo bunny update`; its stack then
  has to be updated, and the alerts stack made. `docs/running/server.md` says how, what each
  alert means, and to check once a month whether the server needs a restart.
- Hourly backups. The server sends the database, still encrypted, with the settings file and the
  `Caddyfile`, to the backups bucket, a new set each day, where nobody can remove them for 30
  days. A backup counts as good only once it is listed, and the first of each day only once the
  day before's can be fetched and opened. Nothing is backed up until the site has been set up,
  so that a server built again doesn't store its empty database. On a server already built they
  start by themselves with `sudo bunny update`. After that `bunny update` also makes one first,
  `sudo bunny backup` makes one by hand, and `sudo bunny status` says when the last good one
  was. `docs/running/server.md` says what to do.
- The server's install script, `deploy/install.sh`, and `bunny`, which updates it, runs the
  site's commands and says how it is. An update copies the database first, and if the new version
  fails, or the update is cut off by a power cut or otherwise, the old version and the data are
  put back before the site can start again. A version older than the database is refused.
  `docs/running/server.md` says how to use it.
- The server in AWS: `deploy/aws/storage.yaml` (backups that nobody can remove for 30 days, and
  the list of removals, where entries can be added, but the bucket's policy lets nobody write
  over or delete one) and
  `deploy/aws/server.yaml`, each with a stack policy. The server has no stored password or key,
  opens only ports 80 and 443, and installs the site at its first start. `deploy/make_keys.py`
  makes the keys and stores them in both regions, and the server fetches them into memory at each
  start, and tries again every five minutes if it couldn't. "Set up AWS" in
  `docs/running/server.md` says how, with the steps for a web address registered at Pair Domains
  whose DNS records are at Cloudflare.
- A fourth key, `backup`, in the key file. `python -m bunnyarchives.keys add-missing <path>`
  adds it to an older file.
- `docs/requirements/incoming-requirements.md`: the running requirements
  doc, imported as captured and then updated with the first round of
  clarifications (tags-first access model, capacity/waitlists, refunds,
  character approval and advancement, data deletion, offline scope).
- `docs/superpowers/specs/2026-12-27-wikis-design.md`: design for optional
  staff and player wikis (DokuWiki), covering publishing between them,
  player groups, and single sign-on. Revised after a second review:
  moderators can reset wiki names and cancel invitations, minors need
  guardian consent, a restored wiki stays closed until it is up to date,
  and a nightly export replaces the offline copy. The News page and
  per-edit wiki names move to a later phase.

- `docs/superpowers/specs/2026-12-27-site-and-laptop-design.md`: design for
  the online site and the main event laptop (build steps 1 and 2): what
  they are built with, storage, sign-in, sync, the backup stick, hosting
  and cost, the order to build in, and what to test first.
- `docs/superpowers/plans/2026-12-28-foundations.md`: the first build plan.
  It covers the trial of Django with an encrypted database (T3) and pieces 1
  to 8 of the design: the change log, accounts, tags and Roles, root mode,
  and the setup wizard.
- The first program code: a Django site with an empty front page, a database
  that is encrypted (SQLCipher) with a key from a key file only its owner can
  read, and automated tests. The README says how to run it.
- A change log. Every change to a record is made by one function, which writes
  a line saying who changed what, when and from what to what, in the same step
  as the change itself. Passwords and other secrets are never written into the
  log, and an edit to text that someone else has changed in the meantime is
  refused. Trying to save any other way is refused too.
- Deleting, restoring and purging. Deleting only marks a record, and whatever
  belongs to it, so it can be restored; anything deleted separately stays
  deleted. Purging empties chosen fields, such as personal details, and the
  log records only which ones. When changes arrive out of order, the status or
  deletion made last wins, and the late one is still logged. A change dated more
  than 30 seconds in the future is refused.
- *Awaiting Merge*. When an edit is refused because someone else changed the
  same thing first, none of it is applied, and everything the person typed is
  kept for them, except passwords and other secrets. Each piece can be compared
  line by line with what is stored now, and marked as dealt with.
- Accounts, and signing in with an email and password. Passwords are stored as
  Argon2id hashes. Five wrong tries stop that account from that internet address
  for 15 minutes, and the page answers the same way whether or not the email has
  an account. A sign-in lasts 28 days, and ends at once when the password changes
  or the account is deleted. Developers make an account with
  `manage.py dev_person`. A development database made before this has to be
  deleted and made again.
- Signing up and changing a password. A new password needs at least 12
  characters and may not be a common one. The sign-up page is closed for now.
  When open, it answers the same way whether or not the email already has an
  account, and does not sign anyone in. A name with control characters, with
  characters that turn the direction of writing round, or with nothing to see
  is refused. Changing a password takes the current one, keeps you signed in
  where you are and signs you out everywhere else; if the password was changed
  elsewhere in the meantime, the change is not made. Someone with a temporary
  password has to choose their own, different one before they can use any other
  page.
- The site's pages may only send forms to the site itself.
- Tags, Roles and grants. The 39 tags are a fixed list, and the nine default
  Roles can be added and each put back as it was. A campaign's own Roles can't
  include root, and no two can have names that differ only in capitals, in how
  many spaces and what kind are between words, or in hidden characters such as a
  zero-width space. Names can still look alike in other ways, such as with
  letters from another alphabet. A line or paragraph separator in a name is now
  refused, for accounts as for Roles.
  Who gave or took away a Role or tag, and when, is kept, so the program can
  work out what someone held at a past moment. Root is given and taken away only
  from root mode or by the program itself. No action can lower the number of
  people who hold it below 2, or raise it above 4. There are no pages for any of
  this yet, and nothing adds the default Roles until the setup wizard does.
- Permissions. One function decides who may do what, and where there is no rule
  nobody may. Every page has to ask it, and a page that doesn't is refused. Tags
  are read afresh for every page. A refusal says what the page takes and which
  tags you hold, and each page has a "Why can I see this?" panel at its foot.
  Someone who isn't signed in is sent to sign in, and brought back.
- "My edits awaiting merge": a list of your own, and a page for each that shows
  it line by line, with a button to settle it. What is stored now is shown beside
  it only if you may read that record; medical and contact details each need a
  rule of their own. No kind of record has any of these rules yet, so for now only
  your own text shows.
- Authenticator codes. Holders of root, `TagAdmin` or `MedicalReader` also enter
  a six-digit code from an authenticator app each time they sign in. Someone newly
  given one of those tags sets up the app at their next page, from a QR code or a
  key typed by hand. Until the code is entered those tags do nothing, and no other
  page can be used, except to change a temporary password. Each code works once,
  and one sent a second time says so without counting as a wrong try.
  Five wrong passwords or codes from one address, or ten wrong codes for one
  account from anywhere, stop further tries for 15 minutes. The secret behind the
  codes is encrypted with its own key. An app can be reset or removed only
  from root mode or by the program. A reset also forgets the account's wrong
  tries. An existing development database needs the packages installed again and
  `manage.py migrate`.
- Root mode. A root holder switches it on by giving their password again, and a
  wrong one counts towards the sign-in lock. While it is on, they may do
  anything that has a permission rule, every page carries a banner and a
  "[Root mode]" title, and deleted records stay out of sight. It belongs to that
  one sign-in, and ends when they leave it, sign out or sign in again, after an
  hour without activity, when the machine's clock is put back, or when they lose
  the root tag, even if they get it back before their next page. A page still
  loading, or a password or code still being checked, no longer brings back root
  mode or a sign-in that has ended. A sign-out that arrives just after another
  request has moved the sign-in to a new session key can still be lost. The "not
  found" and failed form check pages now look like the others.
- The root log. Every change made in root mode, and each start and end of root
  mode, is written to it in the same step as the change. That includes whatever
  is saved in another name while answering a request in root mode, and the entry
  says in whose. Each entry keeps when it was written, and when and where the
  change was made. The database
  refuses to change or delete its entries. Values of passwords and of medical and contact
  details are left out of it, though the part is named. It is read with the
  `RootLogReader` tag or in root mode, 50 entries at a time. Someone else's edit
  awaiting merge, seen in root mode, is no longer called yours. An existing
  development database needs `manage.py migrate`.
- Screens for Roles and for people's access, for holders of `TagAdmin` and for
  root mode. Roles can be added, changed, deleted and, for the nine that ship,
  put back as they were. A person can be given Roles and single tags, have them
  taken away, and have all staff access removed at once. Root is offered only in
  root mode. Every change first shows who gains and who loses which tags, with
  losses marked in words, and is saved only when confirmed, within 10 minutes and
  only if no Role or grant has changed since. A Role form sent after someone else
  changed the same part is kept as *Awaiting Merge*, and its comparison now shows
  what the Role holds. A confirmation makes its change once, and pressed again
  says that it was saved. Someone who takes these screens away from themselves is
  told that the change was saved.
- A second send of the same form within a few seconds, as from a double click,
  is ignored on every page, by the one script of our own that the site loads. A
  double click on **Switch to root mode** or on **Continue** after a code no
  longer signs you out. On a warning about access, the script also ignores the
  button for the first second, so that the second click of a double click can't
  save what has not been read. Forms work without it.
- Accounts set up by staff. Holders of `Staff` have a **People** page with everyone's
  name and email address, and now see a stored email address when comparing an edit
  awaiting merge. Holders of `AccountManager` add an account for someone else, or set a
  temporary password, which is shown once and has to be changed at the next sign-in.
  Setting one signs that person out everywhere. Only root mode can set one for someone
  who holds root or `TagAdmin`, or could get either back through a deleted Role or tag,
  and nobody can set one for their own account or a deleted one. The same root-mode rule
  covers someone who holds `MedicalReader`, or could get it back, and has not set up an
  authenticator app, as whoever knew their password could set one up. A warning about access
  says when someone gaining root, `TagAdmin` or `MedicalReader` still has a temporary
  password, and names anyone gaining one whose stored password changed while it was on screen.
  The site's script takes a temporary password off its page as you leave it.
- Signing up and changing a password ask for the new password twice, and nothing
  changes if the two differ.
- Policies, on a screen for holders of `PolicyAdmin` and for root mode: required
  waivers, audit logging, audit retention, the limits on how many hold root, the
  current rulebook edition and new player registration, which is off. A value that
  isn't allowed is refused with the reason, and new root limits must suit whoever holds
  root at the time. Every change is logged, even with logging off. An edit of a policy
  that someone else has changed since is kept as *Awaiting Merge*. Apart from opening a
  new site, nothing asks for waivers or the rulebook edition yet, and registration
  should stay off on a real site until it is open to players.
- Server settings, for holders of `OpsAdmin` and for root mode: the site's name,
  shown on every page, and the time zone that pages show times in. Times say which
  zone they are in, in the hour the clocks go back too. The zones offered are those
  the machine knows, and UTC.
- `manage.py tidy`. It deletes change log lines older than the retention period,
  and those written while audit logging was off unless they are always logged.
  Lines written while it was on are kept for the whole period. It also clears
  run-out sign-ins and old sign-in counts, and never touches the root log. Age is
  counted back from today or from the newest line, whichever is earlier, and a
  line goes only if those written before it are that old too. That guards only in
  part against a wrong clock. It works a batch at a time. Nothing runs it by itself yet. Deleting,
  restoring and purging an account are now always logged. An existing development
  database needs `manage.py migrate`.
- The setup wizard and the Bootstrap Lock. A new site is closed: only the wizard, signing in and the
  screens needed to set it up are open, every page says what is missing, and sign-up stays closed.
  It opens once enough people hold root and have set up their authenticator app, a required waiver
  is defined and the rulebook edition is set, and never closes again. `manage.py start_setup` prints
  a code that opens the wizard: it works once, for 24 hours, five wrong tries lock it, and only a
  hash of it is stored. The wizard adds the default Roles, sets the site's name, time zone, root
  limits, rulebook edition and waivers, and makes the root holders' accounts, showing each temporary
  password once. A button on each of its pages closes the wizard on that browser. Its answers can be
  written in advance in a file named by `BUNNY_SETUP_FILE` (`docs/setup-file.example.toml`). An
  existing development database is closed after `manage.py migrate` until it is set up; the README
  says how.
- The program refuses to start with `BUNNY_DEBUG` on if `BUNNY_HOSTS` has a public web address.
  This computer, addresses on your own network, names ending `.local` or `.localhost` and a
  one-word machine name are still allowed.

- The warning about access now says when someone who would gain root, `TagAdmin` or
  `MedicalReader` has no authenticator app, as whoever knows that account's password could set
  one up and get the access. If an app is set up or reset while the warning is on screen, its
  button saves nothing and the warning is shown again.

- The change log line saying that someone's password was set by another person, a command or the
  setup wizard is now always kept, with audit logging off too, both for an existing account and
  for one made with a password. It holds no password or hash. People's changes to their own
  passwords are cleared like other things.
- Resetting someone's sign-in, for someone who has lost their authenticator app, or has none and is
  about to be given more access. It removes the app, sets a temporary password, signs them out
  everywhere and forgets their wrong tries, all in one step. It is on **People** in root mode, and
  as `manage.py reset_sign_in <email>` on the server; the password is shown once. Nobody can reset
  their own on the page. The warning about access links to it for someone with no authenticator
  app, or, outside root mode, says to ask a root holder.
- `docs/superpowers/plans/2026-12-29-server-and-backups.md`: the second build
  plan. It covers the server, hourly backups, alerts, the removal list and
  restoring (pieces 9 to 11), and fixes left from the first plan's review.
- The site works behind the Caddy web server. `deploy/serve.sh` and `deploy/Caddyfile` run it
  there, so that forms are accepted over `https` and the lock on signing in counts each visitor's
  own address, not the web server's. Caddy refuses anything over 2 MB, takes in a whole form before
  passing it on so that slow ones don't shut others out, and gives a visitor 2 minutes to send one.
  Browsers are told to use only `https` for 30 days.
- `/up/`, a page that needs no sign-in, says whether the site is running and can read its database.
- `BUNNY_DATABASE_MUST_EXIST=1`: the program never makes a new database, so a wrong or emptied
  folder is an error rather than a new, empty site.
- `deploy/versions.env` pins Caddy to a version and a checksum, and the tests on GitHub run it.

### Fixed

- The restore and server guides now warn, before an update made while something on the site is
  damaged or lost, that it removes older copies of the database kept on the server, perhaps one
  from before the damage. They give the commands to set the copies aside first, and to delete
  what was set aside, which nothing does by itself: within the usual 30 days, unless the site is
  still closed after a restore or its database is damaged, when whoever writes the program is
  asked first.
- The daily tidy no longer deletes old copies of the database while the database in use is
  damaged, when they may be the only good data left. Before deleting any, it checks the database;
  if the check fails or can't be run, every copy is kept, and `sudo bunny tidy` and the log of the
  daily one say what was kept and who to tell. Every copy is kept too while the site is closed
  after a restore: once it is opened with `sudo bunny open`, the next tidy deletes those past
  their 30 days. `bunny`'s usage message now lists `tidy`, and the
  guide says that `tidy` is the one command not run through `bunny manage`.
- A change made on the server now counts even if what it replaces was saved while the server's
  clock was ahead. Before, once the clock was corrected, such a password couldn't be changed, access
  given meanwhile couldn't be taken away, and deleting such an account silently did nothing. The
  change is dated just after what it replaces, so the history can show a date later than the real
  one. Changes that carry their own time, as a laptop's will, follow the old rules.
- The README starts the site with `python -m uvicorn`, as a plain `uvicorn` can run another
  Python's copy, which doesn't have the site's packages.
- Wrong passwords and codes typed while the server's clock was ahead stop counting once the clock is
  corrected, so they no longer lock anyone out until that date. A try counts for nothing when it is
  dated more than a minute ahead, and `tidy` clears it.
- Several programs opening a new database at the same moment no longer get "database is locked".

### Changed

- A password you choose, at sign-up or on **Change password**, now has 12 to 72 characters, and one
  that is easy to guess is refused, as is one built from your name or email address. Years and the
  site's name don't count towards its strength. Passwords chosen before keep working, longer ones
  included. One more package is needed: run
  `sudo bunny update` as usual; on your own computer, run
  `python -m pip install --require-hashes --only-binary=:all: -r requirements.txt`.
- The top of each page has a picture, a painting of a rabbit in a library, and its links are in
  menus: **People** and **Site**, and one under your name for what is your own, with **Sign out**.
  Nobody sees a link they didn't see before, or loses one. The menus need no JavaScript. Pages are
  wider, using 95% of the window, and colours are black and white with green links in dark and blue
  ones in light. The front page's heading is now **Welcome**.
- The copies of the database that updates and installs keep on the server, in
  `/var/lib/bunnyarchives/before-update`, are now deleted 30 days after they were made, so that
  what has been purged since doesn't stay there. No more than the last three are kept, as before.
  What a copy that was cut off left there goes at the same age. `sudo bunny manage tidy` is now
  refused, as it didn't check the server's clock first: use `sudo bunny tidy`.
- Where the warning about access suggests resetting someone's sign-in, it now says there is no need
  to do it again if you have already reset it and they have told you they chose their own password.
- A new database file, and the files SQLite keeps beside it, can be read only by their owner.
  They were encrypted before, and still are.

- `docs/superpowers/specs/2026-12-27-site-and-laptop-design.md`: backups copy
  the encrypted file directly, so that hourly ones stay small. The removal
  list goes by its own records, not by change log lines, which are cleared.
- `docs/superpowers/specs/2026-12-27-site-and-laptop-design.md`: marked as
  approved.
- `docs/requirements/incoming-requirements.md`: changes that follow from the
  site and laptop design. 1.0 is built for Macs and iPhones, with Windows and
  Android later. There is no spare router. Personal offline copies come in
  two kinds, full and light (R19). Build step 2 includes everything in §18.
- `docs/requirements/incoming-requirements.md`: now holds the content of
  the former `incoming-requirements.final.md` — the last checkpoint
  (`20260901T045556`), which resolved the registry defaults, settled P22
  as item print formats, and made class and tier optional attributes. Its
  disaster-recovery header, which asked to be deleted once merged back
  into the running doc, has been removed.
- `docs/requirements/incoming-requirements.md`: the combined open/deferred
  list is now two sections, Open Items and Explicitly Deferred to Later
  Phases. Open Items also gathers unresolved questions from §3, §15, and
  §22. Wikis move from deferred to a stated requirement (§14): 1.0 ships
  with a staff and a player DokuWiki, which a campaign can leave off.
- `docs/requirements/incoming-requirements.md`: medical information and
  event day. The severe-allergy flag now covers food allergies and is
  visible to all event staff; other medical data has rules for who sees
  it, who takes it offline and when it is removed. Offline work now runs
  from one main event laptop that staff reach over local wifi, with
  personal copies limited to comments and closeouts (§18). For statuses
  and check-ins, the most recent action wins even if it syncs late.
- `docs/requirements/incoming-requirements.md`: the main event laptop
  (§18). It backs up to a USB stick, syncs by itself, and owns everything
  about an event until hand-back; an event can be taken back online
  without it. The live spare, account merging and clock correction are
  gone. The build order has three steps, and the first real event needs
  the first two.
- `docs/requirements/incoming-requirements.md`: accounts, permissions
  and the audit log. "Staff" and "Director" are now defined, powerful
  actions such as banning and deleting accounts have their own tags, and
  a restored account comes back without staff powers. The audit log is
  kept for 3 years by default, never stores passwords, and always records
  the most sensitive actions (§15).
- `docs/requirements/incoming-requirements.md`: permission rules (§15).
  Each tag gates only its own action, one table lists what staff can do by
  default, and holders of root, `TagAdmin` or the medical tag need a second
  sign-in step. New tags cover reading post-event letters, closing events,
  entering paper forms and the kitchen. Per-field permissions move to a
  later phase.
- `docs/superpowers/specs/2026-12-27-wikis-design.md`: fixes from the
  design review. Player notes open only after a person's first event,
  groups work by invitation, moderators can permanently remove notes, and
  publishers must view a preview before sending. Adds the DokuWiki
  settings, restore steps and tests the design depends on.
- `docs/requirements/incoming-requirements.md`: registration, waivers and
  minors (§3, §5, §7). Registration has named states and players can
  cancel. A waiver lasts until a new version is required, and is void once
  its account is deleted. Sign-up asks whether someone is under 18.
- `docs/requirements/incoming-requirements.md`: a new Wikis section (§25)
  states what the staff and player wikis must do, with matching tags
  (`WikiPublisher`, `WikiModerator`), policies (P26 to P29) and accepted
  risks (R13, R15).
- `docs/requirements/incoming-requirements.md`: the door and check-in.
  Letters can be planned before an event and handed over at check-in, the
  person who issues one can undo it, and a vouched payment is confirmed by
  someone else. Door staff check paper forms against the ban list and
  report severe allergies at once (§4, §8, §9, §11).
- `docs/requirements/incoming-requirements.md`: events, payments and
  corrections. Each showing of an activity has its own start time and
  status, statuses are Scheduled, Called, Started, Finished and Deferred,
  and card details never reach bunnyarchives. Adds a build order, and
  corrects wrong section references.
- `docs/requirements/incoming-requirements.md`: showings and smaller
  fixes. Closeout counts, inventory needs, clash checks and messages work
  for an activity shown several times. The scheduling chart, container
  labels, the "very helpful" wizard tier and two batch-print formats move
  to a later phase.
- `docs/requirements/incoming-requirements.md`: the remaining open items
  are settled. Tag names are final, including three new ones:
  `MedicalReader`, `AccountRestorer` and `DeletedContentReader`. At most 4
  people hold root by default, skill categories start empty, and players in
  the UK or the EU are out of scope.
- `docs/requirements/incoming-requirements.md`: nine default Roles ship
  with bunnyarchives, and a campaign can change them (§15).
- `docs/requirements/incoming-requirements.md`: uptime, backups and cost
  are decided (§20). The site opens once the main event laptop works,
  returns by the end of the next day after a failure, loses at most an
  hour of work, and costs about $50 a month. Removals are recorded so that
  a restore can't undo them (§5).
- The tests run on ARM Linux, the server's own kind (Ubuntu 26.04), for every pull request. On a
  Mac they run weekly, or when started by hand, no longer for every pull request. The steps GitHub
  uses are pinned to exact commits.
- `requirements.txt` carries the checksum of every ready-made build of each package, and installing
  checks them: pip refuses a package that doesn't match. The README's install command has
  `--require-hashes`.
- Backup and swap copies (`*.bak`, `*~`, `*.swp`), and copies of key files and setup files under
  another ending (such as `.old` or `.orig`), are ignored by git, so they aren't committed by
  mistake.
- `docs/requirements/incoming-requirements.md`: a password set for someone else is on §15's list of
  what is always logged, as the program already does.
- `docs/requirements/incoming-requirements.md`, `docs/running/server.md` and
  `docs/running/restore.md`: they state an exception to erased personal data leaving the backups
  after about 30 days. A copy of the backups as they were at an earlier time can keep it for about
  60, and the requirements say that the delete-account screen is to say so (§5, §20).

### Removed

- The ten timestamped `incoming-requirements` snapshots. They were
  disaster-recovery checkpoints taken while the doc was being elicited;
  git history preserves them, and leaving them in the tree made a public
  reader's first encounter with `docs/requirements/` a directory of
  near-duplicates.
