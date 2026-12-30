import type { ModuleKey } from "@/lib/types";

/** In-app help (Session 23-A, D153).
 *
 *  the operator’s answer in the session prompt: "user guide direkt im system. Ein
 *  kleines ? im oberen header, das zur hilfe-seite führt". One page per module
 *  plus a Getting started section, and the `?` opens the topic for the screen
 *  you are standing on.
 *
 *  WHY THE TEXT LIVES IN THE REPO rather than in the database: it describes
 *  what the code does, so it has to change in the same commit the code does.
 *  A help table would let the two drift, and stale help is worse than none —
 *  it teaches somebody a workflow that no longer exists.
 *
 *  English, like the rest of the UI (CLAUDE.md §3, no exceptions).
 *
 *  Each topic hangs off a module key where one exists, so the help page hides
 *  the sections a reader has no rights to. That is a courtesy, not a boundary:
 *  none of this text is confidential, it just makes the page shorter. */

export interface HelpSection {
  heading: string;
  /** Plain paragraphs. Bullets go in `points`. */
  body?: string;
  points?: string[];
}

export interface HelpTopic {
  /** URL slug, and what `?topic=` carries. */
  key: string;
  title: string;
  /** One line under the title. */
  summary: string;
  /** The module that must be held for this topic to be listed. Undefined means
   *  everyone sees it. */
  module?: ModuleKey;
  sections: HelpSection[];
}

/** Route prefix -> help topic. Longest match wins, so `/staff/absences` picks
 *  the staff topic and `/` only matches the dashboard. */
export const ROUTE_TOPICS: [string, string][] = [
  ["/board", "board"],
  ["/collaboration", "streams"],
  ["/mail", "mail"],
  ["/contacts", "contacts"],
  ["/knowledge", "knowledge"],
  ["/finance", "finance"],
  ["/rentals", "rentals"],
  ["/housekeeping", "housekeeping"],
  ["/staff", "staff"],
  ["/pos", "pos"],
  ["/marketing", "marketing"],
  ["/settings", "settings"],
  ["/me", "my-page"],
  ["/", "dashboard"],
];

export function topicForPath(pathname: string): string {
  const match = ROUTE_TOPICS.find(
    ([prefix]) => pathname === prefix || pathname.startsWith(prefix === "/" ? "//" : `${prefix}/`),
  );
  return match ? match[1] : "getting-started";
}

export const HELP_TOPICS: HelpTopic[] = [
  {
    key: "getting-started",
    title: "Getting started",
    summary: "The five minutes that make the rest obvious.",
    sections: [
      {
        heading: "What this is",
        body:
          "OpenBackoffice is the shared system for every company in this installation. " +
          "Contacts, invoices, bookings, staff records, the till and the knowledge " +
          "base all live in one place, so a guest, an invoice and a conversation " +
          "about them are never in three different apps.",
      },
      {
        heading: "Your companies",
        body:
          "Almost every screen belongs to one company. Some modules " +
          "show both at once and mark each row with a company badge; others follow " +
          "your ACTIVE company, which you set in Settings, Profile. Finance and POS " +
          "carry their own company picker, because there you often want to look at " +
          "one and work in the other.",
      },
      {
        heading: "What you can see",
        body:
          "Each account is given the modules it needs. If a menu entry is missing, " +
          "the module was not granted, not hidden by accident. Ask an admin and it is " +
          "one tick in Settings, Users.",
      },
      {
        heading: "Making it readable",
        points: [
          "Settings, Profile has a light and a dark theme, and four text sizes. Both belong to your account, so they follow you to another computer.",
          "The sidebar folds away with the arrow at its foot when you want the width back.",
          "You can drag the menu entries into your own order, from Edit layout on the dashboard.",
        ],
      },
      {
        heading: "If something looks wrong",
        body:
          "Say so in the Streams channel for it rather than by message: the " +
          "screenshot, the answer and the fix then sit in one place, and the next " +
          "person who hits it finds the thread.",
      },
    ],
  },
  {
    key: "dashboard",
    title: "Dashboard",
    summary: "Your own board of tiles, plus tasks and the calendar.",
    module: "dashboard",
    sections: [
      {
        heading: "It is yours, not everyone's",
        body:
          "The tiles, their order and their width are stored per account. " +
          "Press Edit layout to drag a tile, set it to half or full width, hide " +
          "it, or bring a hidden one back. Nothing you do here changes anybody " +
          "else's dashboard.",
      },
      {
        heading: "The menu order lives here too",
        body:
          "Edit layout also holds the sidebar order: drag an entry, or use the " +
          "arrows if you would rather not drag. It is per account like the tiles.",
      },
      {
        heading: "Tasks",
        points: [
          "A task is private or company-wide. Private means only you see it, including on this board.",
          "A task can belong to one company, or to neither when it is simply not a company matter.",
          "Recurring tasks create their next instance when you tick the current one off, so a series never runs ahead of you.",
          "A monthly reminder can be set to move off a weekend onto the Friday before. The stored date does not move, only where it appears.",
        ],
      },
      {
        heading: "Calendar",
        body:
          "One calendar over everything: tasks, birthdays, South African public " +
          "holidays, bookings, absences and checklist rounds. Each layer can be " +
          "switched off, and each only appears if you hold the module behind it.",
      },
    ],
  },
  {
    key: "board",
    title: "Board",
    summary: "The same tasks, as lanes.",
    module: "board",
    sections: [
      {
        heading: "What it is",
        body:
          "A second view onto the tasks you already have, grouped into lanes and " +
          "optionally into projects. Moving a card changes the task; it does not " +
          "create a copy.",
      },
      {
        heading: "Done is not a lane you set",
        body:
          "A card counts as done because the task is completed, not because it " +
          "sits in the Done column. Drag it there and it is completed; drag it " +
          "back out and it is open again.",
      },
      {
        heading: "Without a mouse",
        body:
          "Every card has a dropdown that moves it, because dragging has no " +
          "keyboard equivalent.",
      },
    ],
  },
  {
    key: "streams",
    title: "Streams",
    summary: "Channels with context, and an assistant that reads what you pin.",
    module: "collaboration",
    sections: [
      {
        heading: "Channels",
        body:
          "A channel is either global or tied to one company. Open channels are " +
          "visible to everyone who holds the module; private ones only to their " +
          "members. Joining a private channel leaves a visible line, so nobody " +
          "reads along invisibly.",
      },
      {
        heading: "Pinning",
        points: [
          "You can pin a note, a link, an invoice or booking, a mail from a shared mailbox, and a branch of the knowledge base.",
          "Pinning is sharing: everything pinned becomes readable to every member of the channel, and to the assistant.",
          "A pinned knowledge branch is indexed so the assistant can search it. Large folders take a moment; the status says where it is.",
        ],
      },
      {
        heading: "Asking the assistant",
        body:
          "Write {mention} and your question. It answers from what is pinned to " +
          "THIS channel and nothing else. It can read; it cannot create tasks, " +
          "send mail or change records.",
      },
      {
        heading: "When it warns you",
        body:
          "If the answer names a document that was not among the sources, a " +
          "warning is attached. Treat that answer as unverified: the model " +
          "invented the reference. This check runs on every answer.",
      },
    ],
  },
  {
    key: "mail",
    title: "Mail",
    summary: "Shared company mailboxes, and your own.",
    module: "mail",
    sections: [
      {
        heading: "Shared and personal",
        body:
          "A company mailbox is shared: everyone with the module sees the same " +
          "messages, and reading or deleting one affects everybody. A mailbox you " +
          "add to your own profile is private and nobody else sees it, not even " +
          "an admin.",
      },
      {
        heading: "Deleting",
        body:
          "Delete moves a message to Trash, where it can be restored. In a shared " +
          "mailbox it disappears for the whole team, because that is what shared " +
          "means.",
      },
      {
        heading: "Blocking a sender",
        body:
          "Block sender stops mail from an address, or from everybody at its " +
          "domain, when unsubscribing does not help. It goes to Trash here and " +
          "to the spam folder on the mail server, so other mail programs stay " +
          "clear too. It covers the mailboxes you can see; a private mailbox " +
          "needs its owner to block. Your profile lists every block and undoes it.",
      },
      {
        heading: "Drafting with the assistant",
        body:
          "The draft panel can take the knowledge base, other mails, pasted text " +
          "and a style sample as context. If the context is too large it is " +
          "condensed rather than dropped, and the screen says what happened.",
      },
      {
        heading: "Contacts",
        body:
          "Mails link to CRM contacts automatically by address, and you can " +
          "attach or detach one by hand. The contact's page then shows the " +
          "correspondence alongside its invoices and notes.",
      },
    ],
  },
  {
    key: "contacts",
    title: "Contacts",
    summary: "People and companies, shared across the companies of this installation.",
    module: "contacts",
    sections: [
      {
        heading: "One address book",
        body:
          "Contacts are deliberately shared between the companies. The company " +
          "badge says who entered a contact; it does not hide it from the other " +
          "companies.",
      },
      {
        heading: "Filters, not tabs",
        body:
          "The filter row picks any mix of people, companies and guests. People " +
          "and companies sit in one alphabetical list, told apart by their icon.",
      },
      {
        heading: "Relationships",
        body:
          "Link a person to a company with a role and dates. The link appears on " +
          "both pages, and can be edited from either.",
      },
      {
        heading: "Notes",
        body:
          "Every save appends a dated entry rather than overwriting the last one, " +
          "so the history stays readable. A note can carry a follow-up date, which " +
          "becomes a real task.",
      },
    ],
  },
  {
    key: "knowledge",
    title: "Knowledge base",
    summary: "The document corpus, searchable and cross-linked.",
    module: "knowledge",
    sections: [
      {
        heading: "Where it comes from",
        body:
          "The knowledge base is synced from OneDrive and compiled by {assistant}. " +
          "The ERP reads it; it does not write into the wiki. Records exported " +
          "from here land in their own folder and come back through the same sync.",
      },
      {
        heading: "Finding things",
        points: [
          "Search runs over the whole corpus you are allowed to see.",
          "A file belonging to a company you may not open does not appear at all.",
          "Wiki links inside a document are clickable, and each file lists what links back to it.",
        ],
      },
      {
        heading: "What the assistant learned",
        points: [
          'In the messenger, write "remember: the bins go out on Tuesday", or after a wrong answer "the right answer is: ...".',
          'If it found nothing but you know where it is, write "it\'s in the lease": a document, a contact, a company or a mail. It answers from there at once, and next time without being told.',
          '"Remember: the shed is also called the barn" teaches another name. "Forget that" takes back the last thing you taught.',
          "It counts at once, for everyone who may see it. A sentence about pay reaches only people with Staff, and a document is opened with the rights of whoever asks.",
          "Learned lists all of it, to correct or delete. Gaps lists the questions it could not answer.",
        ],
      },
      {
        heading: "On a contact",
        body:
          "A contact page shows the documents that mention it, matched on name " +
          "and email domain. You can add or remove a link by hand.",
      },
    ],
  },
  {
    key: "finance",
    title: "Finance",
    summary: "Invoices out, invoices in, and the money against them.",
    module: "finance",
    sections: [
      {
        heading: "Paid is calculated, never ticked",
        body:
          "An invoice is paid because the payments recorded against it add up to " +
          "the total. Mark as paid records a payment for the whole outstanding " +
          "amount in one click; a part payment goes on the Payments card with the " +
          "rest pre-filled. This is why an invoice can never read as paid while " +
          "money is still open.",
      },
      {
        heading: "A deposit is not a payment",
        body:
          "A deposit is money that is DUE before the due date. It sits in its own " +
          "field and does not reduce the outstanding amount until it actually " +
          "arrives and is recorded as a payment.",
      },
      {
        heading: "Correcting a sent invoice",
        points: [
          "A sent invoice is corrected in place and keeps its number. The previous version is kept and shown under Change history.",
          "Unsend puts it back to draft if it never went out.",
          "Once money is recorded against it the document is frozen — remove the payment first.",
        ],
      },
      {
        heading: "Sending",
        body:
          "Send attaches the PDF and goes out through the mailbox of the invoice's " +
          "company, not your active one. The status only moves after the mail is " +
          "away, so a failed delivery never leaves an invoice marked as sent.",
      },
      {
        heading: "Supplier invoices",
        body:
          "Documents put in the watched OneDrive folder appear here as drafts by " +
          "themselves, filed under the company of the FOLDER. Nothing is posted " +
          "automatically: a person always confirms. A draft flagged for review is " +
          "one where the scan could not read every field, and the reason is shown.",
      },
      {
        heading: "Scanning a document",
        body:
          "On an incoming invoice, Scan reads a document that is already in " +
          "OneDrive and fills the form. Your browser fetches the file with your " +
          "own Microsoft login; the server never stores it and never holds a " +
          "Microsoft credential.",
      },
    ],
  },
  {
    key: "rentals",
    title: "Rentals",
    summary: "Properties, bookings, checklists and guest mail.",
    module: "rentals",
    sections: [
      {
        heading: "Bookings",
        points: [
          "Bookings arrive from the Airbnb and Booking.com calendar feeds, or you enter them by hand. Only a manual entry can carry guest details, because the feeds do not include them.",
          "Blocked entries are the platforms closing dates, not guests. They are grouped separately but still count as occupied.",
          "Once you edit an imported booking it becomes yours: the sync then only follows date changes and never touches your status again.",
        ],
      },
      {
        heading: "Checklists",
        body:
          "Booking checklists are created per stay from a template and anchored to " +
          "check-in or check-out. Standalone lists are named rounds on a property. " +
          "Anyone can tick an item, and it is done once — first one wins.",
      },
      {
        heading: "Guest communication",
        body:
          "The message series is off by default on every booking. Switch on the " +
          "whole series or single touchpoints. It needs a guest name and an email, " +
          "and never runs on a cancelled or blocked booking. A missed send window " +
          "is skipped, never sent late.",
      },
      {
        heading: "Meters and money",
        body:
          "The prepaid electricity meter counts DOWN, so consumption is start " +
          "minus end. Readings per stay feed the property ledger automatically, " +
          "as does the booking value.",
      },
    ],
  },
  {
    key: "housekeeping",
    title: "Housekeeping",
    summary: "Who arrives, who leaves, and what to know about the stay.",
    module: "housekeeping",
    sections: [
      {
        heading: "The calendar",
        points: [
          "A bar starts in the afternoon of arrival and ends in the morning of departure. Two bars meeting on one day are a turnover: one guest leaves and the next one comes.",
          "Tap a stay to see the times, the number of guests, the beds and the notes. The List view shows the notes right away.",
          "A time marked (standard) is the house rule, not something agreed with the guest.",
        ],
      },
      {
        heading: "Week sheet and checklist",
        body:
          "The week sheet lists every stay of the week for printing. Each stay " +
          "has a checklist: scan the code or tap it, type your name once, and " +
          "tick what is done. The link works until three days after departure.",
      },
      {
        heading: "Something is wrong or missing",
        body:
          "This page only shows the plan. Changes to a booking are made by the " +
          "office, so tell them.",
      },
    ],
  },
  {
    key: "staff",
    title: "Staff",
    summary: "Personnel files, leave and reviews.",
    module: "staff",
    sections: [
      {
        heading: "Strictly per company",
        body:
          "Unlike contacts, personnel files belong to one company and are not " +
          "visible from the other. Three narrow exceptions exist so the team can " +
          "work across both: absences in the shared calendar, the pending count " +
          "on the inbox, and the bare fact of employment on a contact card.",
      },
      {
        heading: "Leave follows the BCEA literally",
        points: [
          "Cycles run from the hire date, not from January.",
          "Annual leave is available in full from day one; taking it ahead of accrual is allowed and flagged.",
          "Sick leave is one pot of 30 days per 36-month cycle, capped at one day per 26 worked in the first six months.",
          "Every balance tile has a How is this calculated? explanation showing the arithmetic.",
        ],
      },
      {
        heading: "Requests",
        body:
          "An admin can file on behalf of an employee, or the employee can use " +
          "their self-service link or the kiosk QR code. Approving debits the " +
          "balance; cancelling restores it.",
      },
      {
        heading: "Time off in lieu",
        body:
          "Work on a public holiday or a Sunday earns credit at one to one, in " +
          "quarter units. Credits expire after twelve months and are spent " +
          "oldest-expiry first.",
      },
      {
        heading: "When somebody leaves",
        points: [
          "End employment on the personnel file takes the last working day, the day the employment ends, the reason and a link to the signed paper.",
          "Pay in Profit and loss runs up to the day the employment ends, and the certificate of service prints that day.",
          "The record turns inactive by itself the day after. Undo brings it back.",
          "The leave shown is what was earned and not taken by then. Confirm the payout with your accountant.",
        ],
      },
      {
        heading: "Documents",
        body:
          "Contracts, information forms, certificates of service and proof of work " +
          "are generated from the record, so they cannot drift from the leave rules " +
          "the system applies.",
      },
    ],
  },
  {
    key: "pos",
    title: "POS",
    summary: "Selling over the counter, with a receipt.",
    module: "pos",
    sections: [
      {
        heading: "The till follows your active company",
        body:
          "You sell in the company you are currently in. The price list is where " +
          "you choose which company a product belongs to, and that choice is fixed " +
          "afterwards.",
      },
      {
        heading: "Receipts",
        points: [
          "Every line stores the price and name as they were at the moment of sale, so a later price change cannot alter a receipt already handed over.",
          "Receipt numbers run consecutively per company per day.",
          "A wrong receipt is voided, never deleted: the line stays, stops counting, and carries the reason.",
        ],
      },
      {
        heading: "Giving the guest their copy",
        body:
          "A QR code appears after every sale. The guest scans it and gets the " +
          "receipt in their browser, no login. Share also hands the link to your " +
          "phone's own share menu, which can reach WhatsApp or AirDrop.",
      },
      {
        heading: "Day end",
        body:
          "The day end totals by payment method, category, seller and day, counts " +
          "voids separately, and exports as CSV with one row per sale line.",
      },
    ],
  },
  {
    key: "marketing",
    title: "Marketing",
    summary: "Who may be written to, and on what basis.",
    module: "marketing",
    sections: [
      {
        heading: "The list, and what goes out to it",
        body:
          "It holds the subscriber list, the consent behind it and the channel " +
          "each person is on. Since MK-2 it also writes the newsletter and " +
          "sends it, over the channel's newsletter mailbox. The point of keeping " +
          "the list here is that the record of who agreed to what stops living " +
          "in somebody else's system.",
      },
      {
        heading: "Sending takes about twenty minutes",
        body:
          "One mail per person, ten seconds apart, so the mail server is never " +
          "asked to swallow ninety at once. The screen shows the progress and " +
          "you can stop a run at any point; what has already gone out stays " +
          "gone out, and the rest is cancelled. Send yourself a test first, " +
          "which does not touch the list at all.",
      },
      {
        heading: "Every mail carries an unsubscribe link",
        body:
          "Clicking it opens a page that asks first and only unsubscribes when " +
          "the person confirms. That is deliberate: mail scanners in company " +
          "inboxes open links on their own, and a link that unsubscribed on " +
          "sight would remove people who never read the mail.",
      },
      {
        heading: "Unsubscribing and deleting are different things",
        points: [
          "Unsubscribing is a status change. The record stays, because the fact that we may not write to this address is worth keeping.",
          "Deleting removes the person entirely. That is the erasure case, not the everyday one.",
          "An import never moves somebody from unsubscribed back to active. That direction does not exist.",
        ],
      },
      {
        heading: "Importing from Brevo needs BOTH files",
        body:
          "Brevo's contact export does not say who is blocked. The blocked " +
          "addresses sit unmarked among the others, so the blocklist export is " +
          "required as a second file: without it, people who bounced or " +
          "unsubscribed would come back in as active.",
      },
      {
        heading: "The preview is the run",
        body:
          "Choosing the files gives you a preview first, and nothing is written " +
          "until you confirm. The preview reports the same figures the real run " +
          "will, so you can hold them against what Brevo says before anything " +
          "changes.",
      },
      {
        heading: "Where the language comes from",
        body:
          "Most of the imported list has no language in Brevo at all. Those rows " +
          "are set to Both, which is the normal state: a newsletter goes out in " +
          "English and German in one mail, and only someone who states a " +
          "preference gets a single language. The import report lists them so it " +
          "stays clear who has never been asked.",
      },
    ],
  },
  {
    key: "my-page",
    title: "My page",
    summary: "Your own leave, balance and review.",
    sections: [
      {
        heading: "What it shows",
        body:
          "If your login is linked to a personnel file, My page shows your own " +
          "balances, lets you file a leave request and prepare for your review. " +
          "It shows nobody else's.",
      },
      {
        heading: "The other two ways in",
        body:
          "The kiosk QR code in the coffee room and the one-time self-service link " +
          "still work and need no login, for anyone who does not use an account.",
      },
    ],
  },
  {
    key: "settings",
    title: "Settings",
    summary: "Your profile, and the company setup.",
    sections: [
      {
        heading: "Profile",
        points: [
          "Theme, text size and your active company.",
          "Which notifications reach the bell, and whether you get the Monday digest.",
          "Your own contact details, which are the same record as your card in Contacts.",
          "A private mailbox, visible to you alone.",
        ],
      },
      {
        heading: "Notifications",
        body:
          "The bell shows what is true right now: tasks due or overdue, arrivals " +
          "and departures in the next week, overdue invoices and scanned drafts " +
          "waiting for review, and people waiting on an approval. There is no " +
          "history — an item disappears when the thing behind it is dealt with. " +
          "Mail and Streams are not in the bell because they already count in the " +
          "menu.",
      },
      {
        heading: "Admin areas",
        body:
          "Users, Company and Integrations are admin-only. Modules and companies " +
          "are granted per user there; new accounts start with nothing until " +
          "somebody assigns.",
      },
    ],
  },
];

export function topicByKey(key: string): HelpTopic | undefined {
  return HELP_TOPICS.find((t) => t.key === key);
}

/** ID-2: help texts name the Streams assistant as `{assistant}` and its
 *  summons as `{mention}`; the page fills in this installation's values
 *  (`useInstanceBranding`). Until ID-2 they carried instance A's bot name. */
export function fillAssistant(text: string, name: string, mention: string): string {
  return text.replaceAll("{assistant}", name).replaceAll("{mention}", mention);
}
