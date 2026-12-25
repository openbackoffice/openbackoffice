# Operator guide

This guide takes you from an empty machine to a running instance whose backup you have
restored once. Read it from top to bottom the first time: each part builds on the one
before. The last part, [When something goes wrong](#18-when-something-goes-wrong), is for
later.

**An instance** is one installation of the ERP on one machine, with its own data, its own
backup and its own user. **You** are its operator: the person who sets it up and keeps it
running. The people who later work in the ERP only need a browser.

**What you need**

- A machine that stays switched on (section 2 lists what it must have).
- A computer of your own (Windows, macOS or Linux) to work from. You reach the machine
  from it over SSH.
- A password manager. The machine's admin password, the ERP's administrator password and
  the backup key (section 10) live there; the backup key lives nowhere else.
- A place for the off-site copy of the backup: a cloud drive, an SFTP server, or a second
  disk.
- About two hours for sections 1 to 12, plus a few minutes the morning after.

**How to read the commands.** Text in `<angle brackets>` is yours to fill in, without the
brackets: `<instance-user>` becomes for example `shop`. Everything else is typed as it
stands. A line in a box is one command; type it, press Enter, and read what comes back
before you type the next one. Lines starting with `[sovereign]` are what the installer
prints.

## 1. Linux in five minutes

Skip this part if you work in a Linux terminal every day.

- **Terminal and prompt.** You type commands into a terminal. The text before the cursor
  is the prompt; on the machine it shows who you are and where: `shop@server:~$` means
  user `shop` on the machine `server`, in its home directory (`~`).
- **Users.** Every file and every running program belongs to a user. A user can only
  change its own files. This setup uses that on purpose: the instance runs under a user
  of its own, so its files are kept apart from everything else (section 5 says where
  that separation ends).
- **sudo.** `root` is the user that may do everything. Your admin user (the one you
  create when you install the operating system) may act as root for one command by
  putting `sudo` in front of it; it asks for that user's password. The instance's user
  has no sudo at all, by design.
- **SSH and key pairs.** SSH opens a terminal on the machine from your own computer. It
  logs you in with a key pair instead of a password: two files made together. The
  **private** key stays on your computer and is never sent anywhere. The **public** key
  (the file ending in `.pub`) can be handed out freely: whoever holds it can check that
  you hold the private one, but cannot act as you.
- **Paths.** `/` is the top of the file system, `~` your home directory
  (`/home/<user>`). `./install.sh` means "the file `install.sh` in the directory I am
  in"; `cd <dir>` changes the directory, `pwd` prints it.
- **Editing a file.** `nano <file>` opens a simple editor in the terminal. Ctrl+O and
  Enter save, Ctrl+X leaves.
- **Exit codes.** Every command ends with a number: 0 is success, anything else a failure.
  The installer's status commands use it as "number of findings", so 0 is what you want.
  `echo $?` right after a command prints it.

**The names used below.** `<admin>` is the admin user of section 2, `<instance-user>` the
user of section 5, `<instance>` the instance name you give in section 8. `<machine name>`
is the machine's **full Tailscale name** from section 4 (it ends in `.ts.net`); before
section 4 you reach the machine by its `<machine address>` in your home network.
`openbackoffice` is the directory the clone of section 6 makes, and `<instance dir>` the
directory you give in section 8.

### Terminals: one per user

Commands in this guide run as one of three users, and the prompt says which:

| Who | Prompt shows | Used for |
|---|---|---|
| your admin user | `<admin>@<machine>` | root steps, always with `sudo` in front |
| the instance's user | `<instance-user>@<machine>` | everything `./install.sh` does |
| your own computer | your local prompt | SSH, browser, password manager |

To become the instance's user, type **only** this in your admin terminal:

```
sudo -iu <instance-user>
```

The prompt changes to `<instance-user>@<machine>`. Then type the command, **without**
`sudo`: the instance's user has no sudo, so a command with `sudo` in it fails there.
Leave with `exit`. Never paste a line that does both at once. If two terminal windows are
easier for you, open a second SSH session as the instance's user (section 5 sets that up).

## 2. The machine

**What it must have.** `./install.sh check` measures all of this later; here is what it
expects:

| | Needed |
|---|---|
| Processor | x86_64 (also called amd64); the images are built for it only |
| Memory | 4 GB or more |
| Disk | 20 GB free or more on `/`, plus room for the local backups |
| Network | a wired connection |
| Operating system | Ubuntu Server 26.04 is the proven one; a newer Ubuntu runs with a warning |
| Docker | Engine 29.6 or newer, Compose 5.3 or newer |

**Install Ubuntu Server.** Use Ubuntu's own installer from a USB stick. Choose the
**OpenSSH server** when it offers it, and create your admin user there: its name and
password are yours (the password goes into your password manager). Leave the network on
DHCP unless you know you want a fixed address.

**Disk space.** The Ubuntu installer often gives the system only part of the disk. Once
logged in (section 3), check:

```
sudo vgs
```

If the column `VFree` shows more than a few GB, give it to the system:

```
sudo lvextend -r -l +100%FREE /dev/mapper/<vg>-<lv>
```

`<vg>-<lv>` is the name `df -h /` shows in its first column, after `/dev/mapper/`.
`./install.sh check` repeats this check and prints the same command with a warning. If
`vgs` is not found or lists nothing, the disk does not use LVM: skip this step.

**The time zone.** The daily backup runs at midnight **where the machine stands**, and the
machine counts that in its own time zone. An installer often leaves a machine on UTC,
which is a default, not a decision. Set it:

```
sudo timedatectl set-timezone <Area/City>
```

`<Area/City>` is a name such as `Europe/Zurich` or `Africa/Johannesburg`;
`timedatectl list-timezones` lists them all, and `timedatectl` alone shows the current one.

**The programs the installer needs.** In your admin terminal:

```
sudo apt-get update
sudo apt-get install -y git age rclone curl
```

`git` fetches this repository, `age` encrypts the backups, `rclone` copies them off site.

**Docker** runs the ERP in containers. Install it from Docker's own package source, as
Docker describes it in *Install Docker Engine on Ubuntu* (docs.docker.com); if that page
differs from the lines below, the page wins.

```
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
printf 'Types: deb\nURIs: https://download.docker.com/linux/ubuntu\nSuites: %s\nComponents: stable\nSigned-By: /etc/apt/keyrings/docker.asc\n' "$(. /etc/os-release && echo "$VERSION_CODENAME")" | sudo tee /etc/apt/sources.list.d/docker.sources
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

Check: `sudo docker version` shows a Server version of 29.6 or newer, and
`sudo docker compose version` 5.3 or newer.

## 3. SSH from your own computer

On **your own computer**, in its terminal (PowerShell on Windows, Terminal on macOS):

```
ssh-keygen -t ed25519
```

Press Enter at each question to keep the defaults; a passphrase is optional but good. This
makes `~/.ssh/id_ed25519` (private, stays here) and `~/.ssh/id_ed25519.pub` (public).

Find the machine's address: log in at the machine's own screen and type `ip -br addr`; it
is the address after the wired interface (at home often one starting with `192.168.`). Then, from your
computer:

```
ssh <admin>@<machine address>
```

The first time, it asks whether you trust the machine's fingerprint: type `yes`. Then the
admin password. You are now in your **admin terminal**.

To log in with your key instead of the password, put your public key on the machine. On
macOS and Linux: `ssh-copy-id <admin>@<machine address>`. On Windows, open
`id_ed25519.pub` in Notepad, copy its single line and, in the admin terminal:

```
mkdir -p ~/.ssh && chmod 700 ~/.ssh && nano ~/.ssh/authorized_keys
```

Paste the line, save, leave, then `chmod 600 ~/.ssh/authorized_keys`. The next `ssh` asks
for no password.

## 4. Remote access with Tailscale

Tailscale connects your devices into one private network, wherever they are, without
opening a port on your router. It is the base of remote access here: the ERP is reached
through it, and it is the way back if anything else fails. It needs a free account at
tailscale.com; every device of yours signs in to the **same** account.

On the machine, admin terminal:

```
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up --hostname=<machine name> --accept-dns=false
```

`tailscale up` prints a link: open it on your computer and sign in. `--accept-dns=false`
leaves the machine's own name resolution alone. Then install the Tailscale app on your
computer and on every phone or laptop that should reach the ERP, signed in to the same
account.

The Tailscale admin console shows the machine under *Machines* with its full name; with
MagicDNS on (the default of a new account) it ends in `.ts.net`. **Note this full name:
section 8 asks for it**, and it is the address every device will use. From now on you can
also SSH to the machine by that name, from anywhere.

A browser on a device that is **not** in your Tailscale network later says "name not
resolved". That reads like a fault of the ERP, but it is the device being outside the
network.

**If the ERP should be reachable without Tailscale**, under a domain of your own, read *On
the internet, under your own domain* in section 9 before you answer the installer's
questions in section 8. Set up Tailscale anyway: it stays your way in for maintenance.

**Other people's devices.** Everyone who works in the ERP reaches it the same way: their
device runs Tailscale in **your** network. Invite them from the Tailscale admin console
(*Users*, or share just this machine with them); they then need the Tailscale app, a
browser and an ERP account you create for them.

## 5. A user for the instance

Each instance runs under a user of its own: not root, no sudo, in the `docker` group, and
holding no other instance. `./install.sh check` and `./install.sh new` refuse anything
else. In your admin terminal:

```
sudo adduser --disabled-password --gecos "" <instance-user>
sudo usermod -aG docker <instance-user>
id <instance-user>
```

`--disabled-password` means the user has no password at all: nobody can log in as it with
one. `usermod` may answer that nothing changed: on some Ubuntu versions `adduser` already
put the user into `docker`. That is fine; what counts is that the line of `id` shows
`docker` among the groups.

**What the docker group means.** A user in `docker` can start, stop and read **every**
container on the machine, not only its own. A user of its own per instance keeps files
apart and prevents one instance from being changed by mistake through another; it does
**not** protect two instances from each other. For real separation, for example between
two households or two businesses, use one machine each.

To log in as the instance's user directly from your computer (with your key; no password
exists), give it your admin user's list of keys:

```
sudo install -d -m 700 -o <instance-user> -g <instance-user> /home/<instance-user>/.ssh
sudo install -m 600 -o <instance-user> -g <instance-user> ~/.ssh/authorized_keys /home/<instance-user>/.ssh/authorized_keys
```

Then, from your computer: `ssh <instance-user>@<machine name>`.

**Log out and in again** after a group change: a session that was open before it does not
have the new group, and every Docker command then fails with "permission denied".

## 6. This repository on the machine

The repository is public, so the machine needs no account and no key to fetch it. As the
instance's user, clone it and change into the new directory. If you install from a fork, put
its address in the clone command; the directory keeps the name `openbackoffice` as long as
the fork does:

```
cd ~
git clone https://github.com/openbackoffice/openbackoffice.git
cd openbackoffice
```

This directory is **the checkout**: `/home/<instance-user>/openbackoffice`. Every
`./install.sh` command in this guide runs inside it, as the instance's user. It carries the
installer and the ERP together (`services/erp/app/`), at exactly one version: the
`Version` line of `README.md`.

## 7. The pre-flight check

As the instance's user, in the checkout:

```
./install.sh check
```

It only reads, never changes anything. Each line says `ok`, or starts with `WARN` (worth
knowing, does not stop you) or `FAIL` (must be fixed first). A `HUMAN` line is a command
for you, usually for the admin terminal. It ends with `pre-flight passed` or
`pre-flight failed`.

It checks the processor, operating system, memory, disk, free space in the volume group,
the network configuration, the Docker and Compose versions, the `docker` group of this
session, the time zone, and that this user is not root, has no sudo and holds no other
instance.

- **The time zone line.** Before an instance exists, the check cannot know where the
  machine stands, so it takes the machine's zone as the site's and says so: it is not
  confirmed yet. `backup init` (section 10) asks for the site's zone and writes it into
  the instance's `backup.conf` as `SITE_TIMEZONE`; from then on
  `./install.sh check <instance dir>` and the timer of section 12 compare the machine's
  zone with it. A machine on UTC gets a warning here: fix it as in section 2, or answer
  `UTC` in `backup init` if UTC is really meant.
- Without root some checks cannot read their source. They then say `NOT measured` and
  print the command that would measure it; they never guess.

## 8. A new instance

As the instance's user, in the checkout:

```
./install.sh new
```

It asks three questions, and a fourth you leave empty for now (press Enter):

| Question | What to answer |
|---|---|
| Instance name | a short lowercase name, for example `shop`. It also names the instance's containers (`shop_web`, `shop_backend`, `shop_postgres`) |
| Host name or LAN address users reach this machine by | the machine's full Tailscale name from section 4. **The ERP answers only to this name** (and to `localhost` on the machine itself): the address a device types must be exactly this |
| Directory for this instance | an absolute path, for example `/home/<instance-user>/<instance>`. It must not exist yet, or be empty; keep it outside the checkout |
| Mesh VPN address of this machine (Enter: none) | nothing yet: press Enter. Section 13 explains it |

`<host>` below is your answer to the second question. The answers can also come from a
file, one `KEY=value` per line, which is easier to repeat later (section 13 runs `new`
again with one more line):

```
nano ~/<instance>.answers
```

```
INSTANCE_NAME=<instance>
ERP_SITE_HOST=<machine name>
TARGET_DIR=/home/<instance-user>/<instance>
```

then `./install.sh new --answers ~/<instance>.answers`. Keep the file.

Then it works for a while; the first build takes several minutes. In order: the checks of
section 7, the ERP copied from this checkout into the instance directory, two secrets
generated (a database password and the **data key**, which encrypts the passwords the ERP
stores later), the instance's settings written, the containers built and started. Then it
measures the running instance: healthy, database up to date, every outgoing channel
switched off. It ends with:

```
[sovereign] done: instance <name> is up and unarmed
```

and, just before it, a `HUMAN` line with the address of the first visit,
`https://<host>:9443/setup`. On the way it also prints lines such as
`tunnel: not yet (…)` and `backup: not set up by new …`: they say what `new` leaves to
you or to a later version, not that something failed.

**Unarmed** means nothing leaves the machine: no mail, no payment, no message, no AI call,
until you switch each channel on yourself in the ERP (section 9). Every new or restored
instance starts that way.

The ERP uses the ports 9443 (the web page) and 5433 (the database, reachable from the
machine itself only). So it is **one instance per machine**: `new` checks both ports and
refuses if they are taken.

The data key and the database password are written to `<instance dir>/.env`, readable by
the instance's user only. A second run of `new` keeps both. Never delete that file: without
the data key, every password stored in the ERP is unreadable. The backup (section 10)
carries it.

## 9. The first visit in a browser

Open `https://<host>:9443/setup` on your computer, with Tailscale running.

**The certificate warning.** The ERP makes its own certificate, signed by a certificate
authority of its own that no browser knows. So the first visit always shows a warning such
as "Your connection is not private". That is expected here: choose *Advanced* and continue.
Each browser on each device asks once. To get rid of the warning instead, export the
instance's certificate authority and import it into your devices as trusted. As the
instance's user:

```
docker cp <instance>_web:/data/caddy/pki/authorities/local/root.crt ~/<instance>-ca.crt
```

Copy that file to your computer (`scp <instance-user>@<machine name>:<instance>-ca.crt .`,
which needs the direct login of section 5; otherwise copy it to the admin user first) and
import it as a trusted root certificate; how depends on the system (on Windows,
double-click it, *Install Certificate*, *Local Machine*, *Trusted Root Certification
Authorities*). It is the public half only; the private half never leaves the container.
The certificate authority is **not** part of a backup: after a restore (section 11) the
instance makes a new one, the warning comes back, and you import the new one again.

### On the internet, under your own domain

Everything so far keeps the ERP private: only devices in your Tailscale network reach it.
You can also put it on the internet, under a name such as `https://example.com`, so
that any browser reaches it without Tailscale. It is also the only way that gets rid of the
certificate warning on *every* device at once, visitors included. It needs three things,
and the first two are yours rather than this software's:

1. a **public name** — a DNS record under a domain you control, pointing at your line's
   public address, and
2. your **router forwarding WAN port 443** to this machine on the instance's port (9443 by
   default). The automated challenge that proves the name is yours has to arrive on port
   443 from outside; there is no way around that, and
3. a line your provider does not put behind carrier-grade NAT. If several households share
   one public address, only a tunnel helps, and that is a different step.

If your line's public address can change, and most home lines' can, a record typed once
points at a stranger's line one day. "A name that follows your line" below prevents that;
do it before the forward.

Then answer `yes` to *"Is the site host a public name whose port 443 the router forwards
here?"* at `install.sh new`, and give that public name as the site host. The proxy fetches
a publicly trusted certificate for it and **renews it by itself**, with no timer to install
and nothing to forget. The address loses its port, so the URL is `https://example.com`
rather than `https://example.com:9443`.

> ⚠️ **It also means the sign-in page of your installation is on the internet.** Anyone can
> reach it, not only your own devices. What a visitor without an account actually reaches
> was measured rather than assumed, and it is: the sign-in page, the name and logo you gave
> the installation, and a liveness probe. Every other route refuses an unauthenticated
> request, and the guest links (a receipt, a pay page, a magic link) answer "not found" for
> a link that names nothing. That measurement is a script, not a promise: the ERP ships a
> probe for it under its own `deploy/` directory, which asks the running application for
> its own route table and sends every read without a token. Run it again whenever the
> version changes.
>
> Two consequences worth knowing before you decide:
>
> - **Your own network may not reach the public name.** Many routers do not send a request
>   for your own public address back into the house. If `https://example.com` works from
>   your phone on mobile data but not from the sofa, that is the router, not the
>   installation — the mesh address and `localhost` keep working, and a name in your own
>   network can be pointed at the machine.
> - **The sign-in throttle counts real visitors.** It locks an address out after a few wrong
>   passwords, and with a public name every visitor arrives with their own address, which is
>   what that count is for.

Whichever way you chose, `./install.sh site status <instance dir>` says which it is and,
for a public certificate, how many days it has left. It is worth running now and after
every version change: the renewal has no timer, so nothing on the machine would otherwise
notice if it stopped working.

### A name that follows your line

For a public name on a line whose address may change. Your DNS host has to offer a secret
update address; web hosts with cPanel call it *Dynamic DNS*, under *Domains*. Create the
name there, and put the address it shows into your password manager. **Treat it like a
password:** whoever has it can point your name anywhere. Do not open it in a browser: it
enters the address of whoever calls it. As the instance's user:

```
./install.sh dyndns init <instance dir>
```

It asks for the name, then for the update address (paste it, nothing is shown), and calls
it once. Then the timer, in the admin terminal:

```
sudo /home/<instance-user>/openbackoffice/services/dyndns/timer-install.sh <instance dir>
```

A few minutes later, as the instance's user:

```
./install.sh dyndns status <instance dir>
```

`0 findings` means the timer survives a restart, the DNS host confirmed your address in the
last half hour, and the name points at your line. This opens nothing: visitors get in only
once the router forwards the port. A new update address: `dyndns init` with `--replace`.

**The setup assistant** leads through seven steps: your administrator account; what the
installation is for (it only sets defaults); the companies or people it serves; which
modules run; region and formats; each company's details (address, bank details, logo);
the installation's own name and logo. All of it can be changed later in the settings.

- Upload each company's logo in its version for a **light background**. Invoices and every
  other PDF print it on white paper.
- Your administrator password goes into your password manager.
- Leave each company's *Accounting folder* empty for now, or fill it in: it works once
  section 15 is done.

**Arming.** Outgoing channels (mail, payments, messengers, AI) are switched on one by one
under *Settings → Instance*, each after a test. Leave them off until the backup is in
operation (sections 10 to 12); there is nothing to lose before that.

**Mail: two things that look like faults and are not.**

- **The ERP imports only mail that arrives after its first poll.** That first poll only
  notes where the mailbox stands; it runs up to five minutes after *Test & arm*. So wait
  five minutes before you send yourself a test mail, and do not expect older mail to appear:
  it stays in the mailbox at your provider.
- **The "Sender address" under *System email* takes a mail address or stays empty**; empty
  means the username is used. The name people see as the sender goes into "Sender name".

## 10. The backup

The backup is encrypted on the machine with a **key pair**: the machine holds only the
public half, so it can write backups it cannot read. The private half is the **backup
key**; it lives in your password manager and nowhere else. Without it no backup can be
opened, by anyone, you included.

A backup is one **snapshot**: the database, the ERP's files, the instance's settings
(including the data key of section 8) and the rest of the instance directory. Snapshots
stay in a local directory on the machine and are copied to an off-site target.

**Choose the off-site target.** `backup init` offers these types (the list with its details
is `backup/targets/targets.def`):

| Type | What it is |
|---|---|
| `drive` | a Google Drive; `backup init` leads the sign-in itself. Proven with a restore |
| `onedrive`, `dropbox` | the same, with the sign-in led; no restore proven yet |
| `sftp`, `ftps` | a server of your own or a storage box; set it up with `rclone config` first |
| `webdav`, `s3`, `icloud` | likewise with `rclone config` (`icloud` has extra conditions, the list names them) |
| `local` | a second disk mounted on the machine (USB, NAS): its absolute path |
| `remote` | any remote you already set up in rclone yourself |
| `none` | local only; the machine is then the only copy, and `backup status` (section 12) always counts that as a finding |

Plain FTP is not offered: it sends the password in clear text. Use SFTP or FTPS. For every
type except `none` and `drive` the installer says that its probe (write, read back,
delete) is the only proof so far; that is honest, not an error.

**Set it up.** As the instance's user, in the checkout:

```
./install.sh backup init <instance dir>
```

It asks for a local backup directory (outside the instance directory, for example
`/home/<instance-user>/backups`), the target type, the time zone where the machine stands
(it offers the machine's), and, unless the type is `none`, the location:
`<remote>:<path>`. `<remote>` is rclone's name for the connection, `<path>` a folder there,
for example `gdrive:backups/<instance>`:

- for `drive`, `onedrive` and `dropbox` you **invent** the remote's name here, and
  `backup init` creates it: it shows a link; open it in a browser on any device, sign in,
  allow access. The browser ends on an error page such as "connection refused"; that is
  expected. Copy the **whole address** from the address bar and paste it into the
  terminal. Nothing appears while you paste; press Enter once and wait, it can take up to
  two minutes;
- for every other type the remote must **exist already**: create it first with
  `rclone config`, **as the instance's user** (rclone keeps its connections per user),
  following the hint in `backup/targets/targets.def` for that type;
- for `local`, the location is the absolute path of the mounted disk.

Probing a cloud drive can take a minute or two without a line.

**The key ceremony** comes next:

1. The private backup key appears on the screen once, starting with `AGE-SECRET-KEY-1`.
2. Put it into your password manager now, as a new entry, for example "backup key
   `<instance>`".
3. Copy it **back from the password manager** and paste it into the terminal when asked
   (hidden). This proves that the saved copy is complete.
4. The installer clears the screen and its scrollback, so the key is no longer on it, and
   checks that the pasted key opens a test message.

If you paste something else, nothing is written: run `backup init` again (it makes a new
key; the one shown before is worthless). If your terminal keeps a log of its own (tmux,
screen, a session recording), the key is in it: clear that too.

**Rules for the backup key.**

- It comes **from the password manager each time** it is needed, and goes nowhere else:
  never into a file on the machine, never into a chat, a mail or a screenshot.
- Do not park it in `/dev/shm` or `/tmp` "for later": `/dev/shm` is emptied when you log
  out, and anything else stays readable on disk. When you paste it, the installer holds it
  for that one command only, in a memory file only you can read, and shreds it
  afterwards.
- `verify` and `restore` also accept `--key-file <file>`. That is for scripts and tests;
  as an operator, paste the key.

**A first snapshot, and the proof that it opens.**

```
./install.sh backup now <instance dir>
./install.sh backup verify <instance dir> --remote
```

`verify` asks for the backup key (paste it from the password manager) and opens the
off-site copy with it. A snapshot with a label is kept until you delete it:
`./install.sh backup now <instance dir> --label <name>`.

## 11. Rehearse a restore, before real data

A backup counts once a restore from it has worked. Do it now, while the instance holds
nothing but the setup of section 9: if anything fails, you lose an hour, not your data.
The rehearsal removes the instance and brings it back from the **off-site** copy, which
proves the copy, the key and the restore at once.

> **Do it BEFORE real data, and know what it costs while it runs.** On one machine this is
> a restore *over itself*: a second copy cannot stand beside the first — the snapshot names
> the instance, so both would be the same stack, and the fixed ports allow one instance at
> a time anyway. So the rehearsal is not a side exercise next to a running instance. For
> the length of `remove` plus `restore` the instance is **gone**: no browser reaches it, no
> mail is polled, no messenger answers, and the daily timer has to come off and go back on
> with root. The instance also comes back with **every channel switched off** (section 9),
> and you switch them on again one by one.
>
> That is the whole argument for doing it now rather than later. The same hour costs an
> afternoon of nothing once the instance holds work that matters, and the thing being
> proven — that *this* instance comes back — cannot be proven anywhere else.

As the instance's user, in the checkout:

```
./install.sh backup list <instance dir>
./install.sh remove <instance dir>
```

`list` shows the snapshots, local and off-site. `remove` asks you to type the instance's
name, stops the instance and deletes its directory and database; the local backups and the
off-site copies stay. Then:

```
./install.sh restore --from <remote>:<path>
```

with the same location as in `backup init` (for a `local` target its path; for `none` the
local backup directory). It takes the newest snapshot there (or the one given with
`--snapshot <id>` from the list), checks its checksums, then your key (paste it from the
password manager), **before** it writes anything. It asks for the instance directory: give
the same one as before. It then puts back the settings with the data key, the files and the
database, compares the database's row counts with the backup's own, and starts the
instance with **every channel switched off**, also on the machine the snapshot came from.

Check in the browser that your setup is there. That is the rehearsal.

### A restore in earnest, on a new machine

It works the same way, with four things to prepare.

1. **The same names.** Do sections 2 to 7 on the new machine with the **same** instance
   user name and the same directories as before: the snapshot brings back the instance's
   settings, and they name the backup directory, the off-site remote and the host name.
   In the Tailscale admin console, remove the dead machine first, so the new one can take
   the **same Tailscale name**: the restored ERP answers only to the old name.
2. **The same version.** The checkout must carry the snapshot's version. The restore
   checks that; if it differs, it stops before writing anything and prints a `git log`
   command that finds the commit of the snapshot's version. Clone the repository a second
   time into another directory, `git checkout <that commit>` there, and run the restore
   from that clone. Afterwards, from your usual checkout, `./install.sh upgrade
   <instance dir>` moves the instance on (section 16); install the timer (below) from your
   usual checkout too, then delete the second clone.
3. **The egress lock.** On a machine other than the snapshot's, the restore needs it: it
   keeps every container of the machine from opening connections to the outside until you
   have checked the data. A freshly installed operating system on the old hardware counts
   as another machine too. In the admin terminal:

   ```
   sudo /home/<instance-user>/openbackoffice/install.sh egress set
   ```

   The restore measures the lock and refuses without it. The lock does not survive a
   restart of the machine; if one happens in between, set it again.
4. **The backup itself.** For a disk or an SFTP server, point `--from` at it (an SFTP
   remote created as in section 10, with the same name). For a cloud drive, download the
   snapshot's folder from the drive's website (it comes as a zip: unpack it, and keep the
   folder's name, a date and time such as `20261120T000016Z`), copy it to the machine,
   for example `scp -r <folder> <instance-user>@<machine name>:backups/`, and give the
   directory that holds it as `--from`, here `~/backups`.

Then `./install.sh restore --from <...>` as in the rehearsal.

**After every restore:**

- check the data; if you set the egress lock, lift it:
  `sudo /home/<instance-user>/openbackoffice/install.sh egress lift`;
- arm the channels again in *Settings → Instance*, one by one;
- on a new machine, run `./install.sh backup init <instance dir>` once: it keeps the
  restored settings, checks the off-site target and, for a cloud drive, leads its sign-in
  again, so that the nightly copy reaches it;
- install the daily timer again (section 12): it belongs to the machine and is never part
  of a snapshot;
- import the instance's new certificate authority on your devices (section 9); with a public
  certificate there is nothing to import, the proxy fetches a new one by itself;
- if you used voice messages: load the speech model again (section 14). It is half a
  gigabyte anyone can download, so no snapshot holds it;
- if it filed documents into accounting folders: `filing init` and its timer (section 15);
- if a public name followed its line: that timer again (section 9). On another machine run
  `dyndns init` first, and **only if that machine takes over for good**: it pulls the name
  to itself. The same goes for a public certificate: on another machine the instance
  starts with its own one, and the restore says how to change that.

### From trying it out to using it

Most people fill an instance with made-up contacts, a test invoice and a few tasks before
they trust it with anything. That is the right order, and it leaves a question the
installer has no step for: **how does the practice material get out again?**

There is no command for it yet, deliberately — what counts as practice material differs per
installation, and a wrong keep list deletes setup you would have to redo. What has to
survive is everything *entered while setting up*: the administrator, the companies and
**their own contact cards** (the installation links each company to one, and deleting it
breaks the link), rights, modules, settings, region, the arming you did, the AI route and
its key, the model rates, and the messenger binding. What goes is the material: contacts,
notes, tasks, invoices with their files, anything queued for the accounting folder, the
assistant's questions and drafts, and the AI usage log — so the cost panel starts at zero.

Until a command exists, the order that works:

1. a **labelled snapshot first**, which is the way back:
   `./install.sh backup now <instance dir> --label pre-real-data`;
2. remove the rows in **one transaction with a check after it** (row counts of the setup
   tables before and after must be identical), not table by table over an evening;
3. the files by hand: the accounting outbox and the knowledge export;
4. if the backup should start a fresh history as well, set a new root with
   `./install.sh backup init` — keeping **the same key**. A key that never leaked is not
   replaced, and a new one means every older snapshot needs the old key kept somewhere.

Do the restore rehearsal (section 11) **before** this, not after: it is cheapest while the
instance holds nothing you mind losing.

## 12. The daily timer

`backup now` is a run by hand: it proves that the backup works, never that it runs every
night. That is the job of a timer, a small part of the machine's system configuration. It
needs root once. In the admin terminal:

```
sudo /home/<instance-user>/openbackoffice/services/backup/timer-install.sh <instance dir>
```

It first prints `written:` or `unchanged:` for each file it installs, then one line per
check. Every check line must start `[sovereign] ok`; none may start `FAIL`. Near the end
it says `timer of <instance> installed: every assertion holds`, and its last line names
the status command of the next part. Among other things it checks that the timer is enabled (comes back
after a restart), when it runs next, that the machine's time zone is the site's
(`SITE_TIMEZONE` from `backup init`), and that a run missed while the machine was off is
caught up at the next start.

Each night the timer takes a snapshot, copies it off site, thins out old ones (seven local
and thirty off-site are kept, plus every labelled one and the newest one a key has opened)
and writes a status that the ERP shows on its backup panel.

### The morning after: acceptance

The backup is in operation once the timer has run by itself. The morning after the first
night, as the instance's user:

```
./install.sh backup status <instance dir>
```

It reads only, needs no root, and prints one line per check: `ok`, `FINDING` or
`NOT measured`. The last line counts the findings, and so does the exit code:
`backup of <instance> in operation: 0 findings` **is the acceptance.** It checks the timer (installed as in this repository, enabled, active, at the
configured time, for this instance and user), the last run (by the timer, complete, younger
than 48 hours), the newest snapshot (intact, copied off site) and that a key has opened one.
A run by hand never counts here, and neither does a timer installed the same evening: only
the timer's own run does. Whatever it cannot measure it reports as `NOT measured`, and
that counts as a finding too.

From then on, check it now and then, or look at the ERP's backup panel. Now is the time to
enter real data and to arm the channels you need (section 9).

## 13. Devices and the mesh VPN

Tailscale (section 4) is all you need. This section is **optional**: a second private
network that needs no account at all, Nostr VPN. Devices find each other through signed
messages; nobody coordinates them. **Keep Tailscale next to it**, as the way back: the
mesh is young, and it depends on one admin device of yours; if that device or the mesh
fails, Tailscale still reaches the machine. That is a recommendation, and this setup
checks it: `./install.sh vpn status` counts a machine with the mesh but without Tailscale
as a finding.

One of your devices is the mesh's **admin**: it approves every device that joins, by hand.

1. **Admin device.** Install the Nostr VPN app (from the Nostr VPN project; the address
   of its releases is in the `NVPN_URL` line of `services/vpn/nvpn.conf`, phones get it
   from their app store) and create a network. On Windows the app
   cannot create its network adapter by itself on the first start ("access denied" in its
   log): in its *Settings*, install its background service, confirm the system prompt,
   then switch it on.
2. **Machine**, admin terminal:

   ```
   sudo /home/<instance-user>/openbackoffice/services/vpn/nvpn-install.sh --join
   ```

   It installs the version pinned in `services/vpn/nvpn.conf` (checked by its checksum),
   prints what it changed on the network, the device id, then a join link
   `nvpn://join-request/…`. **The link holds a secret.** Bring it to the admin app (*Link Device*) on a
   channel only you use, never through a chat. Clear the app's field before you take a
   screenshot. Check that the app shows the device id the script printed, then approve.
3. **The machine's mesh address** is a placeholder until the admin approves; it changes
   when the approval arrives. After the approval, `./install.sh vpn status` (as any user,
   no directory) prints the final one as `mesh address <address>`. Only then add
   `ERP_MESH_HOST=<mesh address>` to the answer file of section 8 (if you answered in the
   terminal then, write that file now, with the same three answers) and run
   `./install.sh new --answers <file>` again, as the instance's user. Only the web
   container is recreated; the ERP then also answers on the mesh address.
4. **Check**, as the instance's user: `./install.sh vpn status <instance dir>`. 0 findings
   is the goal; it turns red if the address in the answer file and the machine's real one
   disagree.
5. **Each further device:** install the app, make a join request there, bring its link to
   the admin device the same careful way, approve. A phone can usually run one VPN at a
   time: switching Nostr VPN on switches Tailscale off there, and back.

What to expect:

- **Use the address, not the name.** The mesh's own names (`<device>.nvpn`) do not resolve
  on every device. Type `https://<mesh address>:9443`.
- **A second certificate warning.** For an address a browser sends no name, so it gets the
  certificate made for the host name of section 8, and the warning then also names a
  mismatch. Continue as in section 9.
- **Slower than Tailscale.** The path through the mesh can take several times as long; a
  first page load on a phone can look stuck for a while.
- **One version everywhere.** Every device of one mesh should run the version
  `services/vpn/nvpn.conf` pins. The apps offer updates on their own; postpone them where
  you can (a phone's store may not let you). Do not edit `nvpn.conf` yourself: the next
  `git pull` would collide with it. When a new version of this repository pins a newer
  one, update the apps and run the machine's install script again; `vpn status` checks the
  machine's version.

## 14. The messenger bot

Optional. The people of the instance can then ask the ERP from their phone, in Telegram:
their tasks, the calendar of the next days, invoices falling due, the next guests, a
contact; or a question in their own words, such as "what do I have to do this week, and
who still owes us money?". Each morning (07:30 in the installation's time zone, or the time
each person sets in the ERP under *Settings*, *Profile*, *Notifications*, or off) the bot
sends whoever has something due that day a short list; if the bot was off then, it sends the
list later that morning, until noon, and not at all after that. It answers with the rights of the person who asks,
exactly what that person sees in the ERP, and **it changes nothing on its own**: for a part of the
ERP the person cannot open, it says so instead of answering. The one thing it can write is
a CRM entry from a voice message, and only when the person taps *Save* under the draft
(below).

The bot runs as one more container of the instance (it starts, stops and is backed up with
it) and stays **completely silent** until an administrator arms it in the ERP: not armed,
it does not even connect to Telegram. Every new and every restored instance starts that
way.

1. **Create the bot**, on your phone in Telegram: open a chat with `@BotFather`, send
   `/newbot`, give it a name and a user name that ends in `bot`. BotFather answers with a
   **token** (digits, a colon, a long string). The token is the bot's password: put it in
   your password manager, and never into a chat, a document or a screenshot.
2. **The token onto the machine**, as the instance's user:

   ```
   ./install.sh bot token <instance dir>
   ```

   Paste the token at the prompt and press Enter. What you paste stays hidden; it lands in
   the instance's `.env`, readable by the instance's user only. Not as an argument after
   the command: that would be kept in the shell's history.
3. **Check**, as the instance's user: `./install.sh bot status <instance dir>`. 0 findings
   is the goal: a token is set, the container runs this checkout's code and comes back
   after a restart.
4. **Arm it** in the ERP, as an administrator: *Settings*, *Instance*, the line *Messenger
   bot*, *Test & arm*. The test passes when the bot reported to the ERP within the last two
   minutes with a token. Within a minute it connects to Telegram.
5. **Each person links their own account** in the ERP: *Settings*, *Profile*, *Messenger*,
   *Connect Telegram*. On the phone, tap *Open in Telegram*; on a computer, scan the code
   with the phone's camera. Telegram opens the bot; tap *Start*. The bot answers "Linked to
   the ERP account of …" and shows its buttons. The link works once, for ten minutes.

What to expect:

- **Unlinking is immediate**: *Settings*, *Profile*, *Messenger*, *Unlink*, or send
  `/unlink` to the bot. An administrator can also revoke a link in *Settings*,
  *Integrations*, *API access* (its token is labelled "Messenger: telegram …"). A person
  whose ERP account is switched off loses the bot at the same moment.
- **Private chats only.** Added to a group, the bot says nothing.
- **One bot token, one instance.** Two machines with the same token take each other's
  messages, and the ERP's profile page then says another program polls the token. After a
  restore onto a new machine, arm the bot only on the machine that should answer.
- **Telegram carries the messages.** What the bot answers passes through Telegram's
  servers, like any Telegram chat. Choose what you ask accordingly.
- The bot's links (which Telegram account belongs to which ERP user, and their read-only
  tokens) are part of the instance's backup, encrypted like everything in a snapshot.

**Questions in their own words** need a model. The ERP plans the question, reads with the
person's rights, condenses what it read and writes the answer; the bot shows each step while
it works, and on a small machine that takes a minute or two. Planning, reading and
condensing run on this machine. Only the last step can go to a cloud model, and only when an
administrator allows it (*Settings*, *AI*, *Messenger assistant*) and arms cloud AI; it then
receives the condensed facts, never whole mails or documents. Without a model the buttons
and commands still work, and the bot says that free questions are not set up.

1. **A model server on this machine.** Install Ollama as its project describes it for
   Linux (it runs as a system service and listens on `127.0.0.1` only), then fetch the
   models the ERP asks for. On a machine without a graphics card: `ollama pull qwen3:4b`
   and `ollama pull gemma3:4b` (about 6 GB together). The list per machine size is in
   `services/ai/README.md`.
2. **Let the instance reach it**, once per machine, as an administrator of the machine:

   ```
   sudo services/ai/ai-proxy-install.sh
   ```

   It adds a small forwarder that the instance's containers can reach and nothing on the
   site network can, and prints its end state.
3. **Check**, as the instance's user: `./install.sh ai status <instance dir>`. 0 findings
   is the goal: the forwarder survives a restart, the ERP reaches the model server, and
   every model it asks for is there.
4. **Arm it** in the ERP: *Settings*, *Instance*, the line *AI (local)*, *Test & arm*.
   Models and the answer rule are in *Settings*, *AI*; the cost of each step is listed there
   under the tasks whose names start with "Assistant".

**A voice message becomes a CRM entry.** After a meeting, a person sends the bot a voice
message ("met Anna Muster, we talked about …, agreed …, I send her the price list by
Friday"). The ERP turns the speech into text on this machine (the audio never leaves it and
is deleted right after), a local model writes a draft, and the bot shows it: the contact,
the note, the person's own next steps with their dates. **Nothing is saved until the person
taps *Save*** under that draft; *Discard* drops it, and a draft nobody taps is gone after
24 hours. If several contacts have the name, the bot asks which one, with a button each; if
none has it, the bot offers a contact whose name sounds the same (speech models spell a
name they do not know as they hear it: "Stab" for "Staab"), shown as the ERP spells it, so
the person sees it before tapping; if none sounds alike either, the person adds the contact
in the ERP first. A voice message that is a question ("who are our next guests?") is
answered like a typed one, and nothing is drafted. The same works typed: a message without
a question mark is drafted the same way (no speech model involved), one ending in "?" is
answered as a question. A draft with no contact and no task offers *Ask as a question*,
for the message the speech model heard wrong ("we are …" for "who are …"). The note also goes on the
contact's company. The bot saves only what the person could save in the ERP
(*Contacts* with editing rights for that company; tasks also need the *Dashboard*), and a
tap works only on the message the draft was sent in, from the account it was sent to.
It needs, beyond the local model above, a speech model in the instance's speech model
cache (`hf-cache` in the instance directory), once per machine, as the instance's user
(about 0.5 GB):

```
docker run --rm --user "$(id -u):$(id -g)" -e HF_HOME=/hf -e HF_HUB_OFFLINE=0 \
  -v <instance dir>/hf-cache:/hf <project>-backend \
  python -c 'from faster_whisper import download_model; download_model("small")'
```

`<project>-backend` is the instance's backend image (`docker images` lists it). A larger
machine can take `medium` (about 1.5 GB): better names, three times slower on a processor.

## 15. The accounting folder

The ERP can put every finished document where your accountant looks for it: a sent invoice,
a supplier invoice once it is paid, an expense with its receipt, and one sheet per year that
lists the expenses. Each company has a folder of its own, and the ERP sorts by year and
month inside it. It also does this for a bill that arrived **by mail**: when you read the
attachment as an invoice and later mark it as paid, its file goes into the folder. Nothing
else is needed for that.

The folder can be almost anywhere: a cloud drive, a server of your own, a second disk. Until
this section is done, nothing is lost. The documents wait in the ERP, and the Finance page
says how many.

**1. Name the folders, in the ERP.** Under *Settings → Company*, field *Accounting folder*,
one per company. Leave it empty for a company that needs none. The folder has to exist
already; make it on the storage first.

| Where the folder is | What to type | Example |
|---|---|---|
| a cloud drive or a server | a short name of your choice for the storage, a colon, the path in it | `onedrive:Documents/Accounting` |
| a disk of this machine | the path, starting with `/` | `/srv/accounting` |

The short name is how the machine will know the storage. Two companies on the same drive
use the same name.

**2. Connect the storage.** As the instance's user, in the checkout:

```
./install.sh filing init <instance dir>
```

It reads the folders from the ERP. For a storage the machine does not know yet, it asks
which kind it is (the types of section 10, except `none`, `local` and `remote`). For
`onedrive`, `drive` and `dropbox` it then leads the sign-in as `backup init` does: it
shows a link, you sign in on any device, and paste back the address the browser ends on.
Nothing appears while you paste: press Enter once and wait up to two minutes. It
never asks for your password. For the other types it names the `rclone` command to run
first.

Then it proves each folder with a small file that it writes, reads back and deletes, and
ends with `filing set up for <instance>: <n> folder(s); everything outside them is refused`.

That last part matters. The sign-in to a cloud drive usually covers the **whole account**.
So the machine keeps a list of the folders the ERP may write into
(`<instance dir>/filing.conf`), and refuses everything else.

**Google Drive, if the backup goes there too:** the backup's connection sees only files it
wrote itself, so it cannot open a folder you made. Use another short name for the accounting
folder; `filing init` then makes a second connection for it.

**3. Install the timer.** Like the backup, this runs on its own only once a timer is
installed, and that needs root once. In the admin terminal:

```
sudo /home/<instance-user>/openbackoffice/services/filing/timer-install.sh <instance dir>
```

Every check line must start `[sovereign] ok`. From then on the machine looks for waiting
documents every minute.

**4. Check.** After two minutes, as the instance's user:

```
./install.sh filing status <instance dir>
```

`filing of <instance> in operation: 0 findings` is what you want to see. Then file one real
document, for example by marking a paid bill as paid, and look into the folder: it arrives
within a minute or two. The document's page in the ERP shows where it went.

**Good to know**

- **A folder changed in the ERP** files nothing until you run `filing init` again. The ERP
  shows such a document as failed and says so; *Try again* sends it after the change.
- **Nothing is ever deleted or overwritten** in the folder, with one exception: the yearly
  expense sheet, which the ERP builds itself. While somebody has that sheet open in Excel
  it cannot be replaced; the machine tries again for about two hours, then the Finance page
  asks you to close it.
- **The folder is not a backup.** It holds the finished documents, not the ERP's data.
- **After a restore on another machine** nothing is filed until `filing init` and the timer
  were run there, so a rehearsal never writes into your real accounts.
- **To stop it:** the timer's install script with `--remove`.

## 16. A new version

A new version of this repository brings a new ERP and installer together. Before you
upgrade, the backup must be in operation (section 12). As the instance's user:

```
cd /home/<instance-user>/openbackoffice
git pull
./install.sh upgrade <instance dir>
```

`git pull` fetches the new version into the checkout (the `Version` line of `README.md`
shows it). `upgrade` then does, in this order, and stops at the first step that fails:

1. a backup labelled after the version, for `v1.6.1` it is `pre-v1-6-1` (no backup set
   up, or no snapshot, means no upgrade),
2. the new ERP copied next to the old one (`<instance dir>/erp.next`) and checked there
   with the same checks as `new`; the data key and the database password are kept,
3. the two swapped, the old copy kept as `<instance dir>/erp.prev` until the new one is
   healthy,
4. rebuild, health, database up to date, and the ERP still enforcing arming (a channel
   sends only once you have armed it; the ones you armed stay armed).

`--prepare-only` stops before the rebuild. A second run on an instance already at the
version does nothing. Afterwards run `./install.sh backup status <instance dir>`: if a new
version changed the timer's unit files, it says a unit "differs from this repository's";
then run the timer's install script again (section 12).

**The way back, if the new version does not start.** The `pre-…` snapshot holds the
instance as it was, and it stays until you delete it. A restore needs a checkout at the
snapshot's version and an empty instance directory, so:

1. clone the repository a second time into another directory and check out the previous
   version there (`git log --oneline` in your checkout lists one commit per version);
2. admin terminal: the timer's `--remove` (section 17);
3. as the instance's user: `./install.sh remove <instance dir>`;
4. from the second clone: `./install.sh restore --from <backup dir> --snapshot <the pre-… snapshot>`
   (`./install.sh backup list` showed its name before step 3);
5. admin terminal: install the timer again, from the second clone (section 12). The timer
   runs the installer of the checkout it was installed from, so keep that clone until the
   next successful upgrade, and install the timer from your usual checkout again then.

Then open an issue in the repository that says what failed (leave out names, addresses and
anything from `.env`), and wait for the next version before you try again.

**Known limitation, ERP databases from before version 1.1.0 only.** Three old database
migrations wrote data meant for one particular installation onto every company that
already existed when they ran: a description for a second newsletter channel, two X search
topics, and a 15 % VAT rate on every invoice and sale that had VAT. An instance this
installer created starts at 1.1.0 or later and is not affected. Only if your database came
from an older ERP and already had companies then, check those three things.

## 17. Retiring an instance

Two parts, root first, so that no backup run starts while the directory is being removed.
Admin terminal:

```
sudo /home/<instance-user>/openbackoffice/services/backup/timer-install.sh <instance dir> --remove
```

(the timer stops and goes; the shared unit files go when no instance uses them any more),
the same for `services/filing/timer-install.sh` if you did section 15 and for
`services/dyndns/timer-install.sh` if a public name follows your line (delete the record at
your DNS host as well), then as the instance's user, in the checkout:

```
./install.sh remove <instance dir>
```

It asks for the instance's name, stops the instance, deletes its database, hands back what
the containers wrote as root, and removes the instance directory.

**Not removed, only named:** the off-site copies, and the local backups unless
`--with-local-backups` is given. Delete those by hand when no snapshot of the instance is
needed any more. The Docker images stay too, because another instance may share their
parts: `docker image rm <instance>-web <instance>-backend` removes this instance's own.
The user stays; remove it in the admin terminal if it is not needed:
`sudo deluser --remove-home <instance-user>`. **That also deletes everything in its home
directory**: the checkout, rclone's connections and, if they are there as in the example
of section 10, the local backups. Copy away what you want to keep first.

Also left behind, by design: Tailscale and the mesh VPN on the machine, their device entries in the admin
consoles, the certificate authority imported on your devices (section 9), and the entries
in your password manager.

## 18. When something goes wrong

| What you see | What it means | What to do |
|---|---|---|
| `permission denied` on every Docker command | this session started before the user joined `docker` | log out and in again (after `sudo -iu`: `exit`, then `sudo -iu` again); `id` must show `docker` |
| `git clone` asks for a username | the address is mistyped: a public repository never asks | compare it with the repository's web address (section 6) |
| `usermod` says nothing changed | the user is in `docker` already | nothing; check with `id <instance-user>` |
| `... is not in the sudoers file` | you typed `sudo` as the instance's user | run root steps in the admin terminal (section 1) |
| `check` or `new`: `running as root` | you are root, not the instance's user | `exit`, then `sudo -iu <instance-user>` |
| `check`: `already holds another instance` | this user runs an instance already | one user per instance (section 5); to check an existing one: `./install.sh check <its directory>` |
| `check`: time zone not set to the site's | the machine runs UTC, or (with `check <instance dir>`) another zone than `SITE_TIMEZONE` in the instance's `backup.conf` | `sudo timedatectl set-timezone <Area/City>` (section 2) |
| `new`: a port is in use | another instance or program holds 9443 or 5433 | one instance per machine (section 8) |
| The browser says "name not resolved" | the device is not in your Tailscale network | start Tailscale on it, same account (section 4) |
| The browser shows an empty page | the address typed is not the instance's host name | use exactly the name given to `new` (section 8) |
| A certificate warning, or "name mismatch" over the mesh | the ERP's own certificate authority | expected; continue, or import its CA (section 9) |
| The certificate warning is back after a restore | a restored instance makes a new certificate authority | import the new one (section 9) |
| "Test & arm" for the messenger bot: the bot has not reported in | the bot container is not running, or started before the ERP | `./install.sh bot status <instance dir>`; then try again after a minute (section 14) |
| Settings, Profile, Messenger: "Telegram refused the bot token" | the token was mistyped or revoked at BotFather | `./install.sh bot token <instance dir>` with a fresh token (section 14) |
| Settings, Profile, Messenger: "another program polls this bot token" | a second machine (an old instance, a restored copy) runs the same bot token | stop the other one, or disarm "Messenger bot" there; one token, one instance |
| The bot answers "This account is no longer linked" | the link was removed, the ERP user switched off, or an administrator revoked it | link again in Settings, Profile, Messenger |
| `key file … not readable` | the file given with `--key-file` is gone (a file in `/dev/shm` is, after logout) | leave out `--key-file` and paste the key from the password manager |
| `backup status` reports findings | the timer missing, not enabled, not run yet, or a run older than 48 hours | read each `FINDING` and `NOT measured` line; on the first morning only the timer's own run counts (section 12) |
| `backup status`: `no off-site target` | the target is `none` | a finding by design: the machine holds the only copy (section 10) |
| `backup status`: a unit `differs from this repository's` | a new version changed the timer's units | run the timer's install script again (section 12) |
| The Finance page says documents are still on the way, for hours | the filing timer is missing, or the storage does not open | `./install.sh filing status <instance dir>` names it (section 15) |
| `port 53682 is in use` | an earlier sign-in was left open, in another terminal or after an interruption | finish or end it there (`pkill -u <instance-user> rclone` ends it), then run the command again |
| A filing failed: "not one the server may file into" | the folder was changed in the ERP after it was connected | `./install.sh filing init <instance dir>`, then *Try again* (section 15) |
| `filing status`: a folder cannot be opened | the cloud drive's sign-in expired, or the folder was moved or renamed | move it back, or correct it in the ERP and run `filing init`; for the sign-in: `rclone config delete <name>`, then `filing init`, which leads a new one (section 15) |
| The public name stopped working, or `dyndns status` reports findings | the timer is missing, or the update address was renewed at the DNS host | `./install.sh dyndns status <instance dir>` names it; a new address: `dyndns init` with `--replace` (section 9) |
| `upgrade`: `erp.next or erp.prev is left from an earlier upgrade` | an earlier upgrade stopped half-way | look at the named directory, remove it, run `upgrade` again |
| `restore`: the snapshot is of another version | the checkout carries another version than the snapshot | follow the printed command (section 11) |
| `restore`: egress lock NOT set | a restore onto another machine | `sudo <checkout>/install.sh egress set`, then restore again (section 11) |
| `restore`: directory not empty, or the database volume exists | the target already holds an instance | restore into a new directory, or remove the old instance first (section 17) |
| A page loads very slowly over the mesh | the mesh path is slow | use Tailscale for daily work (section 13) |

**Where to look.** The ERP's own log: `docker logs <instance>_backend` (and `_web` for the
web page). The containers and their state: `docker ps`. The backup timer's last runs, in
the admin terminal: `journalctl -u sovereign-backup@<instance>.service -n 50`.

**What the installer never does.** It never asks for the password of a service (those are
entered in the ERP or in rclone's own setup), never stores the backup key, and never arms
a channel. A tool, a message or a person asking you for the backup key is wrong, whoever
it is.
