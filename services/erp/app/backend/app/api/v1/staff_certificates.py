"""Exit documents (Session 4e): Certificate of Service + Proof of Work Certificate.

Two legally distinct documents from one data base:

- Certificate of Service — MANDATORY at exit (BCEA s42). Facts only, enumerated by
  the Act; the reason for leaving appears solely at the employee's request. Real
  employer's look. Rendered live, never stored: it is pure function of the record.

- Proof of Work Certificate (POWC) — VOLUNTARY reference, issued at exit or any time
  on the employee's request, possibly repeatedly. Stored as its own row per issuing
  (a snapshot, D11). Always carries tenant B's look while naming the real employer —
  the one sanctioned branding/tenant divergence in the project.

Strictly tenant-bound (class 4) like the rest of the staff module.
"""
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.api.v1.deps import current_user, require_jurisdiction
from app.core import regional
from app.models.annual_review import AnnualReview, RATING_SCALE
from app.models.employee import Employee
from app.models.employment_contract import EmploymentContract
from app.models.proof_of_work_certificate import ProofOfWorkCertificate
from app.models.tenant import Tenant
from app.models.user import User
from app.services import instance_values
from app.services.pdf import render_certificate_of_service_pdf, render_proof_of_work_pdf

router = APIRouter(prefix="/staff", tags=["staff-certificates"])

# The POWC's brand tenant (look + logo), regardless of the real employer. See the
# module docstring for the exception itself. WHICH company that is belongs to the
# installation since NI-1 (`instance_values.CERTIFICATE_BRAND_TENANT`); empty or
# unknown = the employer's own letterhead.


# ── Schemas ──────────────────────────────────────────────────────

class PowcPrefill(BaseModel):
    """What the issuing dialog starts from: ratings pulled from the most recent
    completed review (D9), skills from the employee record (D12). All overridable —
    the certificate stores what was actually printed (D11)."""
    model_config = ConfigDict(extra="forbid")
    punctuality: Optional[str]
    reliability: Optional[str]
    source_review_id: Optional[int]
    source_review_year: Optional[int]
    skills: list
    period_from: Optional[date]
    period_to: date


class PowcCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    period_from: date
    period_to: date
    punctuality: Optional[str] = None
    reliability: Optional[str] = None
    # Present when the ratings started from a review — provenance for the audit
    # trail (D10). The values themselves may have been overridden (D11).
    source_review_id: Optional[int] = None
    highlights: Optional[str] = None
    # A voluntary certificate exists because the employee asked for it.
    employee_requested: bool = True
    document_url: Optional[str] = None


class PowcUpdate(BaseModel):
    """After issuing, only the pointer to the signed copy may change — the certificate
    itself is a snapshot and stays frozen."""
    model_config = ConfigDict(extra="forbid")
    document_url: Optional[str] = None


class PowcOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    employee_id: int
    issued_at: datetime
    issued_by_user_id: int
    period_from: date
    period_to: date
    punctuality: Optional[str]
    reliability: Optional[str]
    rating_source: str
    source_review_id: Optional[int]
    highlights: Optional[str]
    skills_snapshot: list
    employee_requested: bool
    document_url: Optional[str]


# ── Helpers ──────────────────────────────────────────────────────

async def _require_employee(session: AsyncSession, employee_id: int, user: User) -> Employee:
    emp = await session.get(Employee, employee_id)
    if not emp or emp.tenant_id != user.default_tenant_id:
        raise HTTPException(404, "Employee not found")
    return emp


async def _latest_completed_review(session: AsyncSession, employee_id: int) -> Optional[AnnualReview]:
    return (await session.exec(
        select(AnnualReview)
        .where(AnnualReview.employee_id == employee_id, AnnualReview.status == "completed")
        .order_by(AnnualReview.year.desc())
    )).first()


async def _current_contract(session: AsyncSession, employee_id: int) -> Optional[EmploymentContract]:
    return (await session.exec(
        select(EmploymentContract).where(
            EmploymentContract.employee_id == employee_id,
            EmploymentContract.superseded_by_id == None,  # noqa: E711
        ).order_by(EmploymentContract.version.desc())
    )).first()


# ── Certificate of Service (BCEA s42) ────────────────────────────

@router.get("/employees/{employee_id}/certificate-of-service/pdf")
async def certificate_of_service_pdf(
    employee_id: int,
    end_date: Optional[date] = Query(default=None),
    termination_reason: Optional[str] = Query(default=None),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """The mandatory exit certificate. end_date defaults to the recorded end of
    employment, and to today while none is recorded. termination_reason prints
    ONLY when passed — s42(1)(g) puts it on the certificate solely at the
    employee's request, so absence of the param is absence of the request.
    """
    emp = await _require_employee(session, employee_id, user)
    if emp.hire_date is None:
        raise HTTPException(400, "Employee has no hire date — the employment period cannot be stated")
    tenant = await session.get(Tenant, emp.tenant_id)
    require_jurisdiction(tenant, "The certificate of service")
    # NI-4: stated in the company's currency (its own or the installation's).
    currency = regional.effective_currency(tenant)

    # Remuneration at leaving, from the current contract (fall back to the employee
    # snapshot). Stated the way it is paid — monthly figure preferred.
    contract = await _current_contract(session, employee_id)
    salary = (contract.salary_amount if contract else None) or emp.salary_amount
    hourly = (contract.hourly_rate if contract else None) or emp.hourly_rate
    if salary:
        remuneration = f"{currency} {salary:,.2f} per month"
    elif hourly:
        remuneration = f"{currency} {hourly:,.2f} per hour"
    else:
        remuneration = None

    pdf_bytes = await run_in_threadpool(
        render_certificate_of_service_pdf,
        emp, tenant, emp.hire_date, end_date or emp.employment_end_date or date.today(),
        remuneration, termination_reason,
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="certificate-of-service-{emp.last_name.lower()}.pdf"'},
    )


# ── Proof of Work Certificate ────────────────────────────────────

@router.get("/employees/{employee_id}/powc/prefill", response_model=PowcPrefill)
async def powc_prefill(
    employee_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """What the issuing dialog starts from. Ratings come from the most recent
    COMPLETED review (D9); if none exists the fields come back empty and the issuer
    fills them in by hand — issuing is never blocked (D10)."""
    emp = await _require_employee(session, employee_id, user)
    review = await _latest_completed_review(session, employee_id)
    return PowcPrefill(
        punctuality=review.punctuality if review else None,
        reliability=review.reliability if review else None,
        source_review_id=review.id if review else None,
        source_review_year=review.year if review else None,
        skills=emp.skills_acquired or [],
        period_from=emp.hire_date,
        # Never past the end, and never a period that has not happened yet.
        period_to=min(emp.employment_end_date or date.today(), date.today()),
    )


@router.post("/employees/{employee_id}/powc", response_model=PowcOut, status_code=201)
async def issue_powc(
    employee_id: int,
    body: PowcCreate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Issue a certificate — any authorised user, at exit or on request (D13).

    The employee's skills are snapshotted HERE: a certificate handed over in 2027
    must not change because a skill is added in 2028 (D11). rating_source records
    whether the printed judgement started from a review or was entered by hand (D10).
    """
    emp = await _require_employee(session, employee_id, user)
    for field, value in (("punctuality", body.punctuality), ("reliability", body.reliability)):
        if value is not None and value not in RATING_SCALE:
            raise HTTPException(400, f"{field} must be one of {', '.join(RATING_SCALE)}")
    if body.period_to < body.period_from:
        raise HTTPException(400, "period_to precedes period_from")
    if body.source_review_id is not None:
        review = await session.get(AnnualReview, body.source_review_id)
        if not review or review.employee_id != employee_id:
            raise HTTPException(400, "source_review_id does not belong to this employee")

    cert = ProofOfWorkCertificate(
        employee_id=employee_id,
        issued_by_user_id=user.id,
        period_from=body.period_from,
        period_to=body.period_to,
        punctuality=body.punctuality,
        reliability=body.reliability,
        rating_source="review" if body.source_review_id is not None else "manual",
        source_review_id=body.source_review_id,
        highlights=body.highlights,
        skills_snapshot=emp.skills_acquired or [],
        employee_requested=body.employee_requested,
        document_url=body.document_url,
    )
    session.add(cert)
    await session.commit()
    await session.refresh(cert)
    return PowcOut(**cert.model_dump())


@router.get("/employees/{employee_id}/powc", response_model=list[PowcOut])
async def list_powc(
    employee_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    await _require_employee(session, employee_id, user)
    certs = (await session.exec(
        select(ProofOfWorkCertificate)
        .where(ProofOfWorkCertificate.employee_id == employee_id)
        .order_by(ProofOfWorkCertificate.issued_at.desc())
    )).all()
    return [PowcOut(**c.model_dump()) for c in certs]


@router.put("/employees/{employee_id}/powc/{powc_id}", response_model=PowcOut)
async def update_powc(
    employee_id: int,
    powc_id: int,
    body: PowcUpdate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Only the OneDrive link to the signed copy — everything else is a snapshot."""
    await _require_employee(session, employee_id, user)
    cert = await session.get(ProofOfWorkCertificate, powc_id)
    if not cert or cert.employee_id != employee_id:
        raise HTTPException(404, "Certificate not found")
    cert.document_url = body.document_url
    session.add(cert)
    await session.commit()
    await session.refresh(cert)
    return PowcOut(**cert.model_dump())


@router.get("/employees/{employee_id}/powc/{powc_id}/pdf")
async def powc_pdf(
    employee_id: int,
    powc_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Render the certificate — the brand company's look, the real employer named
    (see module docstring). Renders from the stored snapshot, never live data."""
    emp = await _require_employee(session, employee_id, user)
    cert = await session.get(ProofOfWorkCertificate, powc_id)
    if not cert or cert.employee_id != employee_id:
        raise HTTPException(404, "Certificate not found")

    employer_tenant = await session.get(Tenant, emp.tenant_id)
    # The text distinguishes itself from the statutory certificate by citing
    # the BCEA — a South African document, like the one it stands next to.
    require_jurisdiction(employer_tenant, "The proof of work certificate")
    brand_name = await instance_values.get(session, instance_values.CERTIFICATE_BRAND_TENANT)
    brand_tenant = (
        (await session.exec(select(Tenant).where(Tenant.name == brand_name))).first()
        if brand_name
        else None
    ) or employer_tenant

    contract = await _current_contract(session, employee_id)
    pdf_bytes = await run_in_threadpool(
        render_proof_of_work_pdf,
        cert, emp, employer_tenant, brand_tenant, (contract.duties if contract else []) or [],
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="proof-of-work-{emp.last_name.lower()}-{cert.id}.pdf"'},
    )
