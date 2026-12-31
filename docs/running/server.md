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
2. **Update**, with that ID in place of `<ID>`:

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
during an event.

**If it says *WARNING: THE BACKUP BEFORE THIS UPDATE FAILED***, the update goes on all the same:
it keeps its own copy of the database on the server, and the new version may be what puts backups
right. When it has finished, [back up by hand](#back-up-now). If that fails too, tell whoever
writes the program.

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
Last good backup: <date> <time> UTC, 12 minutes ago.
```

If it says *Something is stopped*, run `sudo bunny recover`: it starts the site and the web
server.

**You can't go back to an older version** this way once the database has been changed: it says
that the older version *doesn't know a database change already made here*, and changes nothing.
Going back after an update that worked would also lose whatever was saved since, so ask whoever
writes the program. A copy of the database from before each of the last three updates that
worked, still encrypted, is in `/var/lib/bunnyarchives/before-update`.

## Backups

The server backs itself up every hour, by itself, so that at most about an hour of work can be
lost. There is nothing to switch on. Backups start once the site has been set up
([Run the setup wizard](#9-run-the-setup-wizard)): until then there is nothing to lose, and a
server that has been built again must not store its empty database as the newest backup.

Each backup holds the database, still encrypted, the settings file and the web server's settings,
and goes to the backups bucket in Oregon, far from the server. **The keys are not in it**, and no
backup can be opened without them: they are in your shared password manager
([Make the keys](#4-make-the-keys)).

The first backup of each day (days go by UTC) also fetches the last one of the day before and
opens it, to see that it really can be had back.

**Backups are kept for 30 days, and nobody can delete one sooner**: not you, not the account's
owner, not AWS support. AWS then removes them by itself. That is what keeps them safe from a
thief or a mistake. It also means that whatever has been stored stays, and is paid for, for 30
days, including what you have since removed from the site.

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

It can take a few minutes. The site stays open, and saving pauses for a moment while the database
is copied. Instead, it may say:

| It says | What it means |
|---|---|
| *A backup is already running, so this one was left to it.* | The hourly one is at work. Wait a few minutes, then `sudo bunny status`. |
| *An update is running. The backup is made when it has finished.* | Leave the window open. After 15 minutes it gives up, and says so. |
| *This is a practice server, so it makes no backups.* | As it says. |
| *The site isn't set up yet, so there is nothing to back up.* | Nothing is wrong, and nothing was stored. [Finish setting the site up](#9-run-the-setup-wizard). |
| *Backups aren't set up here* | This shouldn't happen on the site's server: tell whoever writes the program. |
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
| *unmet condition check*, in a line that ends `keys.json` | The keys aren't on the server, so the site is stopped too. Run `sudo bunny status`, then `sudo bunny recover`. |
| *Gave up waiting for restic*, or restic failed because it couldn't reach the storage | AWS or the network may be in trouble. Try `sudo bunny backup` later. |
| *The newest backup of ... couldn't be fetched and opened* | Today's backups are being stored, but don't count until this works. Tell whoever writes the program the same day. |
| *No space left on device* | See [If the disk is full](#if-the-disk-is-full). |
| Anything else | Tell whoever writes the program, with the lines from the log. |

**Getting a backup back** has steps of its own, which are still being written. Until then, ask
whoever writes the program, and don't try it on the server yourself.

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
copies) or `/var/lib/bunnyarchives-update`. If that isn't enough, make the disk bigger.

**To make the disk bigger**, on the AWS website, in Ohio: **EC2**, **Volumes**, tick the server's
60 GB disk, **Actions**, **Modify volume**, type the new size, **Modify**. Then
[restart the server](#restart-the-server) at a quiet time: it takes up the new room as it starts,
and `df -h /` shows it. A disk can't be made smaller again, and a bigger one costs more each
month.

## Restart the server

Security updates install themselves, and nothing restarts the server but you. Pick a quiet time,
and never during an event:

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
| Delete either stack, or turn off **termination protection** | It protects the server, its disk and its address. |
| **Terminate** the server, or **release** its address (*Elastic IP*) | The database is on its disk, and the web address points at that number. |
| Change or delete the parameter `/bunnyarchives/keys`, in either region | The database and the backups can only be opened with the keys they were made with. |
| Add a **lifecycle rule** to the removals bucket (its **Management** tab) | Such a rule deletes by itself, whatever the bucket's policy says. A restore needs every entry: one lost can bring back what was removed. |
| Edit or delete the removals bucket's **bucket policy** (its **Permissions** tab) | The policy is what stops an entry being written over or deleted. |
| Turn on session logging | See the top of this page. |
| Make an **access key** for any sign-in | Nothing here needs one, and whoever finds one can use the account. |

To install a new version of the program, use [`bunny update`](#update-the-site), never the
stack.

**If the server's stack ever has to be updated**, because a new version says so, start from the
template the stack was made with, not the newest one. The AWS website shows it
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
backup* (see [Backups](#backups)).
