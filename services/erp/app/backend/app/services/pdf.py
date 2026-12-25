"""
Invoice PDF rendering. DB -> PDF, always (never the other way around — v1 pain point).

Bill-To data is a live link (decision 2026-07-01): the PDF always reflects the
recipient's CURRENT CRM data, not a point-in-time snapshot.
"""
import base64
import math
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Optional

from jinja2 import Environment, FileSystemLoader
from weasyprint import HTML

from app import jurisdictions
from app.core import regional
from app.core.templating import markup_autoescape
from app.core.timezone import business_now, to_business
from app.services import bitcoin_pricing, branding, guest_site
from app.models.company import Company
from app.models.employee import Employee
from app.models.employment_contract import EmploymentContract
from app.models.invoice import Invoice, InvoiceLineItem
from app.models.leave_type import ACCRUAL_CYCLE_36, ACCRUAL_UNTRACKED
from app.models.person import Person
from app.models.tenant import Tenant
from app.services import leave_balance, payroll_math
from app.utils.workdays import WorkWeek

APP_DIR = Path(__file__).resolve().parent.parent  # backend/app/
TEMPLATES_DIR = APP_DIR / "templates"
INVOICES_DIR = Path("/app/data/invoices")  # persisted rendered PDFs, per tenant

# Autoescape policy: `app/core/templating.py`, which explains why it is shared
# with the email environment and what was wrong before (SEC-B-17). The templates
# here take free text a user typed — `item.description`, `recipient.name`,
# `invoice.customer_reference`, the address, the VAT number — so this is the
# difference between rendering a description and rendering markup.
_env = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=markup_autoescape(),
)


class BlockedResourceError(Exception):
    """A template tried to load something from outside the document."""


def _data_uri_only_fetcher(url: str):
    """The only fetcher these documents get. `data:` in, everything else out.

    Raising rather than returning empty bytes is deliberate: a silently missing
    logo is a support ticket nobody can diagnose, while an exception names the
    URL in the traceback.
    """
    if url.startswith("data:"):
        from weasyprint.urls import default_url_fetcher

        return default_url_fetcher(url)
    raise BlockedResourceError(
        f"PDF templates may only embed data: URIs; refused {url[:80]!r}"
    )


def _render_pdf(html_str: str) -> bytes:
    """Single choke point for every PDF in this module.

    Exists so the url_fetcher above cannot be forgotten by the next generator
    added here — there were seven separate `HTML(string=...).write_pdf()` calls
    before B/1, and seven places to forget it is six too many.
    """
    return HTML(string=html_str, url_fetcher=_data_uri_only_fetcher).write_pdf()


def _sast(value, fmt: str = "%d %b %Y %H:%M") -> str:
    """Render a stored instant in business time — see app/core/timezone.py.

    Registered as a filter so the template says what it means: `sold_at | sast`
    reads as "the moment of the sale, in the time the bar keeps". Plain dates are
    left to strftime; a date has no timezone to get wrong.
    """
    return to_business(value).strftime(fmt)


_env.filters["sast"] = _sast
# NI-2 b2: "R" for a ZAR invoice exactly as before, the code or sign of any
# other currency the invoice was issued in (core/regional.CURRENCIES).
_env.filters["currency_symbol"] = regional.currency_symbol
# GS-BTC: "2 %" / "2.5 %" on the receipt, the same text the pay page uses.
_env.filters["percent_label"] = lambda v: bitcoin_pricing.label(Decimal(str(v))) if v is not None else ""


def _logo_data_uri(tenant: Tenant) -> Optional[str]:
    # the test box-1 ②: documents print on white, so the document logo wins where the
    # company has one; otherwise the one logo it has, as before.
    full_path = branding.logo_file(tenant.logo_document_path or tenant.logo_path)
    if full_path is None or not full_path.is_file():
        return None
    ext = full_path.suffix.lstrip(".").lower()
    mime = "jpeg" if ext in ("jpg", "jpeg") else ext
    data = base64.b64encode(full_path.read_bytes()).decode("ascii")
    return f"data:image/{mime};base64,{data}"


def _resolve_recipient(recipient_person: Optional[Person], recipient_company: Optional[Company]) -> dict:
    if recipient_company:
        return {
            "name": recipient_company.name,
            "address": recipient_company.primary_address,
            "vat_number": recipient_company.vat_number,
        }
    if recipient_person:
        return {
            "name": f"{recipient_person.first_name} {recipient_person.last_name}",
            "address": recipient_person.address,
            "vat_number": None,  # persons don't carry a VAT number
        }
    return {"name": "(no recipient)", "address": None, "vat_number": None}


def render_invoice_html(
    invoice: Invoice,
    line_items: list[InvoiceLineItem],
    tenant: Tenant,
    recipient_person: Optional[Person],
    recipient_company: Optional[Company],
    bitcoin=None,
) -> str:
    """`bitcoin` is an `invoice_bitcoin.PdfOffer` or None (INV-BTC-1): the pay
    link and QR under the bank details, which stay either way."""
    template = _env.get_template("invoice.html.jinja")
    return template.render(
        tenant=tenant,
        invoice=invoice,
        # NI-4: the rate stored with the invoice, not today's.
        vat_rate_label=jurisdictions.stored_vat_rate_label(invoice.vat_rate, tenant),
        line_items=line_items,
        recipient=_resolve_recipient(recipient_person, recipient_company),
        logo_data_uri=_logo_data_uri(tenant),
        # GS-1: the company's standard number (Company settings → Contact).
        contact=guest_site.contact_of(tenant),
        bitcoin=bitcoin,
    )


def render_invoice_pdf(
    invoice: Invoice,
    line_items: list[InvoiceLineItem],
    tenant: Tenant,
    recipient_person: Optional[Person],
    recipient_company: Optional[Company],
    bitcoin=None,
) -> bytes:
    html_str = render_invoice_html(invoice, line_items, tenant, recipient_person, recipient_company, bitcoin)
    return _render_pdf(html_str)


def render_leave_request_pdf(request, employee, leave_type, tenant: Tenant, decided_by_name: Optional[str] = None) -> bytes:
    """Printable leave request form (Session 4b): the paper step — one print,
    two signatures (employee + employer), then filed in the personnel folder.
    Rendered live from the DB and never persisted (unlike invoice PDFs)."""
    template = _env.get_template("leave_request.html.jinja")
    html_str = template.render(
        request=request,
        employee=employee,
        leave_type=leave_type,
        tenant=tenant,
        decided_by_name=decided_by_name,
        logo_data_uri=_logo_data_uri(tenant),
    )
    return _render_pdf(html_str)


def _format_peak_season(ps) -> str:
    """'15 November - 15 January' — the window repeats yearly, so no year is shown."""
    start = date(2000, ps.start_month, ps.start_day).strftime("%d %B")
    end = date(2000, ps.end_month, ps.end_day).strftime("%d %B")
    return f"{start} – {end}"


def _leave_rows(leave_types: list, working_days: WorkWeek) -> list[dict]:
    """Clause 6's table, built from the tenant's OWN leave configuration.

    Hard-coding the BCEA figures here would let the contract and the quota engine
    drift apart — the exact failure 4d had to repair. base_entitlement() is the same
    function the balance calculation uses, so the printed number is by construction
    the number the system will enforce. Untracked types (unpaid) carry no figure.
    Statutory wording (maternity) comes from the company's jurisdiction package.
    """
    statutory = working_days.jurisdiction.statutory_entitlement_text if working_days.jurisdiction else {}
    rows = []
    for lt in sorted(leave_types, key=lambda t: LEAVE_TYPE_ORDER.get(t.code, 99)):
        if lt.code in statutory:
            entitlement = statutory[lt.code]
        elif lt.accrual_mode == ACCRUAL_UNTRACKED:
            entitlement = "Unpaid, by agreement"
        elif lt.accrual_mode == ACCRUAL_CYCLE_36:
            days = leave_balance.base_entitlement(lt, working_days)
            entitlement = f"{days:g} days over a 36-month cycle (BCEA)"
        else:
            days = leave_balance.base_entitlement(lt, working_days)
            entitlement = f"{days:g} working days per leave cycle (12 months)"
        rows.append({"name": lt.name_display, "entitlement": entitlement})
    return rows


# Print order for clause 6 — the order the operator’s template uses, which reads from
# "most days" to "least" rather than alphabetically.
LEAVE_TYPE_ORDER = {
    "annual": 0, "sick": 1, "family_responsibility": 2, "maternity": 3,
    "personal": 4, "other": 5, "unpaid": 6,
}

def render_employment_contract_pdf(
    contract: EmploymentContract,
    employee: Employee,
    tenant: Tenant,
    leave_types: list,
    working_days: WorkWeek,
    peak_seasons: list,
) -> bytes:
    """The employment contract (Session 4e), both tenants from one template.

    Rebuilt from EmploymentContract_tenant A_Template.docx for structure; several
    clauses were rewritten because the original fell short of the BCEA (clause 4.1 in
    particular). See docs/ROADMAP-STAFF-PHASE2.md -> 4e for the full list.
    Rendered live from the DB and never persisted — the SIGNED copy lives in OneDrive
    and is linked via contract.content_pdf_path.
    """
    template = _env.get_template("employment_contract.html.jinja")
    html_str = template.render(
        contract=contract,
        employee=employee,
        tenant=tenant,
        leave_rows=_leave_rows(leave_types, working_days),
        peak_seasons=[_format_peak_season(p) for p in peak_seasons],
        # NI-4: the company's currency — its own or the installation's.
        currency=regional.effective_currency(tenant),
        logo_data_uri=_logo_data_uri(tenant),
        generated_at=business_now(),
    )
    return _render_pdf(html_str)


# Display labels for the information form's section A. Free-form vocabulary that only
# exists to be printed — nothing branches on it.
_FIELD_LABELS = {
    "male": "Male", "female": "Female", "other": "Other", "prefer_not_to_say": "Prefer not to say",
    "single": "Single", "married": "Married", "divorced": "Divorced",
    "widowed": "Widowed", "life_partner": "Life partner",
    "permanent": "Permanent", "part_time": "Part-time", "casual": "Casual", "contractor": "Contractor",
}


def render_employee_information_form_pdf(
    employee: Employee,
    tenant: Tenant,
    days_per_week: int,
) -> bytes:
    """The Employee Information & Registration Form (Session 4e).

    Rebuilt from Elton's filled-in scan, which carries the footer of a generator that
    existed in v1/Cowork but never made it into v2. Handed to the accountant for SARS /
    UIF registration, so the field set follows the scan exactly rather than our own
    idea of what is useful.

    Rendered live from the DB and never persisted — the signed copy goes to OneDrive.
    """
    hours = employee.working_hours_per_day
    est_monthly = payroll_math.monthly_from_hourly(employee.hourly_rate, hours, days_per_week) \
        if employee.hourly_rate else None

    template = _env.get_template("employee_information_form.html.jinja")
    html_str = template.render(
        employee=employee,
        tenant=tenant,
        currency=regional.effective_currency(tenant),
        labels=lambda v: _FIELD_LABELS.get(v) if v else None,
        employment_type_label=_FIELD_LABELS.get(employee.employment_type, employee.employment_type),
        hours_per_day=hours if hours is not None else payroll_math.DEFAULT_WORKING_HOURS_PER_DAY,
        uses_default_hours=hours is None,
        est_monthly=est_monthly,
        formula=payroll_math.formula_text(
            employee.hourly_rate, hours, days_per_week, regional.effective_currency(tenant)
        )
        if employee.hourly_rate else None,
        # A permit is a fact of the record, not something to infer from nationality:
        # "South African" is free text and a permanent resident is not a citizen either.
        needs_permit=bool(employee.work_permit_number or employee.work_permit_expires),
        # Empty fields print a rule to write on — the form is also used on paper, and a
        # blank line is an instruction where "None" is a bug.
        blank="__________________",
        logo_data_uri=_logo_data_uri(tenant),
        generated_at=business_now(),
    )
    return _render_pdf(html_str)


_RATING_LABELS = {
    "excellent": "Excellent", "good": "Good",
    "satisfactory": "Satisfactory", "needs_improvement": "Needs improvement",
}


def _fmt_days(value: Optional[Decimal]) -> str:
    """5.00 -> "5", 5.50 -> "5.5", None -> "0".

    Leave days come out of Numeric(5,2), so they arrive as Decimal("5.00"), and a
    document that says "5.00 days carried over" reads like a spreadsheet, not like a
    signed agreement. Uses payroll_math's trim so the whole system rounds and prints
    decimals one way — this exact trap (Decimal's :g keeps trailing zeros, unlike
    float's) has now bitten the formula line and this table.
    """
    return payroll_math.trim_decimal(value) if value is not None else "0"


def render_annual_review_pdf(
    review,
    employee: Employee,
    tenant: Tenant,
    completed_by_name: Optional[str] = None,
) -> bytes:
    """The annual review sheet (Session 4e) — printed for the conversation, marked up,
    signed by both, filed.

    Respects the release gate: a side that has not released its preparation prints as
    withheld rather than in full. Both sides prepare without seeing the other's view
    (that is what the gate is for), and a PDF that ignores it would walk around the
    gate on paper. Once the review is completed, everything prints — by then both sides
    have seen it in the meeting.
    """
    template = _env.get_template("annual_review.html.jinja")
    html_str = template.render(
        review=review,
        employee=employee,
        tenant=tenant,
        completed_by_name=completed_by_name,
        rating=lambda v: _RATING_LABELS.get(v, "—") if v else "—",
        days=_fmt_days,
        logo_data_uri=_logo_data_uri(tenant),
        generated_at=business_now(),
    )
    return _render_pdf(html_str)


def render_certificate_of_service_pdf(
    employee: Employee,
    tenant: Tenant,
    period_from: date,
    period_to: date,
    remuneration: Optional[str],
    termination_reason: Optional[str],
) -> bytes:
    """The MANDATORY exit document (BCEA s42), in the real employer's look.

    Facts only — its content is enumerated by the Act, and a performance assessment
    does not belong on it. termination_reason renders ONLY when passed: s42(1)(g)
    puts the reason on the certificate solely at the employee's request.
    """
    template = _env.get_template("certificate_of_service.html.jinja")
    html_str = template.render(
        employee=employee,
        tenant=tenant,
        period_from=period_from,
        period_to=period_to,
        remuneration=remuneration,
        termination_reason=termination_reason,
        logo_data_uri=_logo_data_uri(tenant),
        generated_at=business_now(),
    )
    return _render_pdf(html_str)


def render_proof_of_work_pdf(
    cert,
    employee: Employee,
    employer_tenant: Tenant,
    brand_tenant: Tenant,
    duties: list[str],
) -> bytes:
    """The voluntary reference certificate (POWC, decisions D9-D13).

    brand_tenant styles the page, employer_tenant is named in it — the ONLY place in
    the project where those two deliberately diverge (always tenant B's look, the operator
    2026-07-16: the brand is known and trusted locally; the text still names the real
    employer so the document cannot mislead). The certificate renders from the stored
    SNAPSHOT (cert.skills_snapshot, cert.punctuality/reliability), never live data —
    an issued certificate must not change after the fact (D11).
    """
    template = _env.get_template("proof_of_work_certificate.html.jinja")
    html_str = template.render(
        cert=cert,
        employee=employee,
        employer_tenant=employer_tenant,
        brand_tenant=brand_tenant,
        duties=duties,
        rating=lambda v: _RATING_LABELS.get(v, v) if v else "—",
        logo_data_uri=_logo_data_uri(brand_tenant),
        generated_at=business_now(),
    )
    return _render_pdf(html_str)


def render_hr_form_html(form, tenant: Tenant, employee: Optional[Employee]) -> str:
    """An HR / disciplinary form (HR-1) — prefilled when `employee` is given, a blank
    sheet otherwise. The registry entry (app/services/hr_forms.py) carries the title,
    template and, for warnings, the validity; see there for why nothing is stored."""
    template = _env.get_template(form.template)
    return template.render(
        title=form.title,
        form_key=form.key,
        form_version=form.version,
        final=form.final,
        valid_months=form.valid_months,
        employee=employee,
        tenant=tenant,
        logo_data_uri=_logo_data_uri(tenant),
        generated_at=business_now(),
    )


def render_hr_form_pdf(form, tenant: Tenant, employee: Optional[Employee]) -> bytes:
    return _render_pdf(render_hr_form_html(form, tenant, employee))


# ── Till receipt geometry ────────────────────────────────────────
#
# A till roll is 80mm wide and has no height: it is cut where the receipt ends.
# CSS cannot say that. `size` accepts two lengths, one length, or a page-size
# keyword — there is no `<length> auto` form, so `size: 80mm auto` (Session 16)
# is invalid, and WeasyPrint drops the whole declaration and falls back to its
# default page size, A4. That is exactly what the operator printed on 2026-07-28: a
# full sheet where a 80mm slip belonged.
#
# So the height is MEASURED. One layout pass on a deliberately over-tall page
# tells us where the content actually stops; the real render then uses that
# height, and the result is verified to be a single page before it goes out.
RECEIPT_WIDTH_MM = 80
RECEIPT_MARGIN_MM = 4
#: Taller than any basket anyone will ever ring up — the probe page only has to
#: be big enough that the content is not split across pages while we measure it.
_RECEIPT_PROBE_HEIGHT_MM = 3000
#: A receipt shorter than this is possible but prints badly: thermal cutters need
#: a little paper to grip.
_RECEIPT_MIN_HEIGHT_MM = 40
_MM_PER_CSS_PX = 25.4 / 96  # WeasyPrint lays out in CSS pixels


#: Boxes that may be as tall as the PAPER rather than as tall as their content,
#: and therefore say nothing about where the receipt ends. The page box is the
#: sheet we asked for; the root and body boxes can be stretched to fill it
#: depending on layout. Measuring any of them on a 3000mm probe page would
#: "measure" 3000mm — and the single-page check downstream would happily pass a
#: three-metre receipt, because one very long page IS one page.
_STRETCHABLE_TAGS = {"html", "body"}


def _content_bottom_px(page) -> Optional[float]:
    """Where the laid-out content ends on this page, in CSS pixels.

    Walks the box tree the layout engine produced and takes the lowest edge of
    any box that is sized by its own content. Returns None if the tree holds
    nothing measurable, so the caller falls back rather than emitting a nonsense
    page size.
    """
    root = getattr(page, "_page_box", None)
    if root is None:
        return None
    bottom = 0.0
    stack = list(getattr(root, "children", ()) or ())
    while stack:
        box = stack.pop()
        stack.extend(getattr(box, "children", ()) or ())
        if getattr(box, "element_tag", None) in _STRETCHABLE_TAGS:
            continue
        position_y = getattr(box, "position_y", None)
        margin_height = getattr(box, "margin_height", None)
        if position_y is None or not callable(margin_height):
            continue
        try:
            bottom = max(bottom, float(position_y) + float(margin_height()))
        except (TypeError, ValueError):
            pass
    return bottom or None


def render_receipt_pdf(
    sale,
    lines: list,
    tenant: Tenant,
    seller_name: Optional[str],
    payment_label: str,
    vat_rate_label: str,
) -> bytes:
    """The till receipt (Session 16, D84) — 80mm roll, not a shrunken A4 page.

    Rendered live from the stored sale and never persisted. Unlike an invoice PDF
    (which is saved per version because it is a document that gets re-sent), a
    receipt is handed over once and can always be rebuilt byte-identically: every
    figure on it is a SNAPSHOT column on the sale and its lines, so re-rendering
    a year later cannot pick up a changed price. That property is what lets the
    archive export (Session 16-B) render on demand instead of storing files.

    Everything the template needs is passed in rather than looked up here — the
    seller's name, the payment label, the VAT rate — because a receipt must not
    grow a live dependency by accident. That is the whole difference from the
    invoice renderer, which resolves the recipient on every render on purpose.

    No logo (the operator, 2026-07-29). See the note in the template.
    """
    template = _env.get_template("receipt.html.jinja")

    def _html(height_mm: int) -> str:
        return template.render(
            sale=sale,
            lines=lines,
            tenant=tenant,
            seller_name=seller_name,
            payment_label=payment_label,
            vat_rate_label=vat_rate_label,
            # "2" not "2.00": a receipt says two beers. Same trim the leave
            # figures use, so the whole app prints decimals one way.
            qty=payroll_math.trim_decimal,
            page_width_mm=RECEIPT_WIDTH_MM,
            page_height_mm=height_mm,
            page_margin_mm=RECEIPT_MARGIN_MM,
        )

    # Pass 1 — lay it out on an over-tall page and see where it stops.
    probe = HTML(string=_html(_RECEIPT_PROBE_HEIGHT_MM), url_fetcher=_data_uri_only_fetcher).render()
    bottom_px = _content_bottom_px(probe.pages[0]) if probe.pages else None
    if bottom_px is None:
        height_mm = _RECEIPT_PROBE_HEIGHT_MM
    else:
        # + the bottom margin, then round up: a fraction of a millimetre short
        # pushes the last line onto a second page.
        height_mm = int(math.ceil(bottom_px * _MM_PER_CSS_PX)) + RECEIPT_MARGIN_MM
        height_mm = max(_RECEIPT_MIN_HEIGHT_MM, min(_RECEIPT_PROBE_HEIGHT_MM, height_mm))

    # Pass 2 — the real render, then VERIFY. Measuring is an estimate; the page
    # count is the fact. If the fit was a hair too tight the content spills onto
    # a second page, which on a roll means a stray scrap of paper falling out of
    # the cutter — so grow and retry rather than ship it.
    #
    # The growth is geometric and capped at the probe height, which pass 1 has
    # already PROVEN holds the whole receipt. That is what makes this terminate
    # at a working answer instead of a slightly-less-wrong one: a fixed number of
    # small increments could run out before it ever fit.
    for _ in range(8):
        document = HTML(string=_html(height_mm), url_fetcher=_data_uri_only_fetcher).render()
        if len(document.pages) <= 1:
            return document.write_pdf()
        if height_mm >= _RECEIPT_PROBE_HEIGHT_MM:
            break
        height_mm = min(_RECEIPT_PROBE_HEIGHT_MM, int(height_mm * 1.6) + 10)
    return document.write_pdf()


def save_invoice_pdf(tenant: Tenant, invoice: Invoice, pdf_bytes: bytes) -> str:
    """Persist the rendered PDF to disk and return the relative path (stored on invoice.pdf_path)."""
    tenant_dir = INVOICES_DIR / tenant.name
    tenant_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{invoice.invoice_number}-v{invoice.version}.pdf"
    full_path = tenant_dir / filename
    full_path.write_bytes(pdf_bytes)
    return str(full_path.relative_to(INVOICES_DIR.parent))
