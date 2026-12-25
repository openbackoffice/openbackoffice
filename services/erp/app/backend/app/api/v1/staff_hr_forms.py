"""HR / disciplinary forms (HR-1): the catalogue and the printable PDFs.

Strictly tenant-bound (class 4) like the rest of Staff: the prefilled route goes
through the same employee lookup as the contract (foreign id -> 404), and the
blank route prints the caller's ACTIVE company, never one named in the request.

The wording is South African labour law (LRA, CCMA), so both PDF routes need the
company's jurisdiction — the same gate as the contract and the certificate.
"""
from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import current_user, require_jurisdiction
from app.api.v1.staff import _require_employee
from app.core.database import get_session
from app.models.tenant import Tenant
from app.models.user import User
from app.services import hr_forms
from app.services.pdf import render_hr_form_pdf

router = APIRouter(prefix="/staff", tags=["staff-hr-forms"])


class HrFormOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    title: str
    purpose: str
    version: int
    final: bool
    valid_months: int | None


def _form(key: str) -> hr_forms.HrForm:
    form = hr_forms.BY_KEY.get(key)
    if form is None:
        raise HTTPException(404, "Unknown form")
    return form


def _pdf_response(pdf_bytes: bytes, filename: str) -> Response:
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}.pdf"'},
    )


@router.get("/hr-forms", response_model=list[HrFormOut])
async def list_hr_forms(user: User = Depends(current_user)):
    """The forms in the order a case moves through them."""
    return [HrFormOut(**f.public()) for f in hr_forms.FORMS]


@router.get("/hr-forms/{form_key}/pdf")
async def blank_hr_form_pdf(
    form_key: str,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """A blank sheet in the active company's letterhead — for an applicant who has
    no record yet, or for a form to keep on paper."""
    form = _form(form_key)
    tenant = await session.get(Tenant, user.default_tenant_id)
    if tenant is None:
        raise HTTPException(404, "No active company")
    require_jurisdiction(tenant, f"The {form.title.lower()}")
    pdf_bytes = await run_in_threadpool(render_hr_form_pdf, form, tenant, None)
    return _pdf_response(pdf_bytes, form.key.replace("_", "-"))


@router.get("/employees/{employee_id}/hr-forms/{form_key}/pdf")
async def employee_hr_form_pdf(
    employee_id: int,
    form_key: str,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """The form prefilled with the employee's name, position and ID number."""
    form = _form(form_key)
    emp = await _require_employee(session, employee_id, user)
    tenant = await session.get(Tenant, emp.tenant_id)
    require_jurisdiction(tenant, f"The {form.title.lower()}")
    pdf_bytes = await run_in_threadpool(render_hr_form_pdf, form, tenant, emp)
    return _pdf_response(pdf_bytes, f"{form.key.replace('_', '-')}-{emp.last_name.lower()}")
