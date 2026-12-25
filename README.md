# OpenBackoffice

Version v1.17.1

**Self-hosted ERP and CRM for small businesses**, on a machine of your own. One ERP with
eleven modules, behind a guided Docker Compose installer with encrypted backups. Reach it
privately over a VPN, or publicly under your own domain.

## What it does, in 30 seconds

- **Reads incoming invoices.** Drop in a PDF or a photo; an AI model that can see images
  picks out supplier, amounts, tax and dates, and you check them.
- **Keeps the books in order.** Invoices out and in, expenses with receipts, a
  profit-and-loss view, spreadsheet exports, and finished documents filed into the folder
  your accountant uses.
- **Runs the day.** Contacts, shared mail, tasks and calendar, team channels, rentals,
  staff, a till and a newsletter, each switched on only if you need it.
- **Connects the dots around a contact.** Mails attach themselves to the person or company
  they belong to, a new contact comes straight out of a mail or an invoice, and incoming
  WhatsApp Business messages can land on the same card, by way of an Android phone.
- **Lets the team say what does not fit.** From any screen: take a screenshot, mark the spot,
  post it to a channel. Whoever runs the installation sees what to change for your business.
- **Has an assistant that keeps to your rights.** It drafts mail, turns a meeting recording
  into minutes and answers questions in **Telegram**; a voice message becomes a contact
  entry once you tap *Save*.
- **Keeps your knowledge searchable.** A folder of documents on your server, linked to
  contacts and used by channels and mail drafts. A layer that learns from them is in
  development and not in this release.
- **Looks the way each person wants it.** Everyone arranges their own dashboard, menu, text
  size, light or dark, and notifications.
- **Is reachable from anywhere, if you want that.** Private by default, over a VPN. Or under
  your own domain with a DNS record and one forwarded port, certificate included:
  [how to set it up](docs/operator-guide.md#on-the-internet-under-your-own-domain).

AI is off until you switch it on, and everything but the reading, drafting and answering
works without it. The assistant can run on your own machine; for reading invoices the
ready-made choice is a cloud provider. The full list is in [`FEATURES.md`](services/erp/app/FEATURES.md).

**Licence:** [AGPL-3.0-only](LICENSE). Free to use, change and share; whoever offers a
changed version over a network must offer its source too.

## What it is, and what it is not

It was built hands-on for a small startup in South Africa and shaped by that team's daily
work. That is its strength and its limit: every module does the everyday part of its job
simply and well enough for a few people, not everything a specialised product does. Look
at the modules you need before you move your business onto it, and expect to adapt it to
yours. Some parts need something of your own that is not in here: the till takes cash and
Bitcoin but no cards, Bitcoin needs your own BTCPay Server, and social posts are planned
here but sent by a separate program. The honest list is in
[How we run it, and what you have to bring](services/erp/app/FEATURES.md#how-we-run-it-and-what-you-have-to-bring). Region, formats and public holidays are chosen during setup; the South African ones
are the most used so far.

The modules, each but the dashboard switched on or off for the whole installation (in the setup, and later
under *Settings → Instance*); a module that is off is hidden for everyone, and switching it
on later loses nothing:

| Module | What it does |
|---|---|
| Dashboard | your own board of tiles with tasks and the calendar, arranged by each person |
| Board | the same tasks as lanes |
| Streams | channels with context, and an assistant that reads what you pin |
| Mail | shared company mailboxes, and your own |
| Contacts | people and companies, shared across the companies of the installation |
| Knowledge base | your documents, searchable and cross-linked |
| Finance | invoices out, invoices in, and the money against them |
| Rentals | properties, bookings, checklists and guest mail |
| Staff | personnel files, leave and reviews |
| POS | selling over the counter, with a receipt; cash and Bitcoin, no cards |
| Marketing | newsletter with consent, planned posts for Facebook, Instagram and X, articles for your website |

One repository, n instances, one per machine. Nothing in this repository belongs to an
installation: company names, logos, addresses, banking details and every secret are
entered during setup and exist only on your machine. If you find anything here that looks
like a key, an account or a real company's details, you have found a bug. Please report
it, and do not build on it.

## What is in here

| Path | What it is |
|---|---|
| `install.sh` | the installer: `check`, `new`, `upgrade`, `backup`, `remove` and more (`./install.sh --help`) |
| `services/erp/app/` | the ERP itself; the installer builds and runs it from this tree |
| `services/erp/` | how the installer runs the ERP: settings, the `.env` map, secret names |
| `services/backup/`, `backup/` | the daily encrypted backup and its off-site targets |
| `services/vpn/` | an optional account-free mesh VPN |
| `lib/` | the installer's shell functions |
| `tests/`, `tools/` | the installer's tests and the repository's gates |
| `docs/operator-guide.md` | **start here**: from an empty machine to a running instance whose backup you have restored once |
| `docs/ARCHITECTURE.md` | how the installer is built, for whoever wants to change it |
| `LICENSE`, `NOTICE` | the licence of the whole repository, and the third-party components |
| `CONTRIBUTING.md` | how to report a problem, propose a change and run the tests |

## Getting started

Read [`docs/operator-guide.md`](docs/operator-guide.md) first, from top to bottom; it
assumes no Docker knowledge and explains the Linux basics it needs. In short, on an Ubuntu
Server machine:

1. Docker, Tailscale and a user of its own for the instance (no sudo, in the docker group),
2. this repository cloned there, then `./install.sh check`,
3. `./install.sh new`, then the first admin in the browser at `/setup`,
4. `./install.sh backup init <instance dir>`, one restore rehearsed, the daily timer, and
   `./install.sh backup status <instance dir>` with 0 findings the morning after.

Every instance starts **empty and unarmed**: nothing leaves the machine (no mail, no
payment, no AI call) until you arm each channel yourself in the ERP's settings.

## Growing it together

The idea is that this stack grows with the people who use it: when you adapt it to your
business and the change would help others too, it should flow back, so that everyone it
fits gains from it. This repository is generated, never edited by hand, so a change takes
a slightly unusual way in: [`CONTRIBUTING.md`](CONTRIBUTING.md) explains it. If you only
try the software, the most useful thing you can do is open an issue that says where the
guide lost you.

## Status

Early, and cut to the needs of one team: in daily use by its makers, while the first
installations by others are still ahead. Expect rough edges and things that only make
sense for a business like ours. There is no support and no warranty. Keep your current
books running next to it until you trust it.

## Licence

GNU Affero General Public License, version 3 only (`AGPL-3.0-only`), for everything in this
repository: [`LICENSE`](LICENSE). Third-party components keep their own licences:
[`NOTICE`](NOTICE).

OpenBackoffice is an independent project. It is not affiliated with, endorsed by or derived
from Apache OpenOffice or the Apache Software Foundation, and it is not an office suite.
Apache, OpenOffice and Apache OpenOffice are trademarks of the Apache Software Foundation.
