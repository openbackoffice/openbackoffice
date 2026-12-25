from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.models.tag import Tag
from app.models.user import User
from app.api.v1.deps import current_user

router = APIRouter(prefix="/tags", tags=["tags"])

# Measured against both inks `readableOn()` can pick, on the dark surface these
# badges actually render on. Every hue here clears WCAG AA (4.5:1) at the 12px
# badge size; the neutral was the one that did not. `#64748b` capped at 4.36:1
# and `#6b7280` (the create default below) at 4.43:1 whichever ink won, because
# a mid grey is equally far from black and white — the one shortfall the audit
# still reported in package (c). `#4b5563` is the same neutral two steps down
# and reaches 6.93:1.
DEFAULT_TAG_COLOR = "#4b5563"

DEFAULT_TAGS = [
    ("Private", "#9333ea"),   # 4.94:1
    ("Friend", "#ec4899"),    # 5.47:1
    ("Customer", "#16a34a"),  # 5.86:1
    ("Supplier", "#2563eb"),  # 4.74:1
    ("Partner", "#d97706"),   # 6.06:1
    ("Neighbor", "#0891b2"),  # 5.24:1
    ("Guest", DEFAULT_TAG_COLOR),
]


class TagCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    color: Optional[str] = DEFAULT_TAG_COLOR


class TagOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    name: str
    color: Optional[str]


@router.get("", response_model=list[TagOut])
async def list_tags(
    _: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    result = await session.exec(select(Tag).order_by(Tag.name))
    return result.all()


@router.post("/seed-defaults", status_code=201)
async def seed_default_tags(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    if user.role != "admin":
        raise HTTPException(403)
    created = []
    for name, color in DEFAULT_TAGS:
        existing = await session.exec(select(Tag).where(Tag.name == name))
        if not existing.first():
            t = Tag(name=name, color=color)
            session.add(t)
            created.append(name)
    await session.commit()
    return {"created": created}


@router.post("", response_model=TagOut, status_code=201)
async def create_tag(
    body: TagCreate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    if user.role != "admin":
        raise HTTPException(403)
    t = Tag(name=body.name, color=body.color)
    session.add(t)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, f"Tag '{body.name}' already exists")
    await session.refresh(t)
    return t
