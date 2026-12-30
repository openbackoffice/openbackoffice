from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.models.person import Person
from app.models.company import Company
from app.models.kb_link import KbLink
from app.models.kb_topic_override import KbTopicOverride
from app.models.tenant import Tenant
from app.models.user import User
from app.api.v1.deps import Permissions, current_user, user_permissions
from app.services import kb_export
from app.services import kb_structure as structure
from app.services.knowledge import (
    knowledge_service,
    FileRef,
    FolderRef,
    LinkRef,
    SearchHit,
    TopicRef,
    _is_allowed,
    _path_title,
)

router = APIRouter(prefix="/kb", tags=["knowledge"])


# ── Tenant context ────────────────────────────────────────────────────────────
# Files carry a COMPANY SLUG derived from their folder (D103), while the rights
# axis speaks in tenant IDs. The two are joined here, once per request, and the
# result is handed to the service — which stays free of DB access so it can keep
# running in a threadpool.
#
# The two axes do different jobs and must not be collapsed (CLAUDE.md section 4):
#   allowed_slugs  which companies this user may see AT ALL — a filter
#   active_slug    which company they are working in right now — ordering only


async def tenant_context(
    session: AsyncSession, user: User, perms: Permissions
) -> tuple[frozenset[str], Optional[str]]:
    """Public (no leading underscore) since Session 22-C: the channel branch
    picker applies the same two axes, and a second copy of this rule is exactly
    how the two would drift apart."""
    tenants = (await session.exec(select(Tenant))).all()
    # ID-2: which folder means which company comes from these same rows. Pushed
    # BEFORE `allowed` is handed out, so the filter it feeds never runs on a
    # map older than the companies it filters by.
    knowledge_service.apply_tenant_folders(structure.tenant_folders([
        (
            t.name, t.display_name, t.legal_name,
            (t.settings or {}).get(structure.KB_FOLDER_ALIASES_SETTINGS_KEY),
        )
        for t in tenants
    ]))
    by_id = {t.id: t.name for t in tenants}
    allowed = frozenset(by_id[tid] for tid in perms.tenant_ids if tid in by_id)
    active = by_id.get(user.default_tenant_id) if user.default_tenant_id else None
    return allowed, active


async def sync_topic_overrides(session: AsyncSession) -> None:
    """Push the manual topic assignments into the (DB-free) knowledge service.

    One small query on a table that holds corrections only; the service compares
    and re-derives nothing when nothing changed.
    """
    rows = await session.exec(select(KbTopicOverride))
    knowledge_service.apply_overrides({r.kb_path: r.topic for r in rows.all()})


class PassageOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    title: str
    text: str
    score: float


class KbLinkCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_type: Literal["person", "company"]
    target_id: int
    kb_path: str


async def _require_target_exists(
    target_type: str, target_id: int, session: AsyncSession
) -> None:
    """404 unless the link target exists.

    No tenant comparison: CRM is a documented cross-tenant module
    (decision 2026-07-10, Optimierungsrunde CRM) — all users see all contacts,
    so KB links follow the contact, not the viewer's active tenant.
    """
    model = Person if target_type == "person" else Company
    entity = await session.get(model, target_id)
    if not entity:
        raise HTTPException(404, f"{target_type.capitalize()} not found")


class KbLinkOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    target_type: str
    target_id: int
    kb_path: str
    title: str
    source: str


class KbStatusOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connected: bool


class KbFileOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    title: str
    content: str
    meta: Optional[FileRef] = None
    links: list[LinkRef] = []
    backlinks: list[FileRef] = []


class TopicAssignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kb_path: str
    #: Empty or null puts the file back on the derived topic (index, then folder).
    topic: Optional[str] = PydField(default=None, max_length=120)


class KbExportStatusOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    path: Optional[str]
    writable: bool
    file_count: int


class KbExportRunOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    written: int
    removed: int


@router.get("/status", response_model=KbStatusOut)
async def kb_status(_: User = Depends(current_user)):
    # is_connected() only stats the mount root — no threadpool needed.
    return KbStatusOut(connected=knowledge_service.is_connected())


@router.get("/topics", response_model=list[TopicRef])
async def list_topics(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Every topic with at least one visible file (D102).

    A topic comes from the generated `wiki/00_Topic_Index.md` where it names a
    file, from the folder path otherwise, and from a manual assignment where
    somebody overruled both.
    """
    await sync_topic_overrides(session)
    allowed, _active = await tenant_context(session, user, perms)
    return await run_in_threadpool(knowledge_service.topics, allowed_tenants=allowed)


@router.get("/folders", response_model=list[FolderRef])
async def list_folders(
    tenant: Optional[str] = Query(default=None, description="tenants.name"),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The corpus as a folder tree — the reader's second axis (Session KB-N).

    No `sync_topic_overrides()` here, unlike `/topics` above, and that is
    deliberate rather than forgotten: a folder hangs off no topic assignment, so
    copying that line would cost one query per page load and couple the tree to
    a table it has nothing to do with.

    This is also the first endpoint that spells the COMPANY FOLDER NAMES out
    loud — `derive_folder_topic` throws them away, a tree cannot. The rights
    axis carries it unchanged: `_visible` filters the files, and a folder with
    no visible file is never built in the first place.
    """
    allowed, _active = await tenant_context(session, user, perms)
    return await run_in_threadpool(
        knowledge_service.folder_tree, tenant=tenant, allowed_tenants=allowed
    )


@router.get("/search", response_model=list[SearchHit])
async def search_kb(
    q: str = Query(min_length=2),
    topic: Optional[str] = Query(default=None, description="topic slug"),
    folder: Optional[str] = Query(default=None, description="folder path from /kb/folders"),
    tenant: Optional[str] = Query(default=None, description="tenants.name"),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await sync_topic_overrides(session)
    allowed, active = await tenant_context(session, user, perms)
    # Blocking disk walk/reads → offload so it never stalls the event loop.
    return await run_in_threadpool(
        knowledge_service.search,
        q,
        tenant,
        topic=topic,
        folder=folder,
        allowed_tenants=allowed,
        active_tenant=active,
    )


@router.get("/passages", response_model=list[PassageOut])
async def kb_passages(
    q: str = Query(min_length=1, max_length=500, description="the words that pick the documents"),
    about: str = Query(default="", max_length=1000, description="the whole question, to pick the passage"),
    path: Optional[str] = Query(default=None, description="only this file"),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The passages that answer a question, by relevance (LEARN-1). For the
    assistant, which reads instead of opening a file; people have /search."""
    allowed, active = await tenant_context(session, user, perms)
    try:
        found = await run_in_threadpool(
            knowledge_service.passages, q, about, path=path, allowed_tenants=allowed, active_tenant=active,
        )
    except FileNotFoundError:
        raise HTTPException(404, "KB file not found")
    return [PassageOut(path=p.path, title=p.title, text=p.text, score=p.score) for p in found]


@router.get("/files", response_model=list[FileRef])
async def list_kb_files(
    query: Optional[str] = Query(default=None),
    topic: Optional[str] = Query(default=None, description="topic slug"),
    folder: Optional[str] = Query(default=None, description="folder path from /kb/folders"),
    tenant: Optional[str] = Query(default=None, description="tenants.name"),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await sync_topic_overrides(session)
    allowed, active = await tenant_context(session, user, perms)
    return await run_in_threadpool(
        knowledge_service.list_files,
        tenant,
        query,
        topic=topic,
        folder=folder,
        allowed_tenants=allowed,
        active_tenant=active,
    )


@router.get("/file", response_model=KbFileOut)
async def read_kb_file(
    path: str = Query(..., description="Whitelisted KB path, e.g. wiki/company/acme.md"),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Raw Markdown of a whitelisted KB file, plus its place in the structure.

    `links` are the file's own [[wikilinks]] resolved against the index (D106) —
    an entry without a path is a link the corpus makes to something that is not
    there, which is worth showing as plain text rather than hiding.
    """
    await sync_topic_overrides(session)
    allowed, _active = await tenant_context(session, user, perms)
    try:
        content, meta, links, backlinks = await run_in_threadpool(
            knowledge_service.file_detail, path, allowed_tenants=allowed
        )
    except ValueError:
        # Outside the public whitelist (e.g. a private topics/ path)
        raise HTTPException(400, f"Path '{path}' is outside the public knowledge whitelist")
    except FileNotFoundError:
        raise HTTPException(404, "KB file not found")
    return KbFileOut(
        path=path,
        title=meta.title if meta else _path_title(path),
        content=content,
        meta=meta,
        links=links,
        backlinks=backlinks,
    )


@router.put("/topics/assign", response_model=FileRef)
async def assign_topic(
    body: TopicAssignIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Move a file to another topic by hand — the "lernend" half of D102.

    The topic may be one that exists nowhere yet; that is how a new topic is
    born. Passing no topic drops the override and the file falls back to its
    derived one. PUT, so it needs `knowledge: manage`.
    """
    if not _is_allowed(body.kb_path):
        raise HTTPException(400, f"Path '{body.kb_path}' is outside the public knowledge whitelist")
    allowed, active = await tenant_context(session, user, perms)
    try:
        await run_in_threadpool(knowledge_service.read_file, body.kb_path)
    except FileNotFoundError:
        raise HTTPException(404, "KB file not found")

    existing = (await session.exec(
        select(KbTopicOverride).where(KbTopicOverride.kb_path == body.kb_path)
    )).first()
    topic = (body.topic or "").strip()
    if topic:
        if existing:
            existing.topic = topic
            existing.assigned_by_id = user.id
            session.add(existing)
        else:
            session.add(KbTopicOverride(
                kb_path=body.kb_path, topic=topic, assigned_by_id=user.id,
            ))
    elif existing:
        await session.delete(existing)
    await session.commit()

    await sync_topic_overrides(session)
    files = await run_in_threadpool(
        knowledge_service.list_files,
        None,
        None,
        allowed_tenants=allowed,
        active_tenant=active,
    )
    for ref in files:
        if ref.path == body.kb_path:
            return ref
    raise HTTPException(404, "KB file not found")


@router.get("/export/status", response_model=KbExportStatusOut)
async def export_status(_: User = Depends(current_user)):
    """Where the ERP writes its own records into the KB, and whether it can.

    Empty by default: the target is chosen on purpose, and on staging it points
    at a sandbox outside ~/knowledge until the go-live cutover (D105).
    """
    return KbExportStatusOut(**await run_in_threadpool(kb_export.status))


@router.post("/export/run", response_model=KbExportRunOut)
async def export_run(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Rewrite the whole export folder — repair tool for a folder that drifted
    (export switched off for a while, files edited by hand, a failed write).

    Every save already keeps it current (D101); this is the catch-up, and it is
    the only thing that rewrites the topic catalogue.
    """
    await sync_topic_overrides(session)
    allowed, _active = await tenant_context(session, user, perms)
    topics = await run_in_threadpool(knowledge_service.topics, allowed_tenants=allowed)
    result = await kb_export.export_all(session, topics=topics)
    return KbExportRunOut(**result)


@router.get("/auto-match", response_model=list[FileRef])
async def auto_match(
    entity_type: str = Query(..., pattern="^(person|company)$"),
    entity_id: int = Query(...),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    if entity_type == "person":
        entity = await session.get(Person, entity_id)
        if not entity:
            raise HTTPException(404, "Person not found")
        name = f"{entity.first_name} {entity.last_name}"
        domain = entity.primary_email.split("@")[1] if entity.primary_email and "@" in entity.primary_email else None
    else:
        entity = await session.get(Company, entity_id)
        if not entity:
            raise HTTPException(404, "Company not found")
        name = entity.name
        domain = entity.primary_email.split("@")[1] if entity.primary_email and "@" in entity.primary_email else None
    await sync_topic_overrides(session)
    allowed, active = await tenant_context(session, user, perms)
    return await run_in_threadpool(
        knowledge_service.auto_match,
        name=name,
        email_domain=domain,
        allowed_tenants=allowed,
        active_tenant=active,
    )


@router.get("/links", response_model=list[KbLinkOut])
async def get_kb_links(
    target_type: str = Query(..., pattern="^(person|company)$"),
    target_id: int = Query(...),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    await _require_target_exists(target_type, target_id, session)
    result = await session.exec(
        select(KbLink).where(
            KbLink.target_type == target_type,
            KbLink.target_id == target_id,
        )
    )
    links = result.all()
    return [
        KbLinkOut(
            id=lnk.id,
            target_type=lnk.target_type,
            target_id=lnk.target_id,
            kb_path=lnk.kb_path,
            title=lnk.kb_path.split("/")[-1].replace("-", " ").replace("_", " ").title(),
            source=lnk.source,
        )
        for lnk in links
    ]


@router.post("/links/manual", response_model=KbLinkOut, status_code=201)
async def create_kb_link(
    body: KbLinkCreate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    # Validate path is within whitelist before saving
    if not _is_allowed(body.kb_path):
        raise HTTPException(400, f"Path '{body.kb_path}' is outside the public knowledge whitelist")
    await _require_target_exists(body.target_type, body.target_id, session)
    # Avoid duplicates
    existing = await session.exec(
        select(KbLink).where(
            KbLink.target_type == body.target_type,
            KbLink.target_id == body.target_id,
            KbLink.kb_path == body.kb_path,
        )
    )
    if existing.first():
        raise HTTPException(409, "Link already exists")
    link = KbLink(
        target_type=body.target_type,
        target_id=body.target_id,
        kb_path=body.kb_path,
        source="manual",
        created_by_id=user.id,
    )
    session.add(link)
    await session.commit()
    await session.refresh(link)
    return KbLinkOut(
        id=link.id,
        target_type=link.target_type,
        target_id=link.target_id,
        kb_path=link.kb_path,
        title=link.kb_path.split("/")[-1].replace("-", " ").replace("_", " ").title(),
        source=link.source,
    )


@router.delete("/links/{link_id}", status_code=204)
async def delete_kb_link(
    link_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    link = await session.get(KbLink, link_id)
    if not link:
        raise HTTPException(404, "Link not found")
    await session.delete(link)
    await session.commit()
