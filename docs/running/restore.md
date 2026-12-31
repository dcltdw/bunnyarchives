# Restoring the site

For the volunteers who look after the site. You don't need to have built it. Read the whole page
once before you start. How to sign in to the server and to AWS is in
[Looking after the server](server.md).

A restore puts the database back as it was at the last backup, and then removes again whatever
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

Also: [emails to expect](#emails-to-expect), [if it stops part way](#if-it-stops-part-way) and
[the practice restore](#the-practice-restore).

In the commands, where you see a word between `<` and `>`, type yours, without the `<` and `>`.

## Restore, or wait?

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
    more than a few minutes old is probably in it already. It can't yet go back to an earlier time.
  - anything **deleted or taken away** since that backup is deleted or taken away again, whether
    or not that was a mistake.
- **If you are going to restore because of a change that has only just been made**, don't let it
  be backed up: stop the hourly backups first, on the server:

  ```sh
  sudo systemctl stop bunnyarchives-backup.timer
  ```

  They are started again in [step 8](#8-open-the-site).
- **The server is gone or broken**, and can't be put right: restore onto a new one.

## 1. Choose the server

**If you can sign in to the server and it works**, and the trouble is in what is on it, use it:
go on to [step 2](#2-restore-the-backup).

**Otherwise build a new one**, in Ohio or, if Ohio is down, in Oregon.

### Deal with the old server first

If you can still sign in to it, and what is on it is right (the trouble is the machine, not the
data), make a last backup and send what waits to the removal list:

```sh
sudo bunny backup
sudo bunny manage send_removals
```

Then, whether or not you could do that, **stop it**: on the AWS website, in Ohio, **EC2**,
**Instances**, tick **bunnyarchives-server**, **Instance state**, **Stop instance**. **Never
*Terminate instance*.**

**If it can't be reached just now, stop it as soon as it can be**, the same day. While it runs it
goes on storing backups of its old data, and a later restore would take the newest of them.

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
> database, and the backup must be restored before anyone runs the setup page. An empty site that
> has been set up is backed up within the hour, and would then be the newest backup. If somebody
> has run it, stop, and ask whoever writes the program.

## 2. Restore the backup

On the server:

```sh
sudo bunny restore --replace
```

`--replace` says that the database that is there may be replaced. On a new server that is the
empty one. It is not deleted: it is moved into `/var/lib/bunnyarchives/before-restore`.

You should see something like:

```text
Stopping the site.
Looking for the newest good backup. This can take a few minutes.
The backup to be restored was made <date> <time> UTC, 25 minutes ago. It holds 96 accounts, last changed <date> <time> UTC.
The database here now holds 0 accounts, with nothing ever changed. It is moved aside, not deleted.
Type "restore" to restore that backup, or anything else to stop:
```

**Read it before you type.** Is that the time you expected, and about the right number of
accounts? Lines that start *Passed over:* name newer backups that couldn't be used, and why, so
the one offered is older than it might have been.

To go on, type `restore` and press Enter. Anything else stops, *Nothing was replaced*, and the
site is started again as it was.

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
Starting the site, closed to all but root mode.
Restored. The site is running, closed to everyone but root.
Check it as docs/running/restore.md says, then let everyone back in with: sudo bunny open
```

**Copy everything from *Repeated* down into a note.** You need it in
[step 7](#7-check-the-site).

Instead, it may say:

| It says | What to do |
|---|---|
| *There is a database here already, so nothing was done* | You left out `--replace`. |
| *removals made on this server haven't reached the removal list yet* | Restoring now would bring back what they removed, and the list can't be reached. Try again later. |
| *There is no backup in storage* | Ask whoever writes the program. Change nothing. |
| *Not one backup could be used* | The keys may be wrong: see [If only one region has the keys](server.md#if-only-one-region-has-the-keys), and ask whoever writes the program. |
| *so it was made by a newer version* | Update the server first: `sudo bunny update <COMMIT>`, with the newest version. Then restore again. |
| *restic failed*, or *Gave up waiting for restic* | The storage couldn't be read. Try again later. |
| *The removal list couldn't be read, so the restore isn't finished* | The site is kept stopped. Run `sudo bunny restore` again later. |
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
authenticator app, as they were at the time of the backup. Then press **Switch to root mode** at
the top, and give your password again. A banner says that the site is closed to everyone else.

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

## 5. Payments from Stripe

*Nothing to do yet: the site takes no payments. The piece that adds them (piece 19) writes this
step: fetching the payments that the restored database doesn't know about.*

## 6. The event laptop

*Nothing to do yet: there is no event laptop. The piece that adds it (piece 36) writes this step:
having the laptop send its changes again.*

## 7. Check the site

Go through all of these, in root mode.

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
2. **To see who a person is**, take the long ID after *person* and open
   `https://<ADDRESS>/access/<that ID>/`.
3. **Everyone in a *password-changed* line can't sign in** until they are given a new password:
   **People**, at the top of the site, then **Set a temporary password** beside their name. Note
   who they are, to do it and tell them.
4. **Everything else saved after the backup is gone**: new accounts, edits, things given to
   people. Make again what matters.
5. Open **People's access**: the right people hold root and the other Roles.
6. Look at something that you know was changed lately, and see that it is as you expect.
7. On the server, `sudo bunny status` should say *Site: active*, *Web server: active*,
   *Answers: yes* and that the site is closed. A new server says *Last good backup: none yet*:
   nothing is backed up while the site is closed.

### If a removal could not be repeated

The restore printed *These could not be repeated*, and a line for each, with why. **The site
can't be opened until each one has been done or skipped.**

| Why | What to do |
|---|---|
| *would leave fewer than ... people with root* | In root mode, **People's access**, give root to another person. `sudo bunny open` then does the removal. |
| *doesn't know*, or *It may need: sudo bunny update* | Update the server: `sudo bunny update <COMMIT>`, with the newest version. Then `sudo bunny open`. |
| Anything else | Ask whoever writes the program. |

**Skipping one** means it is never done: what it was to remove stays on the site. Do it only when
you are sure, or have been told to, for one entry at a time. On the server, with the long ID that
follows the word *entry*:

```sh
sudo bunny manage repeat_removals --skip <ID>
```

It shows the entry again, and asks you to type `skip` and the first 8 characters of the ID. It
then says *Skipped entry*. If what it named should still be gone, remove it by hand on the site.

## 8. Open the site

When everything above is right, on the server:

```sh
sudo bunny open
```

You should see *The site is open.* It reads the removal list once more first, and does and prints
anything that has come onto it since. If it says the list couldn't be read, try again later.

Then start the backups again, make one, and see that it worked:

```sh
sudo systemctl start bunnyarchives-backup.timer
sudo bunny backup
sudo bunny status
```

You should see *Backed up.*, and a *Last good backup* of a moment ago. Then tell people what they
need to do again.

**After moving to a new server**, it is the site's server: where other pages say
`bunnyarchives-server` and Ohio, read the new name and its region. The alerts go on working, as
they go by the web address. Leave the old server stopped, and ask whoever writes the program
about deleting it.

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
  `--replace`. It starts the restore over. Don't delete any file to get the site started.
- *The site is closed to all but root mode*, and nothing about an unfinished restore, though the
  restore never said *Restored*:
  - if it had not said *The backup is in place*, nothing was replaced. Run
    `sudo bunny restore --replace` again, or `sudo bunny open` to open the site as it was.
  - if it had, the restore finished. Go on with [step 3](#3-move-the-web-address).
- Neither: nothing was replaced.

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
