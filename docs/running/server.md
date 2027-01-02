# Looking after the server

For the volunteers who look after the site. You don't need to have built it.
[Set up AWS](#set-up-aws), at the end, is done once, for a new site. Most of the rest is typed on
the server itself, after [signing in to it](#sign-in-to-the-server).

**Leave session logging off.** Some commands print a temporary password on the screen. AWS can be
set to keep a copy of everything a session shows (Session Manager, *Preferences*, logging to S3
or to CloudWatch). Anyone who could read those copies could sign in as that person.

## Sign in to the server

1. Sign in to the AWS website as yourself, with the address for your sign-in page that is in the
   shared password manager. At the top right, choose **US East (Ohio)**.
2. Search for **EC2** and open it, then **Instances**.
3. Tick **bunnyarchives-server**, press **Connect**, open the **Session Manager** tab and press
   **Connect**.

It opens in a new window: **if pressing *Connect* seems to do nothing**, your browser blocked
that window. Allow pop-ups for the AWS website and press it again.

You should see a black window with a `$` prompt. **This is the server.** Commands here that start
with `sudo` are typed in this window, not in CloudShell, which is a different machine. `sudo`
asks for no password.

When you have finished, press **Terminate** at the top of that window. It ends your session only.
**Never use *Terminate instance*** in the list of instances: that destroys the server.

## Update the site

1. **Find the version.** On GitHub, open the project and then its list of commits, on `main`.
   Copy the full ID of the one you want: 40 letters and digits, which the copy button beside it
   gives you.
2. **If something on the site has been damaged or lost**, first
   [set the database copies aside](restore.md#set-the-database-copies-aside): an update can remove
   the last one from before it.

   Then **update**, with that ID in place of `<ID>`:

   ```sh
   sudo bunny update <ID>
   ```

3. **What you should see:**

   ```text
   Fetching.
   Installing the new version beside the old one.
   Making a backup.
   Backed up.
   Stopping the site and copying the database.
   Changing the database to suit the new version.
   Starting the new version.
   Updated to <ID>.
   ```

The update that first brings backups shows neither *Making a backup* nor *Backed up*, as the
version before it does the updating: they start by themselves a few minutes later.

The new version is fetched and checked while the old one goes on running. The site is then
closed to everyone, from *Stopping the site* until the end, so pick a quiet time, and never
during an event. If it is closed for more than about 3 minutes, you are both emailed that
[the site doesn't answer](#the-site-doesnt-answer), and again when it does.

**If it says *WARNING: THE BACKUP BEFORE THIS UPDATE FAILED***, the update goes on all the same:
it keeps its own copy of the database on the server, and the new version may be what puts backups
right. When it has finished, [back up by hand](#back-up-now). If that fails too, tell whoever
writes the program.

**If it turns the version down**, it says why, then *The site was not stopped: the old version
is still running.* Nothing was changed. This happens for an ID that isn't on `main`, for a
version older than the database, when the disk is too full ([below](#if-the-disk-is-full)), and
while the server is installing its own updates: try again in a few minutes.

**If something goes wrong**, it says what it was doing, shows the end of its log, and puts the
old version back with the data as it was: *The old version is running again*. (Only the main
database is copied and put back. [The database of uploaded files](#the-two-databases) is left as
it is, which loses nothing.) Nobody could use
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
Last good backup: <date> <time> UTC, 12 minutes ago.
```

If it says *Something is stopped*, run `sudo bunny recover`: it starts the site and the web
server. If it says *A restore isn't finished*, see
[If it stops part way](restore.md#if-it-stops-part-way).

**You can't go back to an older version** this way once the database has been changed: it says
that the older version *doesn't know a database change already made here*, and changes nothing.
Going back after an update that worked would also lose whatever was saved since, so ask whoever
writes the program. A copy of the main database from before each of the last three updates that
worked, still encrypted, is in `/var/lib/bunnyarchives/before-update`. **Each is deleted 30 days
after it was made**, by the daily tidy, so that what has been purged doesn't stay on the server
for good. What a copy that was cut off left there goes then too. The tidy deletes none of these
while the database is damaged, or while the site is closed after a restore: see
[If the tidy keeps old copies](#if-the-tidy-keeps-old-copies). Once there are three, the next
update that works removes the oldest: if you may need it,
[set them aside](restore.md#set-the-database-copies-aside) first.

## The two databases

The site keeps its data in two encrypted databases, side by side in `/var/lib/bunnyarchives`:

| File | What is in it |
|---|---|
| `bunnyarchives.sqlite3` | The **main database**: accounts, and everything else on the site. |
| `bunnyarchives-files.sqlite3` | **The database of uploaded files**, kept apart so that the main one stays small. |

They belong together: the main one names files that are in the other. Backups hold both, and a
restore puts both back. **Never move, copy, replace or delete either by hand.** An update of a
server from before there were two makes the second one by itself.

A file that nothing on the site uses any more is deleted from the second by the daily tidy, once
it has been seen unused for a day.

**What is taken and given at once**, as each file is held in memory while it is dealt with:

- A file is taken only at one address, where a document's PDF is sent, 20 MB at most. The web
  server collects only the first 64 KB before it passes such a file on, and the program reads the
  rest only from someone signed in as staff, or holding root: anyone else is turned away, and the
  file is never gathered in memory. Every other form, 2 MB at most, the web server still collects
  whole first, so that slow ones don't shut others out.
- A file has 2 minutes to arrive, which for 20 MB needs an upload of about 1.4 Mbit/s.
- The program deals with two such uploads at once, each for as long as it takes to arrive. A third
  is told to wait a minute.
- Everyone opening the same PDF shares one copy of it in memory, and up to 200 MB of different
  PDFs are being sent at once. Past that, a reader is told to wait a minute. A reader on a slow
  connection holds their file for as long as it takes them.

**If only one of the two is there:**

| What is missing | What you see | What to do |
|---|---|---|
| The database of uploaded files | The site still answers, but no file can be opened or added. `sudo bunny status` says *The database of uploaded files is missing*, no backup is made (*There is no database at ...bunnyarchives-files.sqlite3*), and after 90 minutes you are emailed that [backups are too old](#backups-are-too-old). An update says that the backup before it failed; once the site is set up, it then goes back to the version from before rather than make an empty one, unless the site can tell that no file was in use. | **Tell whoever writes the program first.** [A restore](restore.md), with `--replace`, puts both back as they were at the last good backup, so what has been saved since then is lost. |
| The main database | The site doesn't answer: the log (`sudo journalctl -u bunnyarchives -n 50`) says *There is no database at ...bunnyarchives.sqlite3*. | [Restore](restore.md). No `--replace` is needed. The files that are there are moved aside with everything else that a restore replaces, not deleted. |

The server never makes a lost main database again, empty. The database of uploaded files is made
again, empty, only by an update, and only when that can't lose a file: when the site can tell
that none was in use, or when it was never set up.

### A damaged or missing file

A backup that finds an uploaded file damaged, or finds that one the site uses isn't there, is
stored, with the main database whole, and doesn't count as good. Its message names each such file
by its id, a long line of letters and numbers. So does every backup after it, until this is put
right, and after 90 minutes you are emailed that [backups are too old](#backups-are-too-old).

1. **Tell whoever writes the program the same day**, with the whole line. Delete nothing.
2. **If the file matters**, an older backup may still have it. Don't restore the real site for one
   file: that loses everything saved since. Restore the older backup on a practice server instead
   ([The practice restore](restore.md#the-practice-restore), from a copy as in
   [Going back to an earlier time](restore.md#going-back-to-an-earlier-time)). There is no way yet
   to take one file from there back to the site: that is for whoever writes the program.
3. **When nobody can get it back, give it up**, one file at a time:

   ```sh
   sudo bunny manage accept_lost_file <ID>
   ```

   It says which file it is, and does nothing unless you type `yes`. It refuses a file that is
   sound. **It can't be undone.** The site keeps a note that the file was lost, and once every file
   named has been given up, backups count as good again.

**If it names many files**, the database of uploaded files is probably an older one, or not this
site's. Give none of them up, and tell whoever writes the program.

## Backups

The server backs itself up every hour, by itself, so that at most about an hour of work can be
lost. There is nothing to switch on. Backups start once the site has been set up
([Run the setup wizard](#9-run-the-setup-wizard)): until then there is nothing to lose, and a
server that has been built again must not store its empty database as the newest backup.

Each backup holds [both databases](#the-two-databases), still encrypted, the settings file and the
web server's settings, and goes to the backups bucket in Oregon, far from the server. **The keys
are not in it**, and no backup can be opened without them: they are in your shared password manager
([Make the keys](#4-make-the-keys)).

The first backup of each day (days go by UTC) also fetches the last one of the day before and
opens it, to see that it really can be had back.

**Backups are kept for 30 days, and nobody can delete one sooner**: not you, not the account's
owner, not AWS support. AWS then removes them by itself. That is what keeps them safe from a
thief or a mistake. It also means that whatever has been stored stays, and is paid for, for 30
days, including what you have since removed from the site.

A restore takes the newest backup. If the newest ones already hold the damage, you can restore
[the backups as they were at an earlier time](restore.md#going-back-to-an-earlier-time). The copy
that this makes is kept for 30 days of its own, so what has been erased from the site can stay for
about 60.

**A server never backs up over, or next to, backups it neither made nor restored from** until one
of you says so. This protects the real backups when a server has been built again: its database is
empty, or set up as new, and backups of it would be newer than the real ones, which a restore
would then pass over. Such a server writes nothing to the storage, and `sudo bunny backup` says:

```text
CommandError: No backup was made, and nothing was written to the backups storage. It already holds backups that this server neither made nor restored from: the newest was made <date> <time> UTC, 3 days ago. ...
```

**If this site was in use here and hasn't been rebuilt or moved, do neither, and tell whoever
writes the program**: a server that has been backing up all along should never say this.

Otherwise it names two ways on. **Nearly always, you want the first:**

- **Put the stored backups back onto this server**: [Restoring the site](restore.md). After
  `sudo bunny open`, backups carry on by themselves.
- **Only if what is on this server is what should be kept**, such as a new site that is to use
  storage an older one used: ask the other volunteer first, then run

  ```sh
  sudo bunny backup --confirm
  ```

  It says when the newest stored backup was made and what confirming does, and asks you to type
  `back up here`. It then backs up, and every hour from then on. The older backups stay for their
  30 days, but a restore takes the newest, which is now this server's. Anything else you type
  changes nothing.

A practice server makes no backups.

### See when the last good backup was

[Sign in to the server](#sign-in-to-the-server), and type:

```sh
sudo bunny status
```

The last line should say something like:

```text
Last good backup: <date> <time> UTC, 12 minutes ago.
```

The time is UTC, which may not be yours. It should be no more than about an hour ago. **If it is
more than two hours ago, or still says *none yet* an hour after the site was set up**,
[find out why](#if-backups-are-failing). If it says the time *is in the future by this server's
clock*, tell whoever writes the program.

### Back up now

For example before making big changes on the site:

```sh
sudo bunny backup
```

You should see:

```text
Backed up.
```

It can take a few minutes. The site stays open, and saving pauses for a moment while each database
is copied. Instead, it may say:

| It says | What it means |
|---|---|
| *A backup is already running, so this one was left to it.* | The hourly one is at work. Wait a few minutes, then `sudo bunny status`. |
| *An update is running. The backup is made when it has finished.* | Leave the window open. After 15 minutes it gives up, and says so. |
| *This is a practice server, so it makes no backups.* | As it says. |
| *The site isn't set up yet, so there is nothing to back up.* | Nothing is wrong, and nothing was stored. [Finish setting the site up](#9-run-the-setup-wizard). |
| *The site is closed while a restore is checked, so no backup is made.* | A [restore](restore.md) hasn't been opened yet. Backups begin again after `sudo bunny open`. |
| *Backups aren't set up here* | This shouldn't happen on the site's server: tell whoever writes the program. |
| *nothing was written to the backups storage. It already holds backups that this server neither made nor restored from* | As [above](#backups). Nothing was stored. `sudo bunny status` says the same until it is put right. |
| *There is no database at ...bunnyarchives-files.sqlite3* | No backup is made while either of [the two databases](#the-two-databases) is missing: see there. |
| *uploaded file is damaged or missing*, or *uploaded files are damaged or missing* | The backup was stored, but doesn't count as good: see [A damaged or missing file](#a-damaged-or-missing-file). |
| *Which uploaded files are in use couldn't be found out* | The backup was stored, but doesn't count as good. Tell whoever writes the program the same day, with the whole line. |
| *CommandError:* and then why | This backup was not made, or doesn't count. The earlier ones are still there. |

### If backups are failing

See what the hourly runs have said, and when the next one is due:

```sh
sudo journalctl -u bunnyarchives-backup -n 30
sudo systemctl list-timers bunnyarchives-backup.timer
```

The first shows *Backed up.* for each that worked, or why one didn't. The second shows a line with
the time of the next run under **NEXT**. **If it lists no timer**, run `sudo bunny status` to see
the version in use, then `sudo bunny update <ID>` with that ID: it switches the timer on again.

| The log says | What to do |
|---|---|
| *The site isn't set up yet* | Nothing is wrong on a new site: [finish setting it up](#9-run-the-setup-wizard). On a site that was in use, tell whoever writes the program at once. |
| *holds backups that this server neither made nor restored from* | [Restore them](restore.md), or confirm, as [above](#backups). Nothing is backed up until you do. On a site that was in use and hasn't been rebuilt or moved, tell whoever writes the program at once. |
| *unmet condition check*, in a line that ends `keys.json` | The keys aren't on the server, so the site is stopped too. Run `sudo bunny status`, then `sudo bunny recover`. |
| *Gave up waiting for restic*, or restic failed because it couldn't reach the storage | AWS or the network may be in trouble. Try `sudo bunny backup` later. |
| *The newest backup of ... couldn't be fetched and opened* | Today's backups are being stored, but don't count until this works. Tell whoever writes the program the same day. |
| *There is no database at* | See [The two databases](#the-two-databases). |
| *uploaded file is damaged or missing*, or *uploaded files are damaged or missing* | Backups go on being stored, and none counts as good until it is put right: see [A damaged or missing file](#a-damaged-or-missing-file). |
| *Which uploaded files are in use couldn't be found out* | Tell whoever writes the program the same day, with the line. Backups go on being stored, and none counts as good until it is put right. |
| *No space left on device* | See [If the disk is full](#if-the-disk-is-full). |
| Anything else | Tell whoever writes the program, with the lines from the log. |

**Getting a backup back** has a page of its own: [Restoring the site](restore.md). Read it first:
a restore loses whatever was saved after the backup.

## What each alert means, and what to do

You are both emailed when something is wrong, and again when it is over, but not in between: an
alert that stays on sends nothing more. Each email names its alert. To see which are on: on the AWS
website, at the top right, choose **US East (N. Virginia)**, then search for **CloudWatch** and open
it, then **All alarms**. The alerts are set up once: see [Turn on the alerts](#10-turn-on-the-alerts).

Amazon asks the site whether it is up. The other four go by figures that the server sends every
5 minutes, and **a figure that stops arriving turns its alert on too**, after about half an hour,
so that a server that is off can't look healthy. To see the figures now,
[sign in to the server](#sign-in-to-the-server) and type:

```sh
sudo bunny manage report_health
```

You should see four lines, then *Sent.*:

```text
BackupAgeMinutes: 23.0
CertificateDaysLeft: 71.4
DiskFreePercent: 82.1
RemovalsWaitingMinutes: 0.0
Sent.
```

A practice server sends nothing, so it can't hide trouble on the real one.

### The site doesn't answer

`bunnyarchives-site-down`: for 3 minutes, Amazon has had no good answer from
`https://<ADDRESS>/up/`. An update or a restart that takes that long does this too, and the second
email soon follows.

1. Open the site in your browser. If it works, wait for the second email.
2. If not, [sign in to the server](#sign-in-to-the-server) and type `sudo bunny status`. If it
   says *Something is stopped*, run `sudo bunny recover`. If it says *A restore isn't finished*,
   see [If it stops part way](restore.md#if-it-stops-part-way).
3. If it says *Answers: yes* and you still can't open the site, the trouble is in front of it:
   `sudo journalctl -u caddy -n 30` shows what the web server says, and the address's record in
   Cloudflare should still be [as it was made](#7-point-the-address-at-the-server).
4. If you can't sign in to the server either: **first ask the other volunteer whether the site is
   being [restored](restore.md) or moved.** A server that has been replaced must stay stopped, as
   does any whose name says `OLD-DO-NOT-START`: started, it would store backups of old data. If
   not: on the AWS website, in Ohio, **EC2**, **Instances**. If it is stopped, tick it,
   **Instance state**, **Start instance**. If it is
   running, **Instance state**, **Reboot instance**. **Never *Terminate instance*.**

If it still doesn't answer, tell whoever writes the program.

### Backups are too old

`bunnyarchives-backup-too-old`: the last good backup is more than 90 minutes old, or the server has
stopped saying. `sudo bunny status` on the server says when it was, and
[If backups are failing](#if-backups-are-failing) says what to do.

**Until the site has been set up, this one is on**, as nothing is backed up before then: nothing is
wrong. [Finish setting it up](#9-run-the-setup-wizard).

**After building a server again, don't wait for an email about it.** The alert has most likely been
on since the old server stopped, and it sends nothing more while it stays on. It goes off, with a
second email, at the new server's first good backup. Until then, `sudo bunny status` says *Last good
backup: none yet* and, once a backup has been turned down, why, and what to run.

### The certificate is running out

`bunnyarchives-certificate-running-out`: the certificate that makes `https` work has less than 14
days left, or couldn't be read. The web server renews it by itself, weeks before it runs out, so
this means that has stopped working. Once it runs out, browsers refuse to open the site.

1. If the site doesn't answer either, [start there](#the-site-doesnt-answer).
2. On the server, `sudo bunny manage report_health`. If *CertificateDaysLeft* is 0, a line above
   says why it couldn't be read.
3. `sudo journalctl -u caddy -n 50` shows what the web server says about renewing it.
4. See that the address's record in Cloudflare is still **DNS only**, with a grey cloud, and
   leads to the server ([step 7](#7-point-the-address-at-the-server)).
5. `sudo systemctl restart caddy`, which makes it try again.

If it is still on a day later, tell whoever writes the program, and don't leave it: once the
certificate has run out, nobody can open the site.

### The disk is nearly full

`bunnyarchives-disk-nearly-full`: less than 15% of the server's disk is free. See
[If the disk is full](#if-the-disk-is-full). Don't leave it: with no room, nothing can be saved.

### Removals are waiting

`bunnyarchives-removals-waiting`: something removed on the site has waited more than 15 minutes to
be added to the removal list, or the server has stopped saying. The removal list is a second record
of what has been removed, kept in the removals bucket, so that getting back an older backup can't
bring those things back. **What was removed stays removed on the site all the same.** But until the
list has it, restoring a backup could bring it back. On the server:

```sh
sudo bunny manage send_removals
sudo systemctl list-timers bunnyarchives-removals.timer
sudo journalctl -u bunnyarchives-removals -n 30
```

The first sends what waits, and says how many it sent and how many still wait, or nothing at all
when none do. The server does the same every minute by itself, so there is nothing more to do once
none wait: the alert goes off by itself.

| The first or the last says | What to do |
|---|---|
| *Storage couldn't be reached* | AWS or the network may be in trouble. It is tried again every minute: look again later. If it is still so after a day, tell whoever writes the program. |
| *Storage answered, and didn't do it* | Tell whoever writes the program, with that line. |
| *already has a different entry* | **Don't leave this one.** Nothing was written over, but this removal can't get onto the list by itself, so restoring a backup could bring it back. The alert stays on for good and sends no more emails, so it can't tell you if another removal gets stuck. Tell whoever writes the program the same day, with that line. |
| Anything else | Tell whoever writes the program, with what it says. |

**If the second lists no timer**, `sudo bunny status` shows the version in use: run
`sudo bunny update <ID>` with that ID, which switches it on again.

**If `sudo bunny manage report_health` shows no *RemovalsWaitingMinutes*,** the server can't read
the database to count them. A line above says why. Run `sudo bunny status`.

### All four of the server's alerts at once

The server's figures have stopped arriving. It is off, stuck, not allowed to send, or can't reach
AWS. These emails come 25 to 30 minutes after the figures stop. If the site doesn't answer,
[start there](#the-site-doesnt-answer). If it works, then on the server:

```sh
sudo systemctl list-timers bunnyarchives-health.timer
sudo journalctl -u bunnyarchives-health -n 30
sudo bunny manage report_health
```

**The likeliest cause:** if what the last says has *AccessDenied* in it, the server's stack hasn't
been updated, so the server may not send. Do step 2 of
[Add the alerts to a server built before them](#add-the-alerts-to-a-server-built-before-them).

**If the first lists no timer**, `sudo bunny status` shows the version in use: run
`sudo bunny update <ID>` with that ID, which switches it on again. The other two say why the
figures can't be sent. If the last still doesn't end with *Sent.*, tell whoever writes the program,
with what it says.

### Once a month

No email tells you any of these, so look.

1. **Are you both still told?** See [Who gets the alerts](#who-gets-the-alerts): there must be two
   lines.
2. **Is an alert on that you have forgotten, or never heard of?** In CloudShell:

   ```sh
   aws cloudwatch describe-alarms --region us-east-1 \
       --query 'MetricAlarms[].[AlarmName,StateValue]' --output table
   ```

   All five should say `OK`. For any that doesn't, see above what it means.
3. **Does the server need a restart?** Some security updates take effect only after one, and Ubuntu
   leaves a file behind to say so. On the server:

   ```sh
   test -e /var/run/reboot-required && echo "A restart is needed" || echo "No restart is needed"
   ```

   If one is needed, [restart the server](#restart-the-server) at a quiet time: **never during an
   event, or within three days of one**.

## Who gets the alerts

An address can stop getting them, or never start, **and nothing says so**: AWS deletes an address
that hasn't been confirmed within two days, and every alert email has a link that stops them for
that address, which asks for no sign-in.

To see who is told, type this in CloudShell, on the AWS website:

```sh
topic=$(aws cloudformation describe-stack-resource --region us-east-1 \
    --stack-name bunnyarchives-alerts --logical-resource-id Topic \
    --query StackResourceDetail.PhysicalResourceId --output text)
aws sns list-subscriptions-by-topic --region us-east-1 --topic-arn "$topic" \
    --query 'Subscriptions[].[Endpoint,SubscriptionArn]' --output text
```

**There must be two lines, one for each of you**: the address, then a long name that starts
`arn:aws:sns:`. A line without such a name hasn't been confirmed.

**To put an address back**, or to add a new volunteer's, with it in place of `<EMAIL>`:

```sh
topic=$(aws cloudformation describe-stack-resource --region us-east-1 \
    --stack-name bunnyarchives-alerts --logical-resource-id Topic \
    --query StackResourceDetail.PhysicalResourceId --output text)
aws sns subscribe --region us-east-1 --topic-arn "$topic" \
    --protocol email --notification-endpoint <EMAIL>
```

An email from AWS arrives: press the link in it within two days. Then look at the list again.

**When a volunteer leaves**, add their successor as above, and remove their own address, with the
long name from its line in place of `<NAME>`:

```sh
aws sns unsubscribe --region us-east-1 --subscription-arn <NAME>
```

## The settings file

The server's settings are in `/etc/bunnyarchives/site.env`. There are no passwords or keys in
it. Each line is one setting, as `NAME=value`: capitals, digits and `_` in the name, no quotes
or backslashes, and no space before the name, after the `=` or at the end. A line starting with
`#` is a note, and empty lines are fine. `bunny` refuses to go on with any other line, and says
which.

## Email

**The server can't send email yet.** It needs a permission from AWS that the stack doesn't give it:
that is issue #141. Until then leave `BUNNY_MAIL` out. The site works as it is: emails wait under
**Email** in the **Site** menu.

Once the server has that permission, and SES has approved the address to send from:

1. Put that address on **Server settings**, and a name for it if the site's name won't do.
2. Add a line to [the settings file](#the-settings-file), with the region SES is used in:

   ```
   BUNNY_MAIL=ses:us-east-2
   ```

3. Check that the program can read the file, and then restart the site:

   ```sh
   sudo bunny manage check
   sudo systemctl restart bunnyarchives
   ```

   The site reads the file only as it starts: until it is restarted, the **Email** page goes on
   saying that sending isn't set up. The check finds a mistyped value now, rather than at some
   later restart, when the site would not start. If it complains, put the line right before doing
   anything else: until then the backups fail too.

A timer runs `sudo bunny send-mail` every minute, which reads the file each time, so sending
starts within a minute, without waiting for the restart. **An email that was written more than
3 days before, and was never tried, is not sent.** It is listed on the **Email** page as not sent.
The rest of what was waiting is sent.

To see what happens: `sudo journalctl -u bunnyarchives-mail -n 30`. It says how many were sent and
how many still wait, and why one couldn't be sent, without saying whom it was for. Why one was
given up on is on the **Email** page.

A practice server and a site that is closed after a restore send nothing.

## Run a command

The site's own commands, those that the README starts with `python manage.py`, are run like this.
The one exception is `tidy`, which is run as `sudo bunny tidy`: that checks the server's clock
first, as a wrong clock can make it delete too much.

```sh
sudo bunny manage <command>
```

For example:

- `sudo bunny manage reset_sign_in ada@example.org` for someone who has lost their authenticator
  app. It prints a temporary password, once. First make sure it really is them: in person, or by
  calling a number you already had.
- `sudo bunny manage reset_sign_in --confirm-email ada@example.org` for someone who can't sign in
  because their email address is unconfirmed, and who can't be sent the link or can't receive it:
  email is switched off or broken, say. It does what the command above does, and also marks the
  address confirmed, so make sure too that the address is theirs.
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

## If the tidy keeps old copies

Each day the tidy deletes old copies of the databases that are past their 30 days: those made
before updates, and those that a restore set aside. In two cases it keeps every one of them,
however old, because they may be needed:

- **While the site is closed after a [restore](restore.md)**, until you open it with
  `sudo bunny open`. The next daily tidy then deletes those past their time, so if one may still
  be needed, ask whoever writes the program before you open the site. Updating while the site is
  closed still trims the copies of the database from before updates, as any update to another
  version that works does: it keeps only the one it has just made and the two newest before it,
  and removes what a copy that was cut off had left. To keep them through an update,
  [set them aside](restore.md#set-the-database-copies-aside) first.
- **If either database in use is damaged, missing or can't be checked**, or an uploaded file is
  not as it was kept: the old copies may be the only good data left. (A file
  [given up](#a-damaged-or-missing-file) no longer counts.)

The tidy emails nobody. A damaged database also stops the hourly backups, so the alert
[Backups are too old](#backups-are-too-old) will most likely arrive if your alerts are on. You see
what the tidy kept when you run `sudo bunny tidy`, or in what the daily one said:

```sh
sudo journalctl -u bunnyarchives-tidy -n 30
```

It says one of these:

- *Nothing was deleted of the old ...*, followed by why, what was kept, and where it is. If the
  reason is that the site is closed after a restore, that is as it should be: there is nothing
  to report. If it is that the database *couldn't be checked*, it may only have been busy: run
  `sudo bunny tidy` again later.
- *Tidying stopped on an error*, at the end of what it printed. It stopped before it got to the
  old copies, so none was deleted. Here too the database may only have been busy: run
  `sudo bunny tidy` again later.

**If it says it again, or says the database is damaged**: delete nothing, and tell whoever writes
the program. Send them those lines. Ask them before you restore or change anything. Once the
database is healthy again, and the site is open, the next daily tidy deletes the old copies that
are past their time.

The tidy checks again each day, so there is nothing to switch back on.

## If the disk is full

`df -h /` shows the space left. An update wants five times the size of the main database free,
and 1 GB more. The database of uploaded files needs room too: a backup keeps a copy of it on the
server, and now and then makes two more for a while, so leave about three times its size free.
To see how big they are: `sudo ls -lh /var/lib/bunnyarchives`.

**These may be deleted**, or cleared by the command given:

- Old system logs: `sudo journalctl --vacuum-size=200M`
- Downloaded system packages: `sudo apt-get clean`
- What is in `/opt/bunnyarchives/downloads`, when no update or install is running.
- A folder in `/opt/bunnyarchives/releases` whose name is neither of the two that
  `readlink /opt/bunnyarchives/current /opt/bunnyarchives/previous` shows, when no update is
  running or cut off. An update removes these itself.

**Delete nothing else**, and above all nothing in `/var/lib/bunnyarchives` (the databases and their
copies) or `/var/lib/bunnyarchives-update`. The one exception: the copies **you** put in
`/var/lib/bunnyarchives/set-aside` are deleted when
[Delete the copies you set aside](restore.md#delete-the-copies-you-set-aside) says, and not
sooner to make room. If that isn't enough, make the disk bigger.

**To make the disk bigger**, on the AWS website, in Ohio: **EC2**, **Volumes**, tick the server's
60 GB disk, **Actions**, **Modify volume**, type the new size, **Modify**. Then
[restart the server](#restart-the-server) at a quiet time: it takes up the new room as it starts,
and `df -h /` shows it. A disk can't be made smaller again, and a bigger one costs more each
month.

## Restart the server

Security updates install themselves, and nothing restarts the server but you
([check once a month](#once-a-month)). Pick a quiet time: never
during an event, or within three days of one.

```sh
sudo reboot
```

The session ends. After a few minutes, open the site. If the keys couldn't be fetched as it
started, the server tries again every five minutes by itself. **If it still doesn't come back**,
sign in again and look:

```sh
sudo bunny status
sudo journalctl -u bunnyarchives-keys -n 30
```

The second says why the keys couldn't be fetched, if that is what went wrong. `sudo bunny
recover` starts the site and the web server once it is put right.

**A bigger server**, if this one is too slow: in **EC2**, **Instances**, tick it, **Instance
state**, **Stop instance**. When it has stopped: **Actions**, **Instance settings**, **Change
instance type**, choose one whose name starts `t4g.` or another with an ARM processor, then
**Instance state**, **Start instance**. The address stays the same. It costs more.

## What never to change

| Never | Because |
|---|---|
| Change **AmiId**, **Commit**, **SiteAddress** or **Practice** of the server's stack | AWS would replace or restart the server, and a new server has an empty disk. The stack is set up to refuse. Don't choose to override its *stack policy*. |
| Delete any of the stacks, or turn off **termination protection** | It protects the server, its disk and its address. Without the alerts, nobody is told of trouble. |
| **Terminate** the server, or **release** its address (*Elastic IP*) | The database is on its disk, and the web address points at that number. |
| Change or delete the parameter `/bunnyarchives/keys`, in either region | The database and the backups can only be opened with the keys they were made with. |
| Add a **lifecycle rule** to the removals bucket (its **Management** tab) | Such a rule deletes by itself, whatever the bucket's policy says. A restore needs every entry: one lost can bring back what was removed. |
| Edit or delete the removals bucket's **bucket policy** (its **Permissions** tab) | The policy is what stops an entry being written over or deleted. |
| Press an *unsubscribe* link in an alert email | That address gets no more alerts, and nothing says so. [Put it back](#who-gets-the-alerts). |
| Turn on session logging | See the top of this page. |
| Make an **access key** for any sign-in | Nothing here needs one, and whoever finds one can use the account. |

To install a new version of the program, use [`bunny update`](#update-the-site), never the
stack.

**If the server's stack ever has to be updated**, because a new version says so, and this page has
no steps of its own for it (as it has for
[the alerts](#add-the-alerts-to-a-server-built-before-them)), start from the template the stack was
made with, not the newest one. The AWS website shows it
(**CloudFormation**, the stack, the **Template** tab), or in CloudShell:

```sh
aws cloudformation get-template --region us-east-2 --stack-name bunnyarchives-server \
    --query TemplateBody --output text > server-now.yaml
```

Change only what you were told to, and keep every parameter's existing value. Leave the part
under `Server` exactly as it is, comments included: if anything there changes, AWS refuses the
whole update.

## Set up AWS

Once, for a new site. You need an AWS account made for it (below); a sign-in to Cloudflare
(<https://dash.cloudflare.com/login>) that can change the site's domain, as that is where the
domain's *DNS records* are kept, the ones that say where its web address and its email lead; the
sign-in for Pair Domains (<https://www.pairdomains.com/>), where the domain is registered; the
password manager that the two of you share; and an authenticator app on each of your phones.

As you go, note in the shared password manager: your sign-in page's address, the web address, the
full ID of the version to install, the AWS account's number, the two bucket names and the
picture's ID. None is secret, and you'll want them again. Where a command below has
`<ADDRESS>`, `<COMMIT>`, `<BACKUPS>`, `<REMOVALS>` or `<AMI>`, type yours, without the `<` and
`>`.

**The account must be able to use both Ohio and Oregon, and to have users of its own.** If you
sign in to it with Google or the like and AWS calls what you have a *project*, it may work in one
region only. Ask whoever writes the program before going on.

### First: make an AWS account for this site

Give the site an AWS account of its own, apart from anything else you run on AWS. If it has been
made already, go on to the last paragraph of this part, which notes its number. A new one can take
a day before it works, so do this early.

You need an email address that no other AWS account uses, and that you'll keep, as it signs in to
the account and gets it back if the password is lost; a payment card; and a phone that takes text
messages. Don't use an address on the site's own domain: if something went wrong with the
domain's records or its registration, your way back into AWS would go with it. Sign out of any
other AWS account first.

1. Open <https://signin.aws.amazon.com/signup?request_type=register>, which AWS calls *Sign up for
   AWS (advanced)*. **Don't sign up with Google, GitHub, Apple or Amazon**: that makes a different
   kind of account, which can't choose the regions this site uses.
2. Type the email address and a name for the account, and press **Verify email address**. Type the
   code that AWS emails you, and press **Verify**.
3. Choose a password that you use nowhere else, type it twice, and press **Continue**.
4. For the account plan, choose the **Paid** one. If it offers no choice, carry on: the check below
   tells you which you have.
5. Enter your contact details, read and accept the **AWS Customer Agreement**, and enter the
   payment card.
6. If it asks you to confirm who you are, give your country code and phone number, press **Send
   SMS**, type the code that arrives, and press **Continue**.
7. For the support plan, choose **Basic**, which is free. Press **Complete sign up**.

Then wait for the email that says the account is active, and look in your spam too. It usually
takes a few minutes, and sometimes up to 24 hours.

Then sign in at <https://console.aws.amazon.com/> as **Root user**, with the new account's email
address. At the top right, press the account's name, then **Security credentials**, and note the
**AWS account ID**, 12 digits, in the shared password manager.

### Before you start: the account must be on the Paid plan

AWS offers a new account a *Free* plan or a *Paid* one. An account on the **Free plan is closed
after six months, or sooner if its credits run out**, and 90 days after that everything in it is
erased, the backups too. Check before anything is made:

1. Sign in at <https://console.aws.amazon.com/> as **Root user**, with the new account's email
   address.
2. On the first page, *Console Home*, look at the **Cost and usage** box. If it speaks of a free
   plan or the days left in one, press **Upgrade plan**, read what it says, and press **Upgrade
   account**.
3. Make sure: press the **CloudShell** button at the top (`>_`), wait for the `$` prompt, and type:

   ```sh
   aws freetier get-account-plan-state --region us-east-1 --query accountPlanType --output text
   ```

**It should print `PAID`.** If it prints `FREE`, upgrade and ask again.

If you had an AWS account before this one, AWS gives the new one no Free plan and no credits,
and you may get an error instead of a word. If the error says `ResourceNotFoundException`, and
the **Cost and usage** box says nothing of a free plan, it is an ordinary paying account: go on.
For any other error, ask whoever writes the program.

On the Paid plan you pay for what credits don't cover. With no credits, that is all of it, from
step 6 on.

### Two things that can look wrong on the AWS website

- **The region menu**, at the top right, says **Global** and can't be used on pages that have no
  region, such as IAM, billing and your account. Press the AWS logo at the top left, and choose
  the region there. A lock beside a region's name doesn't stop you choosing it. To go straight to
  Ohio: <https://us-east-2.console.aws.amazon.com/console/home?region=us-east-2>.
- **CloudShell** is a window in your browser onto a small machine at AWS. It is signed in as you
  already: there is nothing to install or set up on your own computer. It is not the site's
  server.

### 1. Add a second sign-in step to the account

The account's own sign-in, the email address it was opened with, can do anything to it. AWS calls
it the *root user*; it has nothing to do with *root* on the site. Its owner keeps its password to
themselves and doesn't use it day to day.

1. Sign in at <https://console.aws.amazon.com/> as **Root user**, with the new account's email
   address.
2. At the top right, press the account's name, then **Security credentials**.
3. Under **Multi-factor authentication (MFA)**, press **Assign MFA device**. Give it a name,
   choose **Authenticator app**, and press **Next**.
4. Show the QR code, scan it with the app on your phone, type two codes in a row, and press
   **Add MFA**.

You should see the device in the list.

Then do the same at the two places that look after the domain. Whoever gets into Cloudflare can
send the web address somewhere else, and whoever gets into Pair Domains can move the whole domain
away. Whoever's sign-in it is keeps its recovery codes in their own password manager. Put them in
the shared one only if you both mean to have that sign-in, which also controls whatever else is
on the domain, such as a website and mail.

**Cloudflare**, on each sign-in that can change the domain, if it has no second step yet. First
see that Cloudflare has verified that sign-in's email address: without that, a second step can
lock you out.

1. Sign in at <https://dash.cloudflare.com/login>.
2. Open the **My Profile** dropdown, select **My Profile**, then **Authentication**.
3. Under **Two-Factor Authentication**, add **Mobile App Authentication**: select **Add** beside
   it (you may have to select **Set up** first).
4. Scan the QR code with an authenticator app, and type the code from the app. When it asks you to
   confirm who you are, give your password, or the code it emails you.
5. Select **Next** until it shows the *backup codes*, and save them in that password manager. If
   you use **Download**, delete the file once they are saved. Select **Next** to finish.

A backup code gets you in if you lose the phone; each works once. Without the phone or a code,
getting back in takes days, and Cloudflare may not be able to let you in.

**Pair Domains**, if it has no second step yet:

1. Sign in at <https://www.pairdomains.com/login.html>.
2. Choose **Account Settings** from the drop-down menu, then **2FA settings**, then **Turn on
   2FA**.
3. Scan the QR code with an authenticator app.
4. Save the recovery information in that password manager. If you ever can't sign in,
   having lost the phone, and don't have it either, only Pair can turn the second step off, after
   checking who you are.
5. Type the code from the app, and press **Complete 2FA Setup**.

### 2. Give each of you your own sign-in

Still as the root user:

1. Press the account's name, then **Account**. At **IAM user and role access to Billing
   information**, press **Edit**, tick **Activate IAM Access**, and press **Update**.
2. Search for **IAM** and open it. **User groups**, **Create group**: name it `administrators`, tick
   **AdministratorAccess** in the list of permissions, and create it.
3. **Users**, **Create user**. Type a name for one of you, such as `ada`. Tick **Provide user
   access to the AWS Management Console**; if it asks what kind of user, choose **I want to create
   an IAM user**. Keep the password it makes, with **Users must create a new password at next
   sign-in** ticked. Press **Next**, add the user to `administrators`, and create it.
4. You see the **Console sign-in URL**, the user name and a password. Put the URL in the shared
   password manager. Hand the password to that person only, in person. **Don't press *Download
   .csv file***: it would leave the password in a file on your computer.
5. Do steps 3 and 4 for the other volunteer.

Then each of you: sign out, open the sign-in URL, sign in, and choose a password of your own.
Press your name at the top right, **Security credentials**, and add a second sign-in step as in
step 1. Never press **Create access key**.

Use these from now on. Each of you can do everything on this page, and neither needs the other's
password.

### 3. Ask to be told of spending

Search for **Billing and Cost Management** and open it. **Budgets**, **Create budget**, **Use a
template (simplified)**, **Monthly cost budget**. Name it, type `75` as the amount, put both your
email addresses in, and press **Create budget**.

It sends email when the month's cost passes $75, or looks like it will. It stops nothing. The
site is meant to cost under $50 a month, so an email means something is wrong.

### 4. Make the keys

The keys lock the database and the backups. They are made by the program, on the AWS website, and
are never shown on the way.

1. Get the full ID of the version to install: on GitHub, the project's list of commits on
   `main`, then the copy button beside the newest one.
2. Signed in as yourself, choose **US East (Ohio)** at the top right.
3. Press the **CloudShell** button at the top (`>_`). After a minute you see a black window with
   a `$` prompt. If you are asked to confirm pasting, press **Paste**.
4. Type:

   ```sh
   git clone https://github.com/dcltdw/bunnyarchives.git
   cd bunnyarchives
   git checkout <COMMIT>
   aws sts get-caller-identity --query Account --output text
   ```

   It should print the account ID you noted, the same 12 digits. **If it prints another, stop**:
   you are in another AWS account. Sign out, sign in to the site's, then start again from 2.
5. Make the keys:

   ```sh
   python3 -m deploy.make_keys
   ```

You should see:

```text
New keys are stored in us-east-2 and us-west-2, as /bunnyarchives/keys.
Before anything else, copy them into the password manager that the two of you share:
```

and two more lines saying where. **Do that now.** Search for **Systems Manager**, open
**Parameter Store**, open `/bunnyarchives/keys`, and turn on **Show decrypted value**. Copy the
whole of it, from `{` to `}`, into a new secure note in the shared password manager, and nowhere
else. **If these keys are lost, the database and every backup are lost with them.**

Then open the note again and check that it starts with `{`, ends with `}`, and has all four
names in it: `database`, `django-secret`, `authenticator` and `backup`.

If it says *There are already keys*, delete nothing: they are the ones to keep. If it says
anything about one region only, see below.

If it says *There are keys in ... now*, run `python3 -m deploy.make_keys` again: it says which
regions have keys, and changes nothing if either does.

**CloudShell keeps its files separately in each region.** So whenever you come back to it, choose
**US East (Ohio)** at the top right again before opening it, then type `cd bunnyarchives`. If that
says there is no such file or folder, run the first three commands above again.

### If only one region has the keys

Both regions need the same keys. **Never make a second set**: copy the set there is.

1. At the top right, choose the region that has them, Ohio or Oregon. In **Systems Manager**,
   **Parameter Store**, open `/bunnyarchives/keys`, turn on **Show decrypted value**, and copy the
   whole value.
2. Choose the other region at the top right. In **Parameter Store**, press **Create parameter**.
3. Name: `/bunnyarchives/keys`. Tier: **Standard**. Type: **SecureString**, with the key source
   and the key left as they are (`alias/aws/ssm`). Paste the value, and press **Create
   parameter**.
4. See that the shared password manager has the same value.

If both regions have keys, open both and see that the values are the same. If they differ, change
nothing, and ask whoever writes the program.

### 5. Make the storage

> **Read this first: it can't be undone.** The backups bucket is locked in AWS's *compliance*
> mode. Whatever is put in it **can't be removed or changed for 30 days, by anybody**: not by
> you, not by the account's owner, not by AWS support. It is paid for until then, and the bucket
> can't be deleted while anything in it is locked. The only way round it is to close the whole
> AWS account. That is what keeps the backups safe from a thief, or a mistake.

Choose two bucket names that nobody else in the world has, in small letters, digits and hyphens,
such as your site's name followed by `-backups` or `-removals` and a few random letters. In
CloudShell, in Ohio, in the `bunnyarchives` folder (see the end of step 4):

```sh
aws cloudformation create-stack --region us-west-2 \
    --stack-name bunnyarchives-storage \
    --template-body file://deploy/aws/storage.yaml \
    --stack-policy-body file://deploy/aws/storage-policy.json \
    --enable-termination-protection \
    --parameters \
        ParameterKey=BackupsBucketName,ParameterValue=<BACKUPS> \
        ParameterKey=RemovalsBucketName,ParameterValue=<REMOVALS>
aws cloudformation wait stack-create-complete --region us-west-2 \
    --stack-name bunnyarchives-storage
aws cloudformation describe-stacks --region us-west-2 --stack-name bunnyarchives-storage \
    --query 'Stacks[0].StackStatus' --output text
```

The first prints a `StackId`, the second waits and prints nothing, and the last should print
`CREATE_COMPLETE`. The file named `storage-policy.json` is the *stack policy*: it makes AWS
refuse an update that would replace or remove a bucket.

The other bucket holds the list of what was removed from the site, which a restore goes through
so that nothing removed comes back. **An entry can be added to it, but not written over or
deleted**, by the server, by you or by the account's owner: the bucket's policy turns those
requests down. A server that has been broken into could still add false entries under new names.
The policy doesn't stop a *lifecycle rule*, which deletes by itself without asking it, or somebody
changing the policy (see [What never to change](#what-never-to-change)). If an entry ever really
must be removed, the bucket's policy has to be changed first: ask whoever writes the program.

**If the last command doesn't print `CREATE_COMPLETE`**, search for **CloudFormation** in
**Oregon**, open `bunnyarchives-storage` and its **Events**: the first line that says
*CREATE_FAILED* says why, such as a bucket name that is taken. Turn termination protection off
(**Stack actions**, **Edit termination protection**), delete the stack, and run the commands again.

### 6. Make the server

**From this step it costs money**: about $33 a month, until the server is deleted. A server that
is only stopped still costs for its disk and address.

First find Ubuntu's newest picture of 26.04 for ARM. In CloudShell, in Ohio, in the
`bunnyarchives` folder, as before:

```sh
aws ssm get-parameter --region us-east-2 \
    --name /aws/service/canonical/ubuntu/server/26.04/stable/current/arm64/hvm/ebs-gp3/ami-id \
    --query Parameter.Value --output text
```

It prints something like `ami-0123456789abcdef0`. That is `<AMI>`: note it. Check what it calls
its disk:

```sh
aws ec2 describe-images --region us-east-2 --image-ids <AMI> \
    --query 'Images[0].RootDeviceName' --output text
```

It should print `/dev/sda1`. If it prints anything else, stop and ask whoever writes the program.

**Choose the web address now**, as it can't be changed once the server is made. We recommend a
name under your domain that nothing uses yet, such as `larp.example.org`, over the bare
`example.org`: the bare domain's A record may carry a website, and email too if the domain's mail
record points at it.

**See now that nothing uses the name**: look at the domain's records in Cloudflare, and change
nothing. Sign in at <https://dash.cloudflare.com/login>, then open the **DNS Records** page:
<https://dash.cloudflare.com/?to=/:account/:zone/dns/records>. If it asks, pick the account and
the domain. In the list, look in the **Name** column for your *host name*: everything before the
domain, such as `larp` for `larp.example.org`. (The bare domain may show as `@`, or as the domain
itself.) If anything is already there, whatever its type, stop and ask whoever writes the
program. Do the same if you can't find the domain there.

Then make the server:

```sh
aws cloudformation create-stack --region us-east-2 \
    --stack-name bunnyarchives-server \
    --template-body file://deploy/aws/server.yaml \
    --stack-policy-body file://deploy/aws/server-policy.json \
    --enable-termination-protection \
    --capabilities CAPABILITY_IAM \
    --parameters \
        ParameterKey=SiteAddress,ParameterValue=<ADDRESS> \
        ParameterKey=Commit,ParameterValue=<COMMIT> \
        ParameterKey=AmiId,ParameterValue=<AMI> \
        ParameterKey=Practice,ParameterValue=false \
        ParameterKey=BackupsBucketName,ParameterValue=<BACKUPS> \
        ParameterKey=RemovalsBucketName,ParameterValue=<REMOVALS>
aws cloudformation wait stack-create-complete --region us-east-2 \
    --stack-name bunnyarchives-server
aws cloudformation describe-stacks --region us-east-2 --stack-name bunnyarchives-server \
    --query 'Stacks[0].Outputs' --output table
```

`<ADDRESS>` is the web address with no `https://`, such as `larp.example.org`. After a few
minutes you see a table with **Address**, four numbers with dots between them: the server's fixed
address. `--capabilities CAPABILITY_IAM` says that you know the stack makes the server's own
identity, so that it needs no password or key.

**If it fails**, look at the **Events** as in step 5, in **Ohio**. Before deleting the stack:
turn off its termination protection, and, if the server was made, the server's too (**EC2**,
**Instances**, tick it, **Actions**, **Instance settings**, **Change termination protection**).
This is only for a server that never worked. Afterwards, under **EC2**, **Volumes**, delete the
60 GB disk the failed try left, going by the time it was made. The template uses the network AWS
gives every account (the *default VPC*), so it fails if someone deleted that.

If an event says the account is *pending verification* (`PendingVerification`), AWS hasn't
finished checking the new account. Delete the failed stack as above, wait a few hours, and try
again.

### 7. Point the address at the server

You add one record in Cloudflare, which leads the web address to the four numbers from step 6.
The domain is registered at Pair Domains, but its records are kept at Cloudflare, so Cloudflare is
where you add it.

> **At Pair Domains, change nothing: don't click *Use Our DNS*, and don't change the name
> servers.** Either would take the domain away from its records at Cloudflare, and a website or
> email on the domain could stop working.

1. Open the domain's **DNS Records** page in Cloudflare, as in step 6.
2. Before you change anything, select **Import and Export**, then **Export** (not import), and keep
   the file: it shows what was there.
3. Look once more for your host name in the list. If anything is there, stop and ask.
4. Select **Add record**, and fill in:
   - **Type**: **A**
   - **Name**: your host name, such as `larp` for `larp.example.org`. For the bare domain, `@`.
   - **IPv4 address**: the four numbers from step 6
   - **Proxy status**: **DNS only**, with a grey cloud. If it shows **Proxied**, with an orange
     cloud, switch it off: the server gets its own certificate, so visitors must reach it
     directly.
   - **TTL**: **Auto**, which is five minutes for a record that is **DNS only**
5. Select **Save**.

You should see the new record in the list, marked **DNS only**. If you typed something wrong,
select **Edit** on that record, put it right, and select **Save**.

Add this one record and no other. There is nothing to fill in for an *AAAA* record: don't make one. Change and delete nothing else on the domain.

### 8. Check the server

The server installs the site by itself. Wait ten minutes after step 6, then
[sign in to it](#sign-in-to-the-server). **Type these on the server, not in CloudShell**, which
would say that there is no such file:

```sh
sudo grep 'is installed, and the site is at' /var/log/cloud-init-output.log
sudo bunny status
df -h /
```

The first should print `<COMMIT> is installed, and the site is at https://<ADDRESS>/`. `status`
should say *active*, *active*, *Answers: yes* and *Last good backup: none yet* (nothing is backed
up until the site is set up, in the next step), and `df` should show a disk of about 58G. Open
`https://<ADDRESS>/` in your browser: you should see a page headed *Not open yet*.

**If the address doesn't lead anywhere yet**: if anybody tried it before the record was there,
their computer or network may remember for about half an hour that there was nothing. Wait, and
try again. If it still leads nowhere after an hour, look at the record in Cloudflare again, and ask
whoever writes the program.

**If the browser warns about the certificate, or says it can't make a secure connection**, and the
address has been leading to the server for a while: `sudo systemctl restart caddy`, and try again
after a minute.

**If the first command prints nothing**, look at the end of the log
(`sudo tail -n 40 /var/log/cloud-init-output.log`). If it shows an error, run the install again. It
carries on from where it stopped:

```sh
sudo bash /root/bunnyarchives-first/deploy/install.sh <COMMIT> <ADDRESS>
```

If there is no such folder, or it fails again, ask whoever writes the program.

### 9. Run the setup wizard

Do this as soon as step 8 is done. On the server:

```sh
sudo bunny manage start_setup
```

It prints the database folder, `/var/lib/bunnyarchives`, and a code. Open
`https://<ADDRESS>/setup/`, type the code, and go through the steps, as in *Set up a new site* in
the [README](../../README.md#set-up-a-new-site). The code works once, for 24 hours. The page is
open to the internet now, and five wrong tries by anybody lock the code: if that happens, run the
command again for a new one.

Once the wizard says *The site is open*, make the first backup rather than wait for the hourly
one. On the server:

```sh
sudo bunny backup
sudo bunny status
```

The first should say *Backed up.*, and the second should end with the time of the *Last good
backup* (see [Backups](#backups)). This first one looks through the storage before it writes, so
it can take a few minutes. If it says the storage *already holds backups*, see
[Backups](#backups).

### 10. Turn on the alerts

Both of you are then emailed when the site or the server is in trouble
([What each alert means](#what-each-alert-means-and-what-to-do)). It adds about $3 a month. Do it
for the site's server only, not for a practice one. For a server made before there were alerts, do
[the two steps below](#add-the-alerts-to-a-server-built-before-them) first.

`<EMAIL1>` and `<EMAIL2>` are your two email addresses. Don't use ones on the site's own domain:
if the domain stopped working, the email telling you so would not arrive. In CloudShell, in Ohio:

```sh
cd ~/bunnyarchives
aws cloudformation create-stack --region us-east-1 \
    --stack-name bunnyarchives-alerts \
    --template-body file://deploy/aws/alerts.yaml \
    --enable-termination-protection \
    --parameters \
        ParameterKey=SiteAddress,ParameterValue=<ADDRESS> \
        ParameterKey=FirstEmail,ParameterValue=<EMAIL1> \
        ParameterKey=SecondEmail,ParameterValue=<EMAIL2>
aws cloudformation wait stack-create-complete --region us-east-1 \
    --stack-name bunnyarchives-alerts
aws cloudformation describe-stacks --region us-east-1 --stack-name bunnyarchives-alerts \
    --query 'Stacks[0].StackStatus' --output text
```

If the first line fails, there is no copy of the program there: type
`cd ~ && git clone https://github.com/dcltdw/bunnyarchives.git`, then run the commands again.

The last should print `CREATE_COMPLETE`. If it doesn't, look at the stack's **Events** as in step
5, in **N. Virginia**, delete the stack as there, and run the commands again.

**Now each of you has an email from AWS asking you to confirm. Press the link in it within two
days**: until you have, that address is told nothing, and after two days AWS deletes it. Look in
your spam. Then look at [Who gets the alerts](#who-gets-the-alerts): **there must be two lines, one
for each of you**. That section also says how to put back an address that is missing.

On the server, `sudo bunny manage report_health` should end with *Sent.*, and
*CertificateDaysLeft* should be more than 14 ([what the figures look
like](#what-each-alert-means-and-what-to-do)). About 20 minutes later, all five alerts should be
`OK`:

```sh
aws cloudwatch describe-alarms --region us-east-1 \
    --query 'MetricAlarms[].[AlarmName,StateValue]' --output table
```

Any that say otherwise: [see what it means](#what-each-alert-means-and-what-to-do). Until the site
has been set up (step 9) it is never backed up, so `bunnyarchives-backup-too-old` stays on.

**Try them**, when nobody is using the site. On the server, stop the web server, which closes the
site:

```sh
sudo systemctl stop caddy
```

Leave it stopped until you both have the email that the site is down. That can take more than five
minutes: give it up to about ten. Then start it again, whether or not the email has come, and a
second email follows:

```sh
sudo systemctl start caddy
```

For the other four, in CloudShell, tell AWS to take each to be on. You should both get an email
for each, and, within a few minutes, another as it goes off again by itself:

```sh
for alert in backup-too-old certificate-running-out disk-nearly-full removals-waiting; do
    aws cloudwatch set-alarm-state --region us-east-1 --alarm-name "bunnyarchives-$alert" \
        --state-value ALARM --state-reason "Trying the alert"
done
```

## Add the alerts to a server built before them

Two steps, once, then [Turn on the alerts](#10-turn-on-the-alerts). Neither restarts the server.

1. [Update the site](#update-the-site) to a version that has the alerts. The server starts
   measuring by itself, but isn't yet allowed to send what it measures.
2. **Update the server's stack**, which allows it. In CloudShell, in Ohio, with the full ID of
   the same version in place of `<ID>`:

   ```sh
   cd ~/bunnyarchives
   git fetch
   git checkout <ID>
   ```

   If the first line fails, there is no copy of the program there: type
   `cd ~ && git clone https://github.com/dcltdw/bunnyarchives.git`, then the three lines again.
   Then:

   ```sh
   aws cloudformation update-stack --region us-east-2 \
       --stack-name bunnyarchives-server \
       --template-body file://deploy/aws/server.yaml \
       --capabilities CAPABILITY_IAM \
       --parameters \
           ParameterKey=SiteAddress,UsePreviousValue=true \
           ParameterKey=Commit,UsePreviousValue=true \
           ParameterKey=AmiId,UsePreviousValue=true \
           ParameterKey=Practice,UsePreviousValue=true \
           ParameterKey=BackupsBucketName,UsePreviousValue=true \
           ParameterKey=RemovalsBucketName,UsePreviousValue=true
   ```

   Type the lines that say `UsePreviousValue=true` as they are: every value stays as it was,
   `Commit` too, which is the version the server was *first* made with. **It should print a
   `StackId`. If it prints an error, stop here**, and tell whoever writes the program. Otherwise:

   ```sh
   aws cloudformation wait stack-update-complete --region us-east-2 \
       --stack-name bunnyarchives-server
   aws cloudformation describe-stacks --region us-east-2 --stack-name bunnyarchives-server \
       --query 'Stacks[0].StackStatus' --output text
   ```

   The last should print `UPDATE_COMPLETE`. If it prints anything else, tell whoever writes the
   program, and don't choose to override the *stack policy*.

Then, on the server, `sudo bunny manage report_health` should end with *Sent.*, and
*CertificateDaysLeft* should be more than 14.

## Add the alert for removals to alerts made before it

Once, if you turned on the alerts before the site had a removal list. Do the steps in this order:
an alert made before its figure arrives is on at once. If the alerts aren't on at all yet, do
[Turn on the alerts](#10-turn-on-the-alerts) instead: it makes all of them.

1. [Update the site](#update-the-site) to a version that has the removal list.
2. **See that the server sends the figure.** On the server:

   ```sh
   sudo bunny manage report_health
   ```

   There should be a line *RemovalsWaitingMinutes: 0.0*, and *Sent.* at the end. If there isn't,
   or the figure isn't 0, see [Removals are waiting](#removals-are-waiting) first. Then wait
   15 minutes, so that AWS has had the figure a few times.
3. **Update the alerts' stack**, which adds the alert. In CloudShell, in Ohio, with the full ID of
   the same version in place of `<ID>`:

   ```sh
   cd ~/bunnyarchives
   git fetch
   git checkout <ID>
   ```

   If the first line fails, there is no copy of the program there: type
   `cd ~ && git clone https://github.com/dcltdw/bunnyarchives.git`, then the three lines again.
   Then:

   ```sh
   aws cloudformation update-stack --region us-east-1 \
       --stack-name bunnyarchives-alerts \
       --template-body file://deploy/aws/alerts.yaml \
       --parameters \
           ParameterKey=SiteAddress,UsePreviousValue=true \
           ParameterKey=FirstEmail,UsePreviousValue=true \
           ParameterKey=SecondEmail,UsePreviousValue=true
   ```

   **Type the lines that say `UsePreviousValue=true` as they are, with no addresses of your own.**
   Who is told then stays as it is. Typing addresses there could take off one of you who was put
   in by hand ([Who gets the alerts](#who-gets-the-alerts)). **It should print a `StackId`. If it
   prints an error, stop here**, and tell whoever writes the program. Otherwise:

   ```sh
   aws cloudformation wait stack-update-complete --region us-east-1 \
       --stack-name bunnyarchives-alerts
   aws cloudformation describe-stacks --region us-east-1 --stack-name bunnyarchives-alerts \
       --query 'Stacks[0].StackStatus' --output text
   ```

   The last should print `UPDATE_COMPLETE`. If it prints anything else, tell whoever writes the
   program.

About 20 minutes later, all five alerts should be `OK`:

```sh
aws cloudwatch describe-alarms --region us-east-1 \
    --query 'MetricAlarms[].[AlarmName,StateValue]' --output table
```

**Try the new one.** You should both get an email, and, within a few minutes, another as it goes
off again by itself:

```sh
aws cloudwatch set-alarm-state --region us-east-1 --alarm-name bunnyarchives-removals-waiting \
    --state-value ALARM --state-reason "Trying the alert"
```
