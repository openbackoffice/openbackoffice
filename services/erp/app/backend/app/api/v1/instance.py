"""Settings → Instance: which machine this is, and what it is armed for (SAFE-1b, E3).

    GET    /instance            admin — full status per channel
    GET    /instance/banner     any signed-in user — just enough for the banner
    POST   /instance/{channel}/arm     admin — "Test & arm"
    POST   /instance/{channel}/disarm  admin (`all` disarms every channel)
    GET/PUT /instance/modules    admin — which modules run (NI-2 b, bottom of file)
    GET/PUT /instance/regional   admin — time zone, currency, format, holidays (NI-2 b2)

Arming is the one act that turns a restored copy into something that can act
outward, so it has three conditions and all three are checked here:

1. the machine identity is known (`/run/bf2/machine-id` mounted and readable);
2. the admin typed the first 8 characters of THIS machine's hash — the hash is
   computed server-side from the mount, so the page cannot fake a machine;
3. the channel's one-shot probe succeeded (`arming_probes`), no retry.

There is no way to arm by script (E3): `deploy/bf2-arm.sh` only reads and
disarms. A script that arms ends up in a how-to that someone follows on the
drill box.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import admin_user, current_user
from app.core import instance, regional
from app.core.config import settings
from app.core.database import get_session
from app.core.instance import current_instance_hash
from app.core.permissions import MODULES
from app.models.app_setting import AppSetting
from app.models.user import User
from app.services import arming_probes, instance_arming

router = APIRouter(prefix="/instance", tags=["instance"])

CONFIRM_LENGTH = 8


class ChannelOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    description: str
    status: str  # armed | armed_elsewhere | unarmed | not_configured | not_in_use
    configured: bool
    in_use: bool
    armed_at: Optional[str] = None
    armed_by: Optional[str] = None
    tested_at: Optional[str] = None
    armed_for_hash: Optional[str] = None


class InstanceOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instance_hash: Optional[str]
    last_armed_hash: Optional[str]
    enforce: bool
    machine_id_path: str
    confirm_length: int
    channels: list[ChannelOut]


class BannerOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    identity_known: bool
    enforce: bool
    unarmed_channels: list[str]


class ArmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: str


class AttemptOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str
    ok: bool
    error: str


class ArmOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    armed: bool
    attempts: list[AttemptOut]
    instance: InstanceOut


def _require_channel(channel: str) -> None:
    if channel not in instance_arming.CHANNEL_KEYS:
        raise HTTPException(404, f"Unknown channel '{channel}'")


async def _status(session: AsyncSession) -> InstanceOut:
    # The cache may be up to 30 s old; this screen is where a stale answer
    # would mislead, so it reads the row itself.
    state = await instance_arming.load(session)
    instance_arming.set_state(state)
    configured = await arming_probes.configured_channels(session)
    channels = []
    for ch in instance_arming.CHANNELS:
        entry = state["channels"].get(ch.key) or {}
        channels.append(ChannelOut(
            key=ch.key, label=ch.label, description=ch.description,
            status=instance_arming.channel_status(ch.key, configured[ch.key], state),
            configured=configured[ch.key],
            in_use=instance_arming.in_use(ch.key, state),
            armed_at=entry.get("armed_at"), armed_by=entry.get("armed_by"),
            tested_at=entry.get("tested_at"), armed_for_hash=entry.get("instance_hash"),
        ))
    return InstanceOut(
        instance_hash=current_instance_hash(),
        last_armed_hash=instance_arming.last_armed_hash(state),
        enforce=settings.arming_enforce,
        machine_id_path=settings.instance_machine_id_path,
        confirm_length=CONFIRM_LENGTH,
        channels=channels,
    )


@router.get("", response_model=InstanceOut)
async def get_instance(
    _: User = Depends(admin_user), session: AsyncSession = Depends(get_session),
):
    return await _status(session)


@router.get("/banner", response_model=BannerOut)
async def get_banner(
    _: User = Depends(current_user), session: AsyncSession = Depends(get_session),
):
    """Which configured, in-use channels are unarmed. No hashes: a non-admin
    has no use for them, and the banner only needs to say THAT something is
    off."""
    status = await _status(session)
    return BannerOut(
        identity_known=status.instance_hash is not None,
        enforce=status.enforce,
        unarmed_channels=[
            c.key for c in status.channels if c.status in {"unarmed", "armed_elsewhere"}
        ],
    )


@router.post("/{channel}/arm", response_model=ArmOut)
async def arm_channel(
    channel: str,
    body: ArmIn,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    _require_channel(channel)
    current = current_instance_hash()
    if current is None:
        raise HTTPException(
            409,
            f"This machine has no identity ({settings.instance_machine_id_path} is "
            "missing or empty), so nothing can be armed. Mount /etc/machine-id.",
        )
    if body.confirm.strip().lower() != current[:CONFIRM_LENGTH]:
        raise HTTPException(
            422, f"Type the first {CONFIRM_LENGTH} characters of THIS machine's hash to confirm."
        )
    state = await instance_arming.load(session)
    if not instance_arming.in_use(channel, state):
        raise HTTPException(409, f"Channel '{channel}' is not in use on this instance.")

    result = await arming_probes.probe_channel(session, channel)
    if not result.attempts:
        raise HTTPException(409, f"Nothing is configured for '{channel}', so there is nothing to test.")
    if result.ok:
        await instance_arming.mark_armed(
            session, channel, by=user.email, user_id=user.id, tested_at=result.tested_at,
        )
    return ArmOut(
        armed=result.ok,
        attempts=[AttemptOut(target=a.target, ok=a.ok, error=a.error) for a in result.attempts],
        instance=await _status(session),
    )


@router.post("/{channel}/disarm", response_model=InstanceOut)
async def disarm_channel(
    channel: str,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """No confirmation and no test: making an instance SAFER needs neither."""
    channels = list(instance_arming.CHANNEL_KEYS) if channel == "all" else [channel]
    if channel != "all":
        _require_channel(channel)
    await instance_arming.disarm(session, channels, user_id=user.id)
    return await _status(session)


# ── Modules (NI-2 b) ─────────────────────────────────────────────────────────
#
#     GET  /instance/modules   admin — which modules this installation runs
#     PUT  /instance/modules   admin — switch them on and off
#
# N3: off means hidden AND refused for everyone, admins included; data and
# per-user rights stay and come back when the module is switched on again.
# The cut itself is in `permission_loading.load_permissions`.


class ModuleStateOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    enabled: bool
    #: Cannot be switched off (the landing page).
    always_on: bool
    #: Channels that serve only this module and read "not in use" while it is off.
    channels: list[str]


class ModulesOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    modules: list[ModuleStateOut]


class ModulesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: The modules to keep ON. Every other one is switched off.
    enabled: list[str]


def modules_out() -> ModulesOut:
    enabled = instance.enabled_modules()
    return ModulesOut(modules=[
        ModuleStateOut(
            key=key, label=label, enabled=key in enabled,
            always_on=key in instance.ALWAYS_ON_MODULES,
            channels=[c for c, m in instance_arming.CHANNEL_MODULES.items() if m == key],
        )
        for key, label in MODULES.items()
    ])


async def save_modules(session: AsyncSession, enabled: list[str], user_id: Optional[int]) -> None:
    """Write the row and reload the cache. Shared with `/setup`.

    Every module on is stored as `null`, not as the list of today's eleven: a
    module added by a later release then starts ON on an installation that
    never chose, rather than silently off because it was not in an old list.
    Does NOT commit — the caller owns the transaction.
    """
    unknown = sorted(set(enabled) - set(MODULES))
    if unknown:
        raise HTTPException(422, f"Unknown module(s): {', '.join(unknown)}")
    chosen = frozenset(enabled) | instance.ALWAYS_ON_MODULES
    value = None if chosen >= frozenset(MODULES) else json.dumps(sorted(chosen))
    row = (await session.exec(
        select(AppSetting).where(AppSetting.key == instance.MODULES_SETTING_KEY)
    )).first()
    if row is None:
        session.add(AppSetting(key=instance.MODULES_SETTING_KEY, value=value, updated_by_user_id=user_id))
    else:
        row.value = value
        row.updated_at = datetime.utcnow()
        row.updated_by_user_id = user_id


def apply_modules_cache(enabled: list[str]) -> None:
    """After the commit: the new list takes effect in this process at once,
    and a job skipped under the old list may announce itself again."""
    chosen = frozenset(enabled) | instance.ALWAYS_ON_MODULES
    instance.set_enabled_modules(None if chosen >= frozenset(MODULES) else chosen)
    instance_arming.reset_announcements()


@router.get("/modules", response_model=ModulesOut)
async def get_modules(
    _: User = Depends(admin_user), session: AsyncSession = Depends(get_session),
):
    # Read the row, not only the cache: this is the screen where a 30-second-
    # old answer would mislead.
    instance.set_enabled_modules(await instance.load_modules(session))
    return modules_out()


@router.put("/modules", response_model=ModulesOut)
async def put_modules(
    body: ModulesIn,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    await save_modules(session, body.enabled, user.id)
    await session.commit()
    apply_modules_cache(body.enabled)
    return modules_out()


# ── Regional settings (NI-2 b2) ──────────────────────────────────────────────
#
#     GET  /instance/regional   admin — current values + what may be chosen
#     PUT  /instance/regional   admin — change them
#
# Time zone, currency, number format and public holidays of the installation
# (`core/regional.py`). Also written by `/setup`, which shares `RegionalIn`
# and `regional_options()`. The values themselves are public through
# `GET /branding`: the login page formats dates too.


class RegionalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    time_zone: str = Field(max_length=64)
    currency: str = Field(max_length=3)
    locale: str = Field(max_length=10)
    holiday_country: Optional[str] = Field(default=None, max_length=2)
    holiday_region: Optional[str] = Field(default=None, max_length=regional.REGION_MAX)

    def to_value(self) -> regional.Regional:
        """Validated and normalised, or HTTP 422 with the admin-readable reason."""
        try:
            return regional.validate(regional.Regional(
                time_zone=self.time_zone, currency=self.currency, locale=self.locale,
                holiday_country=self.holiday_country, holiday_region=self.holiday_region,
            ))
        except regional.RegionalError as exc:
            raise HTTPException(422, str(exc))


class RegionalValuesOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    time_zone: str
    currency: str
    locale: str
    holiday_country: Optional[str]
    holiday_region: Optional[str]


class CodeLabelOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str
    label: str


class HolidayCountryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str
    #: Region code -> readable name where the package has one, else the code.
    regions: list[CodeLabelOut]


class RegionalOptionsOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    time_zones: list[str]
    #: `label` is the symbol the app prints ("R" for ZAR).
    currencies: list[CodeLabelOut]
    locales: list[CodeLabelOut]
    #: Country names come from the browser (`Intl.DisplayNames`), not from here.
    holiday_countries: list[HolidayCountryOut]


class RegionalOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    values: RegionalValuesOut
    options: RegionalOptionsOut


def regional_values_out(value: regional.Regional) -> RegionalValuesOut:
    return RegionalValuesOut(
        time_zone=value.time_zone, currency=value.currency, locale=value.locale,
        holiday_country=value.holiday_country, holiday_region=value.holiday_region,
    )


def regional_options() -> RegionalOptionsOut:
    """The same for every installation (it is the product's list), so safe to
    hand to the wizard before anyone signs in."""
    return RegionalOptionsOut(
        time_zones=[z for z in sorted(regional.time_zones()) if "/" in z or z == "UTC"],
        currencies=[CodeLabelOut(code=c, label=s) for c, s in regional.CURRENCIES.items()],
        locales=[CodeLabelOut(code=c, label=label) for c, label in regional.LOCALES.items()],
        holiday_countries=[
            HolidayCountryOut(
                code=code,
                regions=[CodeLabelOut(code=r, label=label) for r, label in regions],
            )
            for code, regions in regional.holiday_regions().items()
        ],
    )


@router.get("/regional", response_model=RegionalOut)
async def get_regional(
    _: User = Depends(admin_user), session: AsyncSession = Depends(get_session),
):
    # Read the rows, not only the cache — same reason as `get_modules`.
    value = await regional.load(session)
    regional.set_current(value)
    return RegionalOut(values=regional_values_out(value), options=regional_options())


@router.put("/regional", response_model=RegionalOut)
async def put_regional(
    body: RegionalIn,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    value = body.to_value()
    await regional.save(session, value, user.id)
    await session.commit()
    regional.set_current(value)
    return RegionalOut(values=regional_values_out(value), options=regional_options())
