# Restoring the site

For the volunteers who look after the site. You don't need to have built it. Read the whole page
once before you start. How to sign in to the server and to AWS is in
[Looking after the server](server.md).

A restore puts [both databases](server.md#the-two-databases), the main one and that of uploaded
files, back as they were at the last backup (or, if need be,
[at an earlier time](#going-back-to-an-earlier-time)), and then removes again whatever
had been removed since: deleted accounts, tags and Roles taken away, changed passwords and the
rest. The site stays closed to everyone but root until you have checked it and opened it.

1. [Restore, or wait?](#restore-or-wait)
2. [Choose the server](#1-choose-the-server), building a new one if need be
3. [Restore the backup](#2-restore-the-backup)
4. [Move the web address](#3-move-the-web-address), for a new server
5. [Get a root holder in](#4-get-a-root-holder-in)
6. [Payments from Stripe](#5-payments-from-stripe) and [the event laptop](#6-the-event-laptop)
7. [Check the site](#7-check-the-site)
8. [Open the site](#8-open-the-site)

Also: [going back to an earlier time](#going-back-to-an-earlier-time),
[emails to expect](#emails-to-expect), [if it stops part way](#if-it-stops-part-way) and
[the practice restore](#the-practice-restore).

In the commands, where you see a word between `<` and `>`, type yours, without the `<` and `>`.

## Restore, or wait?

**If the server may have been broken into, stop, and ask the other volunteer and whoever wrote
the program first:** a restore carries out every removal on the list, forged ones included.

**A restore loses whatever was saved after the backup**, up to about an hour of work. Only the
removals are done again.

- **AWS itself is having a major outage** (see its
  [status page](https://health.aws.amazon.com/health/status)): wait first. Move the site to the
  other region only if the outage looks likely to last past the end of the next day, or if an
  event is within three days.
- **Oregon is having trouble:** wait. The backups and the removal list are kept there, and a
  restore can't work without them.
- **Something on the site is wrong**, such as things changed or lost by mistake: ask whoever
  writes the program first. A restore may well not help:
  - it brings back the **newest** good backup, and the server makes one every hour, so a mistake
    more than a few minutes old is probably in it already. There is a way to
    [go back to an earlier time](#going-back-to-an-earlier-time).
  - anything **deleted or taken away** since that backup is deleted or taken away again, whether
    or not that was a mistake.
- **If you are going to restore because of a change that has only just been made**, don't let it
  be backed up: stop the hourly backups first, on the server:

  ```sh
  sudo systemctl stop bunnyarchives-backup.timer
  ```

  They are started again in [step 8](#8-open-the-site). **If you then decide not to restore**, or
  the restore stops with nothing replaced, start them again yourself:

  ```sh
  sudo systemctl start bunnyarchives-backup.timer
  ```
- **The server is gone or broken**, and can't be put right: restore onto a new one.

## Going back to an earlier time

A restore takes the **newest** good backup. That is no help when the newest ones already hold the
damage: a fault in the program spoiled things on the site hours or days ago, or a server that was
broken into has written over the backups or filled the storage. Then you make a **copy of the
backups as they were at an earlier time**, and restore from the copy. The storage keeps what was
there, even what has since been written over or removed.

**Ask the other volunteer and whoever writes the program first.** Know before you start:

- **It doesn't bring back anything removed since.** A restore carries out every removal on the
  list again, however old the backup, **including ones made by mistake**. Deleted accounts stay
  deleted, and tags and Roles taken away stay taken away.
- **Everything else saved after that time is lost.**
- **It goes back 30 days at most.** The storage removes what is older.
- **The copy can't be removed by anyone for 30 days**, not by you, the account's owner or AWS. It
  is paid for like the backups, until AWS removes it by itself.
- **So it can keep personal data that has been erased from the site for longer than the usual 30
  days: about 60**, when the copy is made about a month after the erasure.
- **Copies of the database you [set aside on the server](#set-the-database-copies-aside)** must
  be deleted by their last day, even if you give up on the restore or move to a new server.

**If the server may have been broken into**, do
[these two things first](#if-the-server-may-have-been-broken-into), and restore onto a new one.
Otherwise, if you will use the same server, stop its hourly backups:

```sh
sudo systemctl stop bunnyarchives-backup.timer
```

**If you then decide not to restore**, start them again with
`sudo systemctl start bunnyarchives-backup.timer`.

### If the server may have been broken into

Before you make the copy:

1. **Stop the old server**: steps 3 and 4 of
   [Deal with the old server first](#deal-with-the-old-server-first).
2. **End its sign-in to the storage.** First wait until **Instance state** says **Stopped**, as a
   server that is still shutting down could sign in again afterwards. Whoever broke in may have
   copied that sign-in out of the server, and stopping the server doesn't end a copy of it. On the
   AWS website, choose the old server's region at the top right, then:
   1. **CloudFormation**, **Stacks**, the stack the old server was made from
      (`bunnyarchives-server`, unless it was itself a restored one), the **Resources** tab.
   2. On the line **Role**, press the link under **Physical ID**. It opens the server's *role*,
      which is what the server signs in as.
   3. The **Revoke sessions** tab, **Revoke active sessions**. Tick *I acknowledge that I am
      revoking all active sessions for this role*, and press **Revoke active sessions**.

   AWS adds a rule named `AWSRevokeOlderSessions` to the role. Wait a few minutes before you go on.

**Don't start the old server again**: a server that starts gets a new sign-in, which works.

### Choose the time

Choose a time **from before anything went wrong**, and give it some room: if you aren't sure when
it began, go further back. Times here are **in UTC**, which may not be yours. A backup is made
about once an hour, so a time of 14:30 gives you, as its newest, the backup of about 14:00.

### Make the copy

On the AWS website, not on the server:

1. Sign in as yourself, choose **US West (Oregon)** at the top right, where the backups are, and
   press the **CloudShell** button (`>_`).
2. Get the newest version of the program:

   ```sh
   cd ~
   git clone https://github.com/dcltdw/bunnyarchives.git
   cd ~/bunnyarchives
   git checkout main
   git pull
   ```

   If the second line says that the folder is there already, that is fine.
3. Find the name of the backups bucket:

   ```sh
   aws cloudformation describe-stacks --region us-west-2 --stack-name bunnyarchives-storage \
       --query 'Stacks[0].Parameters' --output table
   ```

   The value beside **BackupsBucketName** is `<BACKUPS>`.
4. Make the copy, with your date and time, in UTC, inside the quotes:

   ```sh
   python3 -m deploy.backups_as_of <BACKUPS> "2026-03-01 14:30"
   ```

It first shows what it would copy, and has changed nothing yet:

```text
The backups as they were at 2026-03-01 14:30 UTC:

  <date>: 24 backups, 98 files, 3.1 MB
  2026-03-01: 15 backups, 61 files, 2.0 MB

In all 30 days, 708 backups, 2900 files, 92.5 MB. The newest backup in it was stored at <date> <time> UTC.

They are copied into a new folder of the same bucket: as-of-20260301-1430-made-20260305-1015
Nothing is removed or changed. Nobody can remove the copy for 30 days: ...

Type "copy" to make the copy, or anything else to stop:
```

**Read it.** Is the newest backup from when you expected? To go on, type `copy` and press Enter.
Anything else stops, and nothing is copied.

It can take some minutes. **Press a key in the window now and then**: CloudShell closes a window
that nobody has touched for 20 to 30 minutes, and doesn't count a program that is running. It is
finished when it says:

```text
Done. The copy is whole: 2900 files in the folder as-of-20260301-1430-made-20260305-1015
```

**Note that name**: it is `<NAME>` below. Instead, it may say:

| It says | What to do |
|---|---|
| *The copy stopped part way*, or the window closed before *Done* | The copy isn't whole, and a restore won't take it. Wait a minute and run the same command again: it makes a new folder. |
| *There is nothing to copy* | No backup had been made by that time. Check that it is in UTC, and the year. |
| *keeps each file for 30 days* | The time is too long ago. It says how far back you can ask for. |
| *hasn't come yet* | The time is in the future: perhaps it isn't in UTC. |
| *already holds something* | Wait a minute, and run it again. |
| *The storage couldn't be looked at* | Check that you are signed in to the site's AWS account, and the bucket's name. |

### Restore from the copy

Choose the server as in [step 1](#1-choose-the-server). Then do [step 2](#2-restore-the-backup)
with the copy's name:

```sh
sudo bunny restore --from <NAME> --replace
```

**Type `--from` first, as here.** A server with an older version then does nothing, and only
prints a line beginning *Use:* or *Usage:*. Typed the other way round, it might leave the name off
and restore the newest backup. If you see that line, either:

- [build a new server](#build-a-new-server), which has the newest version and backs up nothing
  before the restore, or
- update this one, but **first
  [set the database copies aside](#set-the-database-copies-aside)**: an update can remove one
  from before the damage. Then:

  1. [Update the server](server.md#update-the-site).
  2. **Straight afterwards** run `sudo systemctl stop bunnyarchives-backup.timer` again: an
     update first makes a backup of what is on the server, and then starts the hourly backups
     again, the first of them a minute later. The copy you made on the AWS website is not changed
     by that.
  3. Run `sudo bunny restore --from <NAME> --replace` again.

Before it asks anything, it says *The backup is taken from the copy*, and the time the copy is of.
**See that the backup it offers is from before the damage.** The older it is, the more removals
it lists: [check the number](#2-restore-the-backup) all the same. Then go on with steps
[3](#3-move-the-web-address) to [8](#8-open-the-site) as usual.

Once you have opened the site, backups go to their usual place, not into the copy.

**Until a new backup has been made there, a restore without `--from` takes the damaged one.** If
you restore again, for example because the time was wrong, give `--from` again.

### Set the database copies aside

For when something on the site has been damaged or lost, and you are about to update the server.
**An update can remove older copies of the database kept on the server**, perhaps the last one
from before the damage. So, before you update:

1. List them:

   ```sh
   sudo ls -A /var/lib/bunnyarchives/before-update
   ```

   If it shows nothing, or says *No such file or directory*, there are none to keep: go on to the
   update.
2. Otherwise copy them, and list the copy:

   ```sh
   sudo cp -a /var/lib/bunnyarchives/before-update/. /var/lib/bunnyarchives/set-aside
   sudo ls -A /var/lib/bunnyarchives/set-aside
   ```

   **Check that every name in the first list is in the second.** If one is missing, or there is
   an error, don't update: ask whoever writes the program, or build a new server. The copies are
   still in `before-update`, as nothing has been updated.

You can't restore from these copies yourself. If the restore doesn't bring back what is needed,
tell whoever writes the program that you have them. **Never put one in place of the database by
hand**: that would bring back what has been erased.

**Don't delete `set-aside` yet.** Nothing deletes it by itself, and it can hold personal data
that has since been erased from the site. [Step 8](#delete-the-copies-you-set-aside) says when
and how to delete it. **Now work out its last day**, 30 days after the date at the start of the
oldest name (`20260301T...` was made on 1 March 2026), and put it in both volunteers' calendars.
If it has passed already, ask whoever writes the program today. Keep to that day even if you give
up on the restore or move to a new server. Step 8 gives the one exception. Don't start a server
you have left to delete the folder: ask whoever writes the program to delete that server by then.

Now go back to the step that sent you here, and update.

### Backups after going back

After damage or a break-in, **backups may go on failing for days**, because what is damaged is
still in the usual place until its 30 days are over (days go by UTC):

- If **yesterday's** stored backups are damaged, today's are stored but don't count as good:
  `sudo bunny backup` says that the newest backup of yesterday *couldn't be fetched and opened*.
- If **today's** are damaged, none may be made for the rest of the day, and the next day's don't
  count either.
- A server that was broken into may also have stored rubbish for **days that haven't come yet**,
  which can stop backups on each of those days, for weeks.

**Run `sudo bunny status` every day until it shows a good backup made that day.** After a
break-in, go on looking for 30 days. **The first day it doesn't, tell whoever writes the
program**: until backups work again, what is saved on the site can be lost.

## 1. Choose the server

**If you can sign in to the server and it works**, and the trouble is in what is on it, use it:
go on to [step 2](#2-restore-the-backup).

**Otherwise build a new one**, in Ohio or, if Ohio is down, in Oregon.

### Deal with the old server first

A replaced server that is started again goes on storing backups of its old data, and a later
restore would take the newest of them. So, in this order:

1. **Tell the other volunteer** that you are moving the site, and that the old server must stay
   stopped. The alert that the site is down reaches them too, and they would otherwise start it.
2. If you can still sign in to it, and what is on it is right (the trouble is the machine, not
   the data), make a last backup, send what waits to the removal list, and switch its hourly
   backups off for good:

   ```sh
   sudo bunny backup
   sudo bunny manage send_removals
   sudo systemctl disable --now bunnyarchives-backup.timer
   ```

   **If you can sign in but the data is wrong**, don't back it up. Do still send what waits to the
   removal list, before you switch the backups off: type the last two of those, in that order.
   What was removed is then not brought back by the restore. If the server may have been broken
   into, ask first, as what waits could be false.
3. **Stop it**: on the AWS website, in Ohio, **EC2**, **Instances**, tick
   **bunnyarchives-server**, **Instance state**, **Stop instance**. **Never *Terminate
   instance*.**
4. **Rename it**, so that nobody starts it by mistake: with it ticked, open the **Tags** tab
   below, **Manage tags**, change the value of **Name** to `OLD-DO-NOT-START`, and save.

**If it can't be reached just now, stop and rename it as soon as it can be**, the same day. If it
turns out that you must go back to using it, switch its backups on again with
`sudo systemctl enable --now bunnyarchives-backup.timer`.

### Build a new server

It costs about $33 a month more, until one of the two is deleted.

1. On the AWS website, at the top right, choose **US East (Ohio)** or **US West (Oregon)**, where
   the new server is to be. Below, `<REGION>` is `us-east-2` for Ohio and `us-west-2` for Oregon.
2. Press the **CloudShell** button (`>_`), and get the newest version of the program:

   ```sh
   cd ~
   git clone https://github.com/dcltdw/bunnyarchives.git
   cd ~/bunnyarchives
   git checkout main
   git pull
   git rev-parse HEAD
   ```

   If the second line says that the folder is there already, that is fine. The last prints 40
   letters and digits: that is `<COMMIT>`.
3. Find the names of the two buckets:

   ```sh
   aws cloudformation describe-stacks --region us-west-2 --stack-name bunnyarchives-storage \
       --query 'Stacks[0].Parameters' --output table
   ```

   The values beside **BackupsBucketName** and **RemovalsBucketName** are `<BACKUPS>` and
   `<REMOVALS>`.
4. Find Ubuntu's picture:

   ```sh
   aws ssm get-parameter --region <REGION> \
       --name /aws/service/canonical/ubuntu/server/26.04/stable/current/arm64/hvm/ebs-gp3/ami-id \
       --query Parameter.Value --output text
   ```

   It prints something like `ami-0123456789abcdef0`: that is `<AMI>`.
5. Make the server. `<ADDRESS>` is **the site's own web address**, as before, without
   `https://`, such as `larp.example.org`:

   ```sh
   cd ~/bunnyarchives
   aws cloudformation create-stack --region <REGION> \
       --stack-name bunnyarchives-restored \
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
   aws cloudformation wait stack-create-complete --region <REGION> \
       --stack-name bunnyarchives-restored
   aws cloudformation describe-stacks --region <REGION> --stack-name bunnyarchives-restored \
       --query 'Stacks[0].Outputs' --output table
   ```

   After a few minutes you see a table with **Address**, four numbers with dots between them.
   **Note them**: they are needed in step 3. If it fails, see
   [Make the server](server.md#6-make-the-server). If there is a `bunnyarchives-restored` from an
   earlier time, use `bunnyarchives-restored-2`.
6. Wait ten minutes, then sign in to the new server: **EC2** in that region, **Instances**, tick
   **bunnyarchives-restored**, **Connect**, the **Session Manager** tab, **Connect**. There,
   type:

   ```sh
   sudo grep 'is installed, and the site is at' /var/log/cloud-init-output.log
   ```

   It should print `<COMMIT> is installed, and the site is at https://<ADDRESS>/`. If it prints
   nothing, see [Check the server](server.md#8-check-the-server).

> **Don't run the setup wizard, and don't run `start_setup`.** The new server has an empty
> database, and the backup must be restored before anyone uses the site. If somebody has run the
> wizard all the same, the real backups are safe: the server writes nothing over backups it
> neither made nor restored from. Go on to step 2, which moves what they set up aside, and **don't
> run `sudo bunny backup --confirm`**, which would put it ahead of the real backups.
>
> Until you have restored, `sudo bunny backup` on such a server says that *nothing was written to
> the backups storage*, and so do the hourly run in its log and, after that, `sudo bunny status`.
> On a server you have just built, that is as it should be.

## 2. Restore the backup

On the server:

```sh
sudo bunny restore --replace
```

`--replace` says that the databases that are there may be replaced. On a new server those are
the empty ones. They are moved into a folder of their own in
`/var/lib/bunnyarchives/before-restore`, named for the time they were set aside.

Those folders are deleted after 30 days, as backups are, by the daily tidy, so that what has been
purged doesn't stay on the server for good. (Not while the site is still closed after the
restore, nor while the database is damaged: see
[If the tidy keeps old copies](server.md#if-the-tidy-keeps-old-copies).) To keep one longer, give
it another name:

```sh
sudo ls /var/lib/bunnyarchives/before-restore
sudo mv /var/lib/bunnyarchives/before-restore/<FOLDER> /var/lib/bunnyarchives/before-restore/keep-<FOLDER>
```

A folder you have renamed stays until you delete it yourself.

If you have to sign in again while it runs, see [If it stops part way](#if-it-stops-part-way).

You should see something like:

```text
Stopping the site.
Looking for the newest good backup. This can take a few minutes.
The backup to be restored was made <date> <time> UTC, 25 minutes ago. It holds 96 accounts, last changed <date> <time> UTC.
The database here now holds 0 accounts, with nothing ever changed. It is moved aside, not deleted.
The uploaded files here are moved aside too, not deleted.
2 removals on the list aren't in that backup. They are carried out once it is in place, except where it says not. Some may be about things newer than the backup.
  accounts deleted: 1
  tags or Roles taken from people: 1
  entry <id>: deleted (person <id>)
  entry <id>: taken-away (grant <id>), the Role '<name>', of the person <id>
All of these are also in a file: sudo cat /var/lib/bunnyarchives-update/to-be-removed.txt
If that is far more than you expect, stop, and ask the other volunteer and whoever wrote the program.
Type "restore" to restore that backup, or anything else to stop:
```

**If it says *That backup is from before the site kept files***, the backup is older than the
[database of uploaded files](server.md#the-two-databases). The files on this server are moved
aside and **none are put back**. If any had been uploaded since that backup, stop, and ask
whoever writes the program.

**Read it before you type.** Is that the time you expected, and about the right number of
accounts? Lines that start *Passed over:* name newer backups that couldn't be used, and why, so
the one offered is older than it might have been.

**Then look at what is to be removed.** The removal list holds what has been deleted or taken
away, so that a restore doesn't bring it back. A backup that is up to an hour old lacks only the
removals of the last hour or so, which is usually a handful or none; an older one lacks more. A
server that has been broken into could have added false ones, which would remove real people's
accounts and roles.

**If a number is far larger than you expect, stop** (press Enter), and ask the other volunteer and
whoever wrote the program. Saying no changes nothing on the server, and it doesn't take false
entries off the list: they are still there the next time.

Under the numbers is a line for each entry, starting with *entry*; only the first 20 are on the
screen if there are more. All of them are also added to a file, which whoever looks after the
program can work from. After you have stopped, you can read it. Unless a restore was already
unfinished, you can also see who a person in it is, if the server's database has them:

```sh
sudo cat /var/lib/bunnyarchives-update/to-be-removed.txt
sudo bunny manage who_is <ID>
```

**If it asks you to type `older`**, a newer backup is there and couldn't be fetched or listed,
though it was tried three times. That is often a passing trouble. **Press Enter to stop, and try
again later.** Type `older` only if it has gone on failing and you accept losing what it says
will be lost. It is a separate question from the one above, which still follows.

To go on, type `restore` and press Enter. If anything is to be removed, it then asks you to type
`remove` and the total, such as `remove 2`. Anything else, at either question, stops: *Nothing was
replaced*, and the site is started again as it was.

**If it says the removal list can't be read just now**, it stops by itself, *Nothing was
replaced*: it couldn't tell you what would be removed, and a restore can't be finished without the
list. Try again later.

You then see:

```text
The backup is in place.
Changing the database to suit this version.
Repeating what was removed since the backup.
Everyone is signed out.
Repeated 2 removals made since the backup.
  entry <id>: ...
  entry <id>: ...
Among them may be things that had been put back after they were removed: ...
The database is as it was <date> <time> UTC, 25 minutes ago, apart from the removals. Anything else done since then has to be done again.
This is also kept in /var/lib/bunnyarchives-update/removed-again.txt
Starting the site, closed to all but root mode.
Restored. The site is running, closed to everyone but root.
Check it as docs/running/restore.md says, then let everyone back in with: sudo bunny open
```

If emails were waiting to be sent when the backup was made, it also says how many *won't be sent,
as they may have been.* They are not sent again: each is listed under **Email** on the site as
given up, for 30 days, with who it was for and what kind it was.

**You need the lines from *Repeated* down in [step 7](#7-check-the-site).** To see them again:

```sh
sudo cat /var/lib/bunnyarchives-update/removed-again.txt
```

Instead, it may say:

| It says | What to do |
|---|---|
| *There is a database here already, so nothing was done* | You left out `--replace`. |
| *There is no whole copy called*, or *isn't the name of a copy* | Check the name after `--from`. A copy that stopped part way, or one over 30 days old, can't be used: [make a new one](#make-the-copy). |
| *removals made on this server haven't reached the removal list yet* | Restoring now would bring back what they removed, and the list can't be reached. Try again later. |
| *There is no backup in storage* | Ask whoever writes the program. Change nothing. |
| *Not one backup could be used* | The keys may be wrong: see [If only one region has the keys](server.md#if-only-one-region-has-the-keys), and ask whoever writes the program. If the keys are right, the backups may be damaged: see [Going back to an earlier time](#going-back-to-an-earlier-time). |
| *Try again later*, *restic failed*, or *Gave up waiting for restic* | The storage couldn't be read. Nothing was replaced. Try again later. |
| *The disk has too little room* | See [If the disk is full](server.md#if-the-disk-is-full), then restore again. |
| *so it was made by a newer version* | If it says *sudo bunny update*: **if you are undoing damage**, first [set the database copies aside](#set-the-database-copies-aside). Then update with the newest version. If you are undoing damage, straight afterwards run `sudo systemctl stop bunnyarchives-backup.timer`, as an update backs up what is on the server and starts the hourly backups again. Then restore again (with `--from`, if you used it). If the backup it offers is from after the damage, press Enter to stop, and [go back to an earlier time](#going-back-to-an-earlier-time). If it says *build a new server*, see [If it stops part way](#if-it-stops-part-way). |
| *The restore stopped part way* | The site is kept stopped. Put right what the line says, such as a [full disk](server.md#if-the-disk-is-full), and run `sudo bunny restore` again. What was here is kept in `before-restore`. If it says the same again, see [If it stops part way](#if-it-stops-part-way). |
| *The database couldn't be changed* | The site is kept stopped. Run `sudo bunny restore` once more. If it says the same, see [If it stops part way](#if-it-stops-part-way). |
| *What was removed hasn't all been repeated* | The same. |
| *The removal list can't be read just now* | Nothing was replaced. Try again later. If a restore wasn't finished already, the site stays stopped until one is. |
| *The removal list couldn't be read, so the restore isn't finished* | The site is kept stopped. Run `sudo bunny restore` again later. |
| *removals on the list haven't been agreed to* | More has come onto the list since you were asked. Run `sudo bunny restore` again: it shows the new total. |
| *These could not be repeated* | The restore is done. See [If a removal could not be repeated](#if-a-removal-could-not-be-repeated). |

## 3. Move the web address

**Only for a new server.** Do it now: nobody can sign in to the new server until the address
leads to it. The site is closed, so visitors only see that.

1. Open the domain's **DNS Records** page in Cloudflare:
   <https://dash.cloudflare.com/?to=/:account/:zone/dns/records>.
2. Find the **A** record with your host name, such as `larp`, and select **Edit**.
3. In **IPv4 address**, type the four numbers of the new server. Leave **Proxy status** at
   **DNS only**, with a grey cloud. Select **Save**, and change nothing else.
4. Wait five minutes, then on the new server:

   ```sh
   sudo systemctl restart caddy
   ```

   This makes it get its certificate.

Open `https://<ADDRESS>/` in your browser. You should see a page headed *Closed while it is
restored*. If the browser warns about the certificate, wait a few minutes and do step 4 again.

## 4. Get a root holder in

Open `https://<ADDRESS>/sign-in/`, and sign in with your password and the code from your
authenticator app, as they were at the time of the backup. Then press your name at the top,
**Switch to root mode**, and give your password again. A banner says that the site is closed to
everyone else.

**If your password was changed since the backup**, it no longer works: the list of removals
holds no passwords, so the old one is emptied rather than brought back. **If your authenticator
app was reset or replaced since then**, the old one is removed again, and signing in asks you to
set an app up.

If you can't sign in, whether it is the password or the app, type this on the server, with your
email address:

```sh
sudo bunny manage reset_sign_in <EMAIL>
```

You should see:

```text
Their sign-in has been reset: any authenticator app they had is removed, and they have been signed out everywhere.
Temporary password (shown only now): ...
```

Sign in with that password, hyphens included, choose your own, and set up the app again.

**If it says that your email address has yet to be confirmed**, you confirmed it after the backup
was made. A closed site sends no link, so add `--confirm-email` to the command:

```sh
sudo bunny manage reset_sign_in --confirm-email <EMAIL>
```

## 5. Payments from Stripe

*Nothing to do yet: the site takes no payments. The piece that adds them (piece 19) writes this
step: fetching the payments that the restored database doesn't know about.*

## 6. The event laptop

*Nothing to do yet: there is no event laptop. The piece that adds it (piece 36) writes this step:
having the laptop send its changes again.*

## 7. Check the site

Go through all of these: on the site in root mode, and on the server.

1. **Read the lines under *Repeated*.** Each is something removed after the backup, which has
   been removed again:

   | In the line | What was done again |
   |---|---|
   | *deleted* | Something was deleted. The word after it says what, such as `role` or `person`. |
   | *purged* | Content was removed for good, such as a name and email address. |
   | *taken-away* | A Role or tag was taken from a person. |
   | *tags-dropped* | Tags were taken out of a Role. |
   | *password-changed* | Someone's password was changed. It is now empty. |

   **Look for things that had been put back**: a Role that was taken away by mistake and then
   given back, say, is taken away again. Put back what should be there, or ask whoever writes the
   program if you can't.

   Two things to do with skills:

   - **A skill that was deleted and put back after the backup** is deleted again. Someone with
     `DeletedContentReader`, and the tag that changes that skill, ticks **Also include deleted
     skills** on **Skills**, opens it and puts it back.
   - **A revision that was committed after the backup** is lost from the skill, which has its
     older text again, and its working copy is deleted. Put the working copy back in the same
     way, check its text, and have it committed again. It holds what it held at the backup. If
     it was changed after that, or wasn't made yet, revise the skill and type the changes again.
2. **To see who a person is**, deleted or not, take the long ID after *person* and, on the
   server:

   ```sh
   sudo bunny manage who_is <ID>
   ```

   It gives their name and email address, unless those have been removed for good.
3. **Everyone in a *password-changed* line can't sign in** until they are given a new password:
   open the **People** menu at the top of the site, then **People**, then **Set a temporary
   password** beside their name. Note who they are, to do it and tell them.

   **An account whose address was confirmed after the backup is unconfirmed again**, and needs a
   new link. Once the site is open, signing in offers to send one. On its page they type their
   password, or the temporary one that you set.
4. **Everything else saved after the backup is gone**: new accounts, edits, things given to
   people. Make again what matters.
5. Open **People's access**: the right people hold root and the other Roles.
6. Look at something that you know was changed lately, and see that it is as you expect.
7. On the server, `sudo bunny status` should say *Site: active*, *Web server: active*,
   *Answers: yes* and that the site is closed. A new server says *Last good backup: none yet*:
   nothing is backed up while the site is closed.

### If a removal could not be repeated

The restore printed *These could not be repeated*, and a line for each, with why. **The site
can't be opened until each one has been done or skipped.** Each line starts with *entry* and
either a long ID or a name such as `2026/01/<ID>.json`.

**Deal first with one that would take root from somebody**: until it is done, that person still
holds root on the closed site, and can sign in and use it.

| Why | What to do |
|---|---|
| *would leave fewer than ... people with root* | In root mode, **People's access**, give root to another person. `sudo bunny open` then does the removal. |
| *doesn't know*, or *It may need: sudo bunny update* | If you restored to undo damage, first [set the database copies aside](#set-the-database-copies-aside). Then update the server: `sudo bunny update <COMMIT>`, with the newest version, and `sudo bunny open`. |
| *shares its id with another entry* | Two entries claim to be the same removal, which the program never writes: **one may be forged.** Ask the other volunteer and whoever writes the program. Skipping the wrong one of the two lets `sudo bunny open` do the other. |
| Anything else | Ask whoever writes the program. |

Updating while the site is closed still trims the copies of the database from before updates, as
any update to another version that works does: it keeps only the one it has just made and the two
newest before it, and removes what a copy that was cut off had left.

**Skipping one** means it is never done: what it was to remove stays on the site. Do it only when
you are sure, or have been told to, for one entry at a time. On the server, with the ID or name
that follows the word *entry*:

```sh
sudo bunny manage repeat_removals --skip <ID or name>
```

It shows the entry again, and asks you to type `skip` and a few characters of its ID. It then says
*Skipped entry*. If what it named should still be gone, remove it by hand on the site.

**If it says that removals this database says are on the list aren't there**, something has gone
from the list, which should never happen. Those can't be repeated. Tell whoever writes the
program.

## 8. Open the site

Until you open the site, the daily tidy keeps every old copy of the database on the server:
those made before updates, and those that restores set aside. **Once it is opened, the next tidy
deletes the ones over 30 days old.** If you think one may still be needed, because something is
missing or wrong that the restore didn't put right, don't open the site yet: ask whoever writes
the program. (The copies **you** put in `/var/lib/bunnyarchives/set-aside` aren't among these:
see [Delete the copies you set aside](#delete-the-copies-you-set-aside), at the end of this
step.)

When everything above is right, on the server:

```sh
sudo bunny open
```

You should see *The site is open.* It reads the removal list once more first. If more is to be
removed, such as something that has come onto the list since, it says how many of each kind,
lists each entry as in [step 2](#2-restore-the-backup), and asks you to type `remove` and the
total. If you type anything else, nothing is removed and the site stays closed.

**To leave one of them out**, type anything else, then skip it with the ID or name that follows
the word *entry* (read [Skipping one](#if-a-removal-could-not-be-repeated) first), and run
`sudo bunny open` again:

```sh
sudo bunny manage repeat_removals --skip <ID or name>
```

If it says the list couldn't be read, try again later. If it
says *The site doesn't answer, so nothing was changed*, run `sudo bunny recover`, then
`sudo bunny open` again.

Then start the backups again, make one, and see that it worked:

```sh
sudo systemctl start bunnyarchives-backup.timer
sudo bunny backup
sudo bunny status
```

You should see *Backed up.*, and a *Last good backup* of a moment ago. (After going back to an
earlier time, you may not: see [Backups after going back](#backups-after-going-back).) There is
nothing to confirm, on a new server too: having restored from the backups, it may
[add to them](server.md#backups). Then tell people what they need to do again.

**After moving to a new server**, it is the site's server: where other pages say
`bunnyarchives-server` and Ohio, read the new name and its region. The alerts go on working, as
they go by the web address. Leave the old server stopped, and ask whoever writes the program
about deleting it.

### Delete the copies you set aside

**If you [set database copies aside](#set-the-database-copies-aside)**, delete the copies
**you** put in `/var/lib/bunnyarchives/set-aside` as soon as the restored site is open, right
and backed up (`sudo bunny status` shows a good backup made since you opened it), and at the
latest 30 days after the date at the start of the oldest name there. **Only if the site is still
closed after a restore, or its database is damaged, on that day: don't delete yet. Ask whoever
writes the program that same day**, and delete as soon as they say it isn't needed.

If you didn't restore, delete them once the trouble is put right, and by the same last day.

```sh
sudo rm -rf /var/lib/bunnyarchives/set-aside
```

## Emails to expect

Both of you may get [alerts](server.md#what-each-alert-means-and-what-to-do) while restoring.
Each sends a second email when it is over.

| Alert | Why | It ends |
|---|---|---|
| `bunnyarchives-site-down` | The site is stopped for more than a few minutes, or the address doesn't yet lead to a server with a certificate. | When the site answers at the address. |
| `bunnyarchives-backup-too-old` | **No backup is made while the site is closed**, so that a half restored or unchecked database can't become the newest one. A new server has none at all. | After `sudo bunny open` and the next backup. |
| `bunnyarchives-certificate-running-out` | A new server has no certificate until the address leads to it. | A few minutes after step 3. |
| `bunnyarchives-disk-nearly-full` and `bunnyarchives-removals-waiting` | Only if no server has sent its figures for half an hour. | When one does. |

While the site is closed, what you do in root mode is saved, and removals are still added to the
removal list, but **nothing is backed up until it is opened**. So don't leave it closed for long,
and do no more in it than the checks need.

## If it stops part way

A dropped connection, a power cut or a failure can stop a restore. **Once the database has begun
to be replaced, the site is kept stopped** until the restore is finished, so that it is never open
with removed things back. Sign in again and type:

```sh
sudo bunny status
```

- *A restore isn't finished, so the site is kept stopped*: run `sudo bunny restore`, without
  `--replace`. It starts the restore over, and asks its questions again. Don't delete any file
  to get the site started. A restore [from a copy](#going-back-to-an-earlier-time) is finished
  from the same copy, and says so: you needn't give `--from` again.
- *The site is closed to all but root mode*, and nothing about an unfinished restore, though the
  restore never said *Restored*:
  - if it had not said *The backup is in place*, nothing was replaced. Run
    `sudo bunny restore --replace` again (`sudo bunny restore --from <NAME> --replace` if it was
    from a copy), or `sudo bunny open` to open the site as it was.
  - if it had, the restore finished. Go on with [step 3](#3-move-the-web-address).
- Neither: nothing was replaced.

**If it stops the same way again**, the fault may be the program's. A server with an unfinished
restore can't be updated: `sudo bunny update` refuses. Once the program has been fixed, or a newer
version is wanted, [build a new server](#build-a-new-server) with that version, stop and rename
this one as in [Deal with the old server first](#deal-with-the-old-server-first), and restore on
the new one. Tell whoever writes the program what it said.

## The practice restore

Do one before the site opens, and then once a year, using only this page. It restores onto a
second server in Oregon, which reads the real backups and the real removal list and **can write
nothing to them**. The real site goes on running, and no alerts are sent for the practice one. It
costs about a dollar.

**The practice server holds a real copy of everyone's data: delete it the same day.**

1. Do steps 1 to 4 of [Build a new server](#build-a-new-server), choosing **US West (Oregon)**.
   Don't stop or back up the real server.
2. Choose a spare web address that nothing uses yet, such as `practice.example.org`, which is
   `<SPARE>` below. Then make the server:

   ```sh
   cd ~/bunnyarchives
   aws cloudformation create-stack --region us-west-2 \
       --stack-name bunnyarchives-practice \
       --template-body file://deploy/aws/server.yaml \
       --capabilities CAPABILITY_IAM \
       --parameters \
           ParameterKey=SiteAddress,ParameterValue=<SPARE> \
           ParameterKey=Commit,ParameterValue=<COMMIT> \
           ParameterKey=AmiId,ParameterValue=<AMI> \
           ParameterKey=Practice,ParameterValue=true \
           ParameterKey=BackupsBucketName,ParameterValue=<BACKUPS> \
           ParameterKey=RemovalsBucketName,ParameterValue=<REMOVALS>
   aws cloudformation wait stack-create-complete --region us-west-2 \
       --stack-name bunnyarchives-practice
   aws cloudformation describe-stacks --region us-west-2 --stack-name bunnyarchives-practice \
       --query 'Stacks[0].Outputs' --output table
   ```

3. In Cloudflare, **add** a new **A** record for the spare address, with the four numbers from the
   table, **DNS only**. Don't touch the real site's record.
4. Wait ten minutes, sign in to **bunnyarchives-practice** as in step 6 of
   [Build a new server](#build-a-new-server), and do [step 2](#2-restore-the-backup). It also
   says that this is a practice server.
5. Run `sudo systemctl restart caddy`, then do steps [4](#4-get-a-root-holder-in),
   [7](#7-check-the-site) and, with `sudo bunny open` alone, [8](#8-open-the-site), at the spare
   address. It makes no backups.
6. Write down how long it took, and anything on this page that was unclear or wrong.
7. **Delete it**, in CloudShell, in Oregon:

   ```sh
   aws cloudformation delete-stack --region us-west-2 --stack-name bunnyarchives-practice
   aws cloudformation wait stack-delete-complete --region us-west-2 \
       --stack-name bunnyarchives-practice
   ```

   The second waits, and prints nothing. In **EC2** in Oregon, the server should show as
   *Terminated*. Delete the spare address's record in Cloudflare.
