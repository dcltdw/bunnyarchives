# bunnyarchives

An opinionated, generic campaign LARP system that follows the "everyone has
the same number of skills" model as pioneered by Attaway.

Repo created at: 2026-08-20T20:04:31Z

## Run it on your own computer

So far there is only an empty front page. You need a Mac or Linux computer with Python 3.15,
and these commands typed in a terminal, in this folder.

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
   uvicorn bunnyarchives.asgi:application
   ```

   Open <http://127.0.0.1:8000>. Press Ctrl+C to stop.

In a new terminal, run the `source` and `export` lines again first.

If a page says "Server Error", the reason is printed in the terminal where you started the
site. You don't need `BUNNY_DEBUG` to see it.

The database is kept, encrypted, in the `data` folder. **Without the key file nobody can open
it**, so keep a second copy of the key file somewhere safe, such as a password manager.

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
