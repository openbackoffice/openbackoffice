"""Generic global key-value settings.

Unlike Tenant.settings (per-tenant JSON blob), these are app-wide — not scoped
to a tenant. Reads are filtered per key (`may_read_setting`); writes are
admin-only, stricter than v1 where the write endpoint itself had no role
check (only the UI hid the form from non-admins).
"""
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.core.secrets import encrypt_secret
from app.core.timezone import business_date, business_day_bounds, business_today, to_business
from app.models.ai_config import AiModelRate, AiTaskConfig, AiUsageLog
from app.models.app_setting import AppSetting
from app.core import instance
from app.models.user import User
from app.api.v1.deps import Permissions, admin_user, current_user, user_permissions
from app.core.config import settings as settings_config
from app.services import (
    ai_client,
    ai_keyfile,
    ai_provider,
    backup_status,
    invitation_template,
    model_catalog,
    system_email,
)
from app.services.ai_provider import is_secret_setting
from app.services.bot_assistant import pipeline as bot_pipeline
from app.services.email import render_invitation
from app.services import connection_settings, instance_arming, instance_values

router = APIRouter(prefix="/settings", tags=["settings"])

# CAL-MULTI: where the one calendar of the installation lived until 2026-12-23,
# in plain text. Refused, or an old script would put a secret address back here.
_RETIRED_CALENDAR_KEY = "google_cal_ics_url"
# GS-BTC: validated as numbers on write (see set_setting).
_BITCOIN_NUMBER_KEYS = {instance_values.BITCOIN_DISCOUNT_PERCENT, instance_values.BITCOIN_LIGHTNING_MAX_AMOUNT}


# ── Which module owns which settings key (SEC-A-02, 2026-08-06) ──────────────
# `router.py` is the map of route -> module. This is the same statement one
# level down, for a route that carries rows belonging to several modules at
# once, and it exists because gating the whole surface on "holds any module"
# turned out to gate nothing: `require_any_module()` keeps out accounts with
# ZERO modules and no others, so an account with read-only Contacts received the
# same 16 values as the admin, the secret calendar address among them. (That one
# left this table altogether with CAL-MULTI: `models/external_calendar.py`.)
#
# **Unknown keys are admin-only** — the table lists what may be shared, not what
# must be hidden. The next key someone stores is then protected because nobody
# classified it, rather than exposed for the same reason.
#
# Prefixes, because the one shared family is generated: `mail_sync:*` is IMAP
# poll state (`{"uidvalidity": …, "last_uid": …}`) written per mailbox
# and folder — harmless in itself, but the KEYS enumerate which mailboxes exist.
_SETTING_MODULE_PREFIXES: tuple[tuple[str, str], ...] = (
    ("mail_sync:", "mail"),
)


def setting_module(key: str) -> Optional[str]:
    """The module a settings key belongs to, or None for admin-only."""
    for prefix, module in _SETTING_MODULE_PREFIXES:
        if key.startswith(prefix):
            return module
    return None


def may_read_setting(key: str, perms: Permissions) -> bool:
    """May this caller see this key in `GET /settings`?

    Admins see everything: the surface is an operations screen, and the two
    families that land in the admin-only bucket today (`system_email_*`,
    `invitation_email_*`) already have their own admin-gated endpoints — the list
    was simply handing them out a second time, to everyone.
    """
    if perms.is_admin:
        return True
    module = setting_module(key)
    return module is not None and perms.has(module, "view")


class SettingOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    value: Optional[str]


class SettingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: Optional[str] = None


class SystemEmailOut(BaseModel):
    """The outbound system-email account as the settings screen sees it.

    Never exposes the SMTP password — only what is in effect, whether a password
    is set, and whether it came from the database or `.env`. Editable since
    Session 21; before that it was a read-only mirror of the environment and
    the operator had to SSH into the box to change the ERP's own sender.
    """
    model_config = ConfigDict(extra="forbid")
    from_email: Optional[str]
    from_name: str
    host: Optional[str]
    port: int
    user: Optional[str]
    use_tls: bool
    configured: bool
    password_set: bool
    #: True when the password in effect is the stored one rather than `.env`'s.
    password_from_settings: bool
    #: False after a SECRET_KEY rotation — the account still lists, it just
    #: cannot send, and the screen says so instead of failing at 3am.
    credentials_readable: bool
    #: Plain-language reason when `configured` is false.
    status_detail: str
    #: What is stored, as opposed to what is in effect: an empty stored value
    #: with a non-empty effective one means `.env` is filling the gap.
    stored_host: str
    stored_port: str
    stored_user: str
    stored_from_email: str
    stored_from_name: str
    stored_use_tls: str


class SystemEmailUpdate(BaseModel):
    """Omitted field = keep, "" = clear back to the `.env` value.

    The same convention as the mailbox passwords (Session 18) and the AI key
    (Session 20): with a secret you cannot read back, "the form submitted an
    empty string" and "the user did not touch this" have to be different things
    or every save wipes the password.
    """

    model_config = ConfigDict(extra="forbid")
    host: Optional[str] = None
    port: Optional[int] = None
    user: Optional[str] = None
    password: Optional[str] = None
    from_email: Optional[str] = None
    from_name: Optional[str] = None
    use_tls: Optional[bool] = None


class SystemEmailTestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: Where the proof goes. Defaults to the admin's own address, which is the
    #: only recipient who has certainly agreed to receive it.
    to_address: Optional[str] = None


async def _system_email_out(session: AsyncSession) -> SystemEmailOut:
    stored = await system_email.load_stored(session)
    config = system_email.resolve_from(stored)
    return SystemEmailOut(
        from_email=config.from_email or None,
        from_name=config.from_name,
        host=config.host or None,
        port=config.port,
        user=config.user or None,
        use_tls=config.use_tls,
        configured=config.configured,
        password_set=bool(config.password) or not config.credentials_readable,
        password_from_settings=config.password_from_settings,
        credentials_readable=config.credentials_readable,
        status_detail=system_email.describe_unconfigured(config),
        stored_host=stored.get(system_email.KEY_HOST, ""),
        stored_port=stored.get(system_email.KEY_PORT, ""),
        stored_user=stored.get(system_email.KEY_USER, ""),
        stored_from_email=stored.get(system_email.KEY_FROM_EMAIL, ""),
        stored_from_name=stored.get(system_email.KEY_FROM_NAME, ""),
        stored_use_tls=stored.get(system_email.KEY_USE_TLS, ""),
    )


class BackupChainOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    present: bool
    file: Optional[str]
    at: Optional[datetime]
    age_hours: Optional[float]
    stale: bool
    bytes: Optional[int]
    encrypted: bool
    #: NIGHT-2: "full" | "diff" for the artefact chain, None elsewhere. For a
    #: diff, `base_*` is the full archive the restore point also needs.
    kind: Optional[str] = None
    base_file: Optional[str] = None
    base_at: Optional[datetime] = None
    base_bytes: Optional[int] = None


class BackupStatusOut(BaseModel):
    """What the backup panel renders.

    Notice what is NOT in here: no path, no download link, no key material. The
    backend mounts `~/bf2/status` read-only and `~/backups` not at all, so the
    absence is structural rather than a field somebody remembered to leave out.
    """

    model_config = ConfigDict(extra="forbid")
    available: bool
    detail: str
    ran_at: Optional[datetime]
    outcome: Optional[str]
    warnings: int
    encryption: bool
    retain_days: Optional[int]
    stale_after_hours: int
    chains: list[BackupChainOut]


@router.get("/backup-status", response_model=BackupStatusOut)
async def get_backup_status(admin: User = Depends(admin_user)):
    """Age and outcome of the nightly backup chain (Session 24-PRE-2).

    Admin-only, although it reveals nothing secret: it is an operations surface
    like user management, and the people who can act on a stale backup are the
    people who can SSH to the box.

    Reading a small local file, so no threadpool hop — and `backup_status.read`
    never raises, because a reporting bug must not be able to take the settings
    screen down with it.
    """
    status = backup_status.read()
    return BackupStatusOut(
        available=status.available,
        detail=status.detail,
        ran_at=status.ran_at,
        outcome=status.outcome,
        warnings=status.warnings,
        encryption=status.encryption,
        retain_days=status.retain_days,
        stale_after_hours=backup_status.STALE_AFTER_HOURS,
        chains=[
            BackupChainOut(
                key=c.key,
                label=c.label,
                present=c.present,
                file=c.file,
                at=c.at,
                age_hours=round(c.age_hours, 1) if c.age_hours is not None else None,
                stale=c.stale,
                bytes=c.bytes,
                encrypted=c.encrypted,
                kind=c.kind,
                base_file=c.base_file,
                base_at=c.base_at,
                base_bytes=c.base_bytes,
            )
            for c in status.chains
        ],
    )


@router.get("/system-email", response_model=SystemEmailOut)
async def get_system_email(
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    # Declared before PUT /{key} is irrelevant here (different method), but kept
    # with the other GETs for readability. Admin-only: it reveals infra config.
    return await _system_email_out(session)


@router.put("/system-email", response_model=SystemEmailOut)
async def set_system_email(
    body: SystemEmailUpdate,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    updates: dict[str, str] = {}
    for field, key in (
        ("host", system_email.KEY_HOST),
        ("user", system_email.KEY_USER),
        ("from_email", system_email.KEY_FROM_EMAIL),
        ("from_name", system_email.KEY_FROM_NAME),
    ):
        value = getattr(body, field)
        if value is not None:
            updates[key] = value.strip()
    if body.port is not None:
        if not (1 <= body.port <= 65535):
            raise HTTPException(422, "port must be between 1 and 65535")
        updates[system_email.KEY_PORT] = str(body.port)
    if body.use_tls is not None:
        updates[system_email.KEY_USE_TLS] = "true" if body.use_tls else "false"
    if body.password is not None:
        stripped = body.password.strip()
        # Encrypt on the way in; "" clears the row rather than storing the
        # ciphertext of an empty string, so the .env fallback can take over.
        updates[system_email.KEY_CREDENTIAL] = (
            encrypt_secret(stripped) if stripped else ""
        )

    for key, value in updates.items():
        setting = await session.get(AppSetting, key)
        if setting:
            setting.value = value
            setting.updated_at = datetime.utcnow()
            setting.updated_by_user_id = user.id
        else:
            setting = AppSetting(key=key, value=value, updated_by_user_id=user.id)
        session.add(setting)
    if updates:
        await session.commit()
    return await _system_email_out(session)


class InvitationEmailOut(BaseModel):
    """The invitation template as the settings screen sees it (24-ONB)."""

    model_config = ConfigDict(extra="forbid")
    subject: str
    body_html: str
    #: False while the repo suggestion is in force. Drives "Reset to suggested
    #: text", and nothing else — it is not a validity claim.
    customised: bool
    #: The repo suggestion, always sent, so "Use suggested text" needs no
    #: second request and works while offline from the editor's point of view.
    suggested_subject: str
    suggested_body_html: str
    placeholders: list[str]
    #: Rendered with example values — what an invitation would actually look
    #: like. Built by the SAME function that sends, never re-approximated here.
    preview_html: str


def _invitation_out(subject: str, body_html: str, customised: bool) -> InvitationEmailOut:
    _, preview_html, _ = render_invitation(
        to_name="Alex",
        inviter_name="Sam Example",
        reset_link=f"{settings_config.frontend_base_url}/reset-password?token=EXAMPLE",
        subject=subject,
        body_html=body_html,
    )
    return InvitationEmailOut(
        subject=subject,
        body_html=body_html,
        customised=customised,
        suggested_subject=invitation_template.SUGGESTED_SUBJECT,
        suggested_body_html=invitation_template.SUGGESTED_BODY_HTML,
        placeholders=invitation_template.KNOWN_PLACEHOLDERS,
        preview_html=preview_html,
    )


class InvitationEmailUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str
    body_html: str


@router.get("/invitation-email", response_model=InvitationEmailOut)
async def get_invitation_email(
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    subject, body_html, customised = await invitation_template.resolve(session)
    return _invitation_out(subject, body_html, customised)


@router.put("/invitation-email", response_model=InvitationEmailOut)
async def set_invitation_email(
    body: InvitationEmailUpdate,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    subject = body.subject.strip()
    body_html = body.body_html.strip()
    if not subject or not body_html:
        raise HTTPException(422, "subject and body_html must not be empty")
    # Same guard as the guest templates: a misspelt placeholder renders as
    # nothing, and the person who would notice is the new colleague reading
    # "Hi ," — so it is caught here rather than at send time.
    unknown = invitation_template.unknown_placeholders(subject, body_html)
    if unknown:
        raise HTTPException(
            422,
            "Unknown placeholder(s): "
            + ", ".join(f"{{{{{name}}}}}" for name in unknown)
            + ". Available: "
            + ", ".join(f"{{{{{n}}}}}" for n in invitation_template.KNOWN_PLACEHOLDERS),
        )
    await invitation_template.save(
        session, subject=subject, body_html=body_html, user_id=user.id
    )
    return _invitation_out(subject, body_html, True)


@router.delete("/invitation-email", response_model=InvitationEmailOut)
async def reset_invitation_email(
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """Back to the repo suggestion — the stored rows are dropped, not rewritten."""
    await invitation_template.reset(session)
    subject, body_html, customised = await invitation_template.resolve(session)
    return _invitation_out(subject, body_html, customised)


@router.post(
    "/system-email/test",
    dependencies=[Depends(instance_arming.require_request("mail"))],
)
async def test_system_email(
    body: SystemEmailTestIn,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """Send one real message with the settings as they stand.

    Unlike every other send path in this module, this one reports failures to the
    caller instead of logging them: pressing a test button and being told
    "probably fine" is worse than not having the button.
    """
    config = await system_email.resolve(session)
    if not config.configured:
        raise HTTPException(400, system_email.describe_unconfigured(config))
    to_address = (body.to_address or user.email or "").strip()
    if not to_address:
        raise HTTPException(422, "No recipient address")
    try:
        await run_in_threadpool(system_email.send_test_email, config, to_address)
    except Exception as exc:  # smtplib raises a whole family
        raise HTTPException(502, f"Could not send: {exc}")
    return {"ok": True, "to_address": to_address}


class AiTaskOut(BaseModel):
    """One routing task as the settings screen sees it — never the key itself."""

    model_config = ConfigDict(extra="forbid")
    task: str
    label: str
    description: str
    #: "chat" | "vision" | "embedding". The screen uses it to warn that a text
    #: model cannot read an invoice, and that an embedding model is not a chat
    #: model, before the provider does it with a less helpful message.
    kind: str
    #: False for `embedding` (D140) and for `default` itself. Rendered, because
    #: "why is this one not inheriting?" is the first question the asymmetry
    #: raises and the answer belongs next to it.
    inherits_default: bool

    # In effect, after task -> default -> environment.
    base_url: str
    model: str
    max_input_tokens: int
    configured: bool
    key_set: bool
    key_from_settings: bool
    #: A key IS saved on THIS task's own row and this installation cannot open
    #: it, so the call quietly runs on the next key in the chain. Written under
    #: an earlier SECRET_KEY, or restored from another machine. The cure is to
    #: save the key again here, which re-encrypts it, or to remove it.
    #:
    #: Deliberately the OWN row only: a task that inherits a broken Default key
    #: would otherwise repeat the same warning on every task on the screen, and
    #: the Remove button next to it clears this row, not Default's.
    stored_key_unreadable: bool
    #: True when the endpoint is loopback or RFC1918: no key needed, no cost.
    local: bool
    #: Plain-language reason when `configured` is false; "" otherwise.
    status_detail: str
    #: field name -> "task" | "default" | "env" | "". What the screen shows as
    #: "inherited from Default" instead of pretending the value was typed here.
    sources: dict[str, str]

    # What is STORED on this task's own row, as opposed to what is in effect.
    stored_base_url: str
    stored_model: str
    stored_max_input_tokens: Optional[int]
    #: Which preset the stored URL matches, if any. Freeform stays freeform.
    preset_key: Optional[str]
    #: The section of the screen (`ai_provider.GROUPS`).
    group: str
    #: False when nothing on this installation can make the call (its module is
    #: off, no company runs the X search, no private lane, no messenger bot).
    #: The screen hides such a task; the row and its cost history stay.
    in_use: bool
    #: Why `in_use` is false, as a sentence; "" when it is true.
    unavailable_reason: str


class AiPresetOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    base_url: str
    needs_api_key: bool
    suggested_models: list[str]
    hint: str


class AiGroupOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    #: The module the group belongs to, None for every installation.
    module: Optional[str]


class AiProviderOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: Every task in the registry, the ones not in use here included: the
    #: census test reads this list, and the screen decides what to show.
    tasks: list[AiTaskOut]
    presets: list[AiPresetOut]
    #: In display order.
    groups: list[AiGroupOut]


class AiTaskUpdate(BaseModel):
    """Omitted field = keep, "" = clear back to the inherited value.

    Same convention as the mailbox passwords (Session 18) — with a secret you
    cannot read back, "the form submitted an empty string" and "the user did not
    touch this" have to be different things or every save wipes the key.

    `max_input_tokens` follows the same rule with 0 in place of "": omitted
    keeps, 0 restores the task's built-in default.
    """

    model_config = ConfigDict(extra="forbid")
    base_url: Optional[str] = None
    model: Optional[str] = None
    api_key: Optional[str] = None
    max_input_tokens: Optional[int] = None


class AiModelListOut(BaseModel):
    """What an endpoint says it can run, or why we could not ask.

    Degrading rather than failing is the point (the operator’s scope-sync note): an
    admin has to be able to configure a provider that happens to be down right
    now, so an unreachable endpoint yields `available: false` plus a reason and
    the screen falls back to a free-text model field.
    """

    model_config = ConfigDict(extra="forbid")
    available: bool
    models: list[str]
    detail: str = ""


class AiRateOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str
    input_per_million: Decimal
    output_per_million: Decimal
    currency: str
    updated_at: datetime
    #: The model appears in the cost log or a cloud task is set to it. False is
    #: how a mistyped name shows itself (AI-SET-1: `claude-soonet-5` was entered
    #: for a model called `anthropic/claude-sonnet-5`): a rate is matched by the
    #: exact name, and a typo simply never matches anything.
    used: bool


class AiProviderPriceOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input_per_million: Decimal
    output_per_million: Decimal
    currency: str
    #: The host the price was read from, so the screen can name its source.
    source: str


class AiRateCandidateOut(BaseModel):
    """A model the rate form offers: one this installation has called or is set
    to call. Picking from these instead of typing is the point."""

    model_config = ConfigDict(extra="forbid")
    model: str
    #: Cloud calls on record, all time.
    calls: int
    #: A task is currently routed to it (it may not have been called yet).
    configured: bool
    rated: bool
    #: What the provider's own model list says it costs, if it publishes prices.
    provider_price: Optional[AiProviderPriceOut]


class AiRateCandidatesOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    models: list[AiRateCandidateOut]
    #: Endpoints whose price list could not be read, as "host: reason". The
    #: form still works; the prices are just not prefilled.
    price_errors: list[str]


class AiRateUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input_per_million: Decimal
    output_per_million: Decimal
    currency: str = "USD"


class AiUsageBucket(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    calls: int
    failed_calls: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    #: currency code -> amount, as a string. Summed PER CURRENCY: adding USD to
    #: ZAR would need an exchange rate nobody in this system agreed on.
    cost: dict[str, str]
    #: Cloud calls whose model has no rate on file, so `cost` understates. Named
    #: rather than silently rounded to zero.
    unrated_calls: int


class AiUsageRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    at: datetime
    task: str
    model: str
    local: bool
    prompt_tokens: int
    completion_tokens: int
    duration_ms: int
    ok: bool
    error: Optional[str]
    context_trimmed: bool
    cost: Optional[str]
    cost_currency: Optional[str]
    user_name: Optional[str]


class AiUsageOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    since: date
    by_month: list[AiUsageBucket]
    by_task: list[AiUsageBucket]
    by_model: list[AiUsageBucket]
    recent: list[AiUsageRow]
    #: Cloud models seen in the window with no rate on file. The panel turns
    #: these into "set a price for X" rather than leaving the total quietly low.
    unrated_models: list[str]


def _task_out(
    task: ai_provider.AiTask, rows: dict[str, AiTaskConfig], facts: ai_provider.InstanceFacts,
) -> AiTaskOut:
    config = ai_provider.resolve_from(task.key, rows)
    row = rows.get(task.key)
    reason = ai_provider.task_unavailable(task, facts)
    return AiTaskOut(
        group=task.group,
        in_use=reason is None,
        unavailable_reason=reason or "",
        task=task.key,
        label=task.label,
        description=task.description,
        kind=task.kind,
        inherits_default=task.inherits_default,
        base_url=config.base_url,
        model=config.model,
        max_input_tokens=config.max_input_tokens,
        configured=config.configured,
        key_set=bool(config.api_key),
        key_from_settings=config.key_from_settings,
        stored_key_unreadable=("task" in config.unreadable_key_rows),
        local=config.local,
        status_detail=config.status_detail,
        sources=config.sources,
        stored_base_url=row.base_url if row else "",
        stored_model=row.model if row else "",
        stored_max_input_tokens=row.max_input_tokens if row else None,
        preset_key=(
            preset.key
            if row and (preset := ai_provider.preset_for_base_url(row.base_url))
            else None
        ),
    )


async def _instance_facts(session: AsyncSession) -> ai_provider.InstanceFacts:
    """What decides which AI tasks this installation shows (AI-SET-1)."""
    return ai_provider.InstanceFacts(
        modules=instance.enabled_modules(),
        private_lane_on=bool(settings_config.meeting_private_base_url.strip()),
        messenger_in_use=instance_arming.in_use("messenger"),
    )


async def _ai_provider_out(session: AsyncSession) -> AiProviderOut:
    rows = await ai_provider.load_rows(session)
    facts = await _instance_facts(session)
    return AiProviderOut(
        groups=[AiGroupOut(key=g.key, label=g.label, module=g.module) for g in ai_provider.GROUPS],
        tasks=[_task_out(task, rows, facts) for task in ai_provider.TASKS],
        presets=[
            AiPresetOut(
                key=p.key,
                label=p.label,
                base_url=p.base_url,
                needs_api_key=p.needs_api_key,
                suggested_models=ai_provider.suggested_models(p),
                hint=p.hint,
            )
            for p in ai_provider.PRESETS
        ],
    )


@router.get("/ai-provider", response_model=AiProviderOut)
async def get_ai_provider(
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """Where each kind of AI call goes.

    Admin-only and key-free by construction: keys are stored encrypted and never
    leave the backend, so the answer says whether one is set, not what it is.
    """
    return await _ai_provider_out(session)


class AiLocalLaneOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lane: str
    model: str
    label: str
    #: "gpu" | "cpu" | "any" — where the catalog says the model has to run.
    placement: str
    gen_tps: Optional[float]
    docs_per_s: Optional[float]
    error: Optional[str]


class AiProfileOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tier: str
    tier_proposed: str
    tier_reasons: list[str]
    measured_at: str
    fingerprint: str
    cpu: str
    ram_gb: Optional[float]
    accelerator: str
    accelerator_mem_gb: Optional[float]
    local_server: bool


class AiInstanceOut(BaseModel):
    """What this machine can do with AI, and whether it may use the cloud (AI-1b)."""

    model_config = ConfigDict(extra="forbid")
    catalog: bool
    #: None = never measured on this host (run ai-hwprobe.py there).
    profile: Optional[AiProfileOut]
    local_lanes: list[AiLocalLaneOut]
    #: A PPQ key is stored in Settings → AI (never the key itself).
    cloud_key_set: bool
    #: `ai_cloud` / `ai_local` armed for THIS machine (Settings → Instance).
    cloud_armed: bool
    local_armed: bool
    #: The key file for the host's programs: written | unarmed | no_key | no_dir |
    #: error | pending (the backend has not synced since it started).
    key_file: str


@router.get("/ai-instance", response_model=AiInstanceOut)
async def get_ai_instance(
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """Tier, measurement and cloud clearance of this instance. Read-only.

    The bot and the night jobs on the host get the cloud key only through the
    key file, and that file exists only while `cloud_armed` and `cloud_key_set`
    are both true — so this one answer says what every AI caller on the box
    may do, not only the ERP.
    """
    view = model_catalog.instance_profile()
    rows = await ai_provider.load_rows(session)
    status = ai_keyfile.last_status()
    return AiInstanceOut(
        catalog=view["catalog"],
        profile=AiProfileOut(**view["profile"]) if view["profile"] else None,
        local_lanes=[AiLocalLaneOut(**lane) for lane in view["local_lanes"]],
        cloud_key_set=bool(ai_keyfile.ppq_key(rows)),
        cloud_armed=instance_arming.armed("ai_cloud"),
        local_armed=instance_arming.armed("ai_local"),
        key_file=status.state if status else "pending",
    )


@router.get("/ai-provider/models", response_model=AiModelListOut)
async def list_ai_models(
    base_url: str,
    task: Optional[str] = None,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """Ask an OpenAI-compatible endpoint what it can run.

    `base_url` is whatever the admin has typed or picked, which is deliberately
    not restricted to the presets — it grants nothing new, because the same
    admin can already point completions at that host, and this only issues a GET
    to /models on it.

    The key comes from the stored config for `task` when one is given, so the
    list works for a cloud provider without the key ever travelling to the
    browser and back.
    """
    api_key = ""
    if task:
        try:
            ai_provider.get_task(task)
        except KeyError:
            raise HTTPException(422, f"Unknown AI task: {task}")
        api_key = (await ai_provider.resolve(session, task)).api_key
    try:
        models = await ai_client.list_provider_models(base_url, api_key)
    except ai_client.AiProviderError as exc:
        return AiModelListOut(available=False, models=[], detail=str(exc)[:200])
    return AiModelListOut(available=True, models=models)


@router.put("/ai-provider/{task}", response_model=AiProviderOut)
async def set_ai_task(
    task: str,
    body: AiTaskUpdate,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    try:
        ai_provider.get_task(task)
    except KeyError:
        raise HTTPException(422, f"Unknown AI task: {task}")

    row = await ai_provider.upsert_row(session, task, user.id)
    if body.base_url is not None:
        row.base_url = body.base_url.strip()
    if body.model is not None:
        row.model = body.model.strip()
    if body.api_key is not None:
        stripped = body.api_key.strip()
        # Encrypt on the way in; "" clears the field rather than storing the
        # ciphertext of an empty string, so the fallback can take over again.
        row.api_key_enc = encrypt_secret(stripped) if stripped else ""
    if body.max_input_tokens is not None:
        if body.max_input_tokens < 0:
            raise HTTPException(422, "max_input_tokens cannot be negative")
        # 0 means "back to the built-in default for this task", the numeric
        # equivalent of clearing a text field.
        row.max_input_tokens = body.max_input_tokens or None
    await session.commit()
    return await _ai_provider_out(session)


# ── AI cost view (D144) ──────────────────────────────────────────

def _empty_bucket(key: str, label: str) -> dict:
    return {
        "key": key, "label": label, "calls": 0, "failed_calls": 0,
        "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
        "cost": {}, "unrated_calls": 0,
    }


def _add(bucket: dict, row: AiUsageLog) -> None:
    bucket["calls"] += 1
    if not row.ok:
        bucket["failed_calls"] += 1
    bucket["prompt_tokens"] += row.prompt_tokens
    bucket["completion_tokens"] += row.completion_tokens
    bucket["total_tokens"] += row.total_tokens
    if row.cost is not None and row.cost_currency:
        current = bucket["cost"].get(row.cost_currency, Decimal("0"))
        bucket["cost"][row.cost_currency] = current + row.cost
    elif row.cost is None and not row.local:
        bucket["unrated_calls"] += 1


def _bucket_out(bucket: dict) -> AiUsageBucket:
    return AiUsageBucket(
        key=bucket["key"], label=bucket["label"], calls=bucket["calls"],
        failed_calls=bucket["failed_calls"], prompt_tokens=bucket["prompt_tokens"],
        completion_tokens=bucket["completion_tokens"], total_tokens=bucket["total_tokens"],
        cost={code: f"{amount:.4f}" for code, amount in sorted(bucket["cost"].items())},
        unrated_calls=bucket["unrated_calls"],
    )


@router.get("/ai-usage", response_model=AiUsageOut)
async def get_ai_usage(
    months: int = Query(6, ge=1, le=24),
    recent_limit: int = Query(50, ge=0, le=500),
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """What the AI has cost, per month, per task and per model.

    Aggregated in Python rather than in SQL on purpose: the buckets are
    BUSINESS months (D114 — stored UTC, read in Africa/Johannesburg), and the
    volume this counts is a few hundred calls a month, not a table scan worth
    optimising. Doing it here keeps one timezone rule instead of two.
    """
    first_of_this_month = business_today().replace(day=1)
    since = first_of_this_month
    for _ in range(months - 1):
        since = (since - timedelta(days=1)).replace(day=1)
    window_start = business_day_bounds(since, since)[0]

    rows = (
        await session.exec(
            select(AiUsageLog)
            .where(AiUsageLog.created_at >= window_start)
            .order_by(AiUsageLog.created_at.desc())
        )
    ).all()

    by_month: dict[str, dict] = {}
    by_task: dict[str, dict] = {}
    by_model: dict[str, dict] = {}
    unrated: set[str] = set()
    task_labels = {t.key: t.label for t in ai_provider.TASKS}

    for row in rows:
        month_key = business_date(row.created_at).strftime("%Y-%m")
        for store, key, label in (
            (by_month, month_key, month_key),
            (by_task, row.task, task_labels.get(row.task, row.task)),
            (by_model, row.model, row.model),
        ):
            _add(store.setdefault(key, _empty_bucket(key, label)), row)
        if row.cost is None and not row.local and row.model:
            unrated.add(row.model)

    names: dict[int, str] = {}
    user_ids = {r.user_id for r in rows[:recent_limit] if r.user_id}
    if user_ids:
        found = (await session.exec(select(User).where(User.id.in_(user_ids)))).all()
        names = {u.id: u.name for u in found}

    return AiUsageOut(
        since=since,
        by_month=[_bucket_out(b) for b in sorted(by_month.values(), key=lambda b: b["key"])],
        by_task=[_bucket_out(b) for b in sorted(by_task.values(), key=lambda b: -b["calls"])],
        by_model=[_bucket_out(b) for b in sorted(by_model.values(), key=lambda b: -b["calls"])],
        recent=[
            AiUsageRow(
                id=row.id,
                at=to_business(row.created_at),
                task=row.task,
                model=row.model,
                local=row.local,
                prompt_tokens=row.prompt_tokens,
                completion_tokens=row.completion_tokens,
                duration_ms=row.duration_ms,
                ok=row.ok,
                error=row.error,
                context_trimmed=row.context_trimmed,
                cost=(f"{row.cost:.6f}" if row.cost is not None else None),
                cost_currency=row.cost_currency,
                user_name=names.get(row.user_id) if row.user_id else None,
            )
            for row in rows[:recent_limit]
        ],
        unrated_models=sorted(unrated),
    )


@router.get("/ai-rates", response_model=list[AiRateOut])
async def list_ai_rates(
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    rows = (await session.exec(select(AiModelRate).order_by(AiModelRate.model))).all()
    used = await _used_models(session)
    return [_rate_out(r, used) for r in rows]


async def _cloud_calls_by_model(session: AsyncSession) -> dict[str, int]:
    rows = (
        await session.exec(
            select(AiUsageLog.model, func.count(AiUsageLog.id))
            .where(AiUsageLog.local == False, AiUsageLog.model != "")  # noqa: E712
            .group_by(AiUsageLog.model)
        )
    ).all()
    return {model: int(count) for model, count in rows}


async def _cloud_routes(session: AsyncSession) -> tuple[set[str], dict[str, str]]:
    """The models the cloud tasks are set to, and one key per cloud endpoint.

    Every task counts, the ones not in use here included: a rate for a model
    that is configured but idle is not a typo."""
    rows = await ai_provider.load_rows(session)
    models: set[str] = set()
    endpoints: dict[str, str] = {}
    for task in ai_provider.TASKS:
        config = ai_provider.resolve_from(task.key, rows)
        if config.local or not config.base_url:
            continue
        if config.model:
            models.add(config.model)
        # Any key that works on the endpoint is enough to read its model list.
        if not endpoints.get(config.base_url):
            endpoints[config.base_url] = config.api_key
    return models, endpoints


async def _used_models(session: AsyncSession) -> set[str]:
    configured, _ = await _cloud_routes(session)
    return set(await _cloud_calls_by_model(session)) | configured


def _rate_out(rate: AiModelRate, used: set[str]) -> AiRateOut:
    return AiRateOut(
        model=rate.model,
        input_per_million=rate.input_per_million,
        output_per_million=rate.output_per_million,
        currency=rate.currency,
        updated_at=rate.updated_at,
        used=rate.model in used,
    )


@router.get("/ai-rates/candidates", response_model=AiRateCandidatesOut)
async def list_ai_rate_candidates(
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """The models the rate form offers, with the provider's price where known.

    AI-SET-1 (the operator, 2026-11-30): a rate's model name has to match the logged
    name exactly, and a free-text field let `claude-soonet-5` through. The list
    is what this installation has called plus what its cloud tasks are set to,
    so a name cannot be mistyped; and PPQ publishes its prices in the same
    /models answer, so they are offered instead of copied by hand. Not filtered
    by `in_use`: a rate is about money, and a task switched off today still has
    last month's calls.
    """
    calls = await _cloud_calls_by_model(session)
    configured, endpoints = await _cloud_routes(session)
    rated = set((await session.exec(select(AiModelRate.model))).all())

    prices: dict[str, AiProviderPriceOut] = {}
    errors: list[str] = []
    for base_url, api_key in sorted(endpoints.items()):
        host = ai_provider.endpoint_host(base_url)
        try:
            found = await ai_client.list_provider_prices(base_url, api_key)
        except ai_client.AiProviderError as exc:
            errors.append(f"{host}: {str(exc)[:160]}")
            continue
        for model, price in found.items():
            prices.setdefault(model, AiProviderPriceOut(
                input_per_million=price.input_per_million,
                output_per_million=price.output_per_million,
                currency=price.currency,
                source=host,
            ))

    candidates = [
        AiRateCandidateOut(
            model=name,
            calls=calls.get(name, 0),
            configured=name in configured,
            rated=name in rated,
            provider_price=prices.get(name),
        )
        for name in set(calls) | configured
    ]
    # Unpriced models with calls first: they are what the cost panel is
    # understating right now.
    candidates.sort(key=lambda c: (c.rated, -c.calls, c.model))
    return AiRateCandidatesOut(models=candidates, price_errors=errors)


@router.put("/ai-rates/{model:path}", response_model=AiRateOut)
async def set_ai_rate(
    model: str,
    body: AiRateUpdate,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """Set what a model costs, per million tokens.

    Per million because that is the unit every provider quotes in, so the number
    can be copied off a pricing page rather than converted first. Changing a
    rate never rewrites past calls: each usage row snapshotted its cost when it
    happened (the POS receipt rule from Session 16).
    """
    if body.input_per_million < 0 or body.output_per_million < 0:
        raise HTTPException(422, "Rates cannot be negative")
    currency = body.currency.strip().upper()
    if len(currency) != 3:
        raise HTTPException(422, "Currency must be a three-letter code")

    rate = await session.get(AiModelRate, model)
    if rate is None:
        rate = AiModelRate(
            model=model,
            input_per_million=body.input_per_million,
            output_per_million=body.output_per_million,
        )
    rate.input_per_million = body.input_per_million
    rate.output_per_million = body.output_per_million
    rate.currency = currency
    rate.updated_at = datetime.utcnow()
    rate.updated_by_user_id = user.id
    session.add(rate)
    await session.commit()
    return _rate_out(rate, await _used_models(session))


@router.delete("/ai-rates/{model:path}", status_code=204)
async def delete_ai_rate(
    model: str,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    rate = await session.get(AiModelRate, model)
    if rate is None:
        raise HTTPException(404, "No rate on file for that model")
    await session.delete(rate)
    await session.commit()


class WebsiteSettingsOut(BaseModel):
    """The company website as Settings → Instance shows it (tenant B-WEB-1).
    The two secrets are reported as set / not set and never returned."""

    model_config = ConfigDict(extra="forbid")
    base_url: str
    repo: str
    github_token_set: bool
    ftp_host: str
    ftp_user: str
    ftp_password_set: bool
    ftp_dir: str
    media_base_url: str
    #: Secrets stored but unreadable here (another machine's key).
    undecryptable: list[str]


class WebsiteSettingsUpdate(BaseModel):
    """None = leave alone, "" = clear. Secrets are pasted, never typed (§3)."""

    model_config = ConfigDict(extra="forbid")
    base_url: Optional[str] = None
    repo: Optional[str] = None
    github_token: Optional[str] = None
    ftp_host: Optional[str] = None
    ftp_user: Optional[str] = None
    ftp_password: Optional[str] = None
    ftp_dir: Optional[str] = None
    media_base_url: Optional[str] = None


async def _website_out(session: AsyncSession) -> WebsiteSettingsOut:
    from app.services import company_website

    c = await company_website.resolve(session)
    return WebsiteSettingsOut(
        base_url=c.base_url, repo=c.repo, github_token_set=bool(c.github_token),
        ftp_host=c.ftp_host, ftp_user=c.ftp_user, ftp_password_set=bool(c.ftp_password),
        ftp_dir=c.ftp_dir, media_base_url=c.media_base_url,
        undecryptable=list(c.undecryptable),
    )


@router.get("/website", response_model=WebsiteSettingsOut)
async def get_website_settings(
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    return await _website_out(session)


@router.put("/website", response_model=WebsiteSettingsOut)
async def set_website_settings(
    body: WebsiteSettingsUpdate,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    from app.services import company_website as cw

    updates = {
        cw.KEY_BASE_URL: body.base_url,
        cw.KEY_REPO: body.repo,
        cw.KEY_GITHUB_CREDENTIAL: body.github_token,
        cw.KEY_FTP_HOST: body.ftp_host,
        cw.KEY_FTP_USER: body.ftp_user,
        cw.KEY_FTP_CREDENTIAL: body.ftp_password,
        cw.KEY_FTP_DIR: body.ftp_dir,
        cw.KEY_MEDIA_BASE_URL: body.media_base_url,
    }
    try:
        await cw.save(session, updates, user.id)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return await _website_out(session)


# ── BTCPay and the social channels (CRED-UI-1) ───────────────────────────────


class BtcpaySettingsOut(BaseModel):
    """BTCPay as Settings → Instance shows it. The API key is reported as set /
    not set and never returned; the certificate is public and named, not shown."""

    model_config = ConfigDict(extra="forbid")
    url: str
    store_id: str
    api_key_set: bool
    #: False = the public certificate authorities.
    ca_set: bool
    ca_subject: Optional[str]
    ca_expires_at: Optional[datetime]
    configured: bool
    armed: bool
    #: Why BTCPay cannot be used although it is filled in (an unreadable
    #: certificate file), in words.
    problem: Optional[str]
    #: Fields the server's .env still answers, because Settings holds nothing.
    from_env: list[str]
    #: Secrets stored but unreadable here (another machine's key).
    undecryptable: list[str]
    open_payments: int


class BtcpaySettingsUpdate(BaseModel):
    """None = leave alone, "" = remove. The key is pasted, never typed (§3)."""

    # The key must not show up in a validation error or a traceback.
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    url: Optional[str] = None
    store_id: Optional[str] = None
    api_key: Optional[str] = PydField(default=None, repr=False)
    ca_pem: Optional[str] = PydField(default=None, repr=False)
    #: Go ahead although open Bitcoin payments can then no longer be checked.
    confirm_open_payments: bool = False


class SocialSettingsOut(BaseModel):
    """Facebook, Instagram and X. Secrets as set / not set, ids as they are."""

    model_config = ConfigDict(extra="forbid")
    facebook_page_id: str
    facebook_token_set: bool
    instagram_account_id: str
    x_api_key_set: bool
    x_api_secret_set: bool
    x_access_token_set: bool
    x_access_secret_set: bool
    x_user_id: str
    meta_configured: bool
    x_configured: bool
    from_env: list[str]
    undecryptable: list[str]


class SocialSettingsUpdate(BaseModel):
    """None = leave alone, "" = remove."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    facebook_page_id: Optional[str] = None
    facebook_token: Optional[str] = PydField(default=None, repr=False)
    instagram_account_id: Optional[str] = None
    x_api_key: Optional[str] = PydField(default=None, repr=False)
    x_api_secret: Optional[str] = PydField(default=None, repr=False)
    x_access_token: Optional[str] = PydField(default=None, repr=False)
    x_access_secret: Optional[str] = PydField(default=None, repr=False)
    x_user_id: Optional[str] = None


async def _btcpay_out(session: AsyncSession) -> BtcpaySettingsOut:
    from app.services import btcpay

    c = connection_settings.btcpay()
    subject, expires = connection_settings.describe_ca(c)
    problem = None
    if c.configured:
        try:
            btcpay.tls_context()
        except btcpay.BTCPayNotConfigured as exc:
            problem = str(exc)
    return BtcpaySettingsOut(
        url=c.url, store_id=c.store_id, api_key_set=bool(c.api_key),
        ca_set=c.own_ca, ca_subject=subject, ca_expires_at=expires,
        configured=c.configured, armed=instance_arming.armed(btcpay.ARMING_CHANNEL),
        problem=problem, from_env=list(c.from_env), undecryptable=list(c.undecryptable),
        open_payments=await connection_settings.open_bitcoin_payments(session),
    )


def _social_out() -> SocialSettingsOut:
    c = connection_settings.social()
    return SocialSettingsOut(
        facebook_page_id=c.facebook_page_id, facebook_token_set=bool(c.facebook_token),
        instagram_account_id=c.instagram_account_id,
        x_api_key_set=bool(c.x_api_key), x_api_secret_set=bool(c.x_api_secret),
        x_access_token_set=bool(c.x_access_token), x_access_secret_set=bool(c.x_access_secret),
        x_user_id=c.x_user_id, meta_configured=c.meta_configured, x_configured=c.x_configured,
        from_env=list(c.from_env), undecryptable=list(c.undecryptable),
    )


@router.get("/btcpay", response_model=BtcpaySettingsOut)
async def get_btcpay_settings(
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    return await _btcpay_out(session)


@router.put("/btcpay", response_model=BtcpaySettingsOut)
async def set_btcpay_settings(
    body: BtcpaySettingsUpdate,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """Enter, replace or remove BTCPay's address, store, key and certificate.

    "Test & arm" was a test of ONE server with ONE key. This server decides
    whether the ERP books a sale as paid, so any change to it takes the arming
    away until somebody has tested again (the operator, 2026-12-25; mail, website and
    social keep theirs)."""
    from app.services import btcpay, pos_bitcoin

    try:
        updates = connection_settings.encode(
            connection_settings.BTCPAY, body.model_dump(exclude={"confirm_open_payments"}),
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    rows = await connection_settings.load(session)
    before = connection_settings.btcpay_from(rows)
    after = connection_settings.btcpay_from({**rows, **updates})

    if before.configured and (not after.configured or after.store_id != before.store_id):
        count = await connection_settings.open_bitcoin_payments(session)
        if count and not body.confirm_open_payments:
            raise HTTPException(409, {
                "open_payments": count,
                "message": (
                    f"{count} Bitcoin payment{' is' if count == 1 else 's are'} still open. After this "
                    "change the ERP can no longer ask whether the money arrived."
                ),
            })

    if not after.same_counterparty(before):
        # Before the write: if anything fails in between, the channel is
        # unarmed with the old values, never armed with untested ones.
        await instance_arming.disarm(session, [btcpay.ARMING_CHANNEL], user_id=user.id)
    await connection_settings.store(session, updates, user.id)
    pos_bitcoin.reset_reachability()
    return await _btcpay_out(session)


@router.get("/social", response_model=SocialSettingsOut)
async def get_social_settings(
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    return _social_out()


@router.put("/social", response_model=SocialSettingsOut)
async def set_social_settings(
    body: SocialSettingsUpdate,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    try:
        updates = connection_settings.encode(connection_settings.SOCIAL, body.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    await connection_settings.store(session, updates, user.id)
    return _social_out()


async def _adopt_env(group: str, session: AsyncSession, user: User) -> None:
    """Copy what the server's .env still answers into Settings, encrypted, so
    its lines can be deleted. The values are used exactly as before, which is
    why nothing is disarmed, and they pass no screen on the way."""
    try:
        found = connection_settings.adoptable(group, await connection_settings.load(session))
        rows = connection_settings.encode(group, found)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if not rows:
        raise HTTPException(409, "Nothing comes from the server's .env any more.")
    await connection_settings.store(session, rows, user.id)


@router.post("/btcpay/adopt-env", response_model=BtcpaySettingsOut)
async def adopt_btcpay_env(
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    await _adopt_env(connection_settings.BTCPAY, session, user)
    return await _btcpay_out(session)


@router.post("/social/adopt-env", response_model=SocialSettingsOut)
async def adopt_social_env(
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    await _adopt_env(connection_settings.SOCIAL, session, user)
    return _social_out()


@router.get("", response_model=list[SettingOut])
async def list_settings(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The app-wide key/value settings this caller may see.

    Two filters, and they are not the same filter twice:

    * `is_secret_setting` drops anything holding ciphertext, for everyone
      including admins — a credential's shadow is still a credential, and the
      values that need reading have their own endpoints above.
    * `may_read_setting` drops what this caller's modules do not cover
      (SEC-A-02). The router-level `require_any_module()` above is the outer
      gate and keeps zero-module accounts out entirely.
    """
    result = await session.exec(select(AppSetting))
    return [
        SettingOut(key=s.key, value=s.value)
        for s in result.all()
        if not is_secret_setting(s.key) and may_read_setting(s.key, perms)
        and s.key != instance_arming.SETTING_KEY
    ]


@router.put("/{key}", response_model=SettingOut)
async def set_setting(
    key: str,
    body: SettingUpdate,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    # The generic writer stores plaintext. Routing a secret through it would put
    # an API key in a row every module-holder can read, so it is refused here
    # rather than trusted to never be called that way.
    if is_secret_setting(key):
        raise HTTPException(
            400, "This setting holds a credential. Use its own endpoint instead."
        )
    if key == _RETIRED_CALENDAR_KEY:
        raise HTTPException(400, "Calendars are managed in Settings → Integrations, not here.")
    # SAFE-1b: the arming row through this writer would be arming without the
    # test and without the typed confirmation (E3) — any admin could paste the
    # hash the Instance screen shows. It has its own endpoints.
    if key == instance_arming.SETTING_KEY:
        raise HTTPException(
            400, "Instance arming is changed in Settings → Instance, not here."
        )
    # CRED-UI-1: an address written here would skip the checks, the question
    # about open payments and the disarming.
    if key in connection_settings.ALL_KEYS:
        raise HTTPException(400, "This is changed in Settings → Instance → Module settings, not here.")
    # BOT-1b (D199): the assistant reads anything else as "auto", so a typo
    # would quietly send answers to the cloud. Refused instead.
    if key == bot_pipeline.ROUTE_SETTING and (body.value or "").strip() not in bot_pipeline.ROUTES:
        raise HTTPException(422, f"Choose one of: {', '.join(bot_pipeline.ROUTES)}.")
    # GS-BTC: the two Bitcoin values are read as numbers by the till and the
    # pay page. A value they would silently read as "off" (bitcoin_pricing
    # parses anything broken to no discount / no limit) is refused here, so a
    # typo is a 422 on the settings screen and not a quiet change of price.
    if key in _BITCOIN_NUMBER_KEYS and (body.value or "").strip():
        from app.services import bitcoin_pricing

        raw = body.value.strip()
        ok = (
            bitcoin_pricing.parse_percent(raw) > 0 if key == instance_values.BITCOIN_DISCOUNT_PERCENT
            else bitcoin_pricing.parse_limit(raw) is not None
        )
        if not ok:
            raise HTTPException(
                422,
                "Enter a percentage between 0 and 50, or leave it empty for no discount."
                if key == instance_values.BITCOIN_DISCOUNT_PERCENT
                else "Enter an amount above 0, or leave it empty for no Lightning limit.",
            )
    # GS-2: same reasoning for the pay link's days — "zwei Wochen" typed as a
    # word would otherwise silently mean "until the arrival day".
    if key == instance_values.BITCOIN_LINK_VALID_DAYS and (body.value or "").strip():
        from app.services import booking_bitcoin

        if booking_bitcoin.parse_valid_days(body.value) is None:
            raise HTTPException(
                422,
                f"Enter whole days between 1 and {booking_bitcoin.MAX_VALID_DAYS}, "
                "or leave it empty for links that work until the arrival day.",
            )
    # INV-BTC-1: the company whose invoices offer Bitcoin. A name that matches
    # no company would read as "no company" and quietly take the QR off every
    # invoice, so it is refused here.
    if key == instance_values.BITCOIN_INVOICE_TENANT and (body.value or "").strip():
        from app.models.tenant import Tenant

        if (await session.exec(select(Tenant).where(Tenant.name == body.value.strip()))).first() is None:
            raise HTTPException(422, "Choose one of the companies, or leave it empty for none.")
    # GS-IND-OFF: a flag is read as on only for "true" (instance_values.get_flag),
    # so "yes" or "1" would silently stay off. Refused here instead.
    if key == instance_values.INDEMNITY_ONLINE and (body.value or "").strip().lower() not in instance_values.FLAG_VALUES:
        raise HTTPException(422, "Enter true or false, or leave it empty for off.")
    # ID-2: the assistant is summoned as `@` + its name, so a name the mention
    # cannot be built from would leave Streams without an assistant.
    if key == instance_values.ASSISTANT_NAME and not instance_values.valid_assistant_name(body.value or ""):
        raise HTTPException(
            422,
            "One word, starting with a letter: letters, digits, - and _, at most "
            f"{instance_values.ASSISTANT_NAME_MAX} characters. Empty means \"Assistant\".",
        )
    # RENT-MAIL-1: the needs-you alert addresses. A typo here is a hard bounce
    # on the system mailbox every hour a case is open, so it is refused.
    if key in (instance_values.ATTENTION_EMAIL, instance_values.OPS_ALERT_EMAIL) and (body.value or "").strip():
        from email_validator import EmailNotValidError, validate_email

        for address in (a.strip() for a in body.value.replace(";", ",").split(",")):
            if not address:
                continue
            try:
                validate_email(address, check_deliverability=False)
            except EmailNotValidError:
                raise HTTPException(422, f"'{address}' is not an email address.")
    setting = await session.get(AppSetting, key)
    if setting:
        setting.value = body.value
        setting.updated_at = datetime.utcnow()
        setting.updated_by_user_id = user.id
    else:
        setting = AppSetting(key=key, value=body.value, updated_by_user_id=user.id)
    session.add(setting)
    await session.commit()
    await session.refresh(setting)

    return SettingOut(key=setting.key, value=setting.value)
