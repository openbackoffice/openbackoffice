"""
A unit's inventory list (GS-1) — read, replace as a whole, start from the
Mountain View guide or copy another unit's list.

The printable A4 sheet is rendered by the frontend from GET; there is no PDF
route, because the browser's print dialog already produces the paper and a
second rendering path would be a second layout to keep in step.

Cross-tenant like the rest of rentals; every route goes through the central
`_require_property` gate, and the router is mounted behind the rentals module.
"""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import Permissions, current_user, user_permissions
from app.api.v1.properties import _require_property
from app.core.database import get_session
from app.models.inventory import PropertyInventoryItem
from app.models.user import User
from app.services import rental_templates

router = APIRouter(prefix="/properties/{property_id}/inventory", tags=["inventory"])

#: Generous ceiling; the Mountain View guide has ~80 lines. A runaway paste
#: should fail loudly, not produce a 40-page "sheet".
MAX_ITEMS = 400


class InventoryItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    section: str = PydField(min_length=1, max_length=80)
    name: str = PydField(min_length=1, max_length=160)
    quantity: Optional[str] = PydField(default=None, max_length=40)


class InventoryItemOut(InventoryItemIn):
    id: int
    sort_order: int


class InventoryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    property_id: int
    items: list[InventoryItemOut]
    updated_at: Optional[datetime]
    #: Offered while the list is empty: the transcribed Mountain View guide.
    suggestion_label: str
    suggestion: list[InventoryItemIn]


class InventoryPut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[InventoryItemIn]


class InventoryCopyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    from_property_id: int


async def _items(session: AsyncSession, property_id: int) -> list[PropertyInventoryItem]:
    return list((await session.exec(
        select(PropertyInventoryItem)
        .where(PropertyInventoryItem.property_id == property_id)
        .order_by(PropertyInventoryItem.sort_order, PropertyInventoryItem.id)
    )).all())


async def _out(session: AsyncSession, property_id: int) -> InventoryOut:
    rows = await _items(session, property_id)
    return InventoryOut(
        property_id=property_id,
        items=[
            InventoryItemOut(
                id=r.id, sort_order=r.sort_order, section=r.section,
                name=r.name, quantity=r.quantity,
            )
            for r in rows
        ],
        updated_at=max((r.updated_at for r in rows), default=None),
        suggestion_label=rental_templates.INVENTORY_SOURCE_LABEL,
        suggestion=[
            InventoryItemIn(section=i.section, name=i.name, quantity=i.quantity)
            for i in rental_templates.INVENTORY_ITEMS
        ],
    )


async def _replace(
    session: AsyncSession, property_id: int, items: list[InventoryItemIn]
) -> None:
    if len(items) > MAX_ITEMS:
        raise HTTPException(422, f"At most {MAX_ITEMS} inventory lines per unit")
    for row in await _items(session, property_id):
        await session.delete(row)
    await session.flush()
    now = datetime.utcnow()
    for order, item in enumerate(items):
        quantity = (item.quantity or "").strip() or None
        session.add(PropertyInventoryItem(
            property_id=property_id, section=item.section.strip(), name=item.name.strip(),
            quantity=quantity, sort_order=order, created_at=now, updated_at=now,
        ))


@router.get("", response_model=InventoryOut)
async def get_inventory(
    property_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await _require_property(session, property_id, perms)
    return await _out(session, property_id)


@router.put("", response_model=InventoryOut)
async def replace_inventory(
    property_id: int,
    body: InventoryPut,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The editor always saves the whole list, in display order — the order IS
    the layout of the printed sheet."""
    await _require_property(session, property_id, perms)
    await _replace(session, property_id, body.items)
    await session.commit()
    return await _out(session, property_id)


@router.post("/copy", response_model=InventoryOut)
async def copy_inventory(
    property_id: int,
    body: InventoryCopyIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Replace this unit's list with a copy of another unit's. Both units pass
    the company gate — copying from a unit you may not see would leak it."""
    if body.from_property_id == property_id:
        raise HTTPException(422, "Choose another unit to copy from")
    await _require_property(session, property_id, perms)
    await _require_property(session, body.from_property_id, perms)
    source = await _items(session, body.from_property_id)
    if not source:
        raise HTTPException(422, "That unit has no inventory list yet")
    await _replace(session, property_id, [
        InventoryItemIn(section=r.section, name=r.name, quantity=r.quantity) for r in source
    ])
    await session.commit()
    return await _out(session, property_id)
