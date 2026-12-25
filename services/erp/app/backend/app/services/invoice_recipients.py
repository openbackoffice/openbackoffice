"""Resolve the display name behind an invoice's recipient.

Extracted from `app/api/v1/dashboard.py` in Session 23-A, when the notification
feed became the second caller. It moved into a service rather than being copied
because the interesting part is not the join — it is the `(deleted contact)`
fallback, which exists only because the Bill-To on an invoice is a LIVE LINK
(decision 2026-07-01) and the contact behind it can be gone. Two copies of that
fallback would drift, and the drift would show up as a blank line on a screen.
"""
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.company import Company
from app.models.invoice import Invoice
from app.models.person import Person

MISSING = "(deleted contact)"


async def recipient_names(session: AsyncSession, invoices: list[Invoice]) -> dict[int, str]:
    """invoice.id -> recipient display name, batch-resolved (two queries, not N)."""
    person_ids = {i.recipient_person_id for i in invoices if i.recipient_person_id}
    company_ids = {i.recipient_company_id for i in invoices if i.recipient_company_id}
    persons: dict[int, Person] = {}
    companies: dict[int, Company] = {}
    if person_ids:
        result = await session.exec(select(Person).where(Person.id.in_(person_ids)))  # type: ignore[attr-defined]
        persons = {p.id: p for p in result.all()}
    if company_ids:
        result = await session.exec(select(Company).where(Company.id.in_(company_ids)))  # type: ignore[attr-defined]
        companies = {c.id: c for c in result.all()}
    names: dict[int, str] = {}
    for inv in invoices:
        if inv.recipient_person_id and inv.recipient_person_id in persons:
            p = persons[inv.recipient_person_id]
            names[inv.id] = f"{p.first_name} {p.last_name}".strip()
        elif inv.recipient_company_id and inv.recipient_company_id in companies:
            names[inv.id] = companies[inv.recipient_company_id].name
        else:
            names[inv.id] = MISSING
    return names
