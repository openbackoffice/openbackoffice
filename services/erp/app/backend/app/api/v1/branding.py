"""The installation's own name and logo (NI-2).

    GET    /branding                 public — login page, app header, tab title
    PUT    /branding                 admin  — the name
    POST   /branding/logo/{variant}  admin  — `light` or `dark` app logo
    DELETE /branding/logo/{variant}  admin

Public on purpose, and only this much: the login page renders before anyone is
signed in, and it showed a company's name and mark to every visitor long before
NI-2 — it just had them compiled in. Name and two logo URLs are all it gets;
nothing here reads a tenant.

Two logo variants because a logo drawn for a white page is often unreadable on
the dark theme (the tenant B mark has a light and a dark cut for exactly that
reason). `dark` is optional; without it the dark theme shows `light`.

NI-2 b2 adds the installation's time zone, currency and number format. They
are public for the same reason: the login page, the public receipt and every
date the app prints are formatted before (or without) a session, and the
frontend reads them from here once at start. They say where a business keeps
its clock, which its invoices say anyway. Holidays are not here — only the
calendar needs them, and it asks the server.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import admin_user
from app.core import regional
from app.core.database import get_session
from app.models.user import User
from app.services import branding, instance_values

router = APIRouter(prefix="/branding", tags=["branding"])

_VARIANT_KEYS = {"light": branding.INSTANCE_LOGO, "dark": branding.INSTANCE_LOGO_DARK}


class BrandingOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    logo_url: Optional[str]
    logo_dark_url: Optional[str]
    time_zone: str
    currency: str
    locale: str
    #: ID-2: what the Streams assistant is called here, for every screen that
    #: names it. Public like the rest: the name is what a channel shows anyway.
    assistant_name: str


class BrandingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: Empty = back to the product name.
    name: str = Field(max_length=branding.INSTANCE_NAME_MAX)


async def _out(session: AsyncSession) -> BrandingOut:
    reg = regional.current()
    return BrandingOut(
        **await branding.instance_branding(session),
        time_zone=reg.time_zone, currency=reg.currency, locale=reg.locale,
        assistant_name=await instance_values.assistant_name(session),
    )


@router.get("", response_model=BrandingOut)
async def get_branding(session: AsyncSession = Depends(get_session)):
    return await _out(session)


@router.put("", response_model=BrandingOut)
async def update_branding(
    body: BrandingUpdate,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    await branding.set_instance_value(session, branding.INSTANCE_NAME, body.name.strip(), admin.id)
    await session.commit()
    return await _out(session)


def _key(variant: str) -> str:
    if variant not in _VARIANT_KEYS:
        raise HTTPException(404, "Unknown logo variant")
    return _VARIANT_KEYS[variant]


@router.post("/logo/{variant}", response_model=BrandingOut)
async def upload_logo(
    variant: str,
    file: UploadFile = File(...),
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    key = _key(variant)
    raw = await file.read(branding.MAX_UPLOAD_BYTES + 1)
    try:
        processed = branding.process_logo(raw)
    except branding.LogoError as exc:
        raise HTTPException(400, str(exc))
    path = branding.store_logo(f"app-{variant}", processed)
    old = await branding.set_instance_value(session, key, path, admin.id)
    await session.commit()
    branding.remove_logo_files(old)
    return await _out(session)


@router.delete("/logo/{variant}", response_model=BrandingOut)
async def delete_logo(
    variant: str,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    key = _key(variant)
    old = await branding.set_instance_value(session, key, "", admin.id)
    await session.commit()
    branding.remove_logo_files(old)
    return await _out(session)
