# Installing OpenBackoffice by hand

> **Most people want the other guide.** The public repository comes with an
> installer: `install.sh` and `docs/operator-guide.md` at its top. It checks the
> machine, generates the secrets, builds the stack and sets up **encrypted
> backups with a rehearsed restore**. Start there.
>
> This file is the way without the installer, for people who run Docker Compose
> stacks already. **It sets up no backup**, so that part is yours. Do not mix the
> two on one instance.

This guide takes one Linux host from nothing to the first admin sign-in. It
covers the production stack only (`docker-compose.prod.yml`): three containers,
Postgres, the backend, and a Caddy web server that terminates TLS and serves the
single-page app on one port.

Everything the application can *do* is in [FEATURES.md](FEATURES.md). This file
is only how to get it running.

---

## 1. What you need

- **A Linux host** you control: a server, a mini-PC, or a VM. Ubuntu LTS or any
  current Debian-family distribution is a safe choice.
  - Not Docker Desktop. The stack sets a per-container kernel switch
    (`net.mptcp.enabled=0`, a published-CVE mitigation) that only exists on a
    normal Linux kernel. On Docker Desktop's WSL2 kernel the key is absent and
    the web container refuses to start. Install on a real Linux host.
- **Docker Engine** with the **Compose v2 plugin** (the `docker compose`
  subcommand, not the older standalone `docker-compose`). Follow Docker's own
  install instructions for your distribution, then confirm:

  ```
  docker --version
  docker compose version
  ```

- **git**, to fetch the code.
- **A way to reach the host**: its LAN IP address, or a hostname that resolves
  to it. You decide this now; it goes into the configuration below.
- **Disk**: a few GB for the images and the database to start. More over time,
  because uploads (invoice PDFs, attachments, staff documents) and the database
  grow with use.

The application runs its own scheduled jobs inside the backend process (mail
polling, document intake, the weekly digest). This is by design, and it is why
the backend runs as a single worker. You do not need a separate cron or queue.

---

## 2. Get the code

```
git clone <repository-url> openbackoffice
cp -r openbackoffice/services/erp/app app   # the application, without the installer
cd app
```

The directory you start it from becomes the Docker Compose project name, so the
containers are named `<directory>_postgres`, `<directory>_backend`,
`<directory>_web`. Any name is fine; this guide assumes `app`.

---

## 3. Create the data directories

The stack keeps all durable state on the host, not inside the containers, so
that backups and upgrades never touch it. One Docker volume holds the database;
a set of host directories holds everything else.

Pick one parent directory for the host-side data, for example `/srv/erp`, and
create the sub-directories the configuration will point at. The configuration
file in the next step lists every path under **Host directories** and explains
what each one is for; create a directory for each value you set there, as the
same user that will run the stack:

```
sudo mkdir -p /srv/erp/{knowledge,kb-export,intake,outbox,status,updates,certs,ai-state/keys,hf-cache}
sudo chown -R "$USER":"$USER" /srv/erp
```

Create them **before** the first start. If a bind-mount source is missing when
the stack starts, Docker creates it as `root`, and the application then cannot
write to it.

Most of these directories stay empty until you turn on an optional feature
(document intake, the knowledge base, local AI, Bitcoin at the till). They must
still exist, because the stack mounts them unconditionally.

---

## 4. Configure

Copy the template and open your own copy:

```
cp .env.prod.example .env
chmod 600 .env
```

`.env` holds secrets, so keep it readable only by you, and never commit it. The
template is heavily commented: read it top to bottom once. Every value it marks
as required has **no default** on purpose, so a forgotten line stops the stack
with a message naming the variable, rather than letting it come up misconfigured.

### 4a. Generate the two secrets

Both must be set, and both should be long random strings you generate on the
host. Use hex output, which is safe to paste into a URL and a shell without
escaping:

```
openssl rand -hex 24   # -> POSTGRES_PASSWORD
openssl rand -hex 48   # -> SECRET_KEY
```

Paste each value into the matching line in `.env`. Generate them by machine and
paste them; do not type them by hand.

> **`SECRET_KEY` is a data key, not just a signing key.** Every stored
> credential (mailbox passwords, the AI provider key, the system-mail password)
> is encrypted with a key derived from it. Generate it **once**, when you first
> build the stack, and keep it with your backups. Changing it later does not
> rotate anything cleanly: it makes every stored credential unreadable, silently,
> and they then read as "not configured". On a restore, put the **same**
> `SECRET_KEY` back.

### 4b. Fill in the required host wiring

Still in `.env`, set the lines under **Host wiring** to match your host. In
short:

- the address(es) you reach the application on, port included (the web container
  listens on `9443`),
- the host on its own (no scheme, no port), used for the TLS certificate,
- the list of origins allowed to call the API,
- the one canonical public URL the application puts into links that leave the
  building (password-reset mails, invite mails, guest QR codes).

The template explains each line next to it, with worked examples in the
documentation address ranges. Replace every example value with your own.

Then set the **Host directories** lines to the directories you created in step 3.

### 4c. Leave the rest alone for now

Everything below the required blocks (mail, AI, Bitcoin, the cloud-drive picker,
the social-content catalogue) is optional and **off by default**. An empty value
means "not configured", and the matching feature stays disabled with a reason
shown in the app. You can fill these in later, mostly from the application's own
**Settings** screens after you sign in. Start with them empty.

---

## 5. Build and start

```
docker compose -f docker-compose.prod.yml up -d --build
```

The first run builds the backend and frontend images, so it takes a few minutes.
When it returns, the three containers are starting.

**Database migrations run automatically.** The backend runs `alembic upgrade
head` every time it starts, before it begins serving, so the schema is always
current and you never run migrations by hand. On the very first start this
creates the whole schema in an empty database.

---

## 6. Check that it came up

```
docker compose -f docker-compose.prod.yml ps
```

Postgres should be `healthy` and the backend and web containers `Up`. If the
backend is restarting, read its log:

```
docker compose -f docker-compose.prod.yml logs backend
```

On a healthy first start the log shows Alembic applying the migrations, then a
line from the web server saying it is serving. If the stack stopped immediately
with a message naming a variable, a required line in `.env` is missing or empty;
fill it in and run the `up` command again.

---

## 7. First sign-in: create the admin

Open the application in a browser:

```
https://<your-host>:9443
```

**Expect a certificate warning on first contact.** By default the web server
issues its own certificate from a local authority that browsers do not know, so
the browser warns that the connection is not trusted. For a LAN installation
this is normal; proceed past the warning. (If you have a public hostname and want
a publicly trusted certificate instead, the template documents that opt-in under
"Where the certificate comes from". It is a deliberate choice, because it puts
the sign-in page on the internet.)

Because the database is empty, the first screen is a **setup wizard**, not a
login box. It runs once, only while no account exists, and it walks you through:

1. **Your admin account**, name, email, and a password. This becomes the
   installation's first administrator, with access to every module.
2. **What this installation is for**, one or more companies (or just yourself),
   and which of the modules you want switched on.
3. **Region**, your time zone, currency, number format, and holiday country.

Submit the wizard, then sign in on the ordinary login page with the email and
password you just chose. The setup screen does not appear again; afterwards the
installation answers as a normal, already-set-up system.

You are now signed in as the admin of a fresh installation. From here, the rest
of the configuration (inviting the other people, filling in company details,
turning on mail or AI) happens inside the app, under **Settings**.

---

## 8. Turning on the optional features

All of these are off until you configure them, and none is required to use the
core application:

- **Mail**: company and personal mailboxes are configured per account in
  Settings. Outgoing mail is deliberately held back outside a production
  deployment, so a test or staging copy cannot send real email.
- **AI drafting and assistance**: add a provider key in Settings. With none, the
  AI features report "not configured" and make no calls.
- **Bitcoin** at the till, on invoices and on guest pay links: needs a BTCPay
  Server of your own. Enter its address, store ID and API key in Settings,
  Instance, Module settings, then press Test & arm.
- **Facebook, Instagram and X**: enter the credentials in the same place.
- **Cloud-drive file picker**: needs your own app registration, set at build
  time; without it, link fields stay paste-only.

What still needs a line in `.env` has its own notes next to it in
`.env.prod.example`. Add them one at a time, and after a change to `.env`,
re-run the `up` command from step 5 to apply it.

---

## 9. If something goes wrong

- **`up` stops and names a variable.** A required line in `.env` is missing or
  empty. This is intentional. Set it and run `up` again.
- **The browser shows a certificate warning.** Expected with the default
  self-issued certificate on a LAN host. Proceed, or opt into a publicly trusted
  certificate as described in step 7.
- **The web container will not start and the error mentions
  `net.mptcp.enabled`.** You are on a kernel without that switch, almost
  certainly Docker Desktop. Install on a real Linux host (see step 1).
- **Port `9443` is already in use.** Another service holds it. Stop that
  service, or change the published port in `docker-compose.prod.yml` and in your
  site address.
- **A directory is owned by `root` and the app cannot write to it.** It was
  created by Docker because it did not exist at first start. Stop the stack,
  `chown` the directory to the user running the stack, and start again.

---

For what each module does, see [FEATURES.md](FEATURES.md). For how to propose a
change, see [CONTRIBUTING.md](CONTRIBUTING.md).
