# Looking after the server

For the volunteers who look after the site. You don't need to have built it. What is here is
typed on the server itself, after signing in to it. Setting the server up, and signing in to it,
are not written yet.

**Leave session logging off.** Some commands print a temporary password on the screen. AWS can be
set to keep a copy of everything a session shows (Session Manager, *Preferences*, logging to S3
or to CloudWatch). Anyone who could read those copies could sign in as that person.

## Update the site

1. **Find the version.** On GitHub, open the project and then its list of commits, on `main`.
   Copy the full ID of the one you want: 40 letters and digits, which the copy button beside it
   gives you.
2. **Update**, with that ID in place of `<ID>`:

   ```sh
   sudo bunny update <ID>
   ```

3. **What you should see:**

   ```text
   Fetching.
   Installing the new version beside the old one.
   Stopping the site and copying the database.
   Changing the database to suit the new version.
   Starting the new version.
   Updated to <ID>.
   ```

The new version is fetched and checked while the old one goes on running. The site is then
closed to everyone, from *Stopping the site* until the end, so pick a quiet time, and never
during an event.

**If it turns the version down**, it says why, then *The site was not stopped: the old version
is still running.* Nothing was changed. This happens for an ID that isn't on `main`, for a
version older than the database, when the disk is too full ([below](#if-the-disk-is-full)), and
while the server is installing its own updates: try again in a few minutes.

**If something goes wrong**, it says what it was doing, shows the end of its log, and puts the
old version back with the data as it was: *The old version is running again*. Nobody could use
the site in the meantime, so nothing anyone typed is lost. Tell whoever writes the program; the
whole log is shown by `sudo cat /var/lib/bunnyarchives-update/last-update.log`.

**If it says the web server isn't answering**, the new version is in, but nobody can reach the
site. `sudo journalctl -u caddy -n 30` says why, such as another program using port 80 or 443.

**If it says the site is open, but with the Caddy from before**, the version brought a newer web
server which didn't work here, and the one before was put back. The site is fine to use. Tell
whoever writes the program. Until a newer version is out, `sudo bunny status` goes on saying that
something isn't installed. Ignore that: running what it suggests tries the same web server again,
and closes the site while it does.

**If it says some of what the new version needs couldn't be installed**, the new version is in
use. Run the command it gives, which starts `sudo bash`, to finish. `sudo bunny status` says
*Some of what this version needs isn't installed* when an update stopped before finishing: run
`sudo bunny update <ID>` with the version in use.

**If your connection drops** during an update, it puts the old version back by itself. Sign in
again and see where things stand:

```sh
sudo bunny status
```

```text
Version: <ID>
Site: active
Web server: active
Answers: yes
```

If it says *Something is stopped*, run `sudo bunny recover`: it starts the site and the web
server.

**You can't go back to an older version** this way once the database has been changed: it says
that the older version *doesn't know a database change already made here*, and changes nothing.
Going back after an update that worked would also lose whatever was saved since, so ask whoever
writes the program. A copy of the database from before each of the last three updates that
worked, still encrypted, is in `/var/lib/bunnyarchives/before-update`.

## The settings file

The server's settings are in `/etc/bunnyarchives/site.env`. There are no passwords or keys in
it. Each line is one setting, as `NAME=value`: capitals, digits and `_` in the name, no quotes
or backslashes, and no space before the name, after the `=` or at the end. A line starting with
`#` is a note, and empty lines are fine. `bunny` refuses to go on with any other line, and says
which.

## Run a command

The site's own commands, those that the README starts with `python manage.py`, are run like this:

```sh
sudo bunny manage <command>
```

For example:

- `sudo bunny manage reset_sign_in ada@example.org` for someone who has lost their authenticator
  app. It prints a temporary password, once. First make sure it really is them: in person, or by
  calling a number you already had.
- `sudo bunny manage start_setup` prints a code for the setup wizard of a new site.

A command is refused while an update is running, because what it saved would be lost if the
update went back. Try again when the update has finished.

## If an update was cut off

A power cut, a restart or a killed program can stop an update part way. The update notes what it
is about to do, so the old version and the data from just before are put back by themselves,
before the site can start. `sudo bunny status` does the same if nothing has yet. You should see
*The old version is running again*, or the site simply works as before.

**If the site is still closed**, run `sudo bunny recover`. With nothing left to undo, it starts
the site and the web server.

**If it can't be put back**, you see this, and the site stays closed:

```text
An update was cut off, or failed, and could not be undone: <why>.
The site is kept stopped, so that the old version never runs on the newer database.
Put that right, then run: sudo bunny recover
```

After a restart there is no screen to see it on: `sudo journalctl -u bunnyarchives-recover` shows
it.

**Don't delete anything to get the site started**, above all not
`/var/lib/bunnyarchives-update/update-in-progress`, which is the note. Without it, the old
version would start on a half-changed database.

| `<why>` says | What to do |
|---|---|
| *the copy couldn't be copied: is the disk full?* | Make room ([below](#if-the-disk-is-full)), then `sudo bunny recover`. |
| *a program of the site's is still running* | Restart the server. |
| *the copy ... is damaged, or the keys are missing or wrong* | `sudo systemctl restart bunnyarchives-keys`, then `sudo bunny recover`. If it says the same, leave the server as it is and ask whoever writes the program. |
| *the copy ... is gone* | Leave the server as it is and ask whoever writes the program. |
| *the old version ... is gone or incomplete* | The same. |
| *the note of the update ... can't be understood* | The same. |
| *the files couldn't be put in place* | The same. |

If it says *The old version was put back, but doesn't answer*, the data is back and the trouble
is something else: `sudo journalctl -u bunnyarchives -n 50` shows what the site says as it
starts.

## If the disk is full

`df -h /` shows the space left. An update wants five times the size of the database free, and
1 GB more.

**These may be deleted**, or cleared by the command given:

- Old system logs: `sudo journalctl --vacuum-size=200M`
- Downloaded system packages: `sudo apt-get clean`
- What is in `/opt/bunnyarchives/downloads`, when no update or install is running.
- A folder in `/opt/bunnyarchives/releases` whose name is neither of the two that
  `readlink /opt/bunnyarchives/current /opt/bunnyarchives/previous` shows, when no update is
  running or cut off. An update removes these itself.

**Delete nothing else**, and above all nothing in `/var/lib/bunnyarchives` (the database and its
copies) or `/var/lib/bunnyarchives-update`. If that isn't enough, ask whoever looks after the
server to make its disk bigger.
