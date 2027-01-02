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
  draft here. **New contacts come out of the work itself:** from the sender of a
  mail, from the details on an attached document, or from a scanned invoice, with
  the form filled in and nothing saved until you confirm. Mails and **WhatsApp
  Business messages** appear on the person's card. Shared across companies.

- **Finance** — Issue invoices (stored as data, rendered to PDF) and keep the
  bank ledger. **Read incoming invoices and receipts:** drop in a PDF or a photo
  and the scanner pulls out supplier, amounts, tax and dates for review. A
  **watched folder** on the server brings new documents in by itself; a
  **profit-and-loss** view and **spreadsheet exports** round it off. Per
  company, with an all-companies view.

- **Rentals** — Properties, bookings and guest stays, with calendar feeds pulled
  from booking channels, automated guest messages, check-in and housekeeping
  lists opened from a QR code, inventory and indemnity forms, and optional
  Bitcoin payment for website guests. **Drop in payout statements, commission
  invoices and bank statements together**: each is recognised by its content,
  filed, and matched with the stays and the bank account. Only what does not
  agree is shown to you.

- **Staff (HR)** — Employees, leave and sick leave by the local labour-law
  cycle, reviews, exit certificates, an annual-bonus run and self-service
  onboarding by one-time link. When somebody leaves, the last working day and the
  end of the contract carry over to pay, leave balance and certificate. Strictly per company; an employee login sees only
  their own file.

- **Mail** — A shared mailbox the team reads together, with assisted drafts that
  can draw on the knowledge base. **Each mail finds its contact by itself**: by the
  exact address, otherwise by the company's domain, and by hand where neither fits.
  An attached invoice goes to Finance with one click.

- **Streams** — Team channels that can carry a task, a booking, a pasted note or
  a file, each with its own assistant. **Report what does not work, from any
  screen:** a button in the page header takes a screenshot, you mark the spot with
  a box, an arrow or a note, and it lands in the channel you choose. That gives
  whoever runs the installation a list, in the team's own words, of what to change
  for your business.

- **Knowledge base** — The company's searchable document store, linked from
  contacts, channels and mail drafts. What the assistant was taught stands here
  too, beside the questions it could not answer. *In development:* documents are
  compiled into a wiki the assistant reads from.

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
entry with tasks — saved only after you approve it with a tap.

**It learns from the team.** Write "remember: ..." or "the right answer is ...",
and it knows the next time, within the same company and rights. Whatever it was
taught can be read, changed and deleted in the knowledge base.

It acts **as the
person it is paired with** and never beyond their rights.

## Across every module

**On a phone** the menu is a bar at the bottom, a mail is answered right below its
text, and the app can be put on the home screen, where it opens full screen.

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
| **Bitcoin** (till, invoices, guest payments) | our own node with BTCPay Server, on a separate machine | Your own BTCPay Server with a wallet or Lightning node, and, if it has a certificate authority of its own, that certificate to paste. None of it is in this package, and setting it up is a project of its own. |
| **Getting paid on invoices** | cash and Bitcoin | A payment that arrives any other way is entered by hand. No card or online payment besides Bitcoin. |
| **Bank** | statements imported as a file | A CSV with date, description and amount. No live connection to a bank. |
| **Social posts** | planned here, sent by a separate bot of ours | That bot is **not in this package**. You need a program that fetches due posts over the API and reports back. |
| **Website** | our own static site in a GitHub repository | A site that reads the same content files. WordPress and the like are not connected. |
| **Bookings** | calendar links from Airbnb and Booking.com, and the booking mails of NightsBridge | Calendar links work for anyone. The mails are read for that one provider only. |
| **WhatsApp Business** | an Android phone passes its notifications on to the ERP, through the free app Message487 | An Android phone with such an app and a token from the settings; there is no guide for it in this package yet. Only incoming messages that raise a notification arrive, as text without pictures. You answer on the phone and can paste your answer in. It is not a connection to WhatsApp itself. |
| **Staff rules** | South African labour law | The only country package so far. Without it there are no statutory leave types, no holidays in leave counting and no employment documents. |
| **AI** | mostly a cloud provider, paid per use | An account and key of your own, or a model on your own machine, which is slower and less exact. |
