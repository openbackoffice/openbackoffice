from datetime import date
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app import jurisdictions
from app.core import regional
from app.core.database import get_session
from app.models.tenant import Tenant
from app.models.user import User
from app.api.v1.deps import admin_user, current_user, user_permissions
from app.core.permissions import Permissions
from app.models.company import Company
from app.models.user_permission import UserTenantPermission
from app.services import accounting_filing, branding, rental_documents, tenant_admin, tenant_crm
from app.services.guest_automation import GUEST_SIGNATURE_SETTINGS_KEY
from app.services import guest_site
from app.services.notifications import HR_NOTIFY_SETTINGS_KEY
from app.utils.workdays import DEFAULT_WORKING_DAYS, WORKING_DAYS_SETTINGS_KEY

router = APIRouter(prefix="/tenants", tags=["tenants"])


class JurisdictionOut(BaseModel):
    """What the UI needs to know about a package (NI-4)."""
    model_config = ConfigDict(extra="forbid")
    code: str
    label: str
    staff_notice: str
    #: SARS/UIF fields, the SARS export, the UIF onboarding task.
    tax_registrations: bool
    #: The default rate a company of this jurisdiction starts from, in percent.
    vat_rate_percent: Decimal


def _percent(rate: Optional[Decimal]) -> Optional[Decimal]:
    """0.15 -> 15, 0.081 -> 8.1 (the API speaks percent, the column a fraction)."""
    if rate is None:
        return None
    return (Decimal(rate) * 100).quantize(Decimal("0.01")).normalize()


def jurisdiction_out(package) -> Optional[JurisdictionOut]:
    if package is None:
        return None
    return JurisdictionOut(
        code=package.code, label=package.label, staff_notice=package.staff_notice,
        tax_registrations=package.tax_registrations,
        vat_rate_percent=_percent(package.vat_rate),
    )


class TenantBasicOut(BaseModel):
    """Just enough for the company selectors every user sees (Profile default
    company, Finance tenant filter) — no VAT/bank detail."""
    model_config = ConfigDict(extra="forbid")
    id: int
    name: str
    display_name: str
    # NI-2: what the badge and the accent need, for every signed-in user —
    # colours are not confidential, and a badge must render for anyone who
    # sees a row of that company.
    kind: str
    accent_color: Optional[str]
    accent_color_deep: Optional[str]
    # NI-2 b2: the currency this company's amounts are shown in — its own or,
    # when it has none, the installation's. Never null.
    currency: str
    # NI-4: which country's labour law Staff applies for this company, null =
    # none. Not confidential, and every Staff screen needs it to decide what
    # to show; the server enforces the same answer on its own routes.
    jurisdiction: Optional[JurisdictionOut]


class TenantOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    name: str
    display_name: str
    kind: str
    accent_color: Optional[str]
    accent_color_deep: Optional[str]
    # NI-2 b2: the company's OWN currency, null = the installation's. The
    # effective value is `currency_effective`, so the form can show both.
    currency: Optional[str]
    currency_effective: str
    invoice_prefix: Optional[str]
    legal_name: Optional[str]
    registration_no: Optional[str]
    vat_number: Optional[str]
    vat_enabled: bool
    # NI-4: the company's own rate in percent (null = its jurisdiction's), and
    # the rate that applies. `vat_rate_percent_effective` null with
    # `vat_enabled` true cannot be saved.
    vat_rate_percent: Optional[Decimal]
    vat_rate_percent_effective: Optional[Decimal]
    jurisdiction: Optional[str]
    jurisdiction_detail: Optional[JurisdictionOut]
    physical_address: Optional[str]
    postal_address: Optional[str]
    invoice_email: Optional[str]
    invoice_due_days: int
    late_payment_note: Optional[str]
    logo_path: Optional[str]
    logo_url: Optional[str]
    #: the test box-1: the logo printed on documents; None = they print `logo_url`.
    logo_document_url: Optional[str]
    bank_name: Optional[str]
    bank_account_holder: Optional[str]
    bank_account_number: Optional[str]
    bank_branch_name: Optional[str]
    bank_branch_code: Optional[str]
    bank_swift_bic: Optional[str]
    # Leave module (Session 4b): which weekdays count as working days when
    # computing leave workdays (0=Monday .. 6=Sunday). tenant B can add 5/6 for
    # peak-time weekend shifts; default is Mon-Fri.
    leave_working_days: list[int]
    # Session 4f: who gets this tenant's HR notifications (self-service leave
    # request filed / review prep completed). None = nobody, sends are skipped.
    hr_notify_user_id: Optional[int]
    # Session 9 (D33): the TEAM signature under automated guest mails — custom
    # HTML plus an optional image URL (the future WhatsApp Business QR slot).
    # Empty = default "The <account> Team" block.
    guest_signature_html: Optional[str]
    guest_signature_image_url: Optional[str]
    # GS-1: the company's standard number (shown on invoices, in signatures
    # and as {{contact_phone}}), whether it takes WhatsApp, and who to try if
    # nobody answers (one line per person, guest-facing).
    contact_phone: Optional[str] = None
    contact_whatsapp: bool = False
    contact_fallback: Optional[str] = None
    # FIN-FILE-1: rclone path of this company's accounting folder, e.g.
    # `onedrive:Project OpenBackoffice/tenant A/Accounting`. Null = sent and
    # paid invoices of this company are not filed automatically.
    accounting_root: Optional[str] = None
    # RENT-FIN-2: who gets the rentals' document tasks (the bank statement
    # separately: whoever looks after the account), and from when they are made.
    rental_docs_owner_user_id: Optional[int] = None
    rental_docs_bank_owner_user_id: Optional[int] = None
    rental_docs_from: Optional[date] = None
    # The CRM card that IS this company (D168). Read-only here: it is created
    # and kept in step by services/tenant_crm.py, never chosen by hand.
    crm_company_id: Optional[int]
    # NI-2: why `name` and `invoice_prefix` can no longer change, e.g.
    # ["invoices", "mailboxes"]. Empty = both are still editable.
    locked_by: list[str]


class TenantCreate(BaseModel):
    """NI-2. `name` (the slug) and `invoice_prefix` are derived when omitted —
    the form shows the derivation via /tenants/suggest and lets the admin
    correct it before anything uses them."""
    model_config = ConfigDict(extra="forbid")
    kind: str = "company"
    display_name: str = Field(min_length=1, max_length=120)
    name: Optional[str] = None
    invoice_prefix: Optional[str] = None
    accent_color: Optional[str] = None


class TenantSuggestOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    invoice_prefix: str


class TenantUpdate(BaseModel):
    """
    `name` and `invoice_prefix` are accepted only while `locked_by` is empty
    (NI-2, services/tenant_admin.py). `logo_path` is never set here — it has
    its own upload route, which is the only thing that writes a logo file.
    """
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = None
    invoice_prefix: Optional[str] = None
    kind: Optional[str] = None
    accent_color: Optional[str] = None
    accent_color_deep: Optional[str] = None
    #: null or "" = back to the installation's currency (NI-2 b2).
    currency: Optional[str] = None
    display_name: Optional[str] = None
    legal_name: Optional[str] = None
    registration_no: Optional[str] = None
    vat_number: Optional[str] = None
    vat_enabled: Optional[bool] = None
    #: NI-4. Percent (8.1), null = the jurisdiction's default.
    vat_rate_percent: Optional[Decimal] = None
    #: NI-4. A code from GET /tenants/jurisdictions, null or "" = none.
    jurisdiction: Optional[str] = None
    physical_address: Optional[str] = None
    postal_address: Optional[str] = None
    invoice_email: Optional[str] = None
    invoice_due_days: Optional[int] = None
    late_payment_note: Optional[str] = None
    bank_name: Optional[str] = None
    bank_account_holder: Optional[str] = None
    bank_account_number: Optional[str] = None
    bank_branch_name: Optional[str] = None
    bank_branch_code: Optional[str] = None
    bank_swift_bic: Optional[str] = None
    leave_working_days: Optional[list[int]] = None  # stored in tenants.settings JSON
    hr_notify_user_id: Optional[int] = None         # stored in tenants.settings JSON
    guest_signature_html: Optional[str] = None      # stored in tenants.settings JSON
    guest_signature_image_url: Optional[str] = None  # stored in tenants.settings JSON
    contact_phone: Optional[str] = None             # stored in tenants.settings JSON
    contact_whatsapp: Optional[bool] = None         # stored in tenants.settings JSON
    contact_fallback: Optional[str] = None          # stored in tenants.settings JSON
    accounting_root: Optional[str] = None  # stored in tenants.settings JSON (FIN-FILE-1)
    rental_docs_owner_user_id: Optional[int] = None       # settings JSON (RENT-FIN-2)
    rental_docs_bank_owner_user_id: Optional[int] = None  # settings JSON (RENT-FIN-2)
    rental_docs_from: Optional[date] = None               # settings JSON (RENT-FIN-2)


_TENANT_OUT_FIELDS = set(TenantOut.model_fields.keys()) - {
    "logo_url", "logo_document_url", "leave_working_days", "hr_notify_user_id",
    "guest_signature_html", "guest_signature_image_url", "locked_by",
    "contact_phone", "contact_whatsapp", "contact_fallback",
    "accounting_root", "rental_docs_owner_user_id", "rental_docs_bank_owner_user_id",
    "rental_docs_from",
    "currency_effective", "vat_rate_percent", "vat_rate_percent_effective",
    "jurisdiction_detail",
}


def _basic_out(t: Tenant) -> TenantBasicOut:
    return TenantBasicOut(
        id=t.id, name=t.name, display_name=t.display_name, kind=t.kind,
        accent_color=t.accent_color, accent_color_deep=t.accent_color_deep,
        currency=regional.effective_currency(t),
        jurisdiction=jurisdiction_out(jurisdictions.of_tenant(t)),
    )


async def _tenant_out(session: AsyncSession, t: Tenant) -> TenantOut:
    logo_url = branding.logo_url(t.logo_path)
    working_days = (t.settings or {}).get(WORKING_DAYS_SETTINGS_KEY) or DEFAULT_WORKING_DAYS
    guest_sig = (t.settings or {}).get(GUEST_SIGNATURE_SETTINGS_KEY) or {}
    contact = guest_site.contact_of(t)
    return TenantOut(
        **t.model_dump(include=_TENANT_OUT_FIELDS),
        logo_url=logo_url,
        logo_document_url=branding.logo_url(t.logo_document_path),
        currency_effective=regional.effective_currency(t),
        vat_rate_percent=_percent(t.vat_rate),
        vat_rate_percent_effective=_percent(jurisdictions.effective_vat_rate(t)),
        jurisdiction_detail=jurisdiction_out(jurisdictions.of_tenant(t)),
        leave_working_days=list(working_days),
        hr_notify_user_id=(t.settings or {}).get(HR_NOTIFY_SETTINGS_KEY),
        guest_signature_html=guest_sig.get("html"),
        guest_signature_image_url=guest_sig.get("image_url"),
        contact_phone=contact.phone or None,
        contact_whatsapp=contact.whatsapp,
        contact_fallback=contact.fallback or None,
        accounting_root=accounting_filing.accounting_root(t),
        rental_docs_owner_user_id=(t.settings or {}).get(rental_documents.OWNER_KEY),
        rental_docs_bank_owner_user_id=(t.settings or {}).get(rental_documents.BANK_OWNER_KEY),
        rental_docs_from=rental_documents.docs_from(t),
        locked_by=await tenant_admin.usage(session, t),
    )


@router.get("", response_model=list[TenantOut])
async def list_tenants(
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    # Deliberately no tenant_id filter — this IS the cross-tenant admin endpoint
    # (Company Settings needs to show/edit both tenant A and tenant B), gated by
    # admin_user instead of the usual per-request tenant scope.
    result = await session.exec(select(Tenant).order_by(Tenant.display_name))
    return [await _tenant_out(session, t) for t in result.all()]


@router.get("/jurisdictions", response_model=list[JurisdictionOut])
async def list_jurisdictions(admin: User = Depends(admin_user)):
    """The packages this release ships — the choice in Company settings (NI-4).
    Declared before /{tenant_id}, like /basic."""
    return [jurisdiction_out(p) for p in jurisdictions.REGISTRY.values()]


@router.get("/basic", response_model=list[TenantBasicOut])
async def list_tenants_basic(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """
    Unlike list_tenants (admin-only, full VAT/bank detail), this is available to any
    authenticated user — the company selectors (Profile default company, Finance
    tenant filter) need id/display_name for both tenants regardless of role
    (scoping-decisions.md: all 3 users see both tenants).
    Declared before /{tenant_id} on purpose — same static-vs-parameterized route
    ordering rule as users.py's /me/... routes.

    NI-2 b: filtered by `user_tenant_permissions`. Until then every signed-in
    account saw every company's name, which with a person as a tenant (N2)
    would have put a private person's name in front of every employee login.
    """
    query = select(Tenant).order_by(Tenant.display_name)
    if user.role == "admin":
        # ⚠️ A deliberate EXCEPTION to "the tenant filter runs unconditionally"
        # (CLAUDE.md §4, `tenant_scope`): admins see every tenant here. the operator’s
        # decision of 2026-09-26, taken knowingly against the recommendation
        # to filter admins too. Names and colours only — an admin already
        # reads the full records through `list_tenants`. Pinned by
        # `test_basic_admin_sees_every_tenant_by_decision`; changing it is a
        # new decision, not a cleanup.
        pass
    else:
        query = query.where(Tenant.id.in_(perms.tenant_ids or {-1}))
    result = await session.exec(query)
    return [_basic_out(t) for t in result.all()]


async def _apply_identity(session: AsyncSession, t: Tenant, updates: dict) -> None:
    """Validate and apply the NI-2 identity fields; pops them from `updates`.

    Slug and prefix follow `tenant_admin.usage`: once an invoice, receipt,
    mailbox or instance setting uses them, a CHANGE is refused. Sending the
    current value back is not a change — the settings form posts every field.
    """
    if "kind" in updates:
        kind = updates.pop("kind")
        if kind not in tenant_admin.KINDS:
            raise tenant_admin.TenantRuleError("Kind is company or person.")
        t.kind = kind
    if "accent_color" in updates:
        t.accent_color = tenant_admin.validate_accent(updates.pop("accent_color"))
        # A new brand colour makes an old second tone meaningless unless the
        # same request sets one again.
        if "accent_color_deep" not in updates:
            t.accent_color_deep = None
    if "accent_color_deep" in updates:
        t.accent_color_deep = tenant_admin.validate_accent(updates.pop("accent_color_deep"))
    if "currency" in updates:
        code = (updates.pop("currency") or "").strip().upper() or None
        if code is not None and code not in regional.CURRENCIES:
            raise tenant_admin.TenantRuleError(f"Currency not offered: {code}")
        t.currency = code
    if "jurisdiction" in updates:
        try:
            t.jurisdiction = jurisdictions.validate_code(updates.pop("jurisdiction"))
        except ValueError as exc:
            raise tenant_admin.TenantRuleError(str(exc))
    if "vat_rate_percent" in updates:
        percent = updates.pop("vat_rate_percent")
        if percent is None:
            t.vat_rate = None
        else:
            rate = (Decimal(percent) / 100).quantize(Decimal("0.0001"))
            if rate < 0 or rate > jurisdictions.VAT_RATE_MAX:
                raise tenant_admin.TenantRuleError(
                    f"VAT rate must be between 0 and {jurisdictions.VAT_RATE_MAX * 100:.0f} percent."
                )
            if rate * 100 != Decimal(percent):
                raise tenant_admin.TenantRuleError("VAT rate takes at most two decimals.")
            t.vat_rate = rate

    new_name = updates.pop("name", None)
    new_prefix = updates.pop("invoice_prefix", None)
    if new_name is not None:
        new_name = tenant_admin.validate_slug(new_name)
    if new_prefix is not None:
        new_prefix = tenant_admin.validate_prefix(new_prefix)
    changes_name = new_name is not None and new_name != t.name
    changes_prefix = new_prefix is not None and new_prefix != (t.invoice_prefix or "")
    if not (changes_name or changes_prefix):
        return
    locked_by = await tenant_admin.usage(session, t)
    if locked_by:
        raise tenant_admin.TenantRuleError(
            "Short name and invoice prefix are fixed once they are in use ("
            + ", ".join(locked_by) + ")."
        )
    if changes_name:
        clash = (await session.exec(
            select(Tenant).where(Tenant.name == new_name, Tenant.id != t.id)
        )).first()
        if clash:
            raise tenant_admin.TenantRuleError("Another company already uses this short name.")
        t.name = new_name
    if changes_prefix:
        if new_prefix in await tenant_admin.taken_prefixes(session, exclude_id=t.id):
            raise tenant_admin.TenantRuleError("Another company already uses this invoice prefix.")
        t.invoice_prefix = new_prefix


@router.get("/suggest", response_model=TenantSuggestOut)
async def suggest_identity(
    display_name: str,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """What POST would derive for this name — the form shows it as a preview."""
    return TenantSuggestOut(
        name=await tenant_admin.unique_slug(session, display_name),
        invoice_prefix=await tenant_admin.derive_prefix(session, display_name),
    )


@router.post("", response_model=TenantOut, status_code=201)
async def create_tenant(
    body: TenantCreate,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """NI-2: a company or a person the installation works for.

    The creating admin gets the company in `user_tenant_permissions` straight
    away. Without it the admin would create a company they cannot open (D45:
    admin is not a master key), and the next step — Company settings — would
    already fail.
    """
    try:
        t = await tenant_admin.create(
            session, display_name=body.display_name, kind=body.kind, name=body.name,
            invoice_prefix=body.invoice_prefix, accent_color=body.accent_color,
            creator_id=admin.id,
        )
    except tenant_admin.TenantRuleError as exc:
        raise HTTPException(400, str(exc))
    try:
        await session.commit()
    except IntegrityError:  # two admins, same name, same second
        await session.rollback()
        raise HTTPException(409, "Another company was just created with this short name.")
    await session.refresh(t)
    return await _tenant_out(session, t)


@router.get("/{tenant_id}", response_model=TenantOut)
async def get_tenant(
    tenant_id: int,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    t = await session.get(Tenant, tenant_id)
    if not t:
        raise HTTPException(404, "Tenant not found")
    return await _tenant_out(session, t)


@router.put("/{tenant_id}", response_model=TenantOut)
async def update_tenant(
    tenant_id: int,
    body: TenantUpdate,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    t = await session.get(Tenant, tenant_id)
    if not t:
        raise HTTPException(404, "Tenant not found")
    updates = body.model_dump(exclude_unset=True)
    try:
        await _apply_identity(session, t, updates)
    except tenant_admin.TenantRuleError as exc:
        raise HTTPException(400, str(exc))
    if "leave_working_days" in updates:
        # Lives inside the settings JSON, not as its own column. Reassign the
        # dict (never mutate in place) so SQLAlchemy detects the JSON change.
        days = updates.pop("leave_working_days")
        if not days or any(d < 0 or d > 6 for d in days):
            raise HTTPException(400, "leave_working_days must be a non-empty list of weekdays 0 (Mon) - 6 (Sun)")
        t.settings = {**(t.settings or {}), WORKING_DAYS_SETTINGS_KEY: sorted(set(days))}
    if "hr_notify_user_id" in updates:
        # Settings-JSON field like leave_working_days. Explicit null clears it.
        notify_id = updates.pop("hr_notify_user_id")
        if notify_id is not None:
            notify_user = await session.get(User, notify_id)
            if not notify_user or not notify_user.is_active:
                raise HTTPException(400, "hr_notify_user_id must reference an active user")
        t.settings = {**(t.settings or {}), HR_NOTIFY_SETTINGS_KEY: notify_id}
    if "accounting_root" in updates:
        # Settings-JSON field (FIN-FILE-1). Checked here, where it is typed: a
        # Windows path saved silently would fail every filing job later.
        try:
            root = accounting_filing.normalise_root(updates.pop("accounting_root"))
        except accounting_filing.FilingRefused as exc:
            raise HTTPException(400, str(exc))
        t.settings = {**(t.settings or {}), accounting_filing.ACCOUNTING_ROOT_SETTINGS_KEY: root}
    for field, key in (("rental_docs_owner_user_id", rental_documents.OWNER_KEY),
                       ("rental_docs_bank_owner_user_id", rental_documents.BANK_OWNER_KEY)):
        # RENT-FIN-2: settings-JSON user like hr_notify_user_id; null = the first admin.
        if field in updates:
            uid = updates.pop(field)
            if uid is not None:
                owner = await session.get(User, uid)
                if not owner or not owner.is_active or owner.role == "service":
                    raise HTTPException(400, f"{field} must reference an active user")
            t.settings = {**(t.settings or {}), key: uid}
    if "rental_docs_from" in updates:
        start = updates.pop("rental_docs_from")
        # Null = set again on the next pass (the first of that month).
        t.settings = {**(t.settings or {}),
                      rental_documents.FROM_KEY: start.replace(day=1).isoformat() if start else None}
    contact_keys = {"contact_phone": "phone", "contact_whatsapp": "whatsapp",
                    "contact_fallback": "fallback"}
    if any(k in updates for k in contact_keys):
        cfg = dict((t.settings or {}).get(guest_site.CONTACT_SETTINGS_KEY) or {})
        for key, slot in contact_keys.items():
            if key in updates:
                value = updates.pop(key)
                cfg[slot] = bool(value) if slot == "whatsapp" else (value or "").strip()
        t.settings = {**(t.settings or {}), guest_site.CONTACT_SETTINGS_KEY: cfg}
    if "guest_signature_html" in updates or "guest_signature_image_url" in updates:
        # Merged partial update — each field is independently editable/clearable.
        sig = dict((t.settings or {}).get(GUEST_SIGNATURE_SETTINGS_KEY) or {})
        if "guest_signature_html" in updates:
            sig["html"] = updates.pop("guest_signature_html")
        if "guest_signature_image_url" in updates:
            sig["image_url"] = updates.pop("guest_signature_image_url")
        t.settings = {**(t.settings or {}), GUEST_SIGNATURE_SETTINGS_KEY: sig}
    for field, value in updates.items():
        setattr(t, field, value)
    if t.vat_enabled and jurisdictions.effective_vat_rate(t) is None:
        # NI-4: no jurisdiction to take a default from, and none entered — a
        # VAT-registered company whose invoices could not say at what rate.
        raise HTTPException(400, "Enter the VAT rate: this company has no jurisdiction to take it from.")
    session.add(t)
    # Company Settings owns the shared fields, so the CRM card follows on every
    # save (D168). Doing it here rather than on read means the card is correct
    # for anyone who looks, including the users who cannot open this screen —
    # which is the whole reason the card exists.
    await tenant_crm.ensure_tenant_company(session, t, admin.id)
    await session.commit()
    await session.refresh(t)
    return await _tenant_out(session, t)


@router.delete("/{tenant_id}", status_code=204)
async def delete_tenant(
    tenant_id: int,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """Only an EMPTY tenant — one nothing points at but its own rights rows and
    its own CRM card. Anything else is 409 naming the tables that hold rows, so
    the admin knows it is data, not a bug. There is no "delete with contents":
    that would be a purge, and a purge is not a settings-screen button."""
    t = await session.get(Tenant, tenant_id)
    if not t:
        raise HTTPException(404, "Tenant not found")
    remaining = await tenant_admin.blocking_rows(session, t)
    if remaining:
        listed = ", ".join(f"{name} ({n})" for name, n in sorted(remaining.items()))
        raise HTTPException(409, f"This company still has data: {listed}.")
    logo_paths = (t.logo_path, t.logo_document_path)
    card_id = t.crm_company_id
    for row in (await session.exec(
        select(UserTenantPermission).where(UserTenantPermission.tenant_id == t.id)
    )).all():
        await session.delete(row)
    t.crm_company_id = None
    session.add(t)
    await session.flush()
    if card_id is not None:
        card = await session.get(Company, card_id)
        if card is not None:
            await session.delete(card)
    await session.delete(t)
    try:
        await session.commit()
    except IntegrityError:
        # The CRM card carries links (notes, people) that no tenant_id reveals.
        await session.rollback()
        raise HTTPException(409, "This company's CRM card is still linked to other records.")
    for path in logo_paths:
        branding.remove_logo_files(path)
    return Response(status_code=204)


#: the test box-1 ②: `app` is the logo shown in the app and used in mail, `document` the
#: one printed on white paper. One route with a parameter, so both slots keep
#: the same shrinking, naming and clean-up.
_LOGO_FIELDS = {"app": "logo_path", "document": "logo_document_path"}


def _logo_field(variant: str) -> str:
    if variant not in _LOGO_FIELDS:
        raise HTTPException(422, "variant is app or document")
    return _LOGO_FIELDS[variant]


@router.post("/{tenant_id}/logo", response_model=TenantOut)
async def upload_tenant_logo(
    tenant_id: int,
    file: UploadFile = File(...),
    variant: str = Query("app"),
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """Replace the company logo. Shrunk on arrival, original discarded
    (services/branding.py has the measurements behind the numbers)."""
    t = await session.get(Tenant, tenant_id)
    if not t:
        raise HTTPException(404, "Tenant not found")
    raw = await file.read(branding.MAX_UPLOAD_BYTES + 1)
    try:
        processed = branding.process_logo(raw)
    except branding.LogoError as exc:
        raise HTTPException(400, str(exc))
    field = _logo_field(variant)
    old = getattr(t, field)
    stem = f"tenant-{t.id}" if variant == "app" else f"tenant-{t.id}-document"
    setattr(t, field, branding.store_logo(stem, processed))
    session.add(t)
    await session.commit()
    branding.remove_logo_files(old)
    await session.refresh(t)
    return await _tenant_out(session, t)


@router.delete("/{tenant_id}/logo", response_model=TenantOut)
async def delete_tenant_logo(
    tenant_id: int,
    variant: str = Query("app"),
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    t = await session.get(Tenant, tenant_id)
    if not t:
        raise HTTPException(404, "Tenant not found")
    field = _logo_field(variant)
    old = getattr(t, field)
    setattr(t, field, None)
    session.add(t)
    await session.commit()
    branding.remove_logo_files(old)
    await session.refresh(t)
    return await _tenant_out(session, t)
