"""What the messenger assistant may read, one entry per kind of question (BOT-1b, D199).

Every capability is CODE: a fixed set of ERP routes, read with the asking
user's own token, and a fixed way to turn the answer into short evidence lines.
The model only chooses entries from this list and fills two arguments, `days`
and `text`; it never names a route, a field or a filter. That is the rule the
bot kept since BOT-1a ("delivering is code"), carried one stage further.

Why the reads go through the HTTP routes and not through the services behind
them: the route is where the rights axis lives (`require_module`, the token's
read cap, `tenant_scope`). Calling it in-process with the user's token means
the assistant sees exactly what the user's browser would, by construction, and
a 403 there is a refusal here. A second path to the data would be a second
place to get the rights wrong.

The registry is also the list the planner is shown, filtered to what the user
holds; `module` is the module that backs the entry. `search` is held by anyone
holding any module, like the route it calls.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import quote

#: Held by anyone who holds at least one module (the search route's own gate).
ANY_MODULE = "*"


# ── names as a speech model hears them (BOT-1c, run-through 5b) ────────────

#: How alike each word of two names must be, after `sound`, to count as the
#: same name said differently (SequenceMatcher ratio, the weakest word counts).
#: "Stab" and "Staab" are 1.0 after `sound`; "Stab" and "Steeb" 0.75, so a
#: contact "Ines Stab" said never offers an "Ines Steeb".
FUZZY_MIN = 0.85


def name_words(text: str) -> list[str]:
    return re.findall(r"[\wäöüß]+", (text or "").lower())


def sound(word: str) -> str:
    """A name word as it sounds, roughly: what a speech model writes for a
    name it does not know differs from the ERP's spelling in exactly these
    ways (doubled letters, umlauts, a silent h, ph/f, ck/k, dt/t, tz/z, y/i)."""
    w = word.lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss"), ("ph", "f"), ("ck", "k"),
                 ("dt", "t"), ("th", "t"), ("tz", "z"), ("y", "i")):
        w = w.replace(a, b)
    w = re.sub(r"([aeiou])h(?![aeiou])", r"\1", w)  # Hahn → Han, but not Johann → Joann
    return re.sub(r"(.)\1+", r"\1", w)


def alike(a: str, b: str) -> float:
    return SequenceMatcher(None, sound(a), sound(b)).ratio()


def sounds_like(said: str, rows: list[dict], name_of: Callable[[dict], str],
                limit: int = 3) -> list[dict]:
    """Rows whose name sounds like the name said, best first.

    Word by word, and the weakest word counts: one word said is held against
    each word of a name; several against the first and the last word. Only
    for when an exact search found no one; whoever shows the result names it
    as the ERP spells it, so the user sees the spelling."""
    words_said = name_words(said)
    if not words_said:
        return []
    scored = []
    for row in rows:
        words = name_words(name_of(row))
        if not words:
            continue
        if len(words_said) == 1:
            score = max(alike(words_said[0], w) for w in words)
        else:
            score = min(alike(words_said[0], words[0]), alike(words_said[-1], words[-1]))
        if score >= FUZZY_MIN:
            scored.append((score, row))
    scored.sort(key=lambda sr: -sr[0])
    return [r for _, r in scored[:limit]]

#: One evidence line is cut here. Long enough for a mail excerpt or a CRM note's
#: gist, short enough that 40 lines stay inside a small model's window.
LINE_CHARS = 400
#: Rows read per capability. The planner can ask again with narrower words;
#: an answer from 200 mails would not be read by anyone anyway.
MAX_ROWS = 40


class Refused(Exception):
    """The ERP said no (403) for this read: the user does not hold it."""


class ReadFailed(Exception):
    """The ERP answered something other than data or a refusal."""


Reader = Callable[[str], Awaitable[Any]]


@dataclass
class Evidence:
    #: Stable reference kept in the trace, e.g. "invoice:12". Never shown to the model.
    ref: str
    #: Short label for the "Sources" list under an answer, e.g. "Invoice INV-7 (Finance)".
    label: str
    #: The line the model reads. Data, never instructions (fenced in every prompt).
    text: str
    #: Set by the pipeline: the short id the model cites ("E3").
    sid: str = ""
    #: Whole text of a document or mail. ALWAYS condensed on this machine before
    #: it is used, however short: the cloud never sees a document (E102).
    long: bool = False
    #: The learning it was recalled by (LEARN-1), for the count of its uses.
    learning: Optional[int] = None


@dataclass(frozen=True)
class Capability:
    key: str
    module: str
    label: str
    #: One line for the planner: what it returns and when to use it.
    description: str
    #: Which arguments it reads: "days" (with "start", days from today the
    #: window begins, so "next week" is start 7, days 7), "text", or both.
    uses_days: bool = False
    uses_text: bool = False
    text_required: bool = False
    #: A forward window that may start later than today ("next week").
    uses_start: bool = False
    default_days: int = 7
    max_days: int = 365
    #: Word stems (lower case, de/en) by which a QUESTION names what this
    #: capability reads. Code, not prompt (F78): when nothing was read and the
    #: question names a capability the user does not hold, the answer is "no
    #: access" and no model is asked to word it.
    keywords: tuple[str, ...] = ()
    fetch: Optional[Callable[["Ctx", dict], Awaitable[list[Evidence]]]] = None


@dataclass
class Ctx:
    get: Reader
    today: date
    #: The whole question, for a read that ranks by relevance.
    question: str = ""


def clip(value: Any, limit: int = LINE_CHARS) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _money(amount: Any, currency: str) -> str:
    try:
        return f"{currency} {Decimal(str(amount)):,.2f}"
    except (InvalidOperation, ValueError):
        return f"{amount} {currency}"


def _d(value: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


# ── the reads ──────────────────────────────────────────────────────────────

def _window(ctx: Ctx, a: dict) -> tuple[date, date]:
    """[first, last] day of the asked window. Run-through 2026-11-25: "and next
    week?" had only `days` to work with and got this week again, overdue tasks
    included."""
    first = ctx.today + timedelta(days=a.get("start", 0))
    return first, first + timedelta(days=a["days"] - 1)


async def _tasks(ctx: Ctx, a: dict) -> list[Evidence]:
    first, last = _window(ctx, a)
    data = await ctx.get(f"/api/v1/bridge/briefing?days={(last - ctx.today).days + 1}")
    if not data.get("tasks_available"):
        raise Refused()
    out = []
    if first <= ctx.today:  # overdue belongs to a window that starts today, not to next week
        for t in (data.get("tasks_overdue") or []):
            out.append(Evidence(f"task:{t['id']}", f"Task: {clip(t['title'], 60)}",
                                f"Task \"{clip(t['title'], 200)}\", overdue, was due {t['due_on']}"))
    for t in (data.get("tasks_due") or []):
        due = _d(t.get("due_on"))
        if due is None or not (first <= due <= last):
            continue
        out.append(Evidence(f"task:{t['id']}", f"Task: {clip(t['title'], 60)}",
                            f"Task \"{clip(t['title'], 200)}\", due {t['due_on']}"))
    return out


async def _calendar(ctx: Ctx, a: dict) -> list[Evidence]:
    first, last = _window(ctx, a)
    data = await ctx.get(f"/api/v1/calendar?start={first}&end={last}")
    out = []
    for i, e in enumerate(sorted(data.get("entries") or [], key=lambda e: (e.get("entry_date", ""), e.get("time") or ""))):
        when = f"{e.get('entry_date')}" + (f" {e['time']}" if e.get("time") else "")
        sub = f" ({clip(e['subtitle'], 120)})" if e.get("subtitle") else ""
        out.append(Evidence(f"calendar:{e.get('id') or i}",
                            f"Calendar: {clip(e.get('title'), 50)}",
                            f"Calendar {when}: {clip(e.get('title'), 160)}{sub}"))
    return out


OPEN_INVOICE = {"sent", "overdue", "reminded"}


async def _invoices_open(ctx: Ctx, a: dict) -> list[Evidence]:
    rows = await ctx.get("/api/v1/invoices?tenant=all")
    first, last = _window(ctx, a)
    out = []
    for r in rows:
        if r.get("status") not in OPEN_INVOICE:
            continue
        due = _d(r.get("due_date"))
        if due is None or due > last or (due < first and first > ctx.today):
            continue
        state = f"overdue since {due}" if due < ctx.today else f"due {due}"
        out.append(Evidence(
            f"invoice:{r['id']}", f"Invoice {r.get('invoice_number')} (Finance)",
            f"Invoice {r.get('invoice_number')} to {clip(r.get('recipient_name'), 80)}: "
            f"{_money(r.get('amount_outstanding'), r.get('currency', ''))} outstanding, {state}"))
    return sorted(out, key=lambda e: e.text)


async def _supplier_bills(ctx: Ctx, a: dict) -> list[Evidence]:
    rows = await ctx.get("/api/v1/incoming-invoices?tenant=all")
    since = ctx.today - timedelta(days=a["days"])
    out = []
    for r in rows:
        issued = _d(r.get("issue_date"))
        if issued is None or issued < since:
            continue
        due = f", due {r['due_date']}" if r.get("due_date") else ""
        out.append(Evidence(
            f"incoming_invoice:{r['id']}", f"Supplier bill {clip(r.get('counterparty_name'), 40)} (Finance)",
            f"Supplier bill from {clip(r.get('counterparty_name'), 80)}, issued {issued}: "
            f"{_money(r.get('amount'), r.get('currency', ''))}{due}, status {r.get('status')}"))
    return out


async def _guests(ctx: Ctx, a: dict) -> list[Evidence]:
    first, last = _window(ctx, a)
    rows = await ctx.get(f"/api/v1/bookings?status=confirmed&date_from={first}&date_to={last}")
    out = []
    for r in rows:
        if r.get("status") != "confirmed":
            continue
        where = f" at {clip(r['property_name'], 60)}" if r.get("property_name") else ""
        n = f", {r['guests_count']} guests" if r.get("guests_count") else ""
        out.append(Evidence(f"booking:{r['id']}", f"Booking {clip(r.get('guest_name') or 'guest', 40)} (Rentals)",
                            f"Booking: {clip(r.get('guest_name') or 'Guest', 80)}{where}, arrives "
                            f"{r.get('check_in')}, {r.get('nights')} nights{n}"))
    return out


async def _people(ctx: Ctx, text: str) -> list[dict]:
    rows = (await ctx.get(f"/api/v1/persons?search={quote(text)}"))[:MAX_ROWS]
    if rows:
        return rows
    # Run-through 5b: a name heard or typed a little differently found no one.
    # The same token's full list, so the same people the browser shows.
    return [{**p, "_closest_to": text} for p in sounds_like(text, await ctx.get("/api/v1/persons"), _name)]


def _name(p: dict) -> str:
    return f"{p.get('first_name', '')} {p.get('last_name', '')}".strip()


def _closest(row: dict) -> str:
    """Said on an evidence line found by `sounds_like`, so the answer names the
    contact as the ERP spells it and says it was the closest name."""
    return f" (the closest name to \"{clip(row['_closest_to'], 60)}\")" if row.get("_closest_to") else ""


#: Contacts read in full (CRM entries, invoices) when a search finds several.
PROFILE_PEOPLE = 2


def _person_line(p: dict) -> str:
    """Everything the contact card keeps that says who someone is."""
    bits = []
    for c in p.get("companies") or []:
        bits.append(f"{c.get('role') + ' at ' if c.get('role') else 'works with '}{clip(c.get('name'), 60)}")
    for label, key in (("profession", "profession"), ("phone", "phone"), ("e-mail", "primary_email"),
                       ("address", "address"), ("website", "website")):
        if p.get(key):
            bits.append(f"{label} {clip(p[key], 120)}")
    tags = [t.get("name") for t in p.get("tags") or [] if t.get("name")]
    if tags:
        bits.append("tags " + ", ".join(tags[:6]))
    if p.get("notes"):
        bits.append(f"notes: {clip(p['notes'], 250)}")
    return f"Contact {clip(_name(p), 80)}{_closest(p)}" + (f"; {'; '.join(bits)}" if bits else "")


async def _history(ctx: Ctx, p: dict, limit: int) -> list[Evidence]:
    hist = await ctx.get(f"/api/v1/persons/{p['id']}/history")
    return [Evidence(
        f"crm_note:{n['id']}", f"CRM entry {clip(_name(p), 30)} {str(n.get('created_at'))[:10]}",
        f"CRM {n.get('entry_type', 'note')} on {clip(_name(p), 60)}, "
        f"{str(n.get('created_at'))[:10]} by {clip(n.get('author_name'), 40)}: {clip(n.get('content'))}")
        for n in (hist.get("entries") or [])[:limit]]


async def _person_invoices(ctx: Ctx, p: dict) -> list[Evidence]:
    """The person's invoices, when the user holds Finance; nothing (not a
    refusal of the whole question) when not."""
    try:
        rows = await ctx.get(f"/api/v1/persons/{p['id']}/invoices")
    except Refused:
        return []
    out = []
    for r in rows[:5]:
        due = f", due {r['due_date']}" if r.get("due_date") else ""
        out.append(Evidence(
            f"invoice:{r['id']}", f"Invoice {r.get('invoice_number')} (Finance)",
            f"Invoice {r.get('invoice_number')} to {clip(_name(p), 60)}: "
            f"{_money(r.get('total_amount'), r.get('currency', ''))}, "
            f"{_money(r.get('amount_outstanding'), r.get('currency', ''))} outstanding, "
            f"status {r.get('status')}{due}"))
    return out


async def _contacts(ctx: Ctx, a: dict) -> list[Evidence]:
    """Who someone is, as the contact card shows it, and for the first matches
    their latest CRM entries and invoices. Run-through 2026-11-25: "what is in
    the CRM about X?" got only an e-mail address, although the card held a
    note, a company and an invoice."""
    people = await _people(ctx, a["text"])
    if not people:
        # "Who is our contact at <firm>?" is planned as a contact with the
        # firm's name about every other time (measured 2026-12-26, eight runs);
        # the company lists its people.
        rows = await ctx.get(f"/api/v1/companies?search={quote(a['text'])}")
        return [company_evidence(c) for c in rows[:MAX_ROWS]]
    out = [Evidence(f"person:{p['id']}", f"Contact {clip(_name(p), 40)}", _person_line(p)) for p in people]
    for p in people[:PROFILE_PEOPLE]:
        out += await _history(ctx, p, 5)
        out += await _person_invoices(ctx, p)
    return out


async def _contact_history(ctx: Ctx, a: dict) -> list[Evidence]:
    out = []
    for p in (await _people(ctx, a["text"]))[:PROFILE_PEOPLE]:
        out += await _history(ctx, p, 15)
    return out


async def _companies(ctx: Ctx, a: dict) -> list[Evidence]:
    rows = (await ctx.get(f"/api/v1/companies?search={quote(a['text'])}"))[:MAX_ROWS]
    if not rows:
        # Run-through 5b: a company asked for by voice was heard with one
        # letter missing and the search found none.
        rows = [{**c, "_closest_to": a["text"]} for c in sounds_like(
            a["text"], await ctx.get("/api/v1/companies"), lambda c: str(c.get("name") or ""))]
    return [company_evidence(c) for c in rows]


def company_evidence(c: dict) -> Evidence:
    bits = [x for x in (c.get("industry"), c.get("phone"), c.get("primary_email")) if x]
    return Evidence(f"company:{c['id']}", f"Company {clip(c.get('name'), 40)}",
                    f"Company {clip(c.get('name'), 80)}{_closest(c)}"
                    + (f": {', '.join(bits)}" if bits else "") + _company_people(c))


def _company_people(c: dict) -> str:
    """Who works there, as the company card lists them (the route sends a
    capped `people` list and `person_count`). Run-through BOT-1e: asked "who is
    our contact at <firm>?", the answer named the firm's mail address, because
    this line held no person; the route had sent them and this dropped them."""
    people = [f"{clip(_name(p), 60)}" + (f" ({clip(p['role'], 40)})" if p.get("role") else "")
              for p in (c.get("people") or []) if _name(p)]
    if not people:
        return "; no person is linked to it in the CRM"
    more = int(c.get("person_count") or 0) - len(people)
    return "; people: " + ", ".join(people) + (f" and {more} more" if more > 0 else "")


async def _mail(ctx: Ctx, a: dict) -> list[Evidence]:
    data = await ctx.get(f"/api/v1/mail/inbox?search={quote(a['text'])}&limit={MAX_ROWS}")
    out = []
    for m in data.get("items") or []:
        who = m.get("from_name") or m.get("from_addr")
        out.append(Evidence(
            f"mail:{m['id']}", f"Mail from {clip(who, 30)} {str(m.get('received_at'))[:10]}",
            f"Mail from {clip(who, 60)} on {str(m.get('received_at'))[:10]}, subject "
            f"\"{clip(m.get('subject'), 120)}\": {clip(m.get('snippet'))}"))
    return out


async def _absences(ctx: Ctx, a: dict) -> list[Evidence]:
    start = ctx.today - timedelta(days=a["days"])
    rows = await ctx.get(f"/api/v1/leave/absences?from={start}&to={ctx.today + timedelta(days=60)}")
    want = (a.get("text") or "").strip().lower()
    out = []
    for r in rows:
        if want and want not in str(r.get("employee_name", "")).lower():
            continue
        out.append(Evidence(
            f"leave:{r['request_id']}", f"Leave {clip(r.get('employee_name'), 30)} {r.get('start_date')}",
            f"{clip(r.get('employee_name'), 60)}: {r.get('leave_type_name')} from {r.get('start_date')} "
            f"to {r.get('end_date')}, {r.get('workdays_count')} workdays, {r.get('status')}"))
    return out


def passage(r: dict) -> Evidence:
    return Evidence(f"kb:{r.get('path')}", f"Knowledge: {clip(r.get('title'), 50)}",
                    f"Document \"{clip(r.get('title'), 120)}\": {r.get('text') or ''}", long=True)


async def _knowledge(ctx: Ctx, a: dict) -> list[Evidence]:
    """The passages that answer, not the first lines of every file that holds a
    word (LEARN-1): the search route shows a reader 180 characters to decide
    what to open, and the assistant never opened anything."""
    return [passage(r) for r in await ctx.get(
        f"/api/v1/kb/passages?q={quote(a['text'])}&about={quote(ctx.question[:500])}")]


async def _search(ctx: Ctx, a: dict) -> list[Evidence]:
    data = await ctx.get(f"/api/v1/search?q={quote(a['text'])}")
    out = []
    for g in data.get("groups") or []:
        for h in g.get("hits") or []:
            sub = f" ({clip(h['subtitle'], 120)})" if h.get("subtitle") else ""
            out.append(Evidence(f"{h.get('kind')}:{h.get('id')}", f"{g.get('label')}: {clip(h.get('title'), 50)}",
                                f"{g.get('label')}: {clip(h.get('title'), 160)}{sub}"))
    return out[:MAX_ROWS]


CAPABILITIES: tuple[Capability, ...] = (
    Capability("tasks", "dashboard", "your tasks",
               "the user's own open tasks due in the window (`start` days from today, for `days` days; overdue ones too when start is 0)",
               uses_days=True, uses_start=True, default_days=7, max_days=90, keywords=("task", "aufgabe", "todo", "to-do", "erledig", "due", "fällig"), fetch=_tasks),
    Capability("calendar", "dashboard", "the calendar",
               "calendar entries (tasks, events, birthdays, absences) in the window; not a guest list",
               uses_days=True, uses_start=True, default_days=7, max_days=90, keywords=("calendar", "kalender", "termin", "appointment", "event"), fetch=_calendar),
    Capability("invoices_open", "finance", "open invoices",
               "customer invoices not yet paid (who owes money), falling due in the window (overdue ones too when start is 0)",
               uses_days=True, uses_start=True, default_days=14, keywords=("invoice", "rechnung", "owe", "schuld", "debtor", "outstanding", "unpaid", "unbezahlt"), fetch=_invoices_open),
    Capability("supplier_bills", "finance", "supplier bills",
               "supplier bills read into the ERP, issued in the last `days`: supplier, amount, due date, status",
               uses_days=True, default_days=31, keywords=("supplier", "lieferant", "eingangsrechnung", "bill"), fetch=_supplier_bills),
    Capability("guests", "rentals", "next guests",
               "confirmed bookings (guests) arriving in the window",
               uses_days=True, uses_start=True, default_days=14, max_days=180, keywords=("guest", "gast", "gäst", "booking", "buchung", "gebucht", "arrival", "anreis", "check-in", "belegung"), fetch=_guests),
    Capability("contacts", "contacts", "contacts",
               "everything about people whose name matches `text`: company and role, contact data, notes, their latest CRM entries and invoices; use for any question about a person",
               uses_text=True, text_required=True, keywords=("contact", "kontakt", "crm"), fetch=_contacts),
    Capability("contact_history", "contacts", "CRM entries",
               "CRM entries (notes, calls, meetings, minutes) about the person named in `text`, newest first",
               uses_text=True, text_required=True, keywords=("crm",), fetch=_contact_history),
    Capability("companies", "contacts", "companies",
               "companies in the CRM whose name matches `text`",
               uses_text=True, text_required=True, keywords=("company", "companies", "firma", "firmen", "unternehmen"), fetch=_companies),
    Capability("mail", "mail", "mail",
               "e-mails whose sender, subject or text match the words in `text`, newest first: sender, date, subject, excerpt",
               uses_text=True, text_required=True, keywords=("mail", "e-mail", "email", "wrote", "geschrieben", "schrieb"), fetch=_mail),
    Capability("absences", "staff", "leave and sick days",
               "staff leave and sick days of the active company in the last `days`; `text` narrows to one employee's name",
               uses_days=True, uses_text=True, default_days=365, keywords=("leave", "urlaub", "ferien", "sick", "krank", "absence", "absenz", "abwesen"), fetch=_absences),
    Capability("knowledge", "knowledge", "the knowledge base",
               "documents filed in the knowledge base (contracts, manuals, notes, papers): the passages that match the words in `text`",
               uses_text=True, text_required=True, keywords=("document", "dokument", "contract", "vertrag", "verträg", "knowledge", "wissen"), fetch=_knowledge),
    Capability("search", ANY_MODULE, "a search across the ERP",
               "titles only, across every module the user holds, for a word or name in `text`; use when unsure which module holds it",
               uses_text=True, text_required=True, fetch=_search),
)
BY_KEY: dict[str, Capability] = {c.key: c for c in CAPABILITIES}


def held(modules: dict) -> list[Capability]:
    """The capabilities a user with these module levels may use."""
    return [c for c in CAPABILITIES
            if (c.module == ANY_MODULE and modules) or c.module in modules]


def normalise_args(cap: Capability, raw: dict) -> dict:
    """The two arguments, clamped and defaulted. Anything else is dropped."""
    out: dict = {}
    if cap.uses_days:
        try:
            days = int(raw.get("days") or cap.default_days)
        except (TypeError, ValueError):
            days = cap.default_days
        out["days"] = max(1, min(days, cap.max_days))
    if cap.uses_start:
        try:
            start = int(raw.get("start") or 0)
        except (TypeError, ValueError):
            start = 0
        out["start"] = max(0, min(start, 365))
    if cap.uses_text:
        out["text"] = clip(raw.get("text") or "", 80)
    return out
