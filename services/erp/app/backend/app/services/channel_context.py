"""Turning a channel's pins into text the assistant may read (Session 22-C).

This module exists so that `collaboration_ai` can keep not having a database
session. D134 is not a style preference — it is the reason the assistant cannot
write anything, and "just pass it the session, it only reads" is exactly how
that guarantee would be lost. So everything that needs the database happens
here, and what crosses the line is text.

Three things reach the model that did not before (D147):

* **Retrieved passages** from pinned KB branches. Not whole files: the top few
  windows, chosen by similarity to the question, each carrying the path and
  heading it came from so the answer can cite a source.
* **Entity snapshots.** A pinned booking used to reach the model as
  `- Dumbo, 12 Dec (booking #41)` — a label and nothing else, which is why
  asking about it produced nothing. Now a fixed, per-type field list is
  serialised.
* **Mail bodies**, from shared mailboxes only.

**Why a live snapshot does not contradict D133.** The stored LABEL stays frozen,
because a label identifies the pin and a list whose entries rename themselves is
a list nobody can navigate. The snapshot is the current state of the thing the
channel is discussing, which is the only version worth answering about — "what
is the status of that booking" wants today's answer. What both share is the
rule that makes them safe: **pinning is sharing** (D148). Someone with the
rights to see that row decided it belongs in this channel, exactly as they
decide when they paste it into a post.

**Nothing in this module checks the READER, and that is deliberate** (D-B2e,
2026-08-06): a channel whose answers changed depending on who asked would be a
channel nobody could reason about. The sentence above therefore has to be true
rather than hopeful, and until 2026-08-06 it was only half true — the pin
endpoint checked the pinner's COMPANY and not their MODULE, so a Streams account
could attach its own company's invoice without holding Finance. The check that
makes this docstring honest is `_validate_entity` in `api/v1/collaboration.py`.
Weaken it and every snapshot below becomes reachable again.

**The field lists are deliberately short.** Not everything the ERP knows about a
booking is something a channel needs; nothing class-4 is reachable here at all,
because staff records cannot be pinned in the first place (22-A).
"""
import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from fastapi.concurrency import run_in_threadpool
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.booking import Booking
from app.models.collaboration import ChannelKbChunk, ChannelResource
from app.models.company import Company
from app.models.incoming_invoice import IncomingInvoice
from app.models.invoice import Invoice
from app.models.mail import Mail
from app.models.person import Person
from app.models.project import Project
from app.models.property import Property
from app.models.task import Task
from app.models.tenant import Tenant
from app.services import ai_client, kb_retrieval, payments
from app.services.ai_provider import TASK_EMBEDDING, resolve
from app.services.knowledge import knowledge_service

logger = logging.getLogger(__name__)

#: How many retrieved passages reach one answer. Small on purpose: the channel
#: task's budget is 8k tokens and a conversation has to fit beside them. The
#: budget guard would trim more anyway — this keeps it from having to.
TOP_K = 6

#: Below this a passage is noise that displaces a better one. Cosine similarity
#: on bge-m3 puts unrelated text around 0.3-0.4, so this is "vaguely on topic"
#: rather than a confident match; the assistant is told to say when the material
#: does not answer, which is the real protection against a weak hit.
MIN_SCORE = 0.45

#: One pinned file (kind='kb', not a branch) still travels whole while it fits.
MAX_WHOLE_KB_FILES = 3
MAX_MAIL_BODY_CHARS = 4_000


@dataclass(frozen=True)
class Passage:
    """One retrieved window, ready to be cited."""

    source: str          # "wiki/company/tenant B Pty Ltd/Rates.md"
    title: str
    heading: Optional[str]
    text: str
    score: float

    @property
    def citation(self) -> str:
        """What the model is shown as the source name, and told to quote back."""
        if self.heading:
            return f"{self.source} — {self.heading}"
        return self.source


def _money(value: Optional[Decimal]) -> str:
    return "—" if value is None else f"{value:,.2f}"


def _fields(pairs: list[tuple[str, Optional[object]]]) -> str:
    """Render a snapshot, dropping empty fields.

    Empty fields are omitted rather than shown as blank: a model reading
    `Phone: ` will happily decide the phone number is empty and say so, and an
    unfilled field in this ERP usually means "not recorded", not "none".
    """
    return "; ".join(f"{k}: {v}" for k, v in pairs if v not in (None, "", []))


async def _entity_snapshot(
    session: AsyncSession, entity_type: str, entity_id: int
) -> Optional[str]:
    """A short, fixed serialisation of one ERP row. None if it is gone."""
    if entity_type == "booking":
        row = await session.get(Booking, entity_id)
        if row is None:
            return None
        prop = await session.get(Property, row.property_id)
        return _fields([
            ("Property", prop.name if prop else None),
            ("Guest", row.guest_name),
            ("Check-in", row.check_in),
            ("Check-out", row.check_out),
            ("Guests", row.guests_count),
            ("Status", row.status),
            ("Source", row.source),
            ("Value", _money(row.booking_value) if row.booking_value else None),
            ("Notes", row.notes),
        ])
    if entity_type == "property":
        row = await session.get(Property, entity_id)
        if row is None:
            return None
        return _fields([
            ("Name", row.name),
            ("Type", row.type),
            ("Address", row.address),
            ("Bedrooms", row.bedrooms),
            ("Max guests", row.max_guests),
            ("Active", "yes" if row.is_active else "no"),
            ("Description", row.description),
        ])
    if entity_type == "project":
        row = await session.get(Project, entity_id)
        if row is None:
            return None
        return _fields([
            ("Name", row.name),
            ("Description", row.description),
            ("Archived", "yes" if row.archived_at else "no"),
        ])
    if entity_type == "invoice":
        row = await session.get(Invoice, entity_id)
        if row is None:
            return None
        paid = await payments.paid_for(session, row.id)
        return _fields([
            ("Number", row.invoice_number),
            ("Status", payments.effective_status(row.status, row.total_amount, paid)),
            ("Issued", row.issue_date),
            ("Due", row.due_date),
            ("Total", f"{row.currency} {_money(row.total_amount)}"),
            ("Paid", f"{row.currency} {_money(paid)}"),
            ("Outstanding", f"{row.currency} {_money(payments.outstanding(row.total_amount, paid))}"),
            ("Notes", row.notes),
        ])
    if entity_type == "incoming_invoice":
        row = await session.get(IncomingInvoice, entity_id)
        if row is None:
            return None
        return _fields([
            ("Supplier", row.counterparty_name),
            ("Kind", row.document_kind),
            ("Status", row.status),
            ("Issued", row.issue_date),
            ("Due", row.due_date),
            ("Amount", f"{row.currency} {_money(row.amount)}"),
            ("Needs review", "yes" if row.needs_review else "no"),
            ("Review reason", row.review_reason),
            # Deliberately NOT here: the counterparty BANK DETAILS
            # (counterparty_account_number, _branch_code, _swift_bic and the
            # reference). They sit on this very row, and a pinned bill would
            # otherwise read them out to everyone in the channel — pinning is
            # sharing (D148), which is exactly why this list is chosen rather
            # than dumped. Also not here: `amount_paid` and `notes`, because
            # this model HAS NEITHER — payments are their own rows (Session 17,
            # "paid is the sum of the payments"), and reaching for them would
            # have been an AttributeError at answer time.
        ])
    if entity_type == "person":
        row = await session.get(Person, entity_id)
        if row is None:
            return None
        return _fields([
            ("Name", f"{row.first_name} {row.last_name}".strip()),
            ("Email", row.primary_email),
            ("Phone", row.phone),
            ("Address", row.address),
        ])
    if entity_type == "company":
        row = await session.get(Company, entity_id)
        if row is None:
            return None
        return _fields([
            ("Name", row.name),
            ("Email", row.primary_email),
            ("Phone", row.phone),
            ("Website", row.website),
            ("Address", row.primary_address),
            ("Status", row.status),
        ])
    if entity_type == "task":
        row = await session.get(Task, entity_id)
        if row is None:
            return None
        return _fields([
            ("Title", row.title),
            ("Description", row.description),
            ("Due", row.due_date),
            ("Stage", "done" if row.completed_at else row.stage),
        ])
    return None


async def _mail_snapshot(session: AsyncSession, mail_id: int) -> Optional[str]:
    row = await session.get(Mail, mail_id)
    if row is None:
        return None
    if row.owner_user_id is not None:
        # Re-checked at read time even though pinning already refused it (D94):
        # a mailbox can be reconfigured from shared to personal after the pin,
        # and the body is the part that would actually leak.
        logger.info("Pinned mail %s is now in a personal mailbox; body withheld", mail_id)
        return None
    body = row.body_text or ""
    if not body and row.body_html:
        from app.services import mail_smtp
        body = mail_smtp.html_to_text(row.body_html)
    header = _fields([
        ("From", f"{row.from_name} <{row.from_addr}>" if row.from_name else row.from_addr),
        ("Subject", row.subject),
        ("Date", row.received_at.date() if row.received_at else None),
    ])
    return f"{header}\n{body[:MAX_MAIL_BODY_CHARS]}"


class RetrievalUnavailable(Exception):
    """The channel HAS pinned material, but it could not be searched just now.

    A distinct outcome from "nothing is pinned", and keeping them apart is a
    correctness fix from the 22-C walkthrough: the query embedding failed (the
    box's Ollama runner had crashed), retrieval returned nothing, and the
    assistant's answer carried the footer "No knowledge base material is pinned
    to this channel". That sentence was false — 913 chunks were pinned — and it
    is the kind of false that sends someone to re-pin a folder that was fine.
    """


async def retrieve_passages(
    session: AsyncSession,
    channel_id: int,
    question: str,
    *,
    user_id: Optional[int] = None,
    top_k: int = TOP_K,
) -> list[Passage]:
    """The top passages from this channel's pinned branches.

    **The channel is the scope, and it is a WHERE clause on a column.** Not a
    join through the resource table, not a filter applied after ranking: the
    query cannot return a chunk belonging to another channel, which is the one
    property this feature has to get right.

    Returns [] rather than raising when embeddings are unavailable — a channel
    with no retrieval still has its transcript, its notes and its snapshots, and
    an answer from those beats an error page.
    """
    if not question.strip():
        return []
    rows = (
        await session.exec(
            select(ChannelKbChunk).where(ChannelKbChunk.channel_id == channel_id)
        )
    ).all()
    if not rows:
        return []

    config = await resolve(session, TASK_EMBEDDING)
    if not config.configured:
        logger.info("Channel %s has indexed chunks but no embedding config", channel_id)
        raise RetrievalUnavailable("Embeddings are not configured.")
    try:
        # One retry on the live path. Not the three that indexing uses — a person
        # is waiting — but this box's ROCm runner demonstrably crashes and comes
        # back within seconds, and a slightly slower answer beats a wrong one.
        query_vector = await kb_retrieval.embed_query(
            question, config, user_id=user_id, retries=1
        )
    except ai_client.AiNotConfigured as exc:
        raise RetrievalUnavailable(str(exc))
    except ai_client.AiProviderError as exc:
        logger.warning("Retrieval failed for channel %s: %s", channel_id, exc)
        raise RetrievalUnavailable(str(exc))

    vectors = [kb_retrieval.decode_vector(row.embedding) for row in rows]
    scored = kb_retrieval.rank(query_vector, vectors)
    passages: list[Passage] = []
    for hit in scored[:top_k]:
        if hit.score < MIN_SCORE:
            break
        row = rows[hit.index]
        passages.append(
            Passage(
                source=row.file_path,
                title=row.file_title,
                heading=row.heading,
                text=row.content,
                score=hit.score,
            )
        )
    return passages


async def build_resource_context(
    session: AsyncSession,
    resources: list[ChannelResource],
) -> tuple[list[str], list[tuple[str, str]]]:
    """(resource lines, knowledge excerpts) for everything pinned to a channel.

    The knowledge list is `(citation, text)` — the same shape the assistant has
    always taken, so retrieval slots in beside whole files without changing the
    prompt builder.
    """
    lines: list[str] = []
    knowledge: list[tuple[str, str]] = []
    whole_files = 0

    for row in resources:
        if row.kind == "note":
            lines.append(f"- {row.label} (pasted note): {row.body}")
        elif row.kind == "kb":
            lines.append(f"- {row.label} (knowledge base file: {row.ref})")
            if whole_files < MAX_WHOLE_KB_FILES:
                try:
                    text = await run_in_threadpool(knowledge_service.read_file, row.ref)
                except (ValueError, FileNotFoundError, OSError):
                    continue  # a missing mount costs context, never the answer
                knowledge.append((row.ref or row.label, text))
                whole_files += 1
        elif row.kind == "kb_branch":
            state = row.index_state or "pending"
            detail = (
                f"{row.index_chunks} passages" if state == "ready" and row.index_chunks
                else state
            )
            # Named even when empty: "the assistant never saw that folder" has
            # to be visible in the answer's own context, not only in the panel.
            lines.append(
                f"- {row.label} (knowledge base branch, searched for each "
                f"question; {detail})"
            )
        elif row.kind == "link":
            # The honest sentence (D147). The ERP cannot read a OneDrive link,
            # and a model told only "here is a link" invents what is behind it.
            lines.append(
                f"- {row.label} (external link, contents NOT readable by you: "
                f"{row.ref})"
            )
        elif row.kind == "mail":
            snapshot = await _mail_snapshot(session, row.entity_id)
            if snapshot:
                knowledge.append((f"Mail: {row.label}", snapshot))
                lines.append(f"- {row.label} (mail #{row.entity_id}, quoted below)")
            else:
                lines.append(f"- {row.label} (mail #{row.entity_id}, not readable)")
        else:
            snapshot = await _entity_snapshot(session, row.entity_type, row.entity_id)
            if snapshot:
                lines.append(f"- {row.label} ({row.entity_type} #{row.entity_id}): {snapshot}")
            else:
                lines.append(
                    f"- {row.label} ({row.entity_type} #{row.entity_id}, no longer exists)"
                )
    return lines, knowledge


async def tenant_name(session: AsyncSession, tenant_id: Optional[int]) -> str:
    if not tenant_id:
        return "both companies"
    tenant = await session.get(Tenant, tenant_id)
    return tenant.display_name if tenant else "both companies"
