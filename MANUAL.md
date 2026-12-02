# Boord - User & Admin Manual

Boord is a small, self-hosted app that tracks litchis
from the moment they're picked in the field, through dispatch to the pack
house, to receiving, wages, and reporting. It runs on one local server and
is used from several devices at once - a phone or tablet at each field
station, one or two devices at the pack house gate, and a computer in the
farm office.

This manual is for everyone who touches the app:
- **Field capture staff** - picking teams who log crates as they're picked.
- **Pack house staff** - whoever receives incoming loads at the gate.
- **Farm admin / office staff** - whoever manages workers, wages, reports,
  and the server itself.

## Table of Contents

1. [Overview & Concepts](#1-overview--concepts)
2. [Initial Server Setup](#2-initial-server-setup)
3. [Device Setup](#3-device-setup)
4. [Field App - Capturing the Harvest](#4-field-app---capturing-the-harvest)
5. [Worker ID Badges](#5-worker-id-badges)
6. [Pack House Receiving](#6-pack-house-receiving)
7. [Admin - Dashboard](#7-admin---dashboard)
8. [Admin - Master Data](#8-admin---master-data)
9. [Admin - Payments](#9-admin---payments)
10. [Admin - Reports](#10-admin---reports)
11. [Admin - Planner](#11-admin---planner)
12. [Admin - Settings](#12-admin---settings)
13. [Troubleshooting / FAQ](#13-troubleshooting--faq)
    - [Annexe A: Data Field Reference](#annexe-a-data-field-reference)

---

## 1. Overview & Concepts

### The three device roles

Every device that opens the app is one of exactly three roles:

| Role | Used by | What it does |
|---|---|---|
| **Field** | Picking teams, one device per field station | Logs crates as they're picked, sends "picking slips" (loads) to the pack house |
| **Pack House** | Gate/receiving staff | Sees incoming loads, checks them in when the truck arrives |
| **Admin** | Farm office | Manages workers/teams/blocks/suppliers, calculates wages, runs reports, configures settings |

A device only ever shows the screen for its own role - a field tablet never
sees the admin screens, and vice versa. This keeps each device simple and
hard to misuse by accident.

### Why capture is offline-first

Field stations are often out of signal range. The field app is built so
that **capturing a crate never depends on having a connection** - every
crate is saved on the device first, and quietly synced to the server in
the background whenever a connection is available. A picking team can keep
working through a signal dropout without losing anything or needing to
notice it happened.

### Why the oldest-first, color-coded ordering matters

Litchis are highly perishable - quality drops fast once picked, and drops
faster again once picked fruit sits waiting in the sun. Two places in the
app use the same "traffic light" idea to make that visible at a glance:

- The **pack house's incoming queue** shows the oldest (longest-waiting)
  load first, colored **green → yellow → red** as it ages past the
  thresholds set in Settings (see [chapter 12](#12-admin---settings)).
- The **admin Dashboard's Harvesting and In Transit lists** use the exact
  same coloring, so the office can see at a glance whether fruit is moving
  through fast enough.

This isn't just a UI nicety - it's the app's main quality-control signal:
red means "this has been waiting too long, offload/process it before
anything green."

---

## 2. Initial Server Setup

The app is a single Python service (FastAPI) that serves its own frontend
and stores everything in a local SQLite database file - there's no
separate database server, cloud account, or build step involved. It runs
on one ordinary computer in the farm office (the "server"), and every
other device (field phones/tablets, pack house devices) just opens a web
address pointing at that computer - nothing needs to be installed on
those other devices.

### Prerequisites

- A Windows, Mac, or Linux computer that can be left switched on and
  connected to the network for the whole harvest season - this is the
  "server" referred to throughout this manual. It does not need to be
  powerful; any normal office PC is enough (see the recommended spec
  below).
- Python 3.9 or newer (3.11 is a safe default if installing fresh).
- Network access from every device that needs to reach the app (the same
  Wi-Fi/LAN the farm already uses, or a Tailscale network if devices need
  to reach it from outside the farm's own network - the app itself doesn't
  care which, it just needs to be reachable).
- The app's project folder, copied onto that computer (via USB drive,
  email/zip, or `git clone` - however it was given to you). This manual
  assumes it ends up at **`C:\Boord`** on Windows, or
  `~/Boord` on Mac/Linux; adjust the paths below if you use a
  different location.

#### Recommended server PC spec

This is a lightweight app (one Python process, a local SQLite database, no
heavy computation) - it does not need server-grade hardware, just an
ordinary PC that stays switched on.

| Spec | Minimum | Recommended |
|---|---|---|
| OS | Windows 10/11 64-bit, macOS, or Linux | Same |
| CPU | Any dual-core from the last ~10 years (Celeron/i3-class) | Any modern i3/Ryzen 3 or better |
| RAM | 4 GB | 8 GB |
| Storage | 60 GB free | 128 GB+ SSD |
| Network | Wi-Fi or Ethernet, same LAN as field/pack house devices | Ethernet, with a static IP or DHCP reservation |

The app itself (Python plus all its dependencies) takes up around
150 MB. The database is small - a few hundred KB, growing slowly with the
harvest records - and the 14 rolling backups are smaller still, since they
are only written on days something actually changed. Storage capacity is
not a real constraint here.

A small **UPS (uninterruptible power supply)** is worth adding even
though it's not strictly required: the one real risk on a farm is a power
cut corrupting the SQLite database mid-write, and a UPS gives the PC
enough time to either ride out a brief outage or shut down cleanly. No
GPU or other special hardware is needed.

If the server is a **laptop** rather than a desktop, its own battery
already covers this - a brief power cut just runs it on battery instead
of risking a sudden shutdown mid-write, so a separate UPS isn't needed.
See the lid-close note under
[Setting up on a Windows PC](#setting-up-on-a-windows-pc-step-by-step)
though - that's the one laptop-specific setting that still needs
changing.

### Getting the code onto the server: GitHub (recommended) or USB/zip

The app's source code is kept in a **private** GitHub repository at
`github.com/DawiePieterse/Boord`. Deploying from
GitHub is the recommended way to get it onto a new server, and also the
way to pull future updates onto a server that's already running - it
avoids re-copying files by hand and keeps a clear record of exactly what
code is running. Copying the folder via USB drive or a zip file (see
[Prerequisites](#prerequisites)) still works fine if preferred; skip to
[Step 2](#setting-up-on-a-windows-pc-step-by-step) below if so.

**Step A - Install Git for Windows.**
Go to `git-scm.com/download/win` and download/run the 64-bit installer.
The default options on every screen are fine - just click "Next" through
to "Install". This gives the PC the `git` command used below (Windows
already includes the underlying `ssh`/`ssh-keygen` tools it needs, via
its built-in OpenSSH client).

**Step B - Generate an SSH key for this server.**
Since the repo is private, this PC needs its own key to prove it's
allowed to read it. Open Command Prompt and run:
```bat
ssh-keygen -t ed25519 -C "farm-server"
```
Press Enter three times to accept the default file location and no
passphrase. Then display the public key so it can be copied:
```bat
type %USERPROFILE%\.ssh\id_ed25519.pub
```

**Step C - Add the key to GitHub as a deploy key.**
1. In a browser, go to the repository on GitHub, then
   **Settings → Deploy keys → Add deploy key**.
2. Give it a title (e.g. "Farm server"), paste in the public key from
   Step B, and **leave "Allow write access" unchecked** - this server only
   needs to *read* the code, never push changes back, so a read-only key
   is the safer choice.
3. Click **Add key**.

**Step D - Confirm the connection, then clone.**
Test the key against the repository specifically (a plain `ssh -T
git@github.com` does **not** reliably confirm a deploy key - test against
the actual repository URL instead):
```bat
git ls-remote git@github.com:DawiePieterse/Boord.git
```
This should print a list of branches/commits with no error. If it
prints `Permission denied (publickey)`, the key from Step B wasn't added
correctly in Step C - double check it and retry. Once it works, clone the
repo to wherever the app should live, e.g.:
```bat
git clone git@github.com:DawiePieterse/Boord.git C:\Boord
```
Continue from [Step 2 (Install Python)](#setting-up-on-a-windows-pc-step-by-step)
below - the clone replaces Step 1 (copying the folder by hand).

A fresh clone lands on the `main` branch, which is not a release. Once the
server is otherwise set up, do the release-key steps below and then run
`update_server.bat` once - that is what moves it onto the newest signed
release and is where it stays from then on. The clone itself is the one
moment you are trusting the network rather than a signature, so do it over
a connection you control, not on someone else's WiFi.

**Cutting a new release (developer).**
Farm servers install signed tags, so pushing to `main` deploys nothing on
its own.

The whole release in one command, runnable from any directory:

```
~/Documents/Boord/scripts/ship.sh v2.14
```

It pushes `main`, offers the `frontend/shared/api.js` version bump if it is
still on the old number, runs the signing helper below, and asks once more
before pushing the tag - that last pause is where you check the fingerprint.

To do the signing step on its own, or to see exactly what it refuses and
why, use the helper directly rather than tagging by hand:
```
scripts/release.sh v2.1
```
It refuses to proceed unless the working tree is clean, the tag looks like
`v<number>`, that tag doesn't already exist, a `user.signingkey` is
configured, and `Boord.VERSION` in `frontend/shared/api.js` matches the
tag. That last check matters more than it looks: `Boord.VERSION` is what
every screen prints in its header, and it is how you tell at a glance
whether a device actually picked up an update - a header that disagrees
with the deployed release is worse than no version display at all.

The tag is signed and verified locally, but **not pushed**. Push it
yourself when you're ready for farms to see it:
```
git push origin v2.1
```
Never re-point a tag that has already been pushed. Servers compare the tag
name they are on against the newest tag, so a moved tag silently fails to
re-deploy on any server already sitting on it. Cut a new version instead.

**Trusting the release key (one-time, per server).**
A Boord release is not "whatever is on the `main` branch" - it is a
**tag signed with the release key**. `update_server.bat` refuses to
install a tag that isn't signed by that specific key, which means simply
being able to push to GitHub is not enough to ship code to a farm. That
matters because the server runs as SYSTEM: without this, a stolen GitHub
token would mean code execution on every farm running Boord.

For that check to work, the server needs to know two things - the public
key itself, and which fingerprint to insist on. Only the second is manual.

`install.bat` does most of this for you. It installs Gpg4win if GnuPG is
missing, points git at it, and imports the release key that ships in the
repository as `release-key.asc`. What it cannot do is decide **which** key
to trust - that is the one step a person has to perform.

**The only manual step: record the fingerprint.** In the project folder:
```bat
>data\release_key.fpr echo 67C64CFDD584DD140E58AF6E329C9B9DD0562A9D
```
Substitute the fingerprint you were given by whoever maintains this
install. Type it with the **redirect first**, exactly as shown. `cmd` reads a
digit written immediately before a `>` as a file handle number, so the more
natural `echo <FINGERPRINT>> file` drops the fingerprint's last character
whenever it happens to be a digit - and the next update then fails its
signature check, which reads as tampering rather than as a typo. Leading with
the redirect also avoids the trailing space that `echo foo > file` would
write. Check it:
```bat
type data\release_key.fpr
```
40 characters, nothing else.

> **Why the key can ship in the repository but the fingerprint cannot.**
> They do different jobs. The key is just a key; the fingerprint is the
> decision about which key counts. An attacker who could push to the
> repository could swap `release-key.asc` for their own key and sign a
> release with it - and `data\release_key.fpr` is what catches that,
> because their fingerprint would not match the one on file. It lives in
> `data\`, which is gitignored, so no update can rewrite it. Treat that
> file as the thing that actually protects the farm, and change it only
> when you deliberately rotate the key.

If `data\release_key.fpr` is missing, `update_server.bat` stops and updates
nothing. That is intentional: a server that cannot tell a genuine release
from a tampered one should not be installing either. It also checks that
GnuPG actually runs before trusting any signature check, so a missing gpg
reports itself as a missing gpg rather than as a failed signature.

**Doing it by hand.** If you are not using `install.bat`, install Gpg4win
from `gpg4win.org` (Git for Windows bundles a `gpg.exe` that does **not**
work here - it keeps keys in a `keyboxd` daemon the Git distribution does
not ship, so importing fails with `probably not installed` and processes
zero keys). Then:
```bat
where gpg
git config --global gpg.program "C:/Program Files/GnuPG/bin/gpg.exe"
gpg --import release-key.asc
```
Open a new Command Prompt after installing, since PATH changes do not reach
an already-open window.

**Pulling future updates.**
Once a new signed release is tagged and pushed, update an already-running
server.

The easy way: double-click **`update_server.bat`** at the top of the
project folder. It fetches the release tags, picks the newest `v*` by
version order, **verifies its signature against `data\release_key.fpr`**,
checks it out, installs any new dependencies, and restarts the server (via
the Scheduled Task) all in one step - this is the recommended way to deploy an update,
since it's easy to forget the restart step if done by hand (a checkout
alone does not restart anything, so the running server keeps serving the
old code until it's explicitly restarted).

If the signature check fails, the script stops and changes nothing - the
server keeps running the release it was already on. Do not "fix" this by
checking the tag out by hand; find out why it failed first. The usual
innocent cause is a rotated release key that this server wasn't told
about.

It also **stops the server properly before touching the database**, which
is more than ending the Scheduled Task: ending the task kills the launcher,
and the server process it started can outlive it and carry on serving. The
script checks port 8000 is genuinely free and refuses to migrate if it is
not, because a schema change applied underneath a running server does not
report an error - it just leaves the farm with a database two things
disagree about.

**Being told when a release is out.** Nothing checks by itself unless you
ask it to. Double-click **`setup_update_check.bat`** once and a Scheduled
Task ("Boord Update Check") runs `update_server.bat --check` every morning
at 07:30. That looks for a newer signed release, verifies its signature,
and records what it found - **it installs nothing**. When there is one,
[Settings → Server](#12-admin---settings) in the admin app says so, and
installing it stays a double-click of `update_server.bat` at a time that
suits the pack house.

That task deliberately runs as **you**, not as SYSTEM, unlike the server
and Boord Monitor's heartbeat. Fetching from GitHub uses the deploy key in your own
`%USERPROFILE%\.ssh`, and SYSTEM has a different profile with no key in
it - a check running as SYSTEM would fail `Permission denied (publickey)`
every morning, silently, forever. The trade is that the check only runs
while you are logged on, which is also the only time anyone could act on
what it finds. You can run it by hand at any time:
```bat
update_server.bat --check
```

The manual way, if you'd rather do each step yourself: open Command
Prompt in `C:\Boord` and run:
```bat
git fetch --tags --force origin
git tag --list "v*" --sort=-v:refname
git verify-tag <newest-tag>
git checkout --force <newest-tag>
```
Check the `verify-tag` output names your release key **before** the
checkout - that is the whole point of the exercise. The checkout leaves
git in "detached HEAD" state, which is normal and correct here: the server
tracks releases, not a branch.

Doing it by hand, remember the database step as well, with the server
stopped:
```bat
backend\.venv\Scripts\python.exe backend\migrate.py
```

The checkout itself only touches the app's code - the database, worker
photos and backups all live in the gitignored `data/` folder, and no
checkout ever writes there. If `backend/requirements.txt` changed, re-run
the installer (`install.bat`) or `pip install -r requirements.txt` to pick
up any new dependencies. Since Boord started using proper schema
migrations, that is not optional any more: a release that changes the
database cannot run without them, so `update_server.bat` now stops rather
than starting a server it knows will fail.

Then bring the database itself up to date - see
[Database changes on update](#database-changes-on-update) below.

Then restart the server (see
[Stopping, starting, and restarting the server](#stopping-starting-and-restarting-the-server-task-scheduler)
below).

### Database changes on update

Some releases change the shape of the database - a new column, a renamed
one, a table that did not exist before. The server applies those changes
itself the first time it starts on the new release, so an ordinary update
needs nothing from you.

`update_server.bat` does it a moment earlier, on purpose: with the server
stopped, in its own window, while you are still standing there. A database
change is the one part of an update that touches the farm's own records
rather than just the code, and it should happen where somebody can see it
go wrong - not inside a Scheduled Task at seven in the morning.

**Nothing is changed until a copy has been made.** Immediately before any
database change, Boord writes a complete copy of the database to
`data\backups\pre_migration_<date>_<time>_<what>.db` and keeps the three
most recent. If that copy cannot be written - a full disk, almost always -
the update stops and the database is left exactly as it was, which means
the release you were already running still works.

These copies are deliberately different from the nightly backups next to
them: they are plain `.db` files rather than zips, so putting one back is a
single file copy. They are roughly the size of the database itself, which
is a few hundred KB.

To go back to one, stop the server, copy the file over
`data\boord.db`, then check out the release you were on before and start
the server again. The pre-migration copies are never deleted by the
nightly 14-backup pruner; only a fourth database change removes the oldest
of them.

If a release changes the database and something goes wrong, the update
stops with **THE DATABASE COULD NOT BE MIGRATED** and tells you the two
commands to get back to the previous release. Send the message on rather
than trying the update again.

**Checking an install is sound.** After a fresh install, a database
restore, or any update that worries you, run the self-test:
```bat
backend\.venv\Scripts\python.exe scripts\selftest.py
```
It checks the parts of the app where a wrong answer would look plausible -
the schema migration paths, the copy taken before a migration, the guards
on bulk imports, and the setup wizard's view of how far this farm has got -
along with the database's own schema: that this server is on the newest
schema version, and that it matches what this release expects.
It prints a line per check, ending in PASSED or FAILED. It
reads only; it never writes to the database and needs no internet, so it
is safe to run on the live server at any time, including while people are
using the app. If anything reports FAILED, the message names what
disagreed - send that text on rather than acting on the app's figures.

Either way, remember that each phone/tablet's installed app also needs a
full close-and-reopen afterward to pick up the update - see
[Confirming devices picked up an update](#confirming-devices-picked-up-an-update-version-numbers).

### Removing Boord from a PC

Double-click **`uninstall.bat`**. It stops and unregisters the auto-start
Scheduled Task, removes the firewall rule, deletes
the generated `start_server.bat`, and removes the Python virtual
environment. It then prints what is still on the machine.

**It does not delete `data\`, and it does not delete the project folder.**
That folder holds the harvest database, worker photos, the
wage history, every backup, and the release-key fingerprint - a season of
records that reinstalling does not bring back. Deleting it stays a
deliberate act, so the uninstaller prints the commands rather than running
them:

```bat
xcopy /E /I "C:\Boord\data" "%USERPROFILE%\Desktop\boord-data-backup"
rmdir /s /q "C:\Boord"
```

Copy first, and run the second one from a folder outside `C:\Boord` -
a Command Prompt sitting inside it will block its own delete.

Python, Git, Gpg4win, your GnuPG keyring and git's `gpg.program` setting
are all left alone: other things on the PC may depend on them.

> **If a folder refuses to delete**, something still has a file open in it.
> Open Resource Monitor (`resmon`), go to the CPU tab, expand **Associated
> Handles** and search for the folder name - it will name the process.
> Cloud sync clients are the usual culprit, which is one more reason not to
> run the app from a synced folder.

### Stopping, starting, and restarting the server (Task Scheduler)

If the server was set up via `install.bat` (or manual Step 12), it runs as
a Scheduled Task named **"Boord Server"** that starts
automatically at boot, as SYSTEM, with **no visible window** - there's no
Command Prompt to close, so stopping/starting it goes through Task
Scheduler instead.

**Using the Task Scheduler app:**
1. Open **Task Scheduler** (search for it in the Start menu).
2. Find **"Boord Server"** in the Task Scheduler Library.
3. Right-click it → **End** to stop the server, or **Run** to start it.
   To restart (e.g. after an update), do **End** then **Run**.

**Using Command Prompt (must be "Run as administrator"):**
```bat
schtasks /end /tn "Boord Server"
schtasks /run /tn "Boord Server"
```

**Simplest restart:** since the task launches automatically on every
startup anyway, just restarting the PC has the same effect as End + Run.

**If you need it definitely stopped** - before copying the database, or
restoring a backup - use **`stop_server.ps1`** rather than End on its own:
```bat
powershell -NoProfile -ExecutionPolicy Bypass -File stop_server.ps1
```
End stops the launcher, and the server process it started can survive and
keep the database open. This script ends the task, then waits until port
8000 is actually free, and tells you what is holding it if it never comes
free. It only ever stops processes running from Boord's own
`backend\.venv` - if something else on the PC has taken port 8000, it says
so and stops rather than killing it. `update_server.bat` calls it for you.

**Checking it's actually running:** browse to `http://localhost:8000/` on
the server PC itself - if the device setup screen loads, it's up. There's
no window to glance at for this, since the task runs headless.

### Quick setup: the automated installer (recommended)

The project folder includes `install.bat`, which automates everything in
the manual step-by-step section below - installing Python if it's
missing, creating the virtual environment, installing dependencies,
opening the firewall port, and registering the server to auto-start with
Windows (no login or password needed for it to start). It's safe to
double-click again later if something needs redoing - each step checks
what's already in place first.

1. Get the project folder onto the PC, e.g. by
   [cloning it from GitHub](#getting-the-code-onto-the-server-github-recommended-or-usbzip)
   or copying it via USB/zip (see Step 1 below).
2. Double-click **`install.bat`** at the top of that folder.
3. If Windows shows a blue **"Windows protected your PC"** screen, click
   **"More info"**, then **"Run anyway"**. This is normal for any script
   that isn't from a large, registered publisher - it doesn't mean
   anything is wrong with it.
4. If a **User Account Control** prompt appears asking to let the app
   make changes, click **"Yes"** - administrator rights are needed to
   configure the firewall and register the auto-start task.
5. Wait for it to finish. A black window will print its progress (this
   can take a few minutes the first time, mostly spent downloading Python
   and the app's dependencies) and finish with the address to browse to
   from other devices. Press Enter to close the window when it says
   "Setup complete!".
6. **Set up Tailscale before you try to use Admin.** There is no sign-in
   and no password. Boord has one admin, so what decides who reaches the
   Admin screens is which network the request comes from, and the answer
   is **Tailscale only** - see [Connecting via Tailscale
   HTTPS](#enabling-the-qr-camera-scanner-https-via-tailscale---required-for-field-devices).

   That includes this PC. `http://localhost:8000/admin/` on the server
   itself is refused like anywhere else; you open the
   `https://...ts.net/` address whatever machine you are sitting at. The
   reason is that this laptop is normally reached over AnyDesk, and a
   loopback exemption is one that every remote desktop session inherits.

   The Field and Pack House screens are unaffected: any phone or tablet on
   the farm Wi-Fi still reaches them at the LAN address the installer
   printed, and `http://localhost:8000/` on this PC still loads the device
   setup screen. Only `/admin/` is restricted, and anything else asking
   for it gets *"The Admin app is only reachable over Tailscale"*. That is
   what keeps worker contact details and the payroll off the devices in
   the orchard now that there is no password in front of them.

If the installer fails partway, or you'd rather understand/do each part
by hand, use the manual steps below instead - they're exactly what the
installer automates.

### Setting up on a Windows PC (step by step)

This is the most common setup, since most farm offices run Windows. Every
step is done once, when first setting up the server. **Most farms can
skip straight to the automated installer above** - use these steps
instead if you prefer to do it by hand, or need to troubleshoot one
specific part.

**Step 1 - Get the app folder onto the PC.**
Either [clone it from GitHub](#getting-the-code-onto-the-server-github-recommended-or-usbzip)
(recommended), or copy the whole project folder over via USB drive or a
zip file. Either way, place it somewhere permanent and easy to find, e.g.
`C:\Boord`. Avoid Desktop or Downloads, since those are more
likely to get tidied up or deleted by accident.

> **Never put the app folder inside a synced cloud drive** - Google Drive,
> OneDrive, Dropbox or iCloud. Two things go wrong. The sync client keeps
> file handles open, which blocks updates and folder deletion (this is a
> real one: it took a reboot to work out why a folder refused to delete).
> More seriously, `data\` holds a live SQLite database plus every worker's
> name, ID number, WhatsApp number and photograph - syncing a database file while
> it is being written is a known way to corrupt it, and uploading worker
> records to a personal cloud account is a data-protection problem you do
> not want. Back up *to* a cloud drive by all means (chapter 14) - a
> backup zip is a finished file, which is exactly what sync is good at.
> Just do not run the app from one.

> **Set the farm's GPS location (or its own weather station).** The weather
> shown in the header, and the conditions stamped onto every crate and
> picking note, are looked up for whichever is set. Until one is, the app
> fetches no weather at all - the header reads "Set farm location in
> Settings" and crates save without it. Nothing else is affected.

**Step 2 - Install Python.**

1. Go to `python.org` in a browser and download the latest Python 3
   installer for Windows (64-bit).
2. Run the installer. **On the very first screen, tick the checkbox at
   the bottom that says "Add python.exe to PATH"** before clicking
   "Install Now" - this step is easy to miss and, if skipped, every command
   below will fail with `'python' is not recognized`.
3. Once installation finishes, click "Close".

**Step 3 - Open Command Prompt in the `backend` folder.**

1. Open the `C:\Boord\backend` folder in File Explorer.
2. Click into the empty area of the address bar at the top of the
   window, type `cmd`, and press Enter. A black Command Prompt window
   opens already pointed at that folder (confirm the prompt reads
   `C:\Boord\backend>`).

**Step 4 - Create a virtual environment.**
A virtual environment keeps this app's Python packages separate from
anything else on the PC. In the Command Prompt window, run:
```bat
python -m venv .venv
```
This creates a `.venv` folder inside `backend` and takes a few seconds.

**Step 5 - Activate the virtual environment.**
```bat
.venv\Scripts\activate
```
The prompt changes to start with `(.venv)` once this has worked - check
for that before continuing. You'll need to repeat this activation step
every time you open a new Command Prompt window to work with the app
(but *not* every time the server itself runs day-to-day - see Step 10).

**Step 6 - Install the app's dependencies.**
```bat
pip install -r requirements.txt
```
This downloads everything the app needs (FastAPI, the database library,
etc.) into the virtual environment. It can take a few minutes on the
first run, depending on the internet connection. If it fails partway with
a build/compiler error, the most common cause is a 32-bit Python install -
uninstall it and reinstall the 64-bit version from Step 2.

**Step 7 - Run the server for the first time.**
```bat
uvicorn main:app --host 0.0.0.0 --port 8000
```
- `--host 0.0.0.0` makes the server reachable from other devices on the
  network, not just this PC - this is required for field/pack house
  devices to connect.
- `8000` is just an example port; any free port works, but stick with one
  number once devices are configured against it.
- The window will print a few lines ending in something like
  `Uvicorn running on http://0.0.0.0:8000` and then go quiet - that's
  normal; it means the server is up and waiting. **Leave this Command
  Prompt window open** - closing it stops the server.

**Step 8 - Confirm it's working.**
On the same PC, open a browser and go to `http://localhost:8000/`. You
should see the app's device setup screen (see [chapter 3](#3-device-setup)).
If you see this, the server itself is working correctly.

**Step 9 - Find this PC's network address.**
Other devices don't use `localhost` - they need this PC's actual address
on the network. Open a **second** Command Prompt window (leave the server
running in the first one) and run:
```bat
ipconfig
```
Look for **"IPv4 Address"** under the network adapter that's actually
connected (Wi-Fi or Ethernet) - it looks like `192.168.1.50`. Other
devices will reach the app at `http://192.168.1.50:8000/` (using this
PC's own address and the port from Step 7).

**Step 10 - Allow the app through Windows Firewall.**
Windows will usually pop up a "Windows Defender Firewall has blocked some
features of this app" prompt the first time the server starts - tick both
"Private networks" and "Public networks" (if shown) and click "Allow
access". If that prompt was missed or dismissed, add the rule manually:

1. Open **Windows Security → Firewall & network protection → Advanced
   settings**.
2. Click **Inbound Rules → New Rule…**.
3. Choose **Port** → Next.
4. Choose **TCP**, and under "Specific local ports" enter the port from
   Step 7 (e.g. `8000`) → Next.
5. Choose **Allow the connection** → Next.
6. Leave Domain/Private/Public all ticked → Next.
7. Give it a name, e.g. "Boord Server" → Finish.

**Step 11 - Stop the PC from going to sleep.**
The server only works while the PC is awake. Go to **Settings → System →
Power & battery → Screen and sleep**, and set "When plugged in, put my
device to sleep" to **Never**. (The screen itself can still turn off -
that doesn't affect the server - only "sleep"/"hibernate" does.)

> **If the server is a laptop, not a desktop PC:** the above isn't
> enough by itself - closing the lid puts a laptop to sleep (or shuts it
> down) by default, regardless of the sleep-timeout setting, which would
> take the server offline. Search the Start menu for **"Choose what
> closing the lid does"** and set **"When I close the lid" (on battery
> and plugged in)** to **"Do nothing"**. Combined with Step 11 above, the
> server then keeps running lid-closed and plugged in.

**Step 12 - (Recommended) Make the server start automatically.**
Without this step, someone has to manually repeat Steps 3, 5, and 7 every
time the PC restarts (e.g. after a power cut or Windows update). To avoid
that, first create a new text file at `C:\Boord\start_server.bat`
containing exactly:

```bat
@echo off
cd /d "C:\Boord\backend"
call .venv\Scripts\activate.bat
uvicorn main:app --host 0.0.0.0 --port 8000
```

Then set Windows to run it automatically on startup:

1. First close any server already running: Task Manager (Ctrl+Shift+Esc) →
   End task on every `python.exe`. From here on the scheduled task owns the
   server - starting `start_server.bat` by hand as well is what leaves two
   instances running on different ports (see
   [chapter 13](#13-troubleshooting--faq)).
2. Open **Task Scheduler** (search for it in the Start menu).
3. Click **Create Basic Task…** and name it exactly **Boord Server**, Next.

   > The name is not cosmetic. `update_server.bat` restarts the server by
   > looking this task up by that literal string; under any other name it
   > silently skips the restart and leaves the old backend running while
   > the newly-pulled frontend is served straight from disk - so the
   > version badge updates and the fix appears not to have deployed.

4. Trigger: choose **"When the computer starts"**, Next.
5. Action: choose **"Start a program"**, Next, then browse to and select
   `C:\Boord\start_server.bat`, Next, Finish.
6. Find the new task in the Task Scheduler Library, right-click →
   **Properties**, and on the **Settings** tab tick **"If the task fails,
   restart every:"**, set 1 minute, so a crash recovers itself.
7. Still in Properties, set who it runs as - **and match the trigger to
   that choice**, or the task never fires:

   | Account has | General tab | Triggers tab |
   |---|---|---|
   | A Windows password | **"Run whether user is logged on or not"** (asks for the password on save) | leave as **At startup** |
   | No password | **"Run only when user is logged on"** | change to **At log on** |

   > "At startup" fires before anyone has signed in. Combined with "run
   > only when user is logged on" that condition is never true when it
   > fires, so the task quietly never runs and the server stays down after
   > a reboot - with nothing in the task's History to suggest it was
   > supposed to. A PC with no Windows password auto-signs-in at boot, so
   > "At log on" gets there moments later and is the pairing to use.

   Adding a Windows password purely to enable the first row is usually the
   wrong trade for a server left in an office: it makes the PC stop at a
   lock screen after a power cut, which is worse for unattended restarts
   than what it fixes.

8. Right-click the task → **Run**, and check `http://localhost:8000/`
   loads on the server PC itself - the device setup screen is enough to
   prove the server is up. (`/admin/` deliberately will not load here; it
   answers only on the `https://...ts.net/` address.)
9. **Then restart the PC and, without touching anything, check the app
   again from another device.** An auto-start that was never tested this
   way is worse than none, because everyone assumes it's covered.

With this in place the server behaves like any other piece of office
equipment - it just needs the PC left on.

### Setting up on Mac or Linux

From the `backend/` folder:

```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Then, to run it:

```
uvicorn main:app --host 0.0.0.0 --port 8000
```

- `--host 0.0.0.0` makes the server reachable from other devices on the
  network, not just the machine it's running on.
- Find this machine's network address with `ifconfig` (look for `inet`
  under the active Wi-Fi/Ethernet adapter) so other devices can reach
  `http://<that-address>:8000/`.
- To keep the server running after closing the terminal, and to have it
  restart automatically after a reboot, use your platform's standard
  approach for long-running services (e.g. a `launchd` agent on Mac, or a
  `systemd` service on Linux) pointed at the same `uvicorn` command above.

### Connecting external users with Tailscale (only if needed)

Skip this section entirely if every device (field, pack house, admin) stays
on the farm's own Wi-Fi/LAN - it's only needed if someone **outside** that
network has to reach the server, e.g. a remote bookkeeper checking Reports,
or a partner farm's own admin accessing their supplier data from elsewhere.
Tailscale is a free, private network that lets specific outside devices
reach the server securely over the internet, without opening any ports on
the farm's router or exposing the app to the public internet.

> **An off-site owner who only wants to check progress** has a separate app
> of their own - ask whoever set it up for its link. This section is for
> someone who needs the *full* Admin screen remotely.

**Step 1 - Install Tailscale on the server.**

1. On the same PC the server runs on, go to `tailscale.com/download` in a
   browser and download the installer for its operating system (Windows,
   Mac, or Linux).
2. Run the installer, then sign in when prompted (with a Google, Microsoft,
   or email account) - this creates your farm's own private Tailscale
   network (a "tailnet"), separate from anyone else's.
3. Once signed in, Tailscale assigns this server a private address like
   `100.x.x.x`. Find it by clicking the Tailscale icon in the system tray
   (Windows) or menu bar (Mac) and reading the address shown there, or by
   running `tailscale ip -4` in a Command Prompt/terminal.
4. Make sure Tailscale is set to start automatically: right-click its tray
   icon → **Preferences/Settings** → confirm **"Start on login"** (or
   equivalent) is ticked, so it reconnects on its own after every restart,
   the same way the server itself does ([Step 12](#setting-up-on-a-windows-pc-step-by-step)
   on Windows).

> **This farm's setup:** the server is signed into a specific Tailscale
> account, with its own tailnet address. Account, address, and password
> are kept in a password manager, not this file.

**Step 2 - Share (not invite) access to just this one machine.**

Tailscale's **"Share"** feature grants an outside person access to only
this one server, without adding them to the rest of the farm's tailnet or
letting them see any other device on it - this is the right option for an
external user, as opposed to "Invite" (which adds someone as a full member
of the tailnet).

1. In a browser, go to `login.tailscale.com/admin/machines` and sign in
   with the same account used in Step 1.
2. Find this server in the machine list, click the **"…"** menu next to
   it, and choose **Share…**.
3. Enter the external person's email address and send the invite (or copy
   the generated link and send it yourself, e.g. via WhatsApp or email).
4. The external person accepts the invite, creating their own free
   Tailscale account if they don't already have one, and installs
   Tailscale on their own phone, tablet, or PC (same download step as
   Step 1, but signing in with their own account).

**Step 3 - Connecting.**
Once accepted, the external device can reach this one server at its
Tailscale address from anywhere with an internet connection - e.g.
`http://100.x.x.x:8000/` - exactly the same way a device on the farm's own
Wi-Fi reaches it by LAN address. The device setup screen and roles work
identically.

One thing is **not** identical, and it is the reason this chapter is not
optional even if nobody outside the farm needs access: the **Admin app is
served to the tailnet and to nothing else at all**. A device on the farm
Wi-Fi gets the Field and Pack House screens; the server's own console gets
the same. So a tailnet address is not a convenience for working off-site -
it is the only way to open Admin from anywhere, including the machine
Boord is running on.

**Step 4 - Removing access later.**
When an external person no longer needs access (e.g. a contractor's
season is over), go back to `login.tailscale.com/admin/machines`, find
their device under the server's sharing settings, and remove it - this
revokes their access immediately without affecting anyone else.

### Dashboard-only devices (a farm manager's phone)

Every device on Tailscale is the full admin: Settings, Payments, exports and
all. To give somebody the **Dashboard tab only**:

1. Add their device to Tailscale as usual and note **both** its Tailscale
   addresses, the IPv4 (`100.x.y.z`) and the IPv6 (`fd7a:115c:a1e0:…`), from
   the device's page on `login.tailscale.com/admin/machines`. A phone
   (iPhones especially) usually connects over IPv6, so a file with only the
   IPv4 leaves it a full admin.
2. On the server, put each address on a line of its own in
   `C:\Boord\data\dashboard_only.txt`. To make or open it, in a Command
   Prompt: `notepad C:\Boord\data\dashboard_only.txt` (made in Explorer, it
   can end up as `dashboard_only.txt.txt`, which Boord doesn't see).
   Text after a `#` is a note:

   ```
   100.101.102.103                          # Jan's phone
   fd7a:115c:a1e0::1234:5678                # Jan's phone, IPv6
   ```

3. That's all - no restart. The device now opens the Admin app with the
   Dashboard tab alone, and the server refuses it everything else: no
   Payments, Reports, Planner or Settings, no edits, and no worker contact
   details. Remove the line to make it a full admin again.

Three things to know:

- It is **per device**. A second phone for the same person is a full admin
  until its IP is in the file too.
- It covers **Boord only**. Boord Owner, Labour, Packhouse and Monitor are
  other ports on the same server; close those to that device with a Tailscale
  access rule that allows it port 443 alone. Write that rule for the
  manager's device or login only: a rule that also matches the owner's login
  cuts the owner's Mac off Monitor, and with it the Update button and
  `scripts/deploy.sh`.
- Updates never touch the file.

### Enabling the QR camera scanner (HTTPS via Tailscale - required for Field devices)

Android's and iOS's browsers only allow a page to use the camera if it's
loaded over HTTPS or from `localhost` - a plain LAN address like
`http://192.168.1.50:8000/` fails that check, so **Scan Worker QR** in the
Field app (see [chapter 4](#4-field-app---capturing-the-harvest)) cannot
start the camera on any device that reaches the server that way. Since
worker identification is QR-only with no manual picker fallback (see
[Identifying the worker](#identifying-the-worker-qr-scan-only)), this isn't
optional - it must be set up before Field devices can capture harvest data
at all.

A device on a plain-http address says **"Scanning needs the secure
address - check Tailscale is connected, then tell your supervisor"**
rather than opening a scanner that cannot work. If a picker reports that,
this section is the fix: the phone is opening the app from the LAN address
instead of the Tailscale one.

Field devices also need to work over **mobile data** while out picking
(they're only back on the farm's own Wi-Fi at the end of the day), which
rules out a certificate tied to the server's local network address - that
would only ever work from on-site. Tailscale HTTPS is the one setup that
covers both requirements at once, since it's reachable over the internet
from anywhere the device has a signal, not just the farm's LAN.

Fixing this means putting Tailscale's HTTPS in front of the app, which
requires no changes to the app itself:

1. Install Tailscale on the server first (see
   [Connecting external users with Tailscale](#connecting-external-users-with-tailscale-only-if-needed))
   if not already done.
2. Turn on certificates for the tailnet: go to
   `login.tailscale.com/admin/dns` and enable **"HTTPS Certificates"**
   (requires MagicDNS, which is on by default).
3. On the server, run:
   ```
   tailscale serve --bg --https=443 http://localhost:8000
   ```
   (use whichever port the app actually runs on). This runs in the
   background and proxies HTTPS traffic straight through to the existing
   plain-HTTP app - `uvicorn`/`main.py` don't need to change.
4. Find the exact address to use with `tailscale status` - it looks like
   `https://<server-name>.<tailnet-name>.ts.net/`.

#### If other apps are on this machine too

`:443` is one slot per machine, and every one of these apps' instructions
tells you to claim it. Whichever command was run last silently wins, and the
others become unreachable over Tailscale without anything reporting an error.

**Boord takes 443.** It is the app people use all day, and the Field QR
scanner only works on an HTTPS origin, so a Field device pointed at the root
address has to land here. Everything else gets its own port:

| App | Tailscale port | Proxies to | Address |
| --- | --- | --- | --- |
| Boord | 443 | `localhost:8000` | `https://<server>.<tailnet>.ts.net/` |
| Boord Owner | 8443 | `localhost:8010` | `...ts.net:8443/` |
| Boord Notes | 9443 | `localhost:8020` | `...ts.net:9443/app/` |
| Kudde | 8030 | `localhost:8030` | `...ts.net:8030/` |
| Boord Labour | 8040 | `localhost:8040` | `...ts.net:8040/` |
| Boord Monitor | 8050 | `localhost:8050` | `...ts.net:8050/` |
| Boord Packhouse | 8060 | `localhost:8060` | `...ts.net:8060/` |

Set every app this PC runs in one go. `tailscale serve status` should then
list exactly those:

```
tailscale serve reset
tailscale serve --bg --https=443  http://localhost:8000
tailscale serve --bg --https=8443 http://localhost:8010
tailscale serve --bg --https=9443 http://localhost:8020
tailscale serve --bg --https=8030 http://localhost:8030
tailscale serve --bg --https=8040 http://localhost:8040
tailscale serve --bg --https=8050 http://localhost:8050
tailscale serve --bg --https=8060 http://localhost:8060
```

> **`tailscale serve reset` clears every mapping on the machine, including
> the ones it is not about to set.** Run the whole block, and leave out only
> the lines for apps this PC genuinely does not have. Running a shorter
> version of this block that was written when the machine had fewer apps on
> it is the easiest way to unpublish the ones it forgets - and, as below,
> that failure does not look like a port problem.

Same certificate for all of them, so nothing else changes. Kudde's port
matches its app port, which is only a convenience; it is a separate setting
and nothing breaks if they differ.

**The symptom of getting this wrong is the giveaway**, because it looks like
nothing to do with ports: the address loads, but answers
`{"detail":"Not Found"}` for `/admin/` or `/field/`. That is the *other* app
replying - a perfectly healthy server saying it has no such page. Check
`tailscale serve status` before looking anywhere else.

Seen in the field on 2026-09-04: `:443` had been pointing at Boord Owner, so
Boord's Admin was reachable only on `localhost`, and the Field QR scanner
could not have been working at all.

One more consequence, once the mapping changes: both apps serve files under
`/shared/`, so a browser that cached Boord Owner's `/shared/api.js` at that
address will hand it to Boord afterwards. Clear the site data for the host
once, on each browser that used the old mapping.

Once this is done, every Field/Pack House device needs the Tailscale app
installed and connected, and pointed at the new address - see
[Connecting via Tailscale HTTPS](#connecting-via-tailscale-https) in
[chapter 3](#3-device-setup).

### Remote desktop access via AnyDesk

Separate from Tailscale (which only gets a device to the app itself),
[AnyDesk](https://anydesk.com) is installed on the server PC for full
remote-desktop control - useful for admin tasks that need the actual
Windows desktop (restarting the Scheduled Task, running `update_server.bat`,
Windows updates, etc.) without physically being at the farm office.

> **This farm's server:** has a fixed AnyDesk access code for unattended
> access. Code and password are kept in a password manager, not this
> file.

To connect: install AnyDesk on the device you're connecting from, enter
this server's access code, and provide the password when prompted.

### Uptime alerting (email if the server goes down)

**This moved to Boord Monitor.** The heartbeat - the scheduled task that
pings healthchecks.io for each app, so you are emailed when this PC is off
or off the internet - now runs from Boord Monitor's folder, and its ping
URLs live in Boord Monitor's `data\heartbeat_url.txt`. Boord Monitor's
MANUAL.md, chapter "Keeping the apps running", covers setting it up.

If this PC was set up before the move, your `heartbeat_url.txt` in the
Boord folder is copied across the first time Boord Monitor's `install.bat`
runs (or the first time the old heartbeat task runs after updating Boord).
Nothing needs retyping.

### Keeping the server running

However it's started, leave it running continuously during harvest
season - the app expects to be a long-lived local service, not something
started and stopped around each use. (The automatic nightly backup,
[chapter 12](#12-admin---settings), only fires if the server happens to
be running at 02:00 - see that chapter's note on this limitation.
Separately, a night on which nothing changed is skipped on purpose and
adds no backup - that's normal, not a fault.)

**But "leave it running" is not a plan on its own.** Each server on this
PC is registered to start when Windows starts, and after that nothing
looks at it again. The **watchdog** is what notices an app that has
stopped and starts it again - every 5 minutes, for every app on the PC.

**The watchdog moved to Boord Monitor** too, together with the one table
of the farm's apps that it, the heartbeat and the monitor all read. Boord
Monitor's `install.bat` registers it ("Boord Watchdog"), its MANUAL.md
explains what it does and doesn't do, and its log is Boord Monitor's
`data\watchdog.log`. To pause it while you work on a server by hand,
create `data\watchdog.pause` in **Boord Monitor's** folder.

> **Order matters when updating a farm set up before the move:** update
> Boord Monitor to 2.0 and run its `install.bat` first, then update Boord.
> Boord's `watchdog.ps1` and `heartbeat.ps1` are now only forwarders to
> Boord Monitor's copies, so a task still pointing at them keeps working -
> but only once Boord Monitor 2.0 is on the PC.

### What happens on first startup

The very first time the server runs, it automatically creates the
database and seeds a clean starting baseline:

- Two teams: **Span A** and **Span B** (indunas left blank - fill in via
  [Master Data](#8-admin---master-data))
- **8 devices**: `device-01` through `device-05` (field), `device-06` and
  `device-07` (pack house), and `admin-pc` (admin) - see
  [chapter 3](#3-device-setup) for how these get assigned to physical
  devices
- One supplier row representing the pack house's own fruit ("Own fruit") -
  rename it under [Master Data](#8-admin---master-data)
**No admin account, because there are none.** Boord has one admin and no
sign-in. Nothing is seeded, there is no password to write down or lose, and
nothing to reset. Access is decided by the network a request arrives on -
see step 6 of [the installer](#2-initial-server-setup).

**No wage rate.** Nothing is seeded, and **Calculate** under
[Payments](#9-admin---payments) refuses with "No wage rate has been set"
until you enter one under [Settings](#12-admin---settings). A wrong block
list is obvious the moment somebody opens the Field app; a wrong wage rate
produces a perfectly ordinary-looking payslip at the wrong number, and the
person most likely to notice is the one being underpaid. So the app will
not guess, and it will not quietly calculate everyone at R0.00 either.

**No blocks.** A new database has an empty block register, and the Field
app's Block dropdown reads "(no blocks set up yet - add them in Admin)"
until you fill it in. That is deliberate: a block register is the shape of
one particular orchard - its labels, varieties, tree counts and hectares -
and no two farms share one.

Import yours via **Admin → Settings → Master Data → Blocks → Import**, using
`templates/blocks.csv` in the project folder for the column headings
(`id`, `name`, `variety`, `trees`, `hectares`, `supplier_id`, `active`). `templates/README.md`
describes each column. Both `.csv` and `.xlsx` are accepted, and importing
again updates blocks with a matching `id` rather than duplicating them, so
it is safe to correct a mistake and re-import.

### The setup wizard

You do not have to hunt for any of the above. The first time you open the
Admin app on a new install, Boord shows an eight-step setup wizard instead
of the usual tabs:

1. **Whose pack house is this** — pack house name, location description,
   Pack House Code (PHC), how your own fruit is labelled as a supplier
   (with its PUC and GlobalG.A.P. Number), and the season start date
2. **Where is it** — GPS latitude and longitude, with a map to click on
3. **What you pay per kilogram** — the wage rate
4. **How long fruit may sit in transit** — the two urgency thresholds
   (optional; the defaults suit most operations)
5. **Your orchard blocks** — download `blocks.csv`, fill it in, load it back
6. **Your people** — the worker import (optional)
7. **Name your stations** — rename the eight device slots (optional)
8. **Finish** — the address to open on your tablets, and anything still outstanding

Steps 1 to 3 are required, because nothing sensible can be guessed for them.
The rest can be skipped and done later; the last screen lists anything still
outstanding rather than letting you discover it in use.

**It is safe to close half way through.** Reopening the Admin app returns you
to the wizard at the first step you have not finished. It stops appearing
once you press **Open Boord** on the last screen, and everything it collects
can be changed afterwards under **Settings** — nothing on that screen is
decided permanently.

An existing farm upgrading to this version never sees the wizard: Boord
checks that the database has no farm name *and* no captured crates before
offering it, so a server that has been running is left alone.

### ⚠️ Do not run `seed_demo.py` on a real farm database

The repo includes `backend/seed_demo.py`, which fills the database with
**invented harvest data on past dates** for demoing and testing the app. It is
**not** part of normal startup and must never be run against a real farm's
database - doing so will inject invented workers, lots, and payments
alongside real data with no easy way to tell them apart afterward. It's
safe to use only against a throwaway/test copy of the app.

---

## 3. Device Setup

The very first time any device (phone, tablet, or computer) opens the
app's URL, it shows a one-time **Device Setup** screen instead of jumping
straight into a role's screen.

1. Pick this device's **Device ID** from the dropdown. The list comes from
   the server and shows every active device with its station - e.g.
   `device-08 - Field Station 6` - so a device added in
   [Master Data → Devices](#8-admin---master-data) is available here
   straight away, with no change to the app needed.
2. Tap **Continue**.
3. The device looks up that ID's role and **automatically routes itself**
   to the right screen - Field, Pack House, or Admin - based on what's
   configured for that device.
4. The device **remembers its ID** after this (stored in the browser, not
   on the server) - it won't ask again on future visits, and will jump
   straight to its role's screen.

> If the setup screen can't reach the server it can't show the list, and
> falls back to a box for typing the ID by hand. Setup itself still needs
> the server, since the ID has to be checked against Master Data before
> the device can be used.

### Installing as an app icon (optional, recommended)

Each of the three screens - Field, Receiving (the pack house), Admin - is a
small installable app (a "PWA") with its own name and icon, so a device can
show "Field", "Receiving", or "Admin" on its home screen like any
other app, instead of a browser tab/bookmark. This isn't required (the
browser bookmark/URL works fine on its own), but it makes the right screen
one tap away and avoids anyone confusing a browser address bar with the
actual app.

**Upgrading from an older install.** If the device previously had the app
under its old name, remove that icon from the home screen and clear the
site data for the server address before re-adding it. A leftover icon keeps
pointing at the old cached copy, so the device can look like it did not pick
up the update.

**Important: install from the role's own screen, not the setup screen.**
Let the device auto-route itself first (steps above), then install from
the resulting URL (e.g. `.../field/`, `.../packhouse/`, `.../admin/`) -
installing from the very first device-ID entry screen would just save a
generic icon, not the role-specific one.

- **Android (Chrome)**: tap the three-dot menu (top right) → **"Add to
  Home screen"** (or look for an automatic "Install app" banner/icon in
  the address bar).
- **iPhone/iPad (Safari)**: tap the **Share** icon → **"Add to Home
  Screen"**.
- **Windows/Mac (Chrome or Edge)**: look for an **install icon** (a
  monitor with a down-arrow) at the right end of the address bar, or use
  the three-dot/three-line menu → **"Install [app name]..."**.

Each installs independently with its own icon and name - installing the
Field app on a phone doesn't affect what a Pack House tablet or the
office admin computer shows.

### Connecting via Tailscale HTTPS

Assumes the server-side setup is already done - see
[Enabling the QR camera scanner](#enabling-the-qr-camera-scanner-https-via-tailscale---required-for-field-devices)
in [chapter 2](#2-initial-server-setup). Every Field/Pack House device
needs this, not just ones that leave the farm - they need to keep working
over mobile data while out picking, which only Tailscale (not a
LAN-only setup) can do.

**Step 1 - Install and connect Tailscale on this device**, signed into
the same tailnet as the server (see the next section for keeping it
connected reliably on Android).

**Step 2 - Point the device at the new address.**
Open the `https://...ts.net/` address instead of the old LAN IP. This is
a different origin, so it'll show the Device Setup screen again
(above) - re-enter that device's ID once. Then reinstall the home-screen
app icon from the new HTTPS address (see
[Installing as an app icon](#installing-as-an-app-icon-optional-recommended)
above), and delete the old icon that points at the `http://` address.

### Keeping Tailscale always-on on Android field devices

Since every Field/Pack House device depends on Tailscale to reach the
server (see above), Android's aggressive battery management can silently kill the
Tailscale connection in the background, which then breaks the app until
someone notices and reopens Tailscale manually. To stop that happening:

1. **Turn on Always-on VPN.** Settings → **Network & Internet → VPN** → tap
   the gear icon next to Tailscale → enable **"Always-on VPN"**. This
   makes Android keep it running and reconnect it automatically after a
   restart.
2. **Exempt Tailscale from battery optimization.** Settings → **Apps →
   Tailscale → Battery** → set to **"Unrestricted"** (some phones label
   this "Unmonitored app" or "Don't optimize"). Without this, Android
   periodically freezes the app in the background and the connection drops
   until someone opens it again.
3. **Check for a manufacturer-specific app killer.** Samsung, Xiaomi,
   Huawei, and OnePlus phones ship an extra battery manager on top of
   stock Android that can re-kill apps even after Step 2 - look for a
   separate "Sleeping apps," "Protected apps," or "Autostart manager" list
   under that phone's battery/device-care settings and make sure Tailscale
   is excluded/allowed there. [dontkillmyapp.com](https://dontkillmyapp.com)
   has exact steps per phone model.
4. **Stay signed in.** If Tailscale ever gets signed out, it stops
   connecting entirely until someone signs back in - it won't silently
   reconnect on its own.

### Confirming devices picked up an update (version numbers)

Every screen - Field, Pack House, Admin - shows a small **v{number}** in
its top-right corner (e.g. `v1.1`). This is the one reliable way to confirm
a device is actually running the latest code after an update and
restart, since the Field/Pack House/Admin apps are installable PWAs with
an offline cache (see
[Installing as an app icon](#installing-as-an-app-icon-optional-recommended)
above) - a device can stay on an older cached version even after the
server itself has been updated, until its cache is refreshed.

**After deploying an update:** check the version number on a few devices.
If one is behind, do a normal open-close-reopen of the app icon (see
[chapter 13](#13-troubleshooting--faq) - same fix as a stuck "Camera
unavailable" screen); a full close and reopen is what lets the app notice
and install the new cached version in the background, then show it on the
next open.

**What the server itself is running** is a separate question, and the
header cannot answer it - the header says what *that browser* loaded, which
is exactly what goes stale. [Settings → Server](#12-admin---settings) in
the admin app asks the server directly and shows both, so "the update did
not apply" and "this one device is showing an old cached copy" stop looking
the same.

The version number only changes when the code that ships it changes - it's
incremented deliberately each time a real update goes out, not tied to the
date or any automatic counter.

**"This device is running an old copy"** is what a screen shows instead of
starting, when the copy it has cached is too mixed up to run - one release's
page with another release's code, which a device can end up holding if it
caught an update halfway. It carries an **Update this device** button that
throws away everything cached here and fetches the app fresh; that is the
whole fix, and it needs no help from the office.

Before v3.4 this situation produced a completely blank white screen with
nothing on it, which is why it is worth recognising: whoever was looking at
it had no way to tell it from the server being down, and the actual remedy -
clearing the browser's site data by hand - is not something anyone guesses.
Screens now refresh their cached files as one set rather than one at a time,
so this should be rare; the button is there for when it happens anyway.

### "Unknown device id"

If the ID isn't recognized, the device shows an error and refuses to
continue. This is mainly reachable by typing an ID by hand (the dropdown
only ever offers IDs that exist), or if the device was deleted from Master
Data after being set up. **Devices are never auto-registered** - an admin
must create the device first, in
[Master Data → Devices](#8-admin---master-data), before it can be used. This is intentional: it stops a stray or
mistyped device ID from silently attaching itself to the wrong team or
role.

### Reassigning a device

To point a device at a different role/station (e.g. repurposing a spare
tablet), either:
- Clear the device's browser data/cache so it forgets its saved ID and
  shows the setup screen again, or
- Simply change that device ID's role/station in
  [Master Data → Devices](#8-admin---master-data) - the physical device
  keeps using the same ID, but the server now treats it differently on its
  next check-in.

---

## 4. Field App - Capturing the Harvest

The field app is what a picking team's device shows once set up. Its job
is simple: log every crate as it's weighed, and send a "picking slip" (a
load of crates) to the pack house when a truck is ready to take it.

### Station header

The top of the screen shows which station/team/induna this device is
registered as, and a sync status pill. The pill is **colour-coded** so it
can be read at arm's length without stopping to look properly:

| Pill | Colour | Meaning |
|---|---|---|
| **Online - synced** | Green | Everything captured on this device has reached the server. |
| **Syncing 3...** | Amber | Crates are being uploaded right now. |
| **Offline** | Red | The server can't be reached. Capture carries on regardless. |
| **Offline - 3 pending** | Red | Same, and 3 captured crates are waiting to be sent. |
| **Online - sync failed, retrying** | Amber | The server answered but rejected the last attempt. Nothing is lost; it keeps retrying. |

"Offline" covers both having no signal at all and having signal but no
route to the farm server - from the device's point of view they're the
same thing, and it's the second one that's more common in the orchard.

### The offline banner

Whenever a screen can't reach the server it also shows an amber bar under
the header - on the field app, *"Offline - crates save to this device and
sync when back in range"*. It clears itself the moment the connection
comes back. Every screen has one (see
[chapter 6](#6-pack-house-receiving) and
[chapter 7](#7-admin---dashboard)); the wording differs to suit what that
screen does while offline.

### Pull down to refresh

On any screen, dragging down from the top of the page reloads that
screen's data - the same as the Refresh button where there is one. It's
there because an installed app has no browser reload button. Dragging
inside a dialog or a list that scrolls on its own just scrolls it as
normal.

### Identifying the worker: QR scan only

Tap **Scan Worker QR** and point the device's camera at the worker's
printed ID badge (see [chapter 5](#5-worker-id-badges) for how badges are
made). The app matches the scanned code against known workers and shows
the worker's name once matched.

> **Why QR-only, no typing/dropdown?** Picking teams can move dozens of
> workers through a station in a day - manually finding the right name in
> a long dropdown list, especially with common surnames, risks
> misattributing a crate (and therefore wages) to the wrong person. A QR
> scan is unambiguous.

If the scanned code doesn't match any known worker, the app tells you so
and nothing is selected - print or reprint that worker's badge instead of
guessing.

### Selecting the block

Choose the block being picked from the **Block** dropdown.

### Capturing a crate's weight

Use the on-screen numeric keypad to enter the crate's weight in kg, then
tap **Save Crate**. The crate is saved immediately to the device - see
"Offline-first capture" below - and the running totals update:

- **Crate count** and **total weight** for the current, not-yet-dispatched
  load
- **Elapsed time**, color-coded green/yellow/red the same way described in
  [chapter 1](#1-overview--concepts), so the team can see for themselves
  when a load has been sitting long enough that it should go.

### Offline-first capture

Every crate is written to the device's local storage the instant you tap
Save Crate - **capture never waits on a network connection**. In the
background, the app checks for a connection every few seconds and quietly
syncs anything not yet sent to the server. You do not need to do anything
to make this happen, and a signal dropout mid-picking has no effect on
capture.

Until a crate syncs, the tablet holds the only copy. So after each sync
attempt that reaches the server, the tablet also tells the server how many
crates, slips and undos it is still holding, and when the oldest unsent
crate was picked. This is what lets **Boord Monitor** show, on the owner's
phone, a tablet that has been sitting on unsent crates, before anyone drops
it, breaks it or leaves it in a bakkie. Nothing changes on the tablet's own
screen.

### Sending the load: "Send Picking Slip"

When a truck is ready to take the crates picked so far, tap **Send Picking
Slip**. You'll be asked for:

- **Crates harvested** - defaults to every crate captured so far, but can
  be reduced if the truck can't take everything (see "Splitting a load"
  below)
- **Driver name** - required

Once sent, the load moves into "in transit" and will appear in the pack
house's queue (see [chapter 6](#6-pack-house-receiving)). The screen shows
a confirmation banner ("Picking Slip Sent - X crates - Y kg dispatched"),
and the load also appears under **Dispatched Lots Today** on the same
screen.

### Splitting a load

Sometimes a truck arrives before a picking round is finished. If you enter
a **Crates harvested** value lower than the total captured, the app splits
the load: the crates going now are dispatched immediately under the
current slip number, and the remaining crates are automatically rolled
onto a **new** slip number, ready to combine with whatever gets picked
next.

> Splitting requires an active connection (the server needs to be the one
> deciding which crates go on which slip). If offline, the app shows a
> hint and asks you to either reconnect or just send everything on this
> load instead of splitting. Every crate on the slip also has to have
> synced first: the app pushes anything pending when you tap Send, and if
> a crate still hasn't reached the server it asks you to wait for the pill
> to show synced (or send everything), so a crate saved seconds ago can't
> end up on the load that just left.

The Send button is greyed out while a slip is being sent, so a second tap
can't dispatch the same slip twice.

The pack house will see both resulting loads flagged as a **split load**
with a link back to the other part, so receiving staff know part of this
same picking session may arrive separately (see
[chapter 6](#6-pack-house-receiving)).

---

## 5. Worker ID Badges

Badges are what a field device scans to identify a worker (see
[chapter 4](#4-field-app---capturing-the-harvest)). An admin generates and
prints them from **Master Data → Workers**, with the three buttons under
**Print badges**:

- **Filtered** - only the workers currently matching the supplier filter
- **Selected** - only the workers with their row checkbox ticked
- **All** - every active worker

Each badge shows the pack house name, the worker's photo (if one's been
captured - see [chapter 8](#8-admin---master-data)), their name, their
employee number in large text, and a QR code encoding that employee
number.

Badges print **58 mm wide × 78 mm high**, portrait - 1 mm inside the ID
card holders on every edge so the printed badge drops into the sleeve
without catching. Nine to an A4 sheet, with dashed lines to cut along. Cut
on the line and a badge slides straight into a holder; no trimming, and
nothing to laminate unless you want to.

Most of the card is the QR code, at **48 mm square**. That's deliberate:
it's the part the badge gets used for every day, out in the sun at arm's
length, and a bigger code is quicker to catch and can be scanned from
further back. It's printed as line art rather than as a picture, so it
comes out as sharp as the printer can manage, and it carries the highest
error-correction level the format allows - roughly a third of the code
can be scratched, smudged or torn and it will still scan.

> **⚠️ Set the print dialog's scale to 100%.** Browsers default to
> "Fit to page" or "Shrink to fit" in some print dialogs, which quietly
> resizes everything - the badges then come out a few millimetres small
> and won't sit properly in the holder. The print page reminds you of this
> above the Print button. If a batch comes out the wrong size, this is
> almost always why.

---

## 6. Pack House Receiving

This is the screen at the gate where incoming loads are checked in.

### The in-transit queue

Every load currently on its way (dispatched from a field station, or
logged as an external delivery - see below) appears here, **oldest
first**, colored green/yellow/red by how long it's been in transit (the
same thresholds as [chapter 1](#1-overview--concepts), configurable in
[Settings](#12-admin---settings)). Each card shows the slip number, farm/
supplier, team, driver, crate count, and total kg.

If a load is part of a **split** (see [chapter 4](#4-field-app---capturing-the-harvest)),
its card shows a **"Split load - N related slip(s)"** flag. Opening the
load shows the related slip(s) with their own status (still in transit,
already received, or still being picked) - so receiving staff know to
expect (or ask about) the rest of that picking session.

### If the server can't be reached

The queue is kept on the device, so the screen still shows **the last
queue it loaded** rather than going blank - staff can see what was on its
way. The amber offline bar appears, and the timestamp at the top right
reads *"offline - last update 4 min ago"* so it's clear the list is a
snapshot and not live. It refreshes by itself once the connection is
back.

Receiving a load **does** need the connection: confirming a receipt while
offline shows *"Could not confirm - check connection and retry"* and
nothing is recorded. Unlike field capture, receipts are not queued for
later - check the load in again once the connection returns.

### Logging an external delivery

For fruit arriving from another farmer (not via this farm's own field
devices), tap **+ Log External Delivery** and fill in:

- **Supplier** - the external farm this fruit belongs to (must already
  exist in [Master Data → Suppliers](#8-admin---master-data))
- **Crates**
- **Total Kg**
- **Driver**
- **Notes**

This drops the load straight into the in-transit queue like any other
load, ready to be received the same way.

### Receiving a load

Tapping a card opens the **Receive** modal, with fields in this order:

1. **Expected crates** - read-only, what was dispatched
2. **Actual crates received** - enter what actually arrived
3. **Condition** - tick any that apply: **Good**, **Damaged**, **Sunburn**,
   **Wet**, **Other** (more than one can be ticked; all ticked values are
   recorded together)
4. **Notes**
5. **Received by** - required; the app remembers the last name entered
   here and prefills it next time, to save retyping for the same gate
   staff member

Confirming moves the load's status to **received** and records the exact
receiving time - this is what feeds the admin Dashboard/Reports' "Received"
figures.

A load is only ever received once. If the Wi-Fi drops the answer and you
tap **Confirm Receipt** again (or the field tablet re-sends its picking
slip hours later), the receipt already recorded stands: no second
receiving row, and the load does not reappear in the queue.

---

## 7. Admin - Dashboard

The Dashboard is the admin app's landing screen - a farm-wide overview of
what's happening right now, all scoped to a shared filter bar at the top.

### Filter bar

- **Supplier** - narrow everything below to one supplier, or leave on
  "All suppliers"
- **Period start / Period end**, plus quick-fill buttons **Today**,
  **Week 47** (the current week's number), **Season**. The week is the
  ISO week today falls in, Monday to Sunday, the same week numbers the
  Planner uses. The season is a recurring start date (a month
  and a day) set in [Settings](#12-admin---settings); **Season** fills the
  twelve months from that date, and the season is labelled by the year it
  starts in. Or set custom dates directly. Whichever preset matches the
  dates currently selected is highlighted, so it's clear at a glance
  whether "Today" or a custom range is showing.
- Changing any filter - a preset button, a typed date, or the supplier
  dropdown - refreshes everything below immediately, so there's no separate
  Refresh button to remember to press (dragging down from the top of the
  page still refreshes too, same as everywhere else in the app).

### If the server can't be reached

The amber offline bar appears and whatever was last loaded stays on
screen, rather than the figures resetting to zero and reading as a real
day of no harvest. Numbers refresh by themselves once the connection is
back.

There is no session to lose, so a dropped connection cannot sign anybody
out. If the Admin app is open over Tailscale and Tailscale itself drops,
requests start coming from an address the server does not serve Admin to,
and it answers *"The Admin app is only reachable over Tailscale"* -
reconnect Tailscale and reload.

### KPI cards

Teams Active, Workers Active, Blocks Active (all counted as "had activity
in the selected period", not a static list), Total kg picked, Total
Crates, Avg Kg/Slip, Avg Kg/Crate, Harvesting and In Transit crates and
kg, then Delivered kg (the kg on Boord Packhouse's
delivery notes for the period) and Delivered vs Picked (that less the kg
picked).

### The five collapsible lists

Each starts collapsed, showing its running total in the header; tap to
expand for the detail rows.

1. **Harvesting** - loads still being picked (not yet dispatched),
   oldest-first, color-coded the same as pack house
2. **In Transit** - dispatched, not yet received, same ordering/coloring
3. **Received** - newest-received first; tap any row to open that load's
   crates - see
   [Correcting a captured crate](#correcting-a-captured-crate) below
4. **Workers** - per-worker crates/kg/amount-due/avg-kg-per-crate, sorted
   by kg picked (highest first), showing each worker's **Farm/Supplier**
5. **Blocks** - per-block crates/kg/avg-kg-per-crate/avg-kg-per-tree/
   avg-kg-per-hectare, sorted alphabetically by block name

### Correcting a captured crate

Tapping a row in the **Received** list opens that load's individual
crates - time, block, worker, weight, deduction, and net kg - each with
an **Edit** and a **Delete** link. This is the one place to fix a mistake
made at capture time (the wrong worker scanned, a mistyped weight, the
wrong block) after the fact; there's no equivalent for a load still
Harvesting or In Transit. While a slip is still being picked, the field
device can take back its own most recent crates with **Undo last crate**
instead.

Editing a crate lets you change its **Worker**, **Block**, **Weight (kg)**,
and **Deduction (kg)** - the device and when it was picked stay exactly as
captured. **Delete** removes a crate that should never have been logged (a
double tap on Save Crate, a test crate), after asking you to confirm; it
can't be undone. Deleting a slip's last crate removes the slip as well,
with its receiving record, so it doesn't linger at 0 crates. Saving or
deleting:

- Recalculates that lot's total crates/kg immediately, so the Received
  list, Dashboard KPIs, exports, and supplier billing all reflect the
  correction right away.
- Shows a warning if **wages were already calculated** for the affected
  worker(s) and period - correcting a crate doesn't retroactively update a
  wage sheet that was already run, so re-run **Calculate Wages** in
  [Payments](#9-admin---payments) for that period afterward. If the crate
  was reassigned to a different worker, both the old and new worker's
  periods are checked, since the correction changes both their totals.

> A field device is never able to undo a correction made this way - it
> doesn't re-send a crate it thinks already synced, and even if it retried
> after a lost connection, the correction always wins over the device's
> original capture. A deleted crate is remembered for the same reason, so a
> retry can't bring it back.

### Correcting a received slip

The same load window shows the slip's own details under its title -
supplier, team, driver, when it was dispatched and received, its notes,
and the gate's receipt (crates expected and received, condition, waste
kg, who received it, receiving notes). **Print**, top right, opens the
slip as a plain page - the same details and crates, without the Edit and
Delete buttons - with Print and Share / PDF buttons, for a supplier's
query or a picker's. **Edit slip**, beside it, changes any of them in one
form, from the paper picking note:

- **Block (every crate on this slip)** - a slip has no block of its own;
  its block is whichever block its crates were captured against. Choosing
  a block here moves *every* crate on the slip to it, which is what "the
  whole load was block 8a, not 8" means. A slip picked across two blocks
  starts on "(as captured, mixed)", and saving with that left alone moves
  nothing. One crate on the wrong block is a crate edit (above) instead.
- **Supplier**, **Team**, **Driver**, **Dispatched**, **Received**,
  **Crates sent** (blank means the same as picked) and **Slip notes**.
- **Crates picked** and **Kg** are locked on a slip with crates: they are
  added up from the crates below, so correct the crates. On an external
  delivery (slip `EXT-...`), which has no crates, they are typed here.
- **Receiving: crates expected / received / condition / waste (kg)**,
  **Received by** (can't be blank) and **Receiving notes**. The receipt's
  time follows **Received**.

Saving redraws the window, the Received list, the Dashboard KPIs and the
Blocks table; the supplier billing and every report read the corrected
values. The slip then shows "slip edited by admin" with the time, and
each moved crate shows the same stamp. Only a received slip can be
corrected here - one still Harvesting or In Transit belongs to the field.

> A field tablet that queued its "Send Picking Slip" offline replays it
> later, with the driver, time and totals it had at dispatch. A corrected
> slip keeps the office's values over that replay, the way a corrected
> crate does.

---


## 8. Admin - Master Data

Master Data is a section of the **Settings** tab, with six subtabs for the
pack house's reference data.

### Workers

Employee number, name, ID number (SA ID or passport), WhatsApp number, which
supplier they belong to, a photo (captured via the device's camera
right in the edit form, or uploaded), and active/inactive. Supports
CSV/xlsx **Export** and **Import** for bulk edits, and the
[Print Badges](#5-worker-id-badges) buttons.

### Teams

ID (e.g. "A"), name (e.g. "Span A"), induna, active.

### Blocks

Each block has a name, variety, tree count, hectares, an optional
**supplier** (whose orchard the block is - blank means the pack house's
own fruit), and active. Supports CSV/xlsx export/import (the file has a
`supplier_id` column) for bulk edits rather than one block at a time -
useful whenever the actual block layout changes (e.g. a block gets
re-divided by variety).

**Import** always adds new block IDs and updates existing ones from the
file, but never removes anything on its own - a block ID that used to
exist but isn't in the file just stays as it was. Tick **"Import replaces
all (deactivates blocks not in the file)"** before importing when the file is
a complete replacement for the block list (e.g. after re-dividing a block
into smaller ones by variety) - any currently-active block whose ID isn't
in the file gets deactivated, not deleted, so historical harvest records
that reference it are unaffected.

### Devices

ID, role (Field / Receiving / Admin), station name, team, and - for a
Field device - the **supplier** it picks for (blank means the pack
house's own fruit; every picking slip it sends is attributed there),
induna, data capturer, active. This is where new devices must be added
before they can complete [Device Setup](#3-device-setup).

### Suppliers

Every grower whose fruit passes through this pack house, including your
own row (marked "(Own fruit)"). Each carries contact details, a **PUC**
(Product Unit Code) and a **GlobalG.A.P. Number**, and a packing rate
(per kg, or per crate if per-kg is left at 0) used for the **Facility
Billing** panel on this same subtab - pick a supplier and date range,
tap **Calculate**, and see how much facility-use fee that supplier owes
for fruit actually received (not still in transit) in that period.

A supplier also carries what **Boord Packhouse** prints for it. Packhouse's
Pallet Stack, Delivery Note and Juice screens work one supplier at a time,
and each supplier's delivery notes and export papers go out in its own name,
with its own series of note numbers:

- **Name on delivery notes and export papers** - the registered name. Left
  blank, the supplier's name is printed.
- **Registration line** - printed under that name on the delivery note.
- **Contact lines** - the top right of the delivery note, one per line
  (`Tel: 083 ...`, `Email: ...`).
- **Postal address** - the sender's address on the delivery note and the
  producer's address on the export consignment note, one line each.
- **PUC** and **GlobalG.A.P. Number** - printed on the export papers in place
  of the pack house's own.
- **Delivery note prefix** - `JB` prints that supplier's notes as JB-12 and
  its juice notes as JBJ-0001. A supplier without one prints S and its
  number (S3-12).

Your own row left blank prints what Packhouse has always printed for the
farm, with its B-, LW- and J- note numbers; fill a field in to change it.
Packhouse picks a change up within a minute, and a note already saved keeps
what it was saved with until it is saved again.

### Pre-orders

Cartons a target receiver books ahead from the export agent's schedule, like
a forward contract: Sweet Seasons wants 720 cartons of Rhino 4kg packed on
16 November, through Agrilink Sea. Type the schedule in once, one row per
pack day, with **Add pre-order**:

- **Pack day** - the day the fruit must be packed to make the truck. The
  pre-order lands in the Planner's week of that day (**Wk**), the week the
  fruit has to be picked.
- **Receiver** - who the load goes to (Agrilink Sea, Agrilink Air, EU Sea).
- **Target receiver** - who booked it overseas. Only those of the
  receiver's market (USA or EU) are offered. Boord reads the market from
  the receiver's market in Packhouse, else from its name ("Agrilink USA
  Sea"); when it can tell from neither, every target receiver is offered.
- **Pack** - starts on the last pack used, else Rhino 4kg.
- **Cartons**, and a **Note** for the rest of the schedule's line: delivery
  day and time, JNB-CPT, ETD, USDA samples.

**Pallets** follow from the pack's cartons per pallet, as typed on the
Planner (about 1 000 kg a pallet until it is). The pencil edits a row in place; the bin deletes it after asking.

Receivers, target receivers and packs are Boord Packhouse's lists, not
Boord's. **Edit lists in Packhouse** (and **edit list** under each dropdown
while a row is open) opens Packhouse's Settings -> Delivery Note in a new
tab: enter the PIN there to add, edit or delete one. Come back to Boord's
tab and the dropdowns are read again, keeping the row you were typing.

---

## 9. Admin - Payments

Calculates and exports wages for a filtered period.

- Same filter bar convention as the Dashboard (Farm/Supplier + Today/This
  Week/Season/custom dates)
- **Calculate Wages** builds the table below, **grouped by farm/supplier**
  (own farm first, then alphabetically), each group showing a summary row
  (worker count, total kg, total wages) followed by that group's workers
  (name, kg, rate, amount due). Re-running it for the same period replaces
  the earlier figures, and a worker who no longer has any crates in the
  period (their only crate was deleted or moved to someone else) is taken
  off the sheet rather than left at the old amount
- **Export Wage Sheet** downloads the same grouped breakdown as an `.xlsx`
  file

> This screen only calculates what's **owed** - marking wages as paid, or
> tracking payment status, is deliberately not handled inside this app;
> that's managed in whatever external system/process the farm already
> uses for actually paying workers.

---

## 10. Admin - Reports

Downloadable `.xlsx` reports, all sharing the same filter bar as Payments/
Dashboard (Farm/Supplier + date range):

| Report | Contents |
|---|---|
| Daily Harvest Summary | Crates/kg by block and team for one day. Always uses just the period start date, even if a wider range is picked - the reports grid flags this one "Daily report only" when that happens. |
| Lot & Receiving Report | Every lot dispatched in the range, with receiving detail once received |
| Plukstrokies / Picking Notes | One row per dispatched lot - slip number, date/time, block(s), crates sent vs. received, driver, supplier, condition, notes, received by, weather - sorted by date then team, matching the paper picking-slip notes an induna keeps |
| Span Pluklys / Team Picking List | One row per team per day, matching the paper "Inligting van die Dag" slip - data capturer, induna, worker count and total deductions, plus repeating columns for every block picked that day (name, kg, deductions) and every lot dispatched that day (crates, time, slip number) |
| Daaglikse Oesdata / Daily Harvest Data | Kg by date (rows) x block (columns) over a range, with per-day totals (kg, workers, avg/worker, crates, avg/crate) and per-block totals (kg, avg/tree, avg/hectare) |
| Harvesting List | Loads still being picked, matching the Dashboard's Harvesting list |
| In Transit List | Dispatched, not-yet-received loads |
| Pakhuis Ontvangstes / Pack House Receivables | Received loads, matching the pack house's paper "Packhouse Receipt Lists" slip - slip number, date/time split out, the receiving block, farm/supplier, team, driver, crates, kg, and rejected (waste) kg |
| Worker Harvest Report | Per-worker crates/kg/amount-due/avg-kg-per-crate |
| Lietsjie Lone / Litchi Wages | One row per worker, with the net kg (weight less deductions) that worker harvested broken out per day - one column per date worked, plus a total - so a whole pay period reads off a single row |
| Block Harvest Report | Per-block crates/kg/avg-kg-per-crate/avg-kg-per-tree |

**Traceability columns.** The reports that follow a load through the pack
house - Lot & Receiving, Picking Notes, Harvesting List, In Transit List and
Pack House Receivables - each carry the Pack House Code (PHC) from Settings as
their first column. Every report with a Supplier column - those five plus the
Worker Harvest Report - follows it with that supplier's PUC and GlobalG.A.P.
Number. All three come from Master Data, so a blank cell means the number has
not been captured against that supplier (or, for the PHC, in Settings) rather
than that the load is untraceable. Fill them in before sending a report to a
buyer or an auditor.

### Markets & Transport

The **Markets** tab, next to Reports, replaces the season "Markte" workbook
the office used to keep by hand, with one sheet per market and a transport
summary. It has its own dates (**Loaded from** and **Loaded to**), and opens
on the last week, because a statement comes in weeks after its load.

The list shows every delivery note that Boord Packhouse loaded in those
dates: date, note number, receiver, market, transporter, pallets and cartons.
What went out on each note comes from Packhouse. What the market paid, and
what the transporter charged, nobody records but the office. So when a
market's statement or a transporter's invoice arrives, open the note
(**Enter**, or **Edit** once it has been entered) and type in:

- **Per pack:** cartons sold and the price per carton. Leave a pack blank if
  the statement doesn't list it yet.
- **Commission, deductions** (Xtend bags, SALGA, lab fees and so on) **and
  bank cost**, in rand. The form shows gross minus costs equals net as you
  type.
- **Transport:** the waybill (vragbrief) number, the invoice number and the
  cost excluding VAT.

The list then shows the net paid. Notes still waiting for a statement show
"Not entered".

Under the list, **Print (or save as PDF) by** gives five quick reports of
the notes listed, for the dates at the top (Today, the week, Season or your
own). Each opens a page and the print dialog, set to landscape. To make a PDF to email, choose
**Save as PDF** as the printer. At the top of the page (none of it is printed):

- **Share / PDF** makes the report a PDF and opens the phone's own share
  options: email, WhatsApp, messages, Drive, print, whatever the phone has.
  On a computer it downloads the PDF. It reads "Making PDF..." for a moment
  first.
- **Print** opens the print dialog. On a computer it opens by itself.
- **Back to Boord** returns to the app.

- **Receiver, Market, Transporter:** the notes grouped by that, each group with its
  notes (pallets, cartons sent, sold and unsold, gross, net paid, transport)
  and a subtotal, and a grand total at the end.
- **Sold:** every pack that sold, per note, with the cartons sold, the price and the gross.
- **Unsold:** every pack with cartons still outstanding. A note with no
  statement entered yet counts as all unsold.

The same five are on the Reports tab too, under **Markets & Transport**
(Markets by Receiver, by Market, by Transporter, Markets Sold and Markets
Unsold), for the Reports tab's dates.

The four spreadsheet reports are on the Reports tab, under **Markets &
Transport**, and use its date range (the date each note was loaded). They
cover the farm's own notes only, whichever supplier is picked, because the
market's invoices are the farm's. The Delivery Notes report, by contrast,
lists every supplier's notes, or only the picked supplier's.

| Report | Contents |
|---|---|
| Markte Opsomming / Market Summary | One row per receiver and market: notes, how many statements are entered, pallets, cartons sent, sold and outstanding, kg, gross, commission, deductions, bank cost, net paid, net R/carton and R/kg, transport, and net after transport. Ends with a total row. |
| Market Sales by Package Type | Per receiver, market and pack: cartons sent, sold and outstanding, average price per carton, gross and gross R/kg |
| Consignment Sales | One row per delivery note: what went, what sold and at what price, and what the market paid after costs |
| Vervoer Opsomming / Transport Summary | One row per delivery note: transporter, waybill, invoice, pallets, R/pallet, and cost excluding VAT, VAT and including VAT. Ends with a total row. |

Kg comes from each pack's carton weight in Packhouse's Settings ->
Consignment, so R/kg is only as right as those weights. If Boord Packhouse
isn't installed on this server, the list says so and the four reports
return no data.

### Market invoices by email

A market agent's tax invoice can fill in a note's statement by itself, so
nobody has to type it. So far this covers the Johannesburg market's invoices
(`pps_invoice`, as Dapper sends them) and Onderberg's juice payment advice. Every agent on that market uses the
same system and the same layout.

**How it works.** Every 15 minutes the server signs in to the farm Gmail,
`bekfontein01@gmail.com`, and reads each email in the inbox from the last 90
days that has a PDF attached, or a zip of PDFs. Each one it has dealt with gets the Gmail label
**Boord-Done**, so it is never read twice. For each invoice it:

- reads the delivery note number ("PRODUCER D/NOTE"), the invoice number,
  whether it is a part payment or the final one, the cartons paid and income
  per product, the commission and bank charges (including VAT, as they left
  the farm's money) and the nett income;
- refuses it if the figures don't add up (product lines to the sales total,
  deduction lines to the total deductions, sales less deductions to the nett
  income);
- reads each invoice in a PDF on its own when the agent sends a day's
  invoices as one batch, so one that doesn't add up holds back only itself;
- skips an invoice number that is already in (agents resend, and a forwarded
  copy is the same invoice), and keeps a copy of each one in
  `data\market_mail\`.

A note with invoices takes its sales, commission, deductions and net from
them, all its part payments added up. Its form shows them without letting
them be typed over. Transport is still typed. The market's own daily sales
summaries (`producer_daily`) are skipped; the agent's daily sales report
below carries the same figures per note.

**The agent's daily sales report.** Dapper emails a **Daily Sales Report**
every day: for each delivery note still at the market, the cartons received,
sold and unsold so far, and the gross they sold for. Boord reads it the same
way as an invoice (same email, same senders list) and keeps the newest report
per note, so the Markets tab shows what has sold days or weeks before the
invoice arrives:

- **Sold** and **Unsold** come from the report, and count in the totals and
  in every Markets report.
- **Net Paid** shows the gross in amber, "R 43 720,00 not paid", because
  nothing has been paid yet and commission and costs only come off on the
  invoice. The total under Net Paid shows it on its own line, "+ R ... sold,
  not yet paid", never in the paid figure. The spreadsheets have a **Gross
  Not Yet Paid** column for it; Net R/carton and R/kg are worked out over the
  cartons paid for only.
- When a part-payment invoice comes in, its money is the paid part and the
  rest of the report's gross stays "not paid". The **Final Payment** invoice
  takes over the note completely.
- The report is used only while it shows more sold than the invoices (or a
  typed statement) do. A report that arrives late never replaces a newer one.
- A note whose lines don't add up (received must be discards + sold +
  unsold, and the lines must add up to the note's Total row) is refused on
  its own; the other notes on the report still come in.
- The report names the packs its own way again (`LICH TM BX020 CL 1 XL`), so
  each new description shows up once under **Market invoices by email** to
  be matched to a Packhouse pack, like an invoice's.
- A few of 2026's notes went to the market with a 2 in front of the number
  (B-21352 for note 1352). Boord matches a five-digit 2xxxx to note xxxx, for
  the reports and for invoices.

**Boere Trust's Sales Details.** Boere Trust (Tshwane market) sends its own
version: a **Sales Details** PDF per farmer number (007144, 097120 and
007594), forwarded from `andre@laughw.co.za`. Boord reads it the same way as
Dapper's report and files it under the agent "Boere Trust":

- The note is the **REFNO** typed at the market gate. `B21361`, `B-21358` and
  `3054*B-21351` all work (3054 is the farm's code there). A REFNO typed
  wrong at the gate, like `B921364` for 21364, matches no note; ask Boere
  Trust to correct it.
- Sold and unsold are the running totals at the time the report was run,
  so the report counts as from its **RUN ON** date.
- The report leaves out a pack that sold out on an earlier day. Boord keeps
  that pack's last figures, so a note's sold never drops because of it.
- If the day's sales per consignment don't add up to the summary's TOTAL
  row, the whole report is refused.

Reports that came before this was installed are already labelled
**Boord-Done** in Gmail and are not read again. Only the newest report
matters, so the next day's brings every note up to date.

**Setting it up (once).**

1. **Get the invoices to bekfontein01@gmail.com.** The simplest way is to ask
   each agent to add that address to the farm's email addresses. Their
   invoices already go to `admin@laughw.co.za` and `andre@laughw.co.za`, so a
   third address costs them nothing. Otherwise, set up a forwarding filter in
   the control panel of the `laughw.co.za` mail host: "From contains
   `dapper.co.za`", forward a copy to `bekfontein01@gmail.com`. It has to be on
   the mail server, not in Outlook, because an Outlook rule only runs while
   that PC is on. Don't let a Gmail filter archive them: only the inbox is
   read.
2. **Make an app password for that Gmail.** Sign in to the Google Account of
   `bekfontein01@gmail.com` and go to **Security**. Turn on **2-Step
   Verification** if it isn't on (an app password needs it), then open **App
   passwords**, make one called "Boord" and copy the 16 letters it shows.
   This password only lets the server read that mailbox, and it can be
   revoked there at any time.
3. **Give it to the server.** On the farm PC, open Notepad and save this as
   `C:\Boord\data\market_mail.txt`, with your own app password:

   ```
   address=bekfontein01@gmail.com
   app_password=abcd efgh ijkl mnop
   senders=dapper.co.za, laughw.co.za, rmputter.co.za
   ```

   `senders` is the list of email domains an invoice is accepted from. Keep
   `laughw.co.za` in it if Andre's server forwards the mail, because a
   forwarded copy can arrive from his address. The file is never put in Git
   or shown on any page.
4. Open **Reports**. Under the delivery notes, **Market invoices by email**
   shows the address and when it last checked. Press **Fetch now** to check
   straight away rather than wait for the next 15 minutes. Nothing needs
   restarting.

**Onderberg's juice payment advice.** Onderberg's bookkeeper emails a
payment advice for the juice loads from `admin@rmputter.co.za`, so
`rmputter.co.za` must be in `senders`. Each load on it (weighbridge ticket,
date, payable kg, rotten %, our delivery note) is filed as its own invoice,
`OB-` and the ticket number, against Packhouse's juice note with that number
(`J-0008`, or `8` written on the paper). The advice only gives the levies
(SALGA's 2% and the rest) for the whole batch, so each load carries its share
by rand. The agterskot printed at the bottom is a later payment, not money
paid yet, so it isn't counted. An advice whose rows don't add up to its total
is refused. The Boere Unie's membership statements come from the same address
and are skipped.

**Boere Trust's account sales.** Boere Trust (the Pretoria market) doesn't
email its account sales: the office downloads them from its website as a zip
(`3054_2026-10-21.zip`) and emails that from `admin@laughw.co.za` to
`bekfontein01@gmail.com`, zip and all, no need to unzip it. Each account sale
in it is filed as its own invoice, `BT` and the account sales number, against
the Packhouse note in its **REFNO** (the "delivery note no" beside it is the
market's own number). The payment summary in the same zip only totals the
account sales, so it is skipped. An account sale whose cartons or rands don't
add up is refused. Anything else attached to the same email, such as
spreadsheets, is left alone.

**Matching products to packs.** The market describes a pack its own way, for
example `LICH, BX020, THREE MONTH RED, CL 1, XL, *, *`. The first time a
description arrives, it is listed under **Market invoices by email** with an
amber box. Pick the Packhouse pack it is, once, and sold then lines up with
sent on every note. Until then its cartons and money still count in the
note's totals, on a line of their own, but they have no kg and no
outstanding against what was sent.

**Recent activity** lists what each check did: imported, already in, a daily
summary skipped, or skipped because the sender is not on the list (with who
it was from, so a new agent's domain can be added to `senders`).

**Taking an invoice out.** Open the note and press **Remove** next to the
invoice. Its email keeps the Boord-Done label, so it doesn't come back by
itself. To have it read again, remove that label from the email in Gmail.

| "Last check failed" says | What to do |
|---|---|
| `AUTHENTICATIONFAILED` or `Invalid credentials` | The app password is wrong or was revoked. Make a new one and put it in `market_mail.txt`. |
| `Not set up` | `data\market_mail.txt` is missing, or has no address or app password line. |
| A network or timeout error | The PC had no internet. The next check tries again by itself. |

Every generated report is also saved on the server itself, in
`data\reports\` (same filename as the download, e.g.
`Daily_Harvest_2026-08-05.xlsx`) - not just wherever the browser that
downloaded it happened to save it. Regenerating the same report again
(same type and date range) overwrites that file rather than piling up
duplicates. This folder isn't covered by the automatic nightly backup
(see [Data Backup](#data-backup) below) - back it up the same way you'd
back up anything else in `data\`.

---

## 11. Admin - Planner

The **Planner** tab, between Reports and Settings, is the week's harvest
plan: of what the owner expected each block to give this season, how much
is left, how much of that is picked this week and on which days, and
whether that picking covers the cartons the receivers are waiting for. It
replaces the whiteboard the office drew every Monday. It is built for the
PC screen - the two grids are wide and scroll sideways on a phone.

Every figure on it is a whole number: kg, cartons, pallets and
percentages. The one exception is a pack's unit weight (0,48 kg for a
Pre-pac punnet), which is Packhouse's and shown as Packhouse has it.

It reads three places and writes one:

- **Boord Owner's estimate** (its `data\owner.db`, read-only, the version
  saved or edited last for the season) gives each block's estimated kg.
- **This app's crates** give what each block has been picked so far.
- **Boord Packhouse** (its `data\packhouse.db`, read-only) gives the
  receivers, the packs and the delivery notes already loaded.
- **The plan itself** is saved in Boord as you type - there is no Save
  button. The top right reads "Saving…" then "Saved" with the time. One plan
  per week; the last save wins.

If Owner or Packhouse is not on this PC, or has nothing for the season yet,
the Planner says so in amber at the top and shows the rest. The server finds
their databases beside this one (`C:\BoordOwner` and `C:\Boord-packhouse`);
anywhere else, set `BOORD_OWNER_DB` and `BOORD_PACKHOUSE_DB`.

### Choosing the week

Pick the **season** (labelled by the year it starts in, from the season
anchor in Settings) and the **week** - ISO week numbers, Monday to Sunday,
so the first weeks of January still belong to the 2026 season, each shown
with its Monday and Sunday. The arrows step a week at a time, **This week**
jumps back to today's. A week with a plan
saved is marked ● in the list.

### Harvest this week

One row per active block of the farm's own (suppliers' blocks are not
planned here; see the supplier rows below), in block order. The **checkbox in front of the block** says
whether it is picked this week: an unticked block stays in the list with its
figures, greyed, its days hidden and nothing of it in the totals. A new week
starts with every block unticked: tick the ones picked this week. Columns:

- **Estimate** - the owner's kg for the block. A dash means the owner has
  not estimated that block, and it has no remaining or percentage figures;
  its typed kg still count in the totals.
- **YTD** - net kg (weight less deductions) picked from the season's start
  **up to the Sunday before this week**, with its share of the estimate.
  Deliberately not "up to today": counting this week's Monday in YTD would
  shrink what remains and double-count the default below.
- **Last wk** - the previous week's kg and share.
- **Remaining** - estimate less YTD, and how much of the estimate is left.
- **Available this week** - how much of the remaining kg to pick this week,
  as kg or as a % of remaining. It starts at everything that remains; type
  either box to change it, clear the kg box to go back to the default.
- **M T W T F S S** - each day with its date, today's marked; tick the days
  the block is picked. The available kg is
  shared equally over the ticked days. Type a figure under a day to hold it
  (it goes bold) and the other ticked days share what is left; clear it to
  let it share again. If every ticked day is typed and they no longer add
  up to what is available, the Total turns amber and says so. Under each
  day, "picked 207" is what was really picked that day once the week runs.
  In red when the day was not ticked for that block (or the block is off):
  picking went off plan.
- **Total** - the block's planned kg for the week.

Under the blocks, one row per active **external supplier** (Master Data ->
Suppliers, every one but the farm's own) for the fruit they bring in this
week. Tick it like a block, type the week's **total kg** in Available this
week, then tick the days: the kg are shared over the days and can be held
per day exactly as a block's. Its **YTD** and **Last wk** are the kg
received from that supplier at receiving (Kg Sent of its lots, by the day
they were checked in), over the same weeks as a block's. There is no
estimate for a supplier, so Estimate and Remaining show a dash and there is
no % box. Its kg count in the Total row, which says what it adds up, for
example **Total (2 Blocks & 1 External Supplier)**, and so in the planned
harvest and deliverable kg the delivery is measured against.

### Delivery this week

The receivers from Packhouse's Settings down the side, grouped USA, EU and
Local the way Packhouse groups them, each with its **Cartons**, **Kg** and
**Pallets** for the week beside its name; then Packhouse's packs across,
Pre-pac first and the rest by carton size (1kg, 2kg ...), with the weight
Packhouse gives each. In each pack cell, type the **cartons** that receiver
gets of that pack this week. Under it, **YTD** and **last wk** are the
cartons on delivery notes already loaded.

Tick the box in front of each receiver that gets fruit this week, as you
tick the blocks. An unticked receiver is greyed, its cartons can't be typed
and count for nothing in the totals, and it is left off the Excel and the
PDF; anything already typed for it comes back when it is ticked again. A new
week starts with none ticked. A week planned before the tick existed has
every receiver with cartons ticked.

**Pre-orders** (Settings -> Master Data -> Pre-orders, section 8) fill the cells of their
pack day's week by themselves, in **purple**, with the target receivers
behind them underneath, one a line ("2 160 Seasons Farm Fresh", then
"2 880 Solfruit"; a target with two pack days that week is added up, and
pointing at the line shows the days). A
new week also comes up with every receiver that has a pre-order in it
ticked. Type in a purple cell to plan something else for the week: the cell
goes plain and says "typed" over "PO 720", and **reset** hands it back to the
pre-order. Type 0 to plan none at all. Clearing a cell does the same as
reset. The pre-order itself is not changed; change or delete it in
Settings. A pre-order added after a week was saved shows in purple on its
receiver's row, but doesn't tick that receiver for you.

The link beside **Delivery this week** ("3 pre-orders this week · edit in
Settings", or "Add a pre-order in Settings") saves the plan and opens the
Pre-orders under Settings -> Master Data, with that week's rows shaded and in view. **Add
pre-order** there then starts on the week's Monday. Open the Planner again
and the week shows the changes.

The second header row holds two figures per pack that Packhouse does not
keep, so the Planner does, one under the other:

- **/carton** - how many of Packhouse's units make a carton. Packhouse
  counts Pre-pac in punnets (its 0,48 kg is the punnet), and four punnets
  go in a carton, so Pre-pac starts at 4 and every other pack at 1. Kg is
  units × unit weight (500 Pre-pac cartons = 2 000 punnets = 960 kg), and
  Packhouse's delivered punnets read back as cartons.
- **/pallet** - how many cartons make a pallet. Until it is typed, a
  pallet is taken as about 1 000 kg: the box shows, greyed, as many cartons
  as make that (909 of a 1,1 kg carton; 521 Pre-pac cartons of 4 × 0,48 kg).
  Type a figure to use the real one; clear it to go back. Pallets are counted
whole and rounded up, per receiver and pack: each receiver's fruit travels
to its own destination, so 20 cartons of a pack is still a pallet on the
truck, and 3 001 cartons of a 1 500-carton pack is three. A receiver or pack
retired in Packhouse still shows while a note this season used it.

### Grand totals

- **Planned harvest** - the blocks' totals added up.
- **Juice and loss %** - the share of picked kg that does not go out as
  fruit on a delivery note (juice bins, rejects, give-away). It starts at
  the season's own figure so far: everything picked before this week against
  the fruit kg loaded before it, shown underneath. Type a figure to override
  it for the week; clear the box to use the season's figure again. Early in
  a season it can be odd (even negative, when a note was loaded for fruit
  picked the week before) and is shown rather than hidden.
- **Deliverable** - planned harvest after that loss.
- **Planned delivery** - the receivers' cartons as kg, with cartons and
  pallets.
- **Surplus** (green) or **Short** (red) - deliverable less planned
  delivery. Red means the picking planned is short of the cartons.

### Export

**Excel** downloads the whole page for the week - the harvest grid (blocks
that are on, with estimate, YTD, last week, remaining and available), the
delivery grid with each ticked receiver's cartons, kg and pallets beside its name
and then YTD, last week and this week per pack, and the grand totals.
A pre-order's cell is shaded purple, one typed over has a note with the
pre-order's figure, and a list of the week's pre-orders follows the
delivery grid.
**PDF** is the sheet to pin up: each block with something planned and its
kg per day, each ticked receiver's cartons, kg and pallets for the week and then
its cartons per pack, the week's pre-orders, and the grand totals. A
pre-order's cell reads "720 PO" (shaded), one typed over "900 (PO 720)". Both are named
`Harvest_Plan_<season>_week_<n>`, and a copy is kept in `data\reports\`
with the other reports.

---

## 12. Admin - Settings

### Server

What this server is actually running, read from the server rather than from
the page you are looking at:

- **Release** - the signed release tag the server is checked out on. A
  checkout between releases shows as e.g. `v3.0-4-gb1182b3 (between
  releases)`, which is normal on a development machine and unexpected on a
  farm
- **Database schema** - the migration revision the database is at. If it is
  behind what the code expects, this says so in red: the migrations did not
  run, and the app should not be used until that is sorted out
- **Last backup** - the date of the most recent one, and how many are kept
- **This device** - the version this browser has loaded

If the last two disagree, this device is showing cached code and the card
says so: close the app completely and reopen it (see
[chapter 3](#confirming-devices-picked-up-an-update-version-numbers)).

If the daily update check is set up
([chapter 2](#2-initial-server-setup)), this card is also where **"v3.1 is
available"** appears. Nothing installs itself - that stays a double-click
of `update_server.bat` on the server PC.

### Data Backup

- **Backup Now** - immediately zips the pack house data and worker photos
  into a downloadable archive, and adds it to the list below (created date,
  size, a download link per entry). This always creates a backup, whether
  anything changed or not
- The same backup also runs **automatically every day at 02:00**, keeping
  only the **14 most recent** backups (older ones are deleted
  automatically)
- **The nightly run only saves a backup if the farm data actually changed
  that day.** On a quiet day - no crates, no receiving, no payments, no
  edits to workers or master data or settings - nothing is written and no
  new row appears in the list. That is deliberate: it used to write a full
  copy every single night, including right through the off-season, which
  is what made the backups take up so much space. If a full **30 days**
  pass with no changes at all, one backup is taken anyway as a safety net.
- The archive is the whole database. It used to leave the hourly weather
  history out, because that one table was 42 MB of a 42.4 MB file; the
  weather left for the Owner app, and with it the special case. A backup is
  now well under 100 KB and a restore puts everything back.

> **A gap in the backup list is not a problem in itself.** If the newest
> backup is a few days or a few weeks old, the ordinary explanation is
> that nothing has changed since then - there is nothing new to save.
> Press **Backup Now** any time you want a fresh copy regardless.

> **⚠️ The automatic backup only runs if the server happens to be running
> at 02:00.** If the machine is switched off overnight, that night's backup
> simply doesn't happen - there's no separate always-on scheduler behind
> it. Keep the server running continuously during harvest season (see
> [chapter 2](#2-initial-server-setup)).

> **Copy backups off the server.** The 14-backup retention only protects
> against recent mistakes (e.g. accidentally deleting a worker) - it does
> **not** protect against the server's disk failing, the PC being stolen,
> or a fire, since all 14 copies live on that same machine. A copy that
> leaves the machine is the only real safeguard.

**Setting up an automatic off-site copy.** Create a text file at
`data\backup_copy_to.txt` containing one line: the folder every finished
backup should be copied to. Lines starting with `#` are ignored, so it is
worth writing down what the folder is:

```
# Off-site backup copies. See MANUAL.md chapter 11.
# NOT a synced cloud folder - these files are not encrypted and contain
# every worker's name, ID number, WhatsApp number and photograph.
E:\BoordBackups
```

From then on, each backup is copied there as soon as it is written, and
the Data Backup card reports when it last succeeded, or fails loudly in red
if it did not. No file means the feature is simply off. Nothing is ever
deleted at the destination - the folder is yours, and Boord only ever adds
to it. The folder must already exist: a missing one is reported rather than
created, because a folder that appears on the wrong drive is worse than an
error message.

> **⚠️ Do not point this at a synced cloud folder - Google Drive, OneDrive,
> Dropbox, iCloud.** A backup archive contains `boord.db`, which holds
> **every worker's name, ID number, WhatsApp number and photograph**, plus every photo
> file. The archives are not encrypted yet, so copying them into a personal
> cloud account puts the pack house's
> worker records on someone else's servers, under a personal login, outside
> the farm's control. The app warns if the destination looks like one of
> those folders, but it cannot tell for certain - any folder can be added
> to a sync client's backup set, and the folder's name proves nothing
> either way.
>
> **Use somewhere the farm physically controls:** a plugged-in USB stick or
> external drive, a second disk inside the PC, or a shared folder on
> another machine on the farm's own network. Cloud destinations become
> reasonable once backup encryption exists; until then they are a way of
> losing control of worker data quietly.
>
> This is not hypothetical. Google Drive was found to be syncing an earlier
> Boord install, live database included - see chapter 2.

The card also shows **how much space `data\backups\` is using**. Most of
it is usually not the nightly archives at all but the `pre_migration_*.db`
rollback copies, which are full uncompressed databases. Only three are
ever kept, and each schema change evicts the oldest - but if no release has
changed the schema for a while, old ones sit there. They are safe to delete
by hand once a release has been running happily for a few weeks. Nothing in
the app deletes them on a timer, on purpose: code that removes rollback
copies to save disk space is the code that one day removes the one somebody
needed.

### Restoring from a backup

There's currently **no restore button in the app** - Settings only lets
you create and download backups, not load one back in. Restoring means
manually swapping files on the server, and it's a full replacement, not a
merge: **everything captured after the backup's timestamp is lost**
(crates, payments, worker/master-data edits, anything) once you restore
it - there's no way to selectively bring back just part of it.

**Before restoring, protect today's data in case you need it back:**
Copy the *current* `data\boord.db` and `data\photos\` folder
somewhere safe first (e.g. rename them or copy them out of `data\`). If
the restore turns out to be the wrong call, you'll still have what was
there before you overwrote it.

**Steps:**
1. Get the backup zip you want to restore - either downloaded from
   Settings → Data Backup, or directly from `data\backups\` on the server
   (filenames are timestamped, e.g. `backup_20260804_020000.zip`).
   The `pre_migration_*.db` files in that same folder are **not** these
   backups and are not restored this way - see
   [Database changes on update](#database-changes-on-update).
2. Stop the server (see
   [Stopping, starting, and restarting the server](#stopping-starting-and-restarting-the-server-task-scheduler)).
3. Unzip the backup - it contains `boord.db` and a `photos\`
   folder.
4. Copy those into `data\`, replacing the current
   `data\boord.db` and `data\photos\`.
5. Start the server again. Everything is back - harvest data, workers,
   payments, settings and photos all come from the archive, and there is
   nothing to rebuild afterwards.

### Pack House settings

Pack House name, location description, **Pack House Code (PHC)**, the
season start date (a month and a day that repeats every year - drives what
"Season" means throughout the app; the current season year is shown
beside it), the green→yellow and yellow→red urgency thresholds in minutes
(used everywhere the traffic-light coloring appears -
[chapter 1](#1-overview--concepts)), GPS coordinates
(latitude/longitude, or pick a location on the map), and an **iWeathar
station id** - setting either the GPS coordinates or the station id enables
automatic weather capture on every dispatched load. A station id is a real
on-farm weather station (from its `iweathar.co.za/display?s_id=...` link)
and, when set, is used in preference to the GPS-based forecast.

### Harvest rate

The per-kg wage rate used by [Payments](#9-admin---payments). It must be
more than zero - a blank or zero rate is refused, because Calculate Wages
would otherwise produce a whole wage sheet at R0.00 that looks finished.

### Header weather

The admin screen's header shows a live current-weather readout (temperature,
condition, humidity) next to the farm name/clock - a quick at-a-glance
check of conditions without leaving the app.

---

## 13. Troubleshooting / FAQ

**The version in the corner and the server disagree**
Settings → Server shows what the server is running; the header shows what
that browser loaded. If they differ, that device is serving cached code:
close the app completely (not just backgrounded) and reopen it. If instead
Settings → Server says the **database schema** is behind, that is a
different and more serious thing - the migrations did not run. Restart the
server, and if that does not fix it, stop using the app and see
[Database changes on update](#database-changes-on-update).

**Settings → Server says the release is "unknown"**
The server could not read its own version from git. The card shows why.
The usual cause on Windows is git refusing a repository owned by a
different user account than the one the server runs as ("detected dubious
ownership"). The app works normally; only the version reporting is
affected. Running `update_server.bat` once fixes the display either way, by
leaving a note of the tag it installed.

**"Unknown device id" on a device's first setup**
The device ID hasn't been created yet. An admin must add it in
[Master Data → Devices](#8-admin---master-data) first - see
[chapter 3](#3-device-setup).

**"Scanning needs the secure address" when tapping Scan Worker QR**
The device is reaching the server over plain `http://` (a LAN IP) rather
than HTTPS - Android/iOS block camera access on any page that isn't a
secure origin, regardless of camera permissions. See
[Enabling the QR camera scanner](#enabling-the-qr-camera-scanner-https-via-tailscale---required-for-field-devices)
to set up Tailscale HTTPS, which fixes this for every device at once. If
that is already set up, this device is opening the app from the old LAN
address - re-add it from the `https://...ts.net/` one and delete the old
icon.

**"Camera unavailable" when tapping Scan Worker QR**
Different problem: the address is fine, but the camera itself would not
start. Usually camera permission was denied for the browser, or another
app is holding the camera. Check the phone's app permissions, close
anything else using the camera, and reopen. Tailscale being disconnected
can also produce this, since the device then falls back to the LAN
address.

**A device shows an older version number than expected**
Its offline app cache hasn't refreshed yet - see
[Confirming devices picked up an update](#confirming-devices-picked-up-an-update-version-numbers).
Fully close the app (not just background it) and reopen it; if that
doesn't clear it, clear the site's data in the browser and reopen.

> Each screen keeps its **own** copy of the app, so updating the field
> device does nothing for the pack house device and vice versa. After a
> deploy, every device needs one open while it can still reach the
> server. Check the version badge on each rather than assuming one
> device's update covers the rest.

**A device newly added in Master Data doesn't appear on the setup screen**
The setup screen reads the list from the server each time it loads, so a
device added in [Master Data → Devices](#8-admin---master-data) should
appear as soon as the page is reloaded. If it doesn't: check the device
is marked **active** (inactive devices are deliberately not offered), and
that the setup screen can actually reach the server - if it can't, it
falls back to a type-in box and shows no list at all. Typing the ID by
hand always works as long as the ID exists in Master Data.

**"QR code doesn't match a known worker" when scanning a badge**
Either the worker doesn't exist in [Master Data → Workers](#8-admin---master-data)
yet, or their badge is stale/misprinted. Reprint the badge from Workers
after confirming the worker record exists (see
[chapter 5](#5-worker-id-badges)).

**Field app shows "Online - sync failed, retrying"**
The device reached the server but the server rejected the last sync
attempt. Nothing is lost - captured crates stay queued on the device and
the app keeps retrying automatically every few seconds. (If the server
can't be reached at all, the pill reads **Offline** instead, in red.)

**A screen says "Offline" but the device clearly has Wi-Fi**
"Offline" means *this app can't reach the farm server*, which is not the
same as having no signal - the far more common case in the orchard is a
device still associated with an access point that has no route back to
the server PC. Check the server PC is on and awake, and (for anyone
off-site) that **Tailscale** shows Connected. Field capture is unaffected
either way: crates keep saving to the device and go up automatically when
the connection returns.

**Every screen says "Offline", including on the server PC itself**
When even the server PC's own browser shows the amber bar, work down this
list in order - each step rules out a whole layer, and skipping to the
end wastes the most time:

1. **Is the server actually running - exactly once?** Open Task Manager
   (Ctrl+Shift+Esc) → Details and look for `python.exe`. A Windows restart
   (power cut, update) leaves the server down unless the Task Scheduler
   auto-start in [chapter 2](#2-initial-server-setup) Step 12 was set up -
   that step is optional, and without it nothing brings the server back by
   itself. Start it with `start_server.bat`.

   Seeing **more than one** `python.exe` group matters just as much as
   seeing none: a second server started while the first was still running
   binds a different port, so `tailscale serve` may be forwarding to one
   instance while you are reading the other, and the two disagree about
   what has been saved. End every `python.exe` task, confirm none remain,
   then start exactly one.
2. **Try `http://localhost:8000/` on the server PC.** The root address,
   not `/admin/` - Admin is Tailscale-only and will refuse here by
   design, so it tells you nothing. If the device setup screen loads, the
   app and its data are fine and the problem is purely Tailscale -
   continue to step 3. If this *also* fails, go back to step 1.
3. **Check Tailscale.** Its tray icon should read Connected. If the
   browser shows `ERR_NAME_NOT_RESOLVED` on the `.ts.net` address, the
   name isn't resolving at all: those names exist only in Tailscale's own
   MagicDNS, never in ordinary public DNS, which is why an unrelated site
   still loads fine while the farm's own address doesn't. Reconnect
   Tailscale, run `ipconfig /flushdns`, and confirm **MagicDNS** is still
   enabled at `login.tailscale.com/admin/dns`.

> **A working internet connection tells you nothing here.** The farm
> server is reached over Tailscale, not the public internet, so an
> ordinary web page loading normally is not evidence the app should be
> reachable - the two use different DNS and different routes. Test the
> app's own address, not a search engine.

> The header weather readout and the conditions stamped onto each crate as
> it is dispatched both call out to the weather service. If those fail while
> the rest of the app works, the server is fine and it's that outbound call
> failing - the header simply shows nothing and a crate saves without its
> weather, rather than anything breaking.

**"Reconnect to send a partial load, or dispatch everything now" when
sending a picking slip**
You tried to split a load (send fewer crates than captured) while offline.
Splitting needs a connection because the server decides the split; either
wait for a connection or send the full load instead.

**"The Admin app is only reachable over Tailscale"**
The Admin screens answer the tailnet and nothing else - not the farm
Wi-Fi, and not the server's own console either. Connect Tailscale on
whatever device you are using and open the `https://...ts.net/` address.
There is no password involved and nothing to reset; the address is the
whole of it.

Note that this means **if Tailscale is down, Admin is unreachable**, with
no local fallback by design. Recover it by fixing Tailscale on the server
rather than by looking for another way into the app: check the tray icon
reads Connected, and that `tailscale serve status` still shows the
mapping to `http://localhost:8000`. The Field and Pack House screens keep
running on the farm Wi-Fi throughout, so picking and receiving are never
blocked by this.

---

## Annexe A: Data Field Reference

Field-by-field reference for every stored record type, with a realistic
example value and any limitation worth knowing. Types/defaults/foreign
keys below match `backend/models.py` exactly.

### Worker

| Field | Type | Example | Notes / Limitations |
|---|---|---|---|
| `id` | text | `"001"` | Primary key - the employee number. Must be unique and must match the number printed on the worker's badge. |
| `first_name` | text | `"Sipho"` | |
| `last_name` | text | `"Dlamini"` | |
| `id_number` | text | `"8001015009087"` | Optional. SA ID number, or passport number for a foreign worker. Admin-only: never sent to a field or pack house tablet. Until 3.43 there was no such field and the office typed IDs into WhatsApp Number; the 3.43 update moved every value there that is not an SA cell number into this field. |
| `whatsapp_number` | text | `"+27821234567"` | Optional, not currently used to send anything automatically. Admin-only. |
| `supplier_id` | number (optional) | `2` | Which farm this worker belongs to. Left blank for the farm's own workers. |
| `photo_filename` | text | `"001.jpg"` | Set automatically when a photo is captured/uploaded - not hand-edited. |
| `active` | true/false | `true` | Inactive workers are hidden from most pickers/dropdowns but kept for history. |

### Team

| Field | Type | Example | Notes / Limitations |
|---|---|---|---|
| `id` | text | `"A"` | Primary key. Short code, e.g. a single letter. |
| `name` | text | `"Span A"` | |
| `induna` | text | `"Samuel Mthembu"` | |
| `active` | true/false | `true` | |

### Block

| Field | Type | Example | Notes / Limitations |
|---|---|---|---|
| `id` | text | `"8a"` | Primary key - a real block label the orchard uses. Imported by the pack house; not free-form. |
| `name` | text | `"Block 8a"` | |
| `variety` | text | `"Mauritius"` | |
| `trees` | number | `450` | Whole number of trees on the block. |
| `hectares` | decimal | `2.3` | |
| `supplier_id` | number (optional) | `2` | Which supplier's orchard this block is. Blank = the pack house's own fruit. |
| `active` | true/false | `true` | |

### Device

| Field | Type | Example | Notes / Limitations |
|---|---|---|---|
| `id` | text | `"device-01"` | Primary key - must be entered exactly on the physical device's setup screen (chapter 3). |
| `role` | enum | `"field"` | Must be exactly one of `field`, `packhouse`, `admin` (shown as Field / Receiving / Admin). |
| `station` | text | `"Field Station 1"` | |
| `team_id` | text (optional) | `"A"` | Which team this field device belongs to. Not applicable to Receiving/Admin devices. |
| `supplier_id` | number (optional) | `2` | For a Field device: which supplier it picks for. Blank = the pack house's own fruit. Picking slips it sends are attributed there. |
| `induna` | text | `"Samuel Mthembu"` | |
| `data_capturer` | text | `""` | Free text, optional. |
| `active` | true/false | `true` | |
| `last_seen` | timestamp | (auto) | Updated automatically every time the device checks in - not editable. |

### Supplier

| Field | Type | Example | Notes / Limitations |
|---|---|---|---|
| `id` | number | `1` | Primary key, auto-assigned. |
| `name` | text | `"Jansen Boerdery"` | |
| `contact_name` / `contact_phone` / `contact_email` | text | `"Piet Jansen"` / `"082-555-1234"` / — | All optional. |
| `puc` | text | `"PUC1234567"` | Product Unit Code - the grower's registered production unit. Optional. |
| `global_gap_number` | text | `"4049928123456"` | GlobalG.A.P. Number (GGN). Optional. |
| `document_name` / `reg_number` / `document_contact` / `document_address` | text | `"Jansen Boerdery (Pty) Ltd"` | What Boord Packhouse prints for this supplier on its delivery notes and export papers. All optional. |
| `note_prefix` | text | `"JB"` | In front of this supplier's delivery note numbers in Packhouse. Optional. |
| `is_own_farm` | true/false | `false` | Exactly one supplier row in the whole system should ever have this set to `true` - that row represents the pack house's own fruit. |
| `packing_rate_per_kg` | decimal | `1.50` | If greater than 0, this rate is used for Facility Billing; otherwise the per-crate rate below is used. |
| `packing_rate_per_crate` | decimal | `25.00` | Only used when the per-kg rate is 0. |
| `active` | true/false | `true` | |

### HarvestRecord (one crate)

| Field | Type | Example | Notes / Limitations |
|---|---|---|---|
| `uuid` | text | (auto-generated) | Primary key, generated on the capturing device - lets a retry after a dropped connection safely resubmit the same crate without duplicating it. |
| `timestamp` | timestamp | `2026-07-08T09:14:00Z` | When the crate was captured. |
| `worker_id` | text (optional) | `"001"` | Set via the QR badge scan (chapter 4) - required in practice even though nullable in the schema. |
| `block_id` | text (optional) | `"8a"` | Required in practice. |
| `weight_kg` | decimal | `12.4` | A single crate's weight - typically in the 8-20kg range for litchi crates. |
| `deduction_kg` | decimal | `0.0` | "Aftrekkings" (waste/reject deduction), subtracted from the crate's weight everywhere a total is calculated. Always `0` at capture time - there's no field-app screen for it - but an admin can set a non-zero value when [correcting a crate](#correcting-a-captured-crate) after it's received. |
| `lot_id` | number (optional) | `21` | Always set at capture time, pointing at a placeholder load that becomes a real dispatch once "Send Picking Slip" is used. |
| `weather_temp` / `weather_humidity` / `weather_condition` | decimal / decimal / text | `24.1` / `55` / `"Clear"` | Conditions at the farm the moment the crate synced to the server, only if a weather source (station id or GPS coordinates) is set in Settings - same source as the per-lot weather on Lot below, but stamped once per crate rather than once per dispatch. |
| `edited_at` / `edited_by` | timestamp / text (both optional) | — / `"admin"` | Set only when an admin [corrects this crate](#correcting-a-captured-crate) after capture - never touched by the field app. Once set, a re-sync of the capturing device's original copy of this crate can no longer overwrite the correction. |

### Lot (a picking slip / load)

| Field | Type | Example | Notes / Limitations |
|---|---|---|---|
| `slip_number` | text | `"device-01-20260708091400"` | Unique. Auto-generated from the device ID and a timestamp; a split creates a second, related slip number. |
| `timestamp` | timestamp | `2026-07-08T09:14:00Z` | Dispatch time, the moment Send Picking Slip was tapped (before 3.71 it was the first crate's time) - the basis for the urgency color-coding. |
| `supplier_id` | number | `1` | Which farm this load's fruit belongs to. |
| `driver` | text | `"Sello"` | Required when dispatching. |
| `total_crates` / `total_kg` | number / decimal | `18` / `238.5` | |
| `status` | enum | `"in_transit"` | One of `created` (still being picked), `in_transit` (dispatched), `received`, `processing_complete`. |
| `received_at` | timestamp (optional) | — | Set the moment pack house staff confirm receipt. |
| `weather_temp` / `weather_humidity` / `weather_condition` | decimal / decimal / text | `24.1` / `55` / `"Clear"` | Captured automatically at dispatch time (or when an external delivery is logged), only if a weather source (station id or GPS coordinates) is set in Settings. |
| `split_from_slip_number` | text (optional) | — | Only set on the "leftover" slip created by a split (chapter 4) - points back at the original slip it was carved out of. |

### ReceivingRecord

| Field | Type | Example | Notes / Limitations |
|---|---|---|---|
| `lot_id` | number | `21` | Which load this receiving entry belongs to. |
| `expected_crates` / `actual_crates` | number | `18` / `17` | |
| `discrepancy` | number | `-1` | Calculated automatically as `actual - expected` - not entered directly. |
| `condition` | text | `"Good, Sunburn"` | Free text, but in practice a comma-joined list of whichever of Good/Damaged/Sunburn/Wet/Other were ticked. |
| `received_by` | text | `"Elsa"` | Required - the app remembers and prefills the last value entered on this device. |

### Payment

| Field | Type | Example | Notes / Limitations |
|---|---|---|---|
| `worker_id` | text | `"001"` | |
| `period_start` / `period_end` | date | `2026-07-01` / `2026-07-31` | |
| `total_kg` | decimal | `318.6` | Sum of that worker's net crate weights in the period. |
| `rate_applied` | decimal | `3.00` | The per-kg rate in effect when calculated. |
| `amount_due` | decimal | `955.80` | Calculated - not directly editable. There is intentionally no "paid" flag or status field on this record (chapter 9); payment status is tracked outside this app. |

### RateSetting

| Field | Type | Example | Notes / Limitations |
|---|---|---|---|
| `effective_date` | date | `2026-07-01` | |
| `rate_type` | enum | `"per_kg"` | `per_kg` or `per_crate_tier`. |
| `default_rate_per_kg` | decimal | `3.00` | Used when `rate_type` is `per_kg`. |
| `tier_rates_json` | text (JSON) | `{"1": 2.5, "1.5": 3.5, "2": 4.5}` | Only relevant if using `per_crate_tier` - maps a crate-size tier to its own rate. |

### SystemSetting

| Field | Type | Example | Notes / Limitations |
|---|---|---|---|
| `packhouse_name` | text | `"Boord Pack House"` | Blank on a fresh install - set it in Settings. |
| `packhouse_location` | text | `"Bekfontein, Mpumalanga"` (example) | Free text description, not used for weather (see `gps_lat`/`gps_lon`). |
| `packhouse_code` | text | `"PH1234567"` | PHC - the pack house's registered code. Blank until set in Settings. |
| `season_start_month` / `season_start_day` | number | `9` / `1` | The recurring season start (defaults to `1` / `1` = calendar year). Drives what "Season" means throughout the app (chapters 7, 9, 10). |
| `current_harvest_year` | number | `2026` | Derived label for the current season - the year it starts in. Kept in sync from the season start date. |
| `green_to_yellow_minutes` / `yellow_to_red_minutes` | number | `90` / `150` | The urgency color thresholds referenced throughout chapters 1, 4, 6, 7. |
| `gps_lat` / `gps_lon` | decimal (optional) | `-25.572747` / `31.606722` | Setting both enables automatic weather capture on dispatch from a regional forecast (Open-Meteo). Ignored for weather if `weather_station_id` is also set. |
| `weather_station_id` | text (optional) | `"2235"` | The `s_id` from an iWeathar (`iweathar.co.za`) station's display link. When set, takes priority over `gps_lat`/`gps_lon` for weather capture - a real on-farm station reading instead of a regional forecast. |
