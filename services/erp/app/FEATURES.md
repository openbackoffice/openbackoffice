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

- **Dashboard & Board** — A personal board of tiles (your tasks, the week's
  arrivals and departures, overdue invoices, pending leave), laid out per user,
  and a kanban board over the team's tasks.

- **Point of sale** — A till with a product catalogue: sell, void and keep the
  price list.

- **Marketing** — Newsletter subscribers and their consent, the campaigns that
  go out to them, and a catalogue of what was published to social channels and
  the blog.

## The assistant (Telegram)

A messenger bot that answers from the whole suite. Ask across any module you
hold ("who are our next guests?", "which invoices fall due?"), get a
morning list of what is due, and turn a voice message after a meeting into a CRM
entry with tasks — saved only after you approve it with a tap. It acts **as the
person it is paired with** and never beyond their rights.

## Across every module

A notifications bell on every screen, global search, a shared calendar,
colour badges per company, optional two-factor sign-in, and per-user light/dark
mode and text size that follow the account to any device.
