"""
Checklist templates + item completion.

Templates are configuration (which steps, at which offsets around a stay).
Mutations were admin-only in session 5; opened to ALL users in the test round
2026-07-23 (#31, the operator: "die sollen auch checklisten verwalten können") —
a colleague/a colleague maintain lists too. Completion was always open to everyone:
that is the point of shared completion ("wer ihn zuerst erledigt deaktiviert
den Todo auch bei den anderen"). First completer wins; a repeated tick is a
no-op that keeps the original completer.
"""
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import or_, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed,
    current_user,
    tenant_scope,
    user_permissions,
)
from app.core.database import get_session
from app.models.checklist import (
    CHECKLIST_ANCHORS,
    CHECKLIST_ITEM_KINDS,
    CHECKLIST_TEMPLATE_KINDS,
    ChecklistItem,
    ChecklistTemplate,
    ChecklistTemplateItem,
)
from app.models.property import Property
from app.models.user import User
from app.services import booking_checklists, property_tree
from app.api.v1.properties import ChecklistItemOut, checklist_items_out

router = APIRouter(prefix="/checklists", tags=["checklists"])


# ── Schemas ──────────────────────────────────────────────────────

class TemplateItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = PydField(min_length=1)
    kind: str = "generic"
    anchor: Optional[str] = None             # None = undated item
    offset_days: int = 0
    sort_order: int = 0


class TemplateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = PydField(min_length=1)
    property_id: Optional[int] = None        # None = default for all properties
    # "booking" flows instantiate per stay; "standalone" lists (maintenance,
    # amenities) run as rounds — see CHECKLIST_TEMPLATE_KINDS.
    kind: str = "booking"
    recurrence_months: Optional[int] = PydField(default=None, ge=1)
    items: list[TemplateItemIn] = []


class TemplateItemOut(TemplateItemIn):
    id: int


class TemplateOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    property_id: Optional[int]
    name: str
    kind: str
    recurrence_months: Optional[int]
    items: list[TemplateItemOut]


class ItemPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    completed: Optional[bool] = None
    title: Optional[str] = PydField(default=None, min_length=1)
    due_date: Optional[date] = None
    sort_order: Optional[int] = None


# ── Helpers ──────────────────────────────────────────────────────

def _validate_template_items(items: list[TemplateItemIn]) -> None:
    for item in items:
        if item.kind not in CHECKLIST_ITEM_KINDS:
            raise HTTPException(
                422, f"kind must be one of: {', '.join(CHECKLIST_ITEM_KINDS)}"
            )
        if item.anchor is not None and item.anchor not in CHECKLIST_ANCHORS:
            raise HTTPException(
                422, f"anchor must be one of: {', '.join(CHECKLIST_ANCHORS)} (or null)"
            )


def _validate_template_kind(body: TemplateIn) -> None:
    if body.kind not in CHECKLIST_TEMPLATE_KINDS:
        raise HTTPException(
            422, f"kind must be one of: {', '.join(CHECKLIST_TEMPLATE_KINDS)}"
        )
    if body.recurrence_months is not None and body.kind != "standalone":
        raise HTTPException(422, "recurrence_months only applies to standalone lists")
    # A standalone list has no stay to anchor to.
    if body.kind == "standalone" and any(i.anchor for i in body.items):
        raise HTTPException(422, "standalone list items cannot carry check-in/out anchors")


async def _template_out(session: AsyncSession, template: ChecklistTemplate) -> TemplateOut:
    items = (await session.exec(
        select(ChecklistTemplateItem)
        .where(ChecklistTemplateItem.template_id == template.id)
        .order_by(ChecklistTemplateItem.sort_order, ChecklistTemplateItem.id)
    )).all()
    return TemplateOut(
        id=template.id, property_id=template.property_id, name=template.name,
        kind=template.kind, recurrence_months=template.recurrence_months,
        items=[TemplateItemOut(**i.model_dump(exclude={"template_id"})) for i in items],
    )


async def _replace_items(
    session: AsyncSession, template: ChecklistTemplate, items: list[TemplateItemIn]
) -> None:
    """Replace the template's items. Live checklist items keep working: their
    provenance link is nulled in the app layer first (they are instances, not
    views — changing a template never rewrites an already-created checklist)."""
    old_items = (await session.exec(
        select(ChecklistTemplateItem).where(ChecklistTemplateItem.template_id == template.id)
    )).all()
    old_ids = [i.id for i in old_items]
    if old_ids:
        for instance in (await session.exec(
            select(ChecklistItem).where(ChecklistItem.template_item_id.in_(old_ids))  # type: ignore[attr-defined]
        )).all():
            instance.template_item_id = None
            session.add(instance)
        for old in old_items:
            await session.delete(old)
    for item in items:
        session.add(ChecklistTemplateItem(template_id=template.id, **item.model_dump()))


# ── Template routes (literal /templates/seed-defaults before /{id}) ─

@router.get("/templates", response_model=list[TemplateOut])
async def list_templates(
    property_id: Optional[int] = Query(default=None),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    # Property-pinned templates belong to that property's company; templates
    # with property_id NULL are shared configuration for every property and
    # carry no company of their own (Session 12).
    allowed_props = (await session.exec(
        select(Property.id).where(tenant_scope(Property, perms))
    )).all()
    query = select(ChecklistTemplate).where(
        or_(
            ChecklistTemplate.property_id == None,  # noqa: E711
            ChecklistTemplate.property_id.in_(allowed_props or [0]),  # type: ignore[attr-defined]
        )
    )
    if property_id is not None:
        # The picker on a UNIT also offers its BUILDING's templates (Session RS,
        # A.3b) — the same three-stage view the resolvers use. The tenant OR
        # above is untouched: it is a visibility rule, this is a scope filter.
        prop = await session.get(Property, property_id)
        query = query.where(
            ChecklistTemplate.property_id.in_(                    # type: ignore[attr-defined]
                property_tree.template_property_ids(prop) if prop else [property_id]
            )
        )
    templates = (await session.exec(query.order_by(ChecklistTemplate.id))).all()
    return [await _template_out(session, t) for t in templates]


@router.post("/templates/seed-defaults", response_model=TemplateOut)
async def seed_defaults(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Idempotent: the default guest-stay flow (prep -2d fixed by the operator,
    meter reads, cleaning) — created once, edited in place afterwards."""
    template, created = await booking_checklists.seed_default_template(session)
    if created:
        await session.commit()
    return await _template_out(session, template)


@router.post("/templates", response_model=TemplateOut, status_code=201)
async def create_template(
    body: TemplateIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    _validate_template_items(body.items)
    _validate_template_kind(body)
    if body.property_id is not None:
        target = await session.get(Property, body.property_id)
        if not target:
            raise HTTPException(422, "Unknown property")
        assert_tenant_allowed(target.tenant_id, perms)
    template = ChecklistTemplate(
        name=body.name, property_id=body.property_id,
        kind=body.kind, recurrence_months=body.recurrence_months,
    )
    session.add(template)
    await session.flush()
    for item in body.items:
        session.add(ChecklistTemplateItem(template_id=template.id, **item.model_dump()))
    await session.commit()
    return await _template_out(session, template)


@router.put("/templates/{template_id}", response_model=TemplateOut)
async def update_template(
    template_id: int,
    body: TemplateIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    template = await session.get(ChecklistTemplate, template_id)
    if not template:
        raise HTTPException(404, "Template not found")
    if template.property_id is not None:
        # F1: the EXISTING template belongs to its property's company — check it
        # before the new body.property_id below, or a one-company user could
        # edit (or reassign) another company's template.
        current = await session.get(Property, template.property_id)
        if current is None:
            raise HTTPException(404, "Template not found")
        assert_tenant_allowed(current.tenant_id, perms)
    _validate_template_items(body.items)
    _validate_template_kind(body)
    if body.property_id is not None:
        target = await session.get(Property, body.property_id)
        if not target:
            raise HTTPException(422, "Unknown property")
        assert_tenant_allowed(target.tenant_id, perms)
    template.name = body.name
    template.property_id = body.property_id
    template.kind = body.kind
    template.recurrence_months = body.recurrence_months
    template.updated_at = datetime.utcnow()
    session.add(template)
    await _replace_items(session, template, body.items)
    await session.commit()
    return await _template_out(session, template)


@router.delete("/templates/{template_id}", status_code=204)
async def delete_template(
    template_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    template = await session.get(ChecklistTemplate, template_id)
    if not template:
        raise HTTPException(404, "Template not found")
    if template.property_id is not None:
        # F1: a pinned template belongs to its property's company.
        current = await session.get(Property, template.property_id)
        if current is None:
            raise HTTPException(404, "Template not found")
        assert_tenant_allowed(current.tenant_id, perms)
    await _replace_items(session, template, [])   # nulls instance links, drops items
    # No ORM relationships are configured, so the flush has no delete-order
    # topology — force the item deletes out before the parent goes.
    await session.flush()
    await session.delete(template)
    await session.commit()


# ── Item routes (shared completion) ──────────────────────────────

@router.patch("/items/{item_id}", response_model=ChecklistItemOut)
async def patch_item(
    item_id: int,
    body: ItemPatch,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    item = await session.get(ChecklistItem, item_id)
    if not item:
        raise HTTPException(404, "Checklist item not found")
    item_property = await session.get(Property, item.property_id)
    if not item_property:
        raise HTTPException(404, "Checklist item not found")
    assert_tenant_allowed(item_property.tenant_id, perms)

    changes = body.model_dump(exclude_unset=True)
    completed = changes.pop("completed", None)
    for key, value in changes.items():
        setattr(item, key, value)

    if completed is True and item.completed_at is None:
        item.completed_by_user_id = user.id   # first completer wins
        item.completed_by_name = None
        item.completed_at = datetime.utcnow()
    elif completed is False:
        item.completed_by_user_id = None      # reopening is an explicit correction
        item.completed_by_name = None
        item.completed_at = None

    session.add(item)
    await session.commit()
    await session.refresh(item)
    return (await checklist_items_out(session, [item]))[0]


@router.delete("/items/{item_id}", status_code=204)
async def delete_item(
    item_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    item = await session.get(ChecklistItem, item_id)
    if not item:
        raise HTTPException(404, "Checklist item not found")
    item_property = await session.get(Property, item.property_id)
    if not item_property:
        raise HTTPException(404, "Checklist item not found")
    assert_tenant_allowed(item_property.tenant_id, perms)
    await session.delete(item)
    await session.commit()
