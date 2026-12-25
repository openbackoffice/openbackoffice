# OpenBackoffice: what it does

A self-hosted ERP/CRM suite for a small team: the back office **and** the
day-to-day of running one or more companies from a single sign-in, covering
contacts, invoicing and bookkeeping, rentals, HR, a shared mailbox, team
channels, a document store, point of sale and marketing.

It is **modular**: every module but the dashboard is switched on or off per
installation, and each person sees only the modules they were given. One rights
model checks every screen on the server, not just in the menu. Two axes: which
**company's** data a person may touch, and which **modules** they may open.
Everything the web app does is a REST API call.

## Modules

Switch each one on per installation; a user sees only what they hold.

- **Contacts (CRM)** — People and companies kept apart, with tags,
  relationships and a history the system writes itself. A meeting recording
  turns into minutes on the contact; a note dictated to the assistant becomes a
  draft here. Shared across companies.

- **Finance** — Issue invoices (stored as data, rendered to PDF) and keep the
  bank ledger. **Read incoming invoices and receipts:** drop in a PDF or a photo
  and the scanner pulls out supplier, amounts, tax and dates for review. A
  **watched folder** on the server brings new documents in by itself; a
  **profit-and-loss** view and **spreadsheet exports** round it off. Per
  company, with an all-companies view.

- **Rentals** — Properties, bookings and guest stays, with calendar feeds pulled
  from booking channels, automated guest messages, check-in and housekeeping
  lists opened from a QR code, inventory and indemnity forms, and optional
  Bitcoin payment for website guests.

- **Staff (HR)** — Employees, leave and sick leave by the local labour-law
  cycle, reviews, exit certificates, an annual-bonus run and self-service
  onboarding by one-time link. Strictly per company; an employee login sees only
  their own file.

- **Mail** — A shared mailbox the team reads together, with assisted drafts that
  can draw on the knowledge base.

- **Streams** — Team channels that can carry a task, a booking, a pasted note or
  a file, each with its own assistant.

- **Knowledge base** — The company's searchable document store, linked from
  contacts, channels and mail drafts. *A learning layer is in development:*
  documents are compiled into a wiki the assistant reads from.

- **Dashboard & Board** — A start page **each person arranges for themselves**:
  choose from eleven tiles (calendar, mail, tasks, arrivals and departures, open
  invoices, cash flow, today's takings, pending leave and more), drag them into
  your order, set each to half or full width, and hide what you do not need.
  Beside it a kanban board over the team's tasks.

- **Point of sale** — A till with a product catalogue: sell, void and keep the
  price list.

- **Marketing** — Newsletter subscribers with their consent, and the campaigns
  that go out to them. Write and plan posts for **Facebook, Instagram and X** in
  one place, and see what was published where. **Connect your website:** blog
  articles go to its GitHub repository as a pull request, published when you
  merge it. Two limits: the ERP plans social posts but does not send them, a
  program of your own fetches them over the API and reports back; and the
  website has to be a static site with the content layout the ERP writes.

## The assistant (Telegram)

A messenger bot that answers from the whole suite. Ask across any module you
hold ("who are our next guests?", "which invoices fall due?"), get a
morning list of what is due, and turn a voice message after a meeting into a CRM
entry with tasks — saved only after you approve it with a tap. It acts **as the
person it is paired with** and never beyond their rights.

## Across every module

A notifications bell on every screen, global search, shared and personal
calendars, colour badges per company and optional two-factor sign-in.

**Each person sets up their own view**, and it follows the account to any device:

- light or dark, and the text size;
- the order of the menu, and which entries it shows;
- the dashboard's tiles;
- which notifications the bell shows, a weekly summary by mail, and when the
  morning list arrives in Telegram.

**The installation carries your name and logo**, and each company its own colour.

## Where it runs, and from where you reach it

On a machine of your own. From outside there are two ways:

- **private:** only devices in your own network or VPN reach it. This is how the
  installer sets it up unless you say otherwise.
- **public:** under your own domain, for example `https://example.com`, from
  any browser and without a VPN. It takes a DNS record and one forwarded port on
  your router; the certificate is fetched and renewed by itself.

## How we run it, and what you have to bring

This grew out of one team's daily work. Some parts are finished for how **we** work and
need something of your own before they do anything for you:

| Part | How it is with us | What you need, or what is missing |
|---|---|---|
| **Till** | cash and Bitcoin | There is **no card terminal**: card is prepared in the code, not connected. |
| **Bitcoin** (till, invoices, guest payments) | our own node with BTCPay Server, on a separate machine | Your own BTCPay Server with a wallet or Lightning node, and the certificate authority it uses as a file. None of it is in this package, and setting it up is a project of its own. |
| **Getting paid on invoices** | cash and Bitcoin | A payment that arrives any other way is entered by hand. No card or online payment besides Bitcoin. |
| **Bank** | statements imported as a file | A CSV with date, description and amount. No live connection to a bank. |
| **Social posts** | planned here, sent by a separate bot of ours | That bot is **not in this package**. You need a program that fetches due posts over the API and reports back. |
| **Website** | our own static site in a GitHub repository | A site that reads the same content files. WordPress and the like are not connected. |
| **Bookings** | calendar links from Airbnb and Booking.com, and the booking mails of NightsBridge | Calendar links work for anyone. The mails are read for that one provider only. |
| **Staff rules** | South African labour law | The only country package so far. Without it there are no statutory leave types, no holidays in leave counting and no employment documents. |
| **AI** | mostly a cloud provider, paid per use | An account and key of your own, or a model on your own machine, which is slower and less exact. |

**Bitcoin and social channels have no settings screen yet.** Their credentials go into the
instance's `.env` by hand, and the installer writes that file anew at every upgrade. Keep
the lines somewhere safe and add them again afterwards.
