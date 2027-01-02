"""The reminder for a month's documents: one task per month and person (RENT-FIN-5).

It lists what is missing and where to get each, and the ERP ticks it off with the
last document. What a person does to it counts: ticked off or deleted, it does
not come back (the documents stay open on Rentals > Payments, where they are
closed one by one), and a text they changed is not written over.

It appears on the 4th, a day after the last document of a month is issued, so one
visit to the platforms is enough. The bank statement has its own day (the 21st)
and usually its own person.
"""
from __future__ import annotations

from datetime import date, datetime, time
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.rental_document import (
    OWNER_BANK,
    STATUS_OPEN,
    RentalDocumentTask,
    RentalExpectedDocument,
)
from app.models.task import Task
from app.models.tenant import Tenant
from app.services import rental_documents as rd

#: Where the task points (task_links: the first internal link wins).
PAGE = "/rentals/payments"
FROM_DAY = 4


def _appears(doc: RentalExpectedDocument) -> date:
    if doc.owner_role == OWNER_BANK:
        return doc.available_from
    return max(doc.available_from, rd.next_month(doc.month).replace(day=FROM_DAY))


async def _text(session: AsyncSession, docs: list[RentalExpectedDocument]) -> str:
    parts = ["Drop the files on Rentals > Payments, all at once if you like. The ERP sorts and files them, "
             "and ticks this task off with the last one."]
    parts += [f"{doc.title}\n{rd.RULES[doc.rule].where}" for doc in docs]
    for doc in docs:
        if doc.rule == "bank_statement":
            lines = await rd.bank_checklist(session, doc)
            if lines:
                parts.append("Should be on the bank statement:\n" + "\n".join(lines))
    return "\n\n".join(parts)


async def sync(session: AsyncSession, tenant: Tenant, today: Optional[date] = None) -> int:
    """Bring the tasks in step with the open rows; returns how many were made.
    Without `today` nothing new is made. Does not commit."""
    owners: dict[str, Optional[int]] = {}
    groups: dict[tuple[date, int], list[RentalExpectedDocument]] = {}
    for doc in (await session.exec(
        select(RentalExpectedDocument).where(RentalExpectedDocument.tenant_id == tenant.id,
                                             RentalExpectedDocument.status == STATUS_OPEN)
        .order_by(RentalExpectedDocument.rule, RentalExpectedDocument.title)
    )).all():
        if doc.owner_role not in owners:
            owners[doc.owner_role] = await rd.owner_for(session, tenant, doc.owner_role)
        owner = owners[doc.owner_role]
        if owner is not None:
            groups.setdefault((doc.month, owner), []).append(doc)
    links = {(link.month, link.user_id): link for link in (await session.exec(
        select(RentalDocumentTask).where(RentalDocumentTask.tenant_id == tenant.id)
    )).all()}

    now, made = datetime.utcnow(), 0
    for key, link in links.items():
        task = await session.get(Task, link.task_id) if link.task_id and key not in groups else None
        if task is not None and task.completed_at is None:
            task.completed_at, link.closed_by_erp = now, True
            session.add(task)
            session.add(link)
    for (month, owner), docs in groups.items():
        link = links.get((month, owner))
        text = await _text(session, docs)
        due = datetime.combine(min(d.due_on for d in docs), time(9, 0))
        if link is None:
            if today is None or min(_appears(d) for d in docs) > today:
                continue
            task = Task(
                tenant_id=tenant.id, owner_user_id=owner, title=f"Rental documents {month:%B %Y}",
                description=text, due_date=due, module="rentals", links=[PAGE], visibility="company",
            )
            session.add(task)
            await session.flush()
            session.add(RentalDocumentTask(
                tenant_id=tenant.id, month=month, user_id=owner, task_id=task.id, written=text))
            made += 1
            continue
        task = await session.get(Task, link.task_id) if link.task_id else None
        if task is None or (task.completed_at is not None and not link.closed_by_erp):
            continue  # deleted or ticked off by the person
        if task.completed_at is not None:
            task.completed_at, task.due_date, link.closed_by_erp = None, due, False
        if task.description == link.written != text:
            task.description, link.written = text, text
        session.add(task)
        session.add(link)
    await session.flush()
    return made
