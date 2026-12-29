# bunnyarchives

An opinionated, generic campaign LARP system that follows the "everyone has
the same number of skills" model as pioneered by Attaway.

Repo created at: 2026-08-20T20:04:31Z

## Run it on your own computer

So far there is only a front page, signing in (with a code from an authenticator app for those who
need one), changing your password, root mode and its log, and a list of your edits awaiting merge,
which stays empty until there are pages that edit things. You need a Mac or Linux
computer with Python 3.15, and these commands typed in a terminal, in this folder.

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

The sign-up page is closed for now: campaigns can't open it yet. It is not ready to be opened on a
real site. Someone can still learn whether an email has an account, by signing in afterwards with
the password they chose (until email addresses are confirmed) or by timing the answer, and nothing
limits how many sign-ups come from one address.

This makes an account and shows its password, once:

```sh
BUNNY_DEBUG=1 python manage.py dev_person ada@example.org
```

Five wrong passwords within 15 minutes lock that account for your address for a while. The current
password you type when changing it counts too, and so do wrong codes.

### A code from an authenticator app

Holders of root, `TagAdmin` or `MedicalReader` also enter a six-digit code each time they sign in.
To try it, you need an authenticator app, such as on your phone. There is no page for giving tags
yet, so give your account one like this:

```sh
python manage.py shell -c "
from core.grants import give
from core.save import SYSTEM
from people.models import Person
give(Person.objects.get(email='ada@example.org').pk, tag='MedicalReader', by=SYSTEM)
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
back. Root mode expiring, or a double click on **Switch to root mode**, can sign you out
completely: sign in again.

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
