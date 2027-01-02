# bunnyarchives

An opinionated, generic campaign LARP system that follows the "everyone has
the same number of skills" model as pioneered by Attaway.

Repo created at: 2026-08-20T20:04:31Z

## Run it on your own computer

So far there is only the setup wizard, a front page, signing in (with a code from an authenticator
app for those who need one), changing your password, screens for Roles and for who holds which Roles
and tags, a list of people and accounts set up by staff, root mode and its log, policies and server
settings, events, the skill list, character sheets and their approval, documents for characters, and
a list of your edits awaiting merge. You need a Mac or Linux computer with Python 3.15, and these commands typed in a
terminal, in this folder.

1. Install the packages it needs, kept apart from the rest of your computer:

   ```sh
   python3.15 -m venv .venv
   source .venv/bin/activate
   python -m pip install --require-hashes --only-binary=:all: -r requirements.txt
   ```

2. Make a key file. It holds the secret keys, including the one that locks the database, so
   keep it outside this folder and don't send it to anyone.

   ```sh
   python -m bunnyarchives.keys make ~/bunnyarchives-keys.json
   export BUNNY_KEYS_FILE=~/bunnyarchives-keys.json
   ```

   A key file made before the backups' key existed gets it, and keeps the others as they are,
   with `python -m bunnyarchives.keys add-missing ~/bunnyarchives-keys.json`.

3. Set up the database, get the code that opens the setup wizard, then start the site:

   ```sh
   python manage.py migrate
   python manage.py start_setup
   BUNNY_DEBUG=1 python -m uvicorn --no-proxy-headers bunnyarchives.asgi:application
   ```

   Open <http://127.0.0.1:8000/setup/> and type the code (see **Set up a new site**, below).
   Press Ctrl+C to stop.

In a new terminal, run the `source` and `export` lines again first.

`BUNNY_DEBUG=1` is for your own computer only. Without it the sign-in cookies are sent only over
`https`, so some browsers, such as Safari, can't sign in here.

`--no-proxy-headers` is for your own computer too, where nothing stands between the browser and
the site. A server has a web server in front (see **Behind a web server**, below).

If a page says "Server Error", the reason is printed in the terminal where you started the
site. You don't need `BUNNY_DEBUG` to see it.

There are two databases, both kept, encrypted, in the `data` folder: the main one, and one for
uploaded files, so that the main one stays small. `python manage.py migrate` makes and updates
both. **Without the key file nobody can open them**, so keep a second copy of the key file
somewhere safe, such as a password manager.

If an uploaded file is damaged or missing, backups don't count as good until it is put right.
`python manage.py accept_lost_file <id>` gives it up for good: see "A damaged or missing file" in
[Looking after the server](docs/running/server.md#a-damaged-or-missing-file).

**Check `BUNNY_DATA_DIR`** if you set it (see **Settings**). If it names the wrong folder, the
program doesn't complain: `python manage.py migrate` makes a new, empty database there, which is a
new site, closed and with none of your people in it. `start_setup` prints the folder it is using.
With `BUNNY_DATABASE_MUST_EXIST=1`, the program says there is no database instead of making one.

### Set up a new site

A new site is closed. Only the setup wizard, signing in and out, and the screens the people setting
it up need are open, and every page says what is still missing. It opens once all of these are true,
and then never closes again, whatever changes later:

- enough people (2, unless you choose more) hold root and have set up their authenticator app;
- at least one required waiver is defined;
- the current rulebook edition is set.

**Keep a new site off the public internet until you have typed the code.** A stranger can't get in,
but five wrong tries lock the code, whoever makes them, and you would need a new one.

1. On the server, run `python manage.py start_setup`. It prints the database folder and a code. The
   code is shown only then. It works once, for 24 hours, and only in the browser you type it in.
   Five wrong tries lock it. Running the command again stops the earlier code and shuts out whoever
   typed it, even if it then refuses the setup file.
2. Open `/setup/` on the site, type the code, and go through the steps: the site's name and time
   zone, how many may hold root, the rulebook edition, the required waivers, and the root holders.
   Each step is saved as you go, so you can stop and come back, with a new code if need be. To try
   it on your own computer, make the root holders `ada@example.org` and `bea@example.org`, which
   the commands below use. You need an authenticator app, such as on your phone.
3. Each root holder gets a temporary password, shown to you once. Give it to them. They sign in,
   choose their own password and set up an authenticator app. When enough of them have done so, the
   site opens and the wizard is gone.

When you have finished in the wizard, press **Close the wizard**, above all on a computer that others
use.

The wizard gives root only to accounts it makes. If someone who is to hold root already has an
account, use another email address, or have a root holder give that account root in root mode.

Check each email address as you type it: the wizard can't change it. If one is wrong, add the right
one (raising the maximum first if you are at it), and once the site is open take root from the wrong
one, in root mode.

**If the server's clock was wrong**, correct it, and if you are still setting up, run `start_setup`
again for a new code. What was saved while the clock was wrong can still be changed once it is
right: passwords can be changed, access given meanwhile can be taken away, and accounts can be
deleted. A change to something that is dated ahead can be recorded just after that date, so the
history can show a later date than the day it was really made.

**Writing the answers in advance.** Copy [docs/setup-file.example.toml](docs/setup-file.example.toml)
to somewhere outside this folder, as it will hold people's names and email addresses, edit it, and
name it before both `start_setup` and the command that starts the site:

```sh
export BUNNY_SETUP_FILE=~/bunnyarchives-setup.toml
```

The wizard fills its boxes from the file, and nothing is saved until you press each button. A file
with a mistake in it is refused, with the reason. Once the site is set up, the file is not read.

### Passwords

A password someone chooses has 12 to 72 characters, and one that is easy to guess is refused:
common words and patterns, one too like the person's own name or email address, and one that is too
weak once the words of those, the site's name and any years are taken out of it. So
"Summer2027!!" is refused, and a few unrelated words with a year on the end are not. This goes for
sign-up and for **Change password**,
which is also where a temporary password is replaced. Passwords chosen before keep working, longer
ones included. The temporary ones the program makes aren't affected.

### Signing up, and confirming an email address

Both send a link by email, so they work only once the site can send it (**Email**, below).

**Signing up.** The sign-up page is there only while the **New player registration enabled** policy
is on, which it is not unless you turn it on: **leave it off until the site is open to players.**
The form makes no account. It sends a link to the address, which works once, for a day. Opening it,
typing the password chosen on the form and pressing the button makes the account; then sign in. An
address that already has an account is answered the same way and takes as long, and the email says
that it has one, so the pages don't say who has an account.

**Accounts set up by staff.** While the site can send email, such an account has to confirm its
address before anyone can sign in to it: open the link sent there, type the temporary password the
staff gave, and press the button. The link works once, for 7 days, and signs nobody in. Typing the
password means that a stranger who gets the email, at a mistyped address, can't confirm the account.
Signing in with the right password says that the address has yet to be confirmed, and offers to send
another link.

Accounts made by the setup wizard or a command count as confirmed, as do those made while the site
can't send email: before it is set up, and on a practice server or a site closed after a restore.
If the site can no longer send, or someone can't receive the link, `reset_sign_in` with
`--confirm-email` (under **An authenticator app**, below) marks the address confirmed.

Opening a link changes nothing: only pressing its button does, as programs that scan email open
links. A link stops working when it is used, when it runs out, when its account is deleted or
details of it erased or its address changed, and when a backup is restored.

Ten such emails an hour can be asked for from one internet address. Three an hour can be asked for
one email address, of each kind: links to finish signing up don't use up those that confirm an
address. Past ten the visitor is told to wait. Past three nothing more is sent, and sign-up says
what it always says.

To try it on your own computer, give **Server settings** an address for email, start the site with
`BUNNY_DEBUG=1 BUNNY_MAIL=print python manage.py runserver`, and print what is waiting, links and
all, with the command under **Email**.

### An account to try it with

The root holders are accounts already. This makes another, and shows its password, once:

```sh
BUNNY_DEBUG=1 python manage.py dev_person cat@example.org
```

Five wrong passwords within 15 minutes lock that account for your address for a while. The current
password you type when changing it counts too, and so do wrong codes.

### A code from an authenticator app

Holders of root, `TagAdmin` or `MedicalReader` also enter a six-digit code each time they sign in.
The screens for giving tags need `TagAdmin`, so give a root holder that one from the terminal (or in
root mode, below):

```sh
python manage.py shell -c "
from core.grants import give
from core.save import SYSTEM
from people.models import Person
give(Person.objects.get(email='ada@example.org').pk, tag='TagAdmin', by=SYSTEM)
"
```

Then sign in, scan the QR code with the app (or type in the key shown under it), and enter the code
the app shows. Codes depend on the time, so both clocks need to be right. Each code works once: if
you sign in again straight away, wait for the next one.

To start again, as if you had lost the app, reset the sign-in. First make sure it is really them:
in person, or by calling a number you already had.

```sh
python manage.py reset_sign_in ada@example.org
```

This removes their authenticator app, signs them out everywhere and sets a temporary password, which
is printed once. Their old password stops working too, so that whoever else knew it can't set up an
app of their own. In root mode, **People** has **Reset their sign-in**, which does the same on a page,
for any account but your own.

Someone whose email address is still unconfirmed has to open the link sent to it before the temporary
password signs them in. Where the site can't send them one, or they can't receive it, and you know
that the address is theirs, add `--confirm-email`.

Ten wrong codes for one account within 15 minutes, from any addresses, stop further codes for a
while. Only someone who has the account's password gets as far as a code, so if this happens to
someone who didn't type those codes, another person has their password and can keep them out. A
root holder then switches to root mode, opens **People** and sets them a temporary password, which
ends the old one; the count of wrong codes runs out within 15 minutes.

A key file made by `bunnyarchives.keys make` already has the key that protects the app's secret.

### Roles and who holds them

With `TagAdmin` (above), and once you have entered a code, **Roles** and **People's access** are
in the **People** menu at the top of each page. The setup wizard adds the nine Roles bunnyarchives
ships with.
Make an account with `dev_person` to have someone to give them to. Every change first shows
who would gain and who would lose which tags, and is saved only when you press **Save this
change**. That button works for 10 minutes, and if anything about Roles or who holds them changes
meanwhile, you are shown the warning again instead. With JavaScript on, it does nothing for the
first second, so that a double click can't save a change before its warning is read. Once it has
made its change, pressing it again only says that the change was saved. If someone else changes
the same part of a Role while you have its form open, yours is kept under **My edits awaiting
merge** and theirs stays.

Taking `TagAdmin` away from yourself takes these screens away too; give it back from the terminal.

### Accounts set up by staff

On **People's access**, give your own account the `Staff` and `AccountManager` tags. The **People**
menu then has **People**, which lists everyone's name and email address, and **Add an account**.

- **Add an account** asks for a name and an email address, and shows a temporary password. It is
  shown only once: copy it before you leave the page. To try it, sign in with it in a private window,
  where you are asked to choose your own password before anything else. If the site can send
  email, the address has to be confirmed first: by the link that is sent to it, on whose page the
  temporary password is typed.
- Until it is confirmed, **Correct their email address** on **People** puts a mistyped one right.
  The link sent to the old address stops working, and another goes to the new one. It is refused
  where setting a temporary password would be, as it too would be a way into the account.
- On **People**, **Set a temporary password** does the same for someone who already has an account,
  and signs them out everywhere. You can't set one for your own account.
- Only root mode can set one for someone who holds root or `TagAdmin`, or could get either back
  because a Role or tag of theirs was deleted and could be restored.
- The same goes for someone who holds `MedicalReader`, or could get it back, and has not set up an
  authenticator app: whoever knew their password could set one up in their place. Once they have an
  app, anyone with `AccountManager` can set one, as signing in still takes a code from the app.

When a change would give root, `TagAdmin` or `MedicalReader` to someone who still has a temporary
password, the warning says so: whoever set that password could sign in as them until they have
chosen their own. It also says when such a person has no authenticator app: whoever knows that
account's password could set one up and get the access. It only warns. In root mode it links to
**Reset their sign-in**; otherwise it says to ask a root holder, and tells a root holder that they can
switch to root mode. After a reset they choose their own password, and are asked to set up an app
once they hold a tag that needs one. If the stored password of
someone who would gain one of these tags changes while the warning is on screen, pressing its button
saves nothing and the next warning names them.

### Root mode

Holding root allows nothing until you switch to root mode. The people you made root holders while
setting up have it. Once the site is open, nobody can bring their number below the minimum.

Sign in as one of them and enter a code, follow **Switch to root mode** in the menu under your name,
at the top of the page, and give your password again. Every page then has a banner saying so, with a
button to leave. Root mode also ends when you sign out, after an hour in which you do nothing, or if
the computer's clock is put back. Root mode expiring can sign you out completely: sign in again. So
can a double click on **Switch to root mode** in a browser with JavaScript turned off.

Root is given and taken away on a person's page under **People's access**, in root mode only.

What is done in root mode is listed at <http://127.0.0.1:8000/root-log/>. The database refuses to
change or delete those entries, so to empty the log on your own computer you have to start again
with a new database, as below.

**If you have a database from before accounts were added**, delete it and start again: stop
the site, delete the `data` folder (or the folder `BUNNY_DATA_DIR` names), and run
`python manage.py migrate`. You will also need to install the packages again (step 1).

**If you have a database from before tags and Roles were added**, keep it: run
`python manage.py migrate` once.

**If you have a database from before authenticator codes were added**, keep it: install the
packages again (step 1), as there are new ones, then run `python manage.py migrate`.

**If you have a database from before root mode was added**, keep it: run
`python manage.py migrate` once.

**If you have a database from before policies were added**, keep it: run
`python manage.py migrate` once.

**If you have a database from before the setup wizard was added**, run `python manage.py migrate`.
The site is then closed, as nothing says it was set up. Either delete the database and start again,
or keep it and run `python manage.py start_setup`: root holders who have set up their app count,
and if nothing is missing the command opens the site and says it is already set up.

**If you have a database from before a logo could be uploaded**, keep it: install the packages
again (step 1), as there is a new one, then run `python manage.py migrate`.

**If you have a database from before there was one for uploaded files**, keep it: run
`python manage.py migrate` once, which makes the second.

### Policies and server settings

Give your account the `PolicyAdmin` and `OpsAdmin` tags:

```sh
python manage.py shell -c "
from core.grants import give
from core.save import SYSTEM
from people.models import Person
ada = Person.objects.get(email='ada@example.org')
give(ada.pk, tag='PolicyAdmin', by=SYSTEM)
give(ada.pk, tag='OpsAdmin', by=SYSTEM)
"
```

**Policies** and **Server settings** are then in the **Site** menu at the top of each page.

- **Policies** are the campaign's own settings: required waivers, audit logging, how long the change
  log is kept, how many people may hold root, the rulebook edition, new player registration, and
  five about characters (see **Characters** below). Apart from opening a new site, nothing asks for
  the waivers or the rulebook edition yet.
- **Root tag count min/max** has to suit whoever holds root at the time, once the site is open.
- **Server settings** are the site's name, the time zone that pages show times in, the colours and
  the logo.
  Passwords and keys never go there. The zones offered come from the machine's time zone data
  (`tzdata` on Linux; macOS has it). A machine without it offers only UTC.
- **Colours** are ready-made sets: **Plain**, black and white, which is the one to begin with, and
  **Library**, dark wood, parchment and amber. Each has a light and a dark form, and a visitor's
  device says which they see.
- **Email address** and **email name** are what emails come from: see **Email** below.
- **Logo** is the picture at the top of every page, which visitors who aren't signed in see too.
  Upload a PNG, JPEG or WebP picture smaller than 2 MB, or go back to the default one. What is kept
  is a fresh copy, shrunk to fit 512 by 256 pixels and with hidden details, such as where a photo
  was taken, dropped. It is kept in the database, so backups hold it. The change log says who
  changed it and when, but not what the picture was.
- If someone else changes the same setting while you have its form open, yours is kept under
  **My edits awaiting merge** and theirs stays.

### Events

**Events**, in the **Campaign** menu, is open to everyone signed in. Give your account the
`EventCreator` tag, on **People's access**, to add one.

- An event has a name, a start and an end, and may have a place, a short description for players
  and a capacity: how many players there is room for. Leave it empty for no limit.
- It starts as a **Draft**. Players can't see it: to them its page is not there. Staff (the `Staff`
  tag) and holders of `EventCreator` see Drafts and the capacity. Players never see the capacity.
- **Publish** shows it to everyone signed in, at once. A published event can still be changed, and
  its dates corrected, but it can't be made a Draft again or deleted. Nobody is emailed.
- Only a Draft can be deleted. Publishing and deleting each ask you to confirm first.
- Times are typed and shown in the time zone on **Server settings**. One that a clock change skips,
  or that comes twice, is refused: choose another.
- If someone else changes the same box while you have the form open, yours is kept under
  **My edits awaiting merge** and theirs stays. Boxes you didn't touch change nothing.

Registration, check-in and closing an event are later pieces.

### Skills

**Skills**, in the **Campaign** menu, is the campaign's skill list, a copy of the one in the
rulebook. Anyone signed in sees the skills a player may pick: each with its description, and
whether it needs preparation before an event.

- Changing the list takes `CatalogEditor`. A **custom** skill, which only staff give to a
  character, takes `CustomSkillCreator` instead, and neither tag does the other's work. Players
  see no custom skill. Whether a skill is custom can't be changed later.
- A new skill is a **Draft**, which only its owner sees. **Share** makes it **Working**: staff
  see it, and it can be changed. With `Committer` you **commit** it, which brings it into use.
  Sharing and committing ask you to confirm first, and neither can be taken back. If a skill is
  changed after you were asked, nothing is committed: you are shown it again and asked again.
- **Add a list of skills** takes one name on each line, 200 at most, and adds them all as
  Working, or, if a line is wrong, none, and says which. It adds no custom skills.
- To commit several at once, tick them under **Not committed yet**.
- A committed skill isn't changed directly. **Revise** makes a working copy: everyone goes on
  using the committed version until the copy is committed, which replaces it. It stays the same
  skill.
- No two skills have the same name, capitals and spacing aside, custom ones included.
- **Delete** takes a skill off the list, and its working copy with it, and asks first. It asks
  again if the skill has been changed or committed since. With `DeletedContentReader` as well as
  the tag that changes it, you tick **Also include deleted skills** on the list and **put back**
  one that was deleted. If another skill has its name by then, rename that one first.

Categories and prerequisites are later pieces.

### Characters

**Characters**, in the **Campaign** menu, is open to everyone signed in, who sees their own there
and can make one. Staff (the `Staff` tag) see everyone's too, those awaiting approval first.

- A sheet holds the player's name, which is their account's, the character's name and pronouns,
  skills, a background, long-term and short-term goals, and open notes. Only the character's name
  has to be filled in. Its player and staff can see and change it. To anyone else it is not there.
- **Staff notes** are on a page of their own, which only staff have. A player never sees them, and
  isn't told whether there are any, also of a character of their own, unless they are staff.
- **Skills** are picked from the list. A player picks no custom skill: staff who hold
  `CustomSkillCreator` give those.
- The player presses **Submit for approval** when it is ready. Holders of `CharacterApprover` (who
  need `Staff` too, to see it) approve it or say what should be changed, and the player is emailed
  either way. The email doesn't say what is to be changed: the sheet does. If the sheet or its
  skills change while the approver reads it, nothing is done and they are shown it again. A
  character is approved once: nothing goes back for approval.
- While the **Players can change skills once picked** policy is off, approval locks the skills a
  character has for its player. One picked later locks once its player is checked in to play at an
  event. Check-in is a later piece, so for now such a pick stays open. A custom skill is always
  locked for the player. Staff can change any of them.
- **Skill cap** (2 unless changed) is the same for every PC. Lowering it takes nothing away: staff
  see that a character is over it. **Custom skills count toward the skill cap** unless turned off.
- A player can have **Speculative PC cap** (3 unless changed) speculative characters at most. A
  speculative character can be deleted, by its player or by staff, and there is no button to bring
  it back.
- If someone else changes the same box while you have the form open, yours is kept under
  **My edits awaiting merge** and theirs stays.

#### Active and retired

- Approval leaves a character speculative. Its player presses **Make active** when they want to
  play it. A player has one active character at a time.
- **Retire** takes a character out of play, as when it has died. If its player retired it, they
  can **Bring back** the character, which makes it active again, once no other of theirs is.
- A `CharacterApprover` (with `Staff`) can retire one too. The player is emailed, and only an
  approver can bring it back.
- Retiring and bringing back leave the approval and the locked skills as they were. A character
  that has been played never becomes speculative again.

#### NPCs

Staff have **NPCs** in the **Campaign** menu.

- Only staff see an NPC: no list or count has it, and to anyone else its addresses are answered
  like ones with nothing at them. Only staff can make one or hand one over. Whoever makes it owns
  it, and stops seeing it if they stop being staff.
- An NPC needs no approval, nothing on it locks, and the skill cap doesn't apply to it. Staff move
  it to any standing, and any number can be active.
- **Hand over** gives it to another member of staff. A PC never becomes an NPC, or the other way
  round: make a new character.
- If its owner's account is deleted, it goes too, and is listed under **NPCs** until someone hands
  it over, which brings it back.
- The root log, which a player may be given to read, keeps no value of any character, NPC or not,
  nor of its skills or staff notes, and doesn't say which part of a character was changed. So
  nothing in it says that a character is an NPC. One exception: handing over the NPC of a deleted
  account, in root mode, writes a delete, a change and a restore together, which happens to no PC.

#### Printing

**Print this sheet** shows the sheet as it will print: use your browser's Print. It always has the
player's name, the character's name, an event's date and the skills. The date is the next event's,
unless you choose another published event, and there is none if no event is published. The
**Character-print extra fields** policy adds pronouns, background, long-term goals, short-term
goals or open notes. Staff notes are never printed. The printed pages are black on white, without
the site's header. If your browser still puts the date or the page's address at the edges, turn
off headers and footers in its print window.

### Documents

**Documents**, in the **Campaign** menu, is open to everyone signed in. A player sees there what
each of their characters holds, retired ones too: its title, its text and its PDF, and nothing
about who else has it or who wrote it. Staff also see every document, by status.

- A document has a title, and text, a PDF or both. A PDF is 20 MB at most, and is sent as it is:
  anything hidden inside it goes to the players too. One taken off a document, or replaced by
  another, is deleted for good about a day later.
- Any staff write one. It starts as a **Draft**, which only its writer sees. **Share it with staff**
  makes it **Working**, which any staff change.
- **Commit** (`Committer`) fixes the words and the PDF, and shows you what you are committing.
  `Committer` can move it back to Working until it is issued.
- **Issue it to characters** (`DocumentIssuer`) gives a committed document to the characters you
  tick, Active ones first, NPCs too. Their players can read it at once. No email is sent. It is then
  **Issued**, and is never changed again.
- **Take back** (`DocumentIssuer`) takes it from one character.
- **Replace it with another** (`DocumentIssuer`): write and commit the new one, then choose it.
  Everyone who had the old one gets the new one in its place, and can't read the old one. Staff
  reach the old one past a warning, marked **SUPERSEDED**, and its PDF is saved under a name that
  says so. If the new one is deleted, the old one counts again.
- **Delete** (`DocumentDeleter`) takes it from everyone. There is no button to bring it back.

Each of those tags is for staff: without `Staff` a document isn't seen at all. Issuing, committing,
replacing, taking back and deleting show you what you are acting on, and do nothing if it has
changed since.

Only staff see that an NPC holds a document. The PDF asks the same permission as the page, every
time, and a document you don't hold is answered like an address with nothing at it. No more than
200 MB of different PDFs are being sent out at once; past that a reader is told to wait a minute.

### Email

Emails wait in a queue, and are sent a few at a time. So far there are seven: to someone whose edit
wasn't saved because another person had changed the same thing first; to a player whose
character was approved, needs changes before it can be, or was retired by a `CharacterApprover`;
to confirm the address of an account that staff made; to finish signing up; and to someone who
signs up with an address that already has an account.

Nothing is sent until the program is told how (`BUNNY_MAIL`, under **Settings**) and there is an
address on **Server settings** for emails to come from. Until then they wait, and one that has
waited more than 3 days is not sent once it can be: it is given up. Staff see the queue
under **Email** in the **Site** menu: who each is for, what kind it is and how long it has waited.
Reading one takes the `EmailReader` tag, and a link that lets someone in is never shown, to them
or to root.

To see on your own computer what would be sent, set an address on **Server settings**, then:

```sh
BUNNY_DEBUG=1 BUNNY_MAIL=print python manage.py send_mail
```

It prints each email, secret links included, and marks it as sent.

An email that can't be sent is tried again for up to 3 days. One that has been sent, or given up
on, is deleted 30 days later. Emails aren't in the change log. Removing a person's account removes
their emails too.

### Tidying up

```sh
python manage.py tidy
```

This clears what is past its time, and says how many of each:

- change log lines older than the **Audit retention** policy (3 years unless changed);
- lines written while **Audit logging enabled** was off, except what is always logged: root mode,
  tags, Roles and policies, accounts deleted or restored, and one person (or a command or the setup
  wizard) setting another's password;
- sign-ins that have run out, and old counts of wrong tries and used codes;
- links sent by email, a day after they run out, and old counts of how often one was asked for;
- emails sent or given up on 30 days ago, and those still waiting that are past their use, such as
  one whose link has run out: they are given up, and the link forgotten;
- on a server, the copies of the database from before updates, 30 days after each was made, and
  what a copy that was cut off had copied that long ago;
- on a server, the databases that restores have set aside, 30 days after that was done, and what
  a restore that was cut off had fetched that long ago;
- uploaded files that it has seen nothing use for more than a day.

It deletes no copy of the database, and none set aside, while the site is closed after a restore,
or unless both databases in use pass their health check: they may be needed then, so they are all
kept and the command says so.

It never touches the root log. **What it clears can't be got back**, so it is wary of the clock:

- age is counted back from today, or from the last thing written down if that is earlier, so a
  quiet site keeps lines a little longer;
- a log line goes for its age only if every line written before it is that old too;
- a line dated before 2026 has a wrong date, so it goes only along with a later one that is old
  enough;
- if the last line is dated more than a day ahead of the clock, nothing goes for age.

If the clock looks wrong, the command says so; check the machine's date. These guards are only
partial: a clock that was wrong when things were written can still lose history, so keep it right.

It deletes a little at a time, so others can use the site while it runs. A server runs it once a
day by itself. To run it there by hand, type `sudo bunny tidy`, which does nothing unless the
server's clock is synchronised. To try it on your own computer, turn audit logging off, change a
Role's name, and run it.

### Settings

These are environment variables, set with `export` like the one above.

| Name | What it does | If you leave it out |
|---|---|---|
| `BUNNY_KEYS_FILE` | Where the key file is | The databases can't be opened |
| `BUNNY_DATA_DIR` | The folder for the two databases | `data` in this folder |
| `BUNNY_DATABASE_MUST_EXIST` | `1` never makes a new database: a missing or empty one is an error. For a server, once its database is made | A new one is made when there is none |
| `BUNNY_HOSTS` | Web addresses the site answers to, separated by commas | Only this computer |
| `BUNNY_DEBUG` | `1` shows detailed error pages and allows sign-in cookies over plain `http`. **Only while developing**: with it on, the site won't start if `BUNNY_HOSTS` has a public web address | Off |
| `BUNNY_MODE` | How the program runs. Only `site` exists so far | `site` |
| `BUNNY_SETUP_FILE` | Answers for the setup wizard, written in advance | The wizard's boxes start empty or with the usual values |
| `BUNNY_MAIL` | How email is sent: `ses:` and an AWS region, such as `ses:us-east-2`, through Amazon SES as the server itself; or `print`, which prints each email in place of sending it, and works only with `BUNNY_DEBUG` | Nothing is sent: emails wait |
| `BUNNY_SITE_ADDRESS` | The site's own address, such as `larp.example.org`, which links in emails lead to. Caddy needs it too | Links lead to `http://localhost:8000` |

### Behind a web server

A real server has [Caddy](https://caddyserver.com), a web server, in front of the program. Caddy
gets the `https` certificate, sends plain `http` visitors to `https`, answers only to the site's
own address, and refuses anything larger than 2 MB, saying why. (The one address where a
document's file is sent takes 21 MB, for a file of 20 MB.) The program refuses it too, for when
there is no Caddy. Caddy takes in the whole of a form before it passes it to the program, and
gives a visitor 2 minutes to send one, so that slow ones don't shut others out. Of a document's
file it takes in only the first 64 KB, and the program reads the rest only from someone who may
send one. Setting up a whole server isn't written yet. These are the two parts that run on it:

- `deploy/serve.sh` starts the program, on port 8000, reachable only from the server itself. It
  takes each visitor's address, which the lock on signing in counts, from Caddy and nobody else.
- `deploy/Caddyfile` is Caddy's settings. Caddy needs `BUNNY_SITE_ADDRESS`, the site's address,
  such as `larp.example.org`, and the program needs the same address in `BUNNY_HOSTS`. Restart
  Caddy after changing the file, as it can't reload it while running.

`/up/` on the site answers `ok` while the program runs and can read its database, so that
something can watch the site. It needs no sign-in, on a new site too. Someone signed in with a
temporary password, or who still has a code to enter, is sent to deal with that instead.

Browsers that have visited are told to use only `https` for that address for 30 days, unless
`BUNNY_DEBUG` is on.

The versions of the programs a server downloads are in `deploy/versions.env`, each with a
checksum of the exact file. [docs/running/server.md](docs/running/server.md) says how a server
is looked after once it is installed.

### Checking that it works

With the packages installed and `BUNNY_KEYS_FILE` set:

```sh
python manage.py test
python manage.py check
python manage.py makemigrations --check
```

Some tests run Caddy in front of the site, with a certificate that it makes for itself and
that your computer is never told to trust. Others back up with restic, to a folder in place of
AWS. They are skipped if the program isn't installed. To have them fail instead, set
`BUNNY_NEED_TOOLS=1`, with the versions of Caddy and restic named in `deploy/versions.env`.

GitHub runs the same three on every pull request, and on `main`, on the kind of Linux the
server will use, with Caddy, restic and `BUNNY_NEED_TOOLS=1`. It runs them on a Mac once a week,
with restic and without Caddy, and whenever someone starts the **mac** workflow by hand on the
**Actions** tab.

Your computer makes no backups: there are none unless `BUNNY_BACKUPS` names somewhere to put them.
