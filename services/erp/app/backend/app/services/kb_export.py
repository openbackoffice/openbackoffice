"""
ERP -> Knowledge-Base export (Session 19, D100/D101/D104).

the operator’s requirement: "Alles im crm/erp/os gepflegte sind firmen-informationen,
die in die wissensdatenbank reinsollen, damit die firmenübergreifende themensuche
aus dem system wirklich kraftvoll ist."

Where it writes, and why it is not a second writer on one corpus: the KB already
has a drop-zone for new sources. `knowledge/README.md` describes the loop as
"Neue Quelle in raw/ kippen -> Agent liest, integriert in wiki/, setzt
Backlinks". So the ERP writes ONE folder inside raw/ and never touches wiki/;
`the bot-wiki-compile.py` remains the only writer of the compiled corpus. Two
owners, no overlap.

What stays out, deliberately:
  * Class-4 staff data (personnel files, bank and ID details, payroll) — the
    rule in CLAUDE.md section 4, unchanged by this session.
  * Mails from PERSONAL mailboxes (`mails.owner_user_id` set) — D94 promised
    those stay private, and the knowledge base is read by every KB-holder and by
    the bot's compile.
  * Tasks marked `visibility='private'`.
  * Anything at all when KB_EXPORT_PATH is empty, which is the default. An
    export target has to be chosen on purpose (on staging it is a sandbox
    outside ~/knowledge until go-live, D105).

Failure is never allowed to break the write that triggered it: every caller goes
through the *_safe wrappers, which log and move on. A note that saved but did not
reach the KB is a stale document; a note that failed to save because a bind-mount
was missing is a lost note.
"""
import logging
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi.concurrency import run_in_threadpool
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.models.company import Company
from app.models.crm_note import CrmNote, note_author_name
from app.models.mail import Mail
from app.models.mail_contact_link import MailContactLink
from app.models.person import Person
from app.models.relationship import Relationship
from app.models.tag import ContactTag, Tag
from app.models.task import Task
from app.models.tenant import Tenant
from app.models.user import User

logger = logging.getLogger(__name__)

# Prefix on every exported filename. It is also the wikilink target other
# exported files use, so it has to be unique within the whole corpus — a bare
# "daniel-a colleague.md" would collide with a scanned document of the same name and
# silently steal its backlinks.
FILE_PREFIX = "erp"

# Caps. Both are announced in the document itself rather than applied silently:
# a reader (human or LLM) must be able to tell a short history from a truncated
# one.
MAX_MAILS = 20
MAX_MAIL_BODY_CHARS = 2000


def is_enabled() -> bool:
    return bool(settings.kb_export_path)


def _root() -> Path:
    return Path(settings.kb_export_path)


def _slug(text: str) -> str:
    """ASCII kebab-case, per the corpus filename convention in meta/index.md."""
    normalised = unicodedata.normalize("NFKD", text)
    ascii_text = normalised.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", ascii_text).strip("-").lower()
    return slug[:60] or "unnamed"


def _stem(target_type: str, target_id: int, name: str) -> str:
    return f"{FILE_PREFIX}-{target_type}-{target_id}-{_slug(name)}"


def _fmt_date(value: Optional[datetime]) -> str:
    return value.strftime("%Y-%m-%d") if value else "unknown date"


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def _remove_existing(target_type: str, target_id: int) -> None:
    """Drop every file for this contact — the slug changes when a name changes."""
    root = _root()
    if not root.exists():
        return
    for stale in root.glob(f"{FILE_PREFIX}-{target_type}-{target_id}-*.md"):
        try:
            stale.unlink()
        except OSError:  # pragma: no cover — race with another export
            pass


# ── Rendering ────────────────────────────────────────────────────────────────


def _render_contact(
    *,
    target_type: str,
    target_id: int,
    title: str,
    tenant_name: str,
    facts: list[tuple[str, str]],
    archived: bool,
    relationships: list[str],
    notes: list[tuple[str, str, str]],       # (date, author, content)
    follow_ups: list[tuple[str, str]],       # (due date, title)
    mails: list[tuple[str, str, str, str]],  # (date, subject, participants, body)
    mail_total: int,
    generated_on: str,
) -> str:
    """One contact as a Markdown article.

    Follows the conventions the corpus documents in `meta/index.md`: an H1 on the
    first line, `[[wikilinks]]` for cross-references, a sources section at the
    end and a "Stand" date. English throughout, like every other document this
    system generates (invoices, contracts, receipts).
    """
    lines: list[str] = [f"# {title}", ""]
    kind = "Person" if target_type == "person" else "Company"
    header = f"{kind} · {tenant_name}"
    if archived:
        header += " · archived"
    lines += [header, ""]

    for label, value in facts:
        lines.append(f"- {label}: {value}")
    if facts:
        lines.append("")

    if relationships:
        lines += ["## Relationships", ""]
        lines += [f"- {r}" for r in relationships]
        lines.append("")

    if notes:
        lines += ["## Notes", ""]
        for date_str, author, content in notes:
            lines += [f"### {date_str} — {author}", "", content.strip(), ""]

    if follow_ups:
        lines += ["## Open follow-ups", ""]
        lines += [f"- {due} — {task_title}" for due, task_title in follow_ups]
        lines.append("")

    if mails:
        lines += ["## Email", ""]
        if mail_total > len(mails):
            lines += [
                f"The {len(mails)} most recent of {mail_total} linked messages "
                "from the shared company mailboxes. Personal mailboxes are not "
                "exported.",
                "",
            ]
        for date_str, subject, participants, body in mails:
            lines += [f"### {date_str} — {subject}", "", participants, ""]
            if body:
                lines += [body.strip(), ""]

    lines += [
        "## Sources",
        "",
        f"OpenBackoffice, {kind.lower()} record #{target_id}. "
        f"Exported automatically, do not edit by hand. Stand: {generated_on}.",
        "",
    ]
    return "\n".join(lines)


def _render_readme(generated_on: str) -> str:
    """Explains the folder to whoever opens it next — human, agent or compile run."""
    return "\n".join([
        "# ERP records",
        "",
        "Machine-written export from OpenBackoffice (the ERP). One file per CRM",
        "contact: master data, relationships, notes, open follow-ups and the mail",
        "history from the SHARED company mailboxes.",
        "",
        "- Written by the ERP on every save, never edited by hand. Anything typed",
        "  in here is lost on the next export.",
        "- Files cross-reference each other with `[[erp-person-<id>-<name>]]` and",
        "  `[[erp-company-<id>-<name>]]` targets.",
        "- `_catalog.md` lists the knowledge topics as the ERP currently sees",
        "  them, including the assignments made by hand in the ERP.",
        "",
        "Deliberately NOT here: personnel files, bank and ID details, payroll,",
        "mails from personal mailboxes, and tasks marked private.",
        "",
        f"Stand: {generated_on}.",
        "",
    ])


def _render_catalog(topics: list, generated_on: str) -> str:
    """The topic catalogue (D102) — the ERP's view of how the corpus is filed.

    This is the piece the Cerebras write-ups call a catalog: a compact map of
    which topic answers what, so a later agent can pick a source before reading
    anything. It is generated from the same derivation the KB screen shows,
    including every manual assignment.
    """
    lines = [
        "# Knowledge topics",
        "",
        "How OpenBackoffice currently files the knowledge base. Topics come",
        "from `wiki/00_Topic_Index.md` where it names a file, from the folder",
        "path otherwise, and from a manual assignment in the ERP where somebody",
        "overruled both.",
        "",
    ]
    for topic in topics:
        companies = ", ".join(topic.tenants) if topic.tenants else "both / unfiled"
        source = "curated" if topic.curated else "derived from folders"
        lines.append(
            f"- **{topic.topic}** — {topic.file_count} files, {companies} ({source})"
        )
    lines += ["", f"Stand: {generated_on}.", ""]
    return "\n".join(lines)


# ── Data gathering ───────────────────────────────────────────────────────────


async def _gather_tags(session: AsyncSession, target_type: str, target_id: int) -> list[str]:
    rows = await session.exec(
        select(Tag.name)
        .join(ContactTag, ContactTag.tag_id == Tag.id)
        .where(ContactTag.target_type == target_type, ContactTag.target_id == target_id)
    )
    return sorted(rows.all())


async def _gather_notes(
    session: AsyncSession, target_type: str, target_id: int
) -> list[tuple[str, str, str]]:
    rows = await session.exec(
        select(CrmNote)
        .where(CrmNote.target_type == target_type, CrmNote.target_id == target_id)
        .order_by(CrmNote.created_at.desc())
    )
    notes = []
    for note in rows.all():
        notes.append((_fmt_date(note.created_at), await note_author_name(session, note), note.content))
    return notes


async def _gather_follow_ups(
    session: AsyncSession, target_type: str, target_id: int
) -> list[tuple[str, str]]:
    """Open tasks hanging off this contact. Private ones stay out (D104)."""
    rows = await session.exec(
        select(Task).where(
            Task.contact_type == target_type,
            Task.contact_id == target_id,
            Task.completed_at == None,  # noqa: E711
            Task.visibility != "private",
        )
    )
    # Undated tasks last; never compare None against a datetime.
    tasks = sorted(rows.all(), key=lambda t: (t.due_date is None, t.due_date or datetime.max))
    return [(_fmt_date(t.due_date) if t.due_date else "no due date", t.title) for t in tasks]


async def _gather_mails(
    session: AsyncSession, target_type: str, target_id: int
) -> tuple[list[tuple[str, str, str, str]], int]:
    """Linked mails from SHARED mailboxes only — `owner_user_id IS NULL` (D94)."""
    condition = (
        MailContactLink.person_id == target_id
        if target_type == "person"
        else MailContactLink.company_id == target_id
    )
    rows = await session.exec(
        select(Mail)
        .join(MailContactLink, MailContactLink.mail_id == Mail.id)
        .where(
            condition,
            Mail.owner_user_id == None,  # noqa: E711 — personal mailboxes never exported
            Mail.soft_deleted == False,  # noqa: E712
        )
        .order_by(Mail.received_at.desc())
    )
    # A mail can carry more than one link row to the same contact (exact address
    # plus domain fallback), so de-duplicate by id rather than trusting the join.
    by_id: dict[int, Mail] = {}
    for mail in rows.all():
        by_id.setdefault(mail.id, mail)
    mails = list(by_id.values())
    rendered = []
    for mail in mails[:MAX_MAILS]:
        participants = f"From: {mail.from_addr}"
        if mail.to_addrs:
            participants += f" · To: {', '.join(str(a) for a in mail.to_addrs)}"
        body = (mail.body_text or "").strip()
        if len(body) > MAX_MAIL_BODY_CHARS:
            body = body[:MAX_MAIL_BODY_CHARS] + "\n\n[truncated]"
        rendered.append((
            _fmt_date(mail.received_at),
            mail.subject or "(no subject)",
            participants,
            body,
        ))
    return rendered, len(mails)


async def _tenant_name(session: AsyncSession, tenant_id: int) -> str:
    tenant = await session.get(Tenant, tenant_id)
    return tenant.display_name if tenant else "Unknown company"


async def _person_payload(session: AsyncSession, person: Person) -> dict:
    facts: list[tuple[str, str]] = []
    if person.primary_email:
        facts.append(("Email", person.primary_email))
    if person.secondary_email:
        facts.append(("Email (secondary)", person.secondary_email))
    if person.phone:
        facts.append(("Phone", person.phone))
    if person.phone_secondary:
        facts.append(("Phone (secondary)", person.phone_secondary))
    if person.address:
        facts.append(("Address", person.address.replace("\n", ", ")))
    if person.birthday:
        facts.append(("Birthday", person.birthday.isoformat()))
    tags = await _gather_tags(session, "person", person.id)
    if tags:
        facts.append(("Tags", ", ".join(tags)))

    rows = await session.exec(
        select(Relationship).where(Relationship.person_id == person.id)
    )
    relationships = []
    for rel in rows.all():
        company = await session.get(Company, rel.company_id)
        if not company:
            continue
        role = rel.role or "linked"
        target = _stem("company", company.id, company.name)
        relationships.append(f"{role} at [[{target}]] ({company.name})")

    return {
        "title": f"{person.first_name} {person.last_name}".strip(),
        "tenant_id": person.tenant_id,
        "facts": facts,
        "archived": person.is_archived,
        "relationships": relationships,
    }


async def _company_payload(session: AsyncSession, company: Company) -> dict:
    facts: list[tuple[str, str]] = []
    if company.industry:
        facts.append(("Industry", company.industry))
    if company.primary_email:
        facts.append(("Email", company.primary_email))
    if company.phone:
        facts.append(("Phone", company.phone))
    if company.website:
        facts.append(("Website", company.website))
    if company.primary_address:
        facts.append(("Address", company.primary_address.replace("\n", ", ")))
    if company.registration:
        facts.append(("Registration", company.registration))
    if company.vat_number:
        facts.append(("VAT number", company.vat_number))
    tags = await _gather_tags(session, "company", company.id)
    if tags:
        facts.append(("Tags", ", ".join(tags)))

    rows = await session.exec(
        select(Relationship).where(Relationship.company_id == company.id)
    )
    relationships = []
    for rel in rows.all():
        person = await session.get(Person, rel.person_id)
        if not person:
            continue
        name = f"{person.first_name} {person.last_name}".strip()
        role = rel.role or "linked"
        target = _stem("person", person.id, name)
        relationships.append(f"{name} — {role} ([[{target}]])")

    return {
        "title": company.name,
        "tenant_id": company.tenant_id,
        "facts": facts,
        "archived": company.status == "archived",
        "relationships": relationships,
    }


# ── Public API ───────────────────────────────────────────────────────────────


async def export_contact(session: AsyncSession, target_type: str, target_id: int) -> Optional[str]:
    """Write (or rewrite) one contact's file. Returns the path, or None if off."""
    if not is_enabled():
        return None
    if target_type == "person":
        entity = await session.get(Person, target_id)
        payload = await _person_payload(session, entity) if entity else None
    else:
        entity = await session.get(Company, target_id)
        payload = await _company_payload(session, entity) if entity else None
    if payload is None:
        await run_in_threadpool(_remove_existing, target_type, target_id)
        return None

    notes = await _gather_notes(session, target_type, target_id)
    follow_ups = await _gather_follow_ups(session, target_type, target_id)
    mails, mail_total = await _gather_mails(session, target_type, target_id)
    tenant_name = await _tenant_name(session, payload["tenant_id"])
    generated_on = datetime.utcnow().strftime("%Y-%m-%d")

    content = _render_contact(
        target_type=target_type,
        target_id=target_id,
        title=payload["title"],
        tenant_name=tenant_name,
        facts=payload["facts"],
        archived=payload["archived"],
        relationships=payload["relationships"],
        notes=notes,
        follow_ups=follow_ups,
        mails=mails,
        mail_total=mail_total,
        generated_on=generated_on,
    )
    stem = _stem(target_type, target_id, payload["title"])
    path = _root() / f"{stem}.md"

    def _write_contact() -> None:
        _remove_existing(target_type, target_id)  # the name may have changed
        _write(path, content)

    await run_in_threadpool(_write_contact)
    return str(path)


async def remove_contact(target_type: str, target_id: int) -> None:
    if not is_enabled():
        return
    await run_in_threadpool(_remove_existing, target_type, target_id)


async def export_contact_safe(session: AsyncSession, target_type: str, target_id: int) -> None:
    """Best-effort: a broken mount must never fail the write that triggered it."""
    if not is_enabled():
        return
    try:
        await export_contact(session, target_type, target_id)
    except Exception:  # noqa: BLE001 — deliberately broad, this is a side channel
        logger.warning("KB export failed for %s %s", target_type, target_id, exc_info=True)


async def remove_contact_safe(target_type: str, target_id: int) -> None:
    if not is_enabled():
        return
    try:
        await remove_contact(target_type, target_id)
    except Exception:  # noqa: BLE001
        logger.warning("KB export cleanup failed for %s %s", target_type, target_id, exc_info=True)


async def export_all(session: AsyncSession, topics: Optional[list] = None) -> dict:
    """Rewrite the whole folder: README, catalogue and every contact.

    Used by the manual run in Settings and by tests. Contacts that vanished from
    the CRM while the export was disabled are removed here, which is what makes
    this the repair tool for a folder that drifted.
    """
    if not is_enabled():
        return {"enabled": False, "written": 0, "removed": 0}

    generated_on = datetime.utcnow().strftime("%Y-%m-%d")
    written = 0
    keep: set[str] = set()

    persons = (await session.exec(select(Person))).all()
    companies = (await session.exec(select(Company))).all()
    for person in persons:
        await export_contact(session, "person", person.id)
        keep.add(_stem("person", person.id, f"{person.first_name} {person.last_name}".strip()))
        written += 1
    for company in companies:
        await export_contact(session, "company", company.id)
        keep.add(_stem("company", company.id, company.name))
        written += 1

    def _write_meta_and_prune() -> int:
        root = _root()
        _write(root / "README.md", _render_readme(generated_on))
        if topics is not None:
            _write(root / "_catalog.md", _render_catalog(topics, generated_on))
        removed = 0
        for existing in root.glob(f"{FILE_PREFIX}-*.md"):
            if existing.stem not in keep:
                try:
                    existing.unlink()
                    removed += 1
                except OSError:  # pragma: no cover
                    pass
        return removed

    removed = await run_in_threadpool(_write_meta_and_prune)
    return {"enabled": True, "written": written, "removed": removed}


def status() -> dict:
    """What the UI shows in Settings: is it on, where does it point, does it work."""
    if not is_enabled():
        return {"enabled": False, "path": None, "writable": False, "file_count": 0}
    root = _root()
    exists = root.exists()
    writable = False
    if exists:
        probe = root / ".write-probe"
        try:
            probe.write_text("", encoding="utf-8")
            probe.unlink()
            writable = True
        except OSError:
            writable = False
    return {
        "enabled": True,
        "path": str(root),
        "writable": writable,
        "file_count": len(list(root.glob("*.md"))) if exists else 0,
    }
