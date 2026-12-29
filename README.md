# bunnyarchives

An opinionated, generic campaign LARP system that follows the "everyone has
the same number of skills" model as pioneered by Attaway.

Repo created at: 2026-08-20T20:04:31Z

## Run it on your own computer

So far there is only a front page, signing in (with a code from an authenticator app for those who
need one), changing your password, screens for Roles and for who holds which Roles and tags, a list
of people and accounts set up by staff, root mode and its log, policies and server settings, and a
list of your edits awaiting merge. You need a Mac or Linux computer with Python 3.15, and these commands typed in a terminal,
in this folder.

1. Install the packages it needs, kept apart from the rest of your computer:

   ```sh
   python3.15 -m venv .venv
   source .venv/bin/activate
   python -m pip install --only-binary=:all: -r requirements.txt
   ```

2. Make a key file. It holds the secret keys, including the one that locks the database, so
   keep it outside this folder and don't send it to anyone.

   ```sh
   python -m bunnyarchives.keys make ~/bunnyarchives-keys.json
   export BUNNY_KEYS_FILE=~/bunnyarchives-keys.json
   ```

3. Set up the database, then start the site:

   ```sh
   python manage.py migrate
   BUNNY_DEBUG=1 uvicorn --no-proxy-headers bunnyarchives.asgi:application
   ```

   Open <http://127.0.0.1:8000>. Press Ctrl+C to stop.

In a new terminal, run the `source` and `export` lines again first.

`BUNNY_DEBUG=1` is for your own computer only. Without it the sign-in cookies are sent only over
`https`, so some browsers, such as Safari, can't sign in here.

If a page says "Server Error", the reason is printed in the terminal where you started the
site. You don't need `BUNNY_DEBUG` to see it.

The database is kept, encrypted, in the `data` folder. **Without the key file nobody can open
it**, so keep a second copy of the key file somewhere safe, such as a password manager.

### An account to try it with

The sign-up page is closed unless the **New player registration enabled** policy is on (below).
Leave it off on a real site for now. Someone can still learn whether an email has an account, by
signing in afterwards with the password they chose (until email addresses are confirmed) or by
timing the answer, and nothing limits how many sign-ups come from one address.

This makes an account and shows its password, once:

```sh
BUNNY_DEBUG=1 python manage.py dev_person ada@example.org
```

Five wrong passwords within 15 minutes lock that account for your address for a while. The current
password you type when changing it counts too, and so do wrong codes.

### A code from an authenticator app

Holders of root, `TagAdmin` or `MedicalReader` also enter a six-digit code each time they sign in.
To try it, you need an authenticator app, such as on your phone. The screens for giving tags need
`TagAdmin`, so give your first account that one from the terminal:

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

To start again, as if you had lost the app:

```sh
python manage.py shell -c "
from core.save import SYSTEM
from people.models import Person
from people.second_step import reset
reset(Person.objects.get(email='ada@example.org'), by=SYSTEM)
"
```

Ten wrong codes for one account within 15 minutes, from any addresses, stop further codes for a
while. A key file made by `bunnyarchives.keys make` already has the key that protects the app's
secret.

### Roles and who holds them

With `TagAdmin` (above), and once you have entered a code, the top of each page links to
**Roles** and **People's access**. The setup wizard that adds the Roles bunnyarchives ships with
isn't written yet, so add them like this:

```sh
python manage.py shell -c "
from core.roles import install_default_roles
from core.save import SYSTEM
install_default_roles(SYSTEM)
"
```

Make a second account with `dev_person` to have someone to give them to. Every change first shows
who would gain and who would lose which tags, and is saved only when you press **Save this
change**. That button works for 10 minutes, and if anything about Roles or who holds them changes
meanwhile, you are shown the warning again instead. With JavaScript on, it does nothing for the
first second, so that a double click can't save a change before its warning is read. Once it has
made its change, pressing it again only says that the change was saved. If someone else changes
the same part of a Role while you have its form open, yours is kept under **My edits awaiting
merge** and theirs stays.

Taking `TagAdmin` away from yourself takes these screens away too; give it back from the terminal.

### Accounts set up by staff

On **People's access**, give your own account the `Staff` and `AccountManager` tags. The top of each
page then links to **People**, which lists everyone's name and email address, and to **Add an
account**.

- **Add an account** asks for a name and an email address, and shows a temporary password. It is
  shown only once: copy it before you leave the page. To try it, sign in with it in a private window,
  where you are asked to choose your own password before anything else.
- On **People**, **Set a temporary password** does the same for someone who already has an account,
  and signs them out everywhere. You can't set one for your own account.
- Only root mode can set one for someone who holds root or `TagAdmin`, or could get either back
  because a Role or tag of theirs was deleted and could be restored.
- The same goes for someone who holds `MedicalReader`, or could get it back, and has not set up an
  authenticator app: whoever knew their password could set one up in their place. Once they have an
  app, anyone with `AccountManager` can set one, as signing in still takes a code from the app.

When a change would give root, `TagAdmin` or `MedicalReader` to someone who still has a temporary
password, the warning says so: whoever set that password could sign in as them until they have
chosen their own. If the stored password of someone who would gain one of these tags changes
while the warning is on screen, pressing its button saves nothing and the next warning names them.

### Root mode

Holding root allows nothing until you switch to root mode. To try it, give your account the root
tag:

```sh
python manage.py shell -c "
from core.grants import give
from core.save import SYSTEM
from people.models import Person
give(Person.objects.get(email='ada@example.org').pk, tag='root', by=SYSTEM)
"
```

The only holder of root can't have it taken away again until someone else holds it too.

Sign in and enter a code as above, follow **Switch to root mode** at the top of the page, and give
your password again. Every page then has a banner saying so, with a button to leave. Root mode also
ends when you sign out, after an hour in which you do nothing, or if the computer's clock is put
back. Root mode expiring can sign you out completely: sign in again. So can a double click on
**Switch to root mode** in a browser with JavaScript turned off.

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

The top of each page then links to **Policies** and **Server settings**.

- **Policies** are the campaign's own settings: required waivers, audit logging, how long the change
  log is kept, how many people may hold root, the rulebook edition and new player registration.
  Nothing asks for the waivers or the rulebook edition yet.
- **Root tag count min/max** has to suit whoever holds root now, so with nobody or one person holding
  it you can't change the limits. Give root to two people first (see Root mode).
- **Server settings** are the site's name and the time zone that pages show times in. Passwords and
  keys never go there. The zones offered come from the machine's time zone data (`tzdata` on Linux;
  macOS has it). A machine without it offers only UTC.
- If someone else changes the same setting while you have its form open, yours is kept under
  **My edits awaiting merge** and theirs stays.

### Tidying up

```sh
python manage.py tidy
```

This clears what is past its time, and says how many of each:

- change log lines older than the **Audit retention** policy (3 years unless changed);
- lines written while **Audit logging enabled** was off, except what is always logged: root mode,
  tags, Roles and policies, and accounts deleted or restored;
- sign-ins that have run out, and old counts of wrong tries and used codes.

It never touches the root log. **What it clears can't be got back**, so it is wary of the clock:

- age is counted back from today, or from the last thing written down if that is earlier, so a
  quiet site keeps lines a little longer;
- a log line goes for its age only if every line written before it is that old too;
- a line dated before 2026 has a wrong date, so it goes only along with a later one that is old
  enough;
- if the last line is dated more than a day ahead of the clock, nothing goes for age.

If the clock looks wrong, the command says so; check the machine's date. These guards are only
partial: a clock that was wrong when things were written can still lose history, so keep it right.

It deletes a little at a time, so others can use the site while it runs. A real server will run it
once a day; setting that up isn't written yet. To try it, turn audit logging off, change a Role's
name, and run it.

### Settings

These are environment variables, set with `export` like the one above.

| Name | What it does | If you leave it out |
|---|---|---|
| `BUNNY_KEYS_FILE` | Where the key file is | The database can't be opened |
| `BUNNY_DATA_DIR` | The folder for the database | `data` in this folder |
| `BUNNY_HOSTS` | Web addresses the site answers to, separated by commas | Only this computer |
| `BUNNY_DEBUG` | `1` shows detailed error pages and allows sign-in cookies over plain `http`. **Only while developing** | Off |
| `BUNNY_MODE` | How the program runs. Only `site` exists so far | `site` |

### Checking that it works

With the packages installed and `BUNNY_KEYS_FILE` set:

```sh
python manage.py test
python manage.py check
python manage.py makemigrations --check
```

GitHub runs the same three on every pull request, on a Mac and on the kind of Linux the
server will use.
