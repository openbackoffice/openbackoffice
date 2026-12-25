"""What the bot can show, one entry per question, each tied to the module behind it.

Every capability is a code path: a fixed ERP route and a fixed way to print
its answer. No model decides what is fetched or how it is shown. Free questions
in a person's own words come later, and then a model may only CHOOSE one of
these entries; delivering stays code.

The module named here is what the menu shows the button for. It is not the
permission: the ERP decides that, on the user's token, and a refusal there
(403) becomes the same answer as a module missing from the menu.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from bot.erp import q

MAX_LINES = 15
OPEN_INVOICE = {"sent", "overdue", "reminded"}

MODULE_LABEL = {
    "dashboard": "Dashboard",
    "finance": "Finance",
    "rentals": "Rentals",
    "contacts": "Contacts",
}


class NotAvailable(Exception):
    """The ERP answered, and said this part is not available to the user."""


@dataclass(frozen=True)
class Capability:
    key: str
    command: str
    label: str
    module: str
    #: (today, query) -> the ERP path, query string included
    path: Callable[[date, str], str]
    #: (ERP answer, today) -> the message text
    render: Callable[[Any, date], str]
    needs_query: bool = False


def _d(value: str) -> date:
    return date.fromisoformat(value[:10])


def _day(d: date, today: date) -> str:
    if d == today:
        return "today"
    if d == today + timedelta(days=1):
        return "tomorrow"
    return d.strftime("%a %d %b")


def _money(amount: Any, currency: str) -> str:
    try:
        value = Decimal(str(amount))
    except (InvalidOperation, ValueError):
        return f"{amount} {currency}"
    return f"{currency} {value:,.2f}"


def _cap(lines: list[str], total: int) -> list[str]:
    if total > MAX_LINES:
        return lines[:MAX_LINES] + [f"… and {total - MAX_LINES} more in the ERP."]
    return lines


# ── tasks ──
def _render_tasks(data: dict, today: date) -> str:
    if not data.get("tasks_available"):
        raise NotAvailable()
    overdue = data.get("tasks_overdue") or []
    due = data.get("tasks_due") or []
    if not overdue and not due:
        return f"No task of yours is due in the next {data.get('window_days', 7)} days."
    lines: list[str] = []
    if overdue:
        lines.append("Overdue:")
        lines += [f"• {t['title']} (was due {_day(_d(t['due_on']), today)})" for t in overdue]
    if due:
        lines.append("Due:")
        lines += [f"• {t['title']}, {_day(_d(t['due_on']), today)}" for t in due]
    return "Your tasks\n" + "\n".join(_cap(lines, len(lines)))


def tasks_reminder(data: dict, today: date) -> str:
    """The morning push: overdue and due today only, or nothing at all."""
    if not data.get("tasks_available"):
        return ""
    overdue = data.get("tasks_overdue") or []
    today_due = [t for t in (data.get("tasks_due") or []) if _d(t["due_on"]) <= today]
    if not overdue and not today_due:
        return ""
    lines = [f"• {t['title']} (overdue)" for t in overdue] + [f"• {t['title']}" for t in today_due]
    return "Good morning. Due today:\n" + "\n".join(_cap(lines, len(lines)))


# ── calendar ──
def _render_calendar(data: dict, today: date) -> str:
    entries = sorted(data.get("entries") or [], key=lambda e: (e["entry_date"], e.get("time") or ""))
    if not entries:
        return "Nothing in the calendar for the next 7 days."
    lines = []
    for e in entries:
        when = _day(_d(e["entry_date"]), today) + (f" {e['time']}" if e.get("time") else "")
        sub = f" ({e['subtitle']})" if e.get("subtitle") else ""
        lines.append(f"• {when}: {e['title']}{sub}")
    return "Next 7 days\n" + "\n".join(_cap(lines, len(lines)))


# ── invoices ──
def open_invoices(rows: list[dict], today: date, days: int = 14) -> list[dict]:
    horizon = today + timedelta(days=days)
    keep = []
    for r in rows:
        if r.get("status") not in OPEN_INVOICE:
            continue
        try:
            if Decimal(str(r.get("amount_outstanding", "0"))) <= 0:
                continue
        except InvalidOperation:
            pass
        if _d(r["due_date"]) <= horizon:
            keep.append(r)
    return sorted(keep, key=lambda r: r["due_date"])


def _render_invoices(rows: list[dict], today: date) -> str:
    due = open_invoices(rows, today)
    if not due:
        return "No open invoice falls due in the next 14 days."
    lines = []
    for r in due:
        d = _d(r["due_date"])
        when = f"overdue since {_day(d, today)}" if d < today else f"due {_day(d, today)}"
        lines.append(f"• {r['invoice_number']} {r['recipient_name']}: "
                     f"{_money(r['amount_outstanding'], r['currency'])}, {when}")
    return "Open invoices\n" + "\n".join(_cap(lines, len(lines)))


# ── guests ──
def _render_guests(rows: list[dict], today: date) -> str:
    rows = sorted((r for r in rows if r.get("status") == "confirmed"), key=lambda r: r["check_in"])
    if not rows:
        return "No guest arrives in the next 14 days."
    lines = []
    for r in rows:
        who = r.get("guest_name") or "Guest"
        n = f", {r['guests_count']} guests" if r.get("guests_count") else ""
        where = f" at {r['property_name']}" if r.get("property_name") else ""
        lines.append(f"• {_day(_d(r['check_in']), today)}: {who}{where}, {r['nights']} nights{n}")
    return "Next guests\n" + "\n".join(_cap(lines, len(lines)))


# ── contacts ──
def _render_people(rows: list[dict], today: date) -> str:
    if not rows:
        return "No contact matches."
    lines = []
    for r in rows:
        bits = [x for x in (r.get("phone"), r.get("primary_email")) if x]
        lines.append(f"• {r.get('first_name', '')} {r.get('last_name', '')}".rstrip()
                     + (f": {', '.join(bits)}" if bits else ""))
    return "Contacts\n" + "\n".join(_cap(lines, len(lines)))


def render_person(r: dict, entries: list[dict], invoices: list[dict], today: date) -> str:
    """One contact in full: what the card keeps, the latest CRM entries, the open
    invoices. Run-through 2026-11-25: the button showed a name and an e-mail
    address while the card held a note, a company and an invoice. `entries`
    and `invoices` are empty when the user does not hold the module behind them."""
    name = f"{r.get('first_name', '')} {r.get('last_name', '')}".strip()
    lines = [name]
    for c in r.get("companies") or []:
        lines.append(f"{c.get('role') + ' at ' if c.get('role') else ''}{c.get('name', '')}")
    for key in ("profession", "phone", "primary_email", "address", "website"):
        if r.get(key):
            lines.append(str(r[key]))
    tags = [t.get("name") for t in r.get("tags") or [] if t.get("name")]
    if tags:
        lines.append("Tags: " + ", ".join(tags))
    if r.get("notes"):
        lines.append("Notes: " + " ".join(str(r["notes"]).split())[:300])
    if entries:
        lines.append("")
        lines.append("Latest CRM entries:")
        for e in entries[:3]:
            text = " ".join(str(e.get("content", "")).split())
            lines.append(f"• {_day(_d(e['created_at']), today)}: {text[:200]}")
    open_ones = [i for i in invoices if i.get("status") in OPEN_INVOICE]
    if open_ones:
        lines.append("")
        lines.append("Open invoices:")
        for i in open_ones[:5]:
            lines.append(f"• {i.get('invoice_number')}: {_money(i.get('amount_outstanding'), i.get('currency', ''))}"
                         f", due {_day(_d(i['due_date']), today)}" if i.get("due_date") else
                         f"• {i.get('invoice_number')}: {_money(i.get('amount_outstanding'), i.get('currency', ''))}")
    return "\n".join(lines)


CAPABILITIES: list[Capability] = [
    Capability("tasks", "tasks", "My tasks", "dashboard",
               lambda t, _q: "/api/v1/bridge/briefing?days=7", _render_tasks),
    Capability("calendar", "calendar", "Calendar", "dashboard",
               lambda t, _q: "/api/v1/calendar?days=7", _render_calendar),
    Capability("invoices", "invoices", "Invoices due", "finance",
               lambda t, _q: "/api/v1/invoices?tenant=all", _render_invoices),
    Capability("guests", "guests", "Next guests", "rentals",
               lambda t, _q: f"/api/v1/bookings?status=confirmed&date_from={t.isoformat()}"
                             f"&date_to={(t + timedelta(days=14)).isoformat()}",
               _render_guests),
    Capability("find", "find", "Find a contact", "contacts",
               lambda t, query: f"/api/v1/persons?search={q(query)}", _render_people, needs_query=True),
]
BY_KEY = {c.key: c for c in CAPABILITIES}
BY_COMMAND = {c.command: c for c in CAPABILITIES}
