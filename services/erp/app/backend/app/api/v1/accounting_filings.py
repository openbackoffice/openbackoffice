"""Filing invoices into the accountants' OneDrive folders (FIN-FILE-1).

Most filing happens on its own — on send, and when an incoming invoice becomes
fully paid (services/accounting_filing.py). These routes are what a person
needs around that: see where a document went, retry a failed job, and hand
over a file the ERP does not have (a scanned supplier invoice, a proof of
payment) from the payment dialog.

Finance-gated in router.py; every read is scoped to the companies the user
may hold, like the documents themselves.
"""
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed,
    current_user,
    tenant_scope,
    user_permissions,
)
from app.core.database import get_session
from app.models.accounting_filing import (
    KIND_PROFIT_LOSS_SHEET,
    KIND_RENTAL_SHEET,
    SHEET_KINDS,
    STATUS_FAILED,
    STATUS_QUEUED,
    AccountingFiling,
)
from app.models.incoming_invoice import IncomingInvoice
from app.models.invoice import Invoice
from app.models.payment import Payment
from app.models.tenant import Tenant
from app.models.user import User
from app.services import accounting_filing, expenses, profit_loss_sheet, rental_payments_sheet

router = APIRouter(prefix="/accounting-filings", tags=["accounting-filings"])


class FilingOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    kind: str
    action: str
    target: str
    status: str
    error: Optional[str]
    invoice_id: Optional[int]
    incoming_invoice_id: Optional[int]
    payment_id: Optional[int]
    created_at: datetime
    done_at: Optional[datetime]
    #: Set once somebody has left this failure as it is (FIL-DISMISS). The
    #: document's own page keeps showing the row, so it has to be able to say
    #: that the failure is known rather than new.
    dismissed_at: Optional[datetime] = None
    #: Where this file belongs now, when that is NOT where it is (EXP-1c).
    #:
    #: Set only on the document's own page, and only for a filed row. It is
    #: what a date correction leaves behind: the month folder comes from the
    #: document's date, the target was written when the file went out, and
    #: nothing recomputed it. Null is the normal state.
    should_be_at: Optional[str] = None


class FilingStateOut(BaseModel):
    """Everything a document's page needs to show and offer filing."""
    model_config = ConfigDict(extra="forbid")
    filings: list[FilingOut]
    #: The installation has an outbox at all (false in dev, and on a box where
    #: nobody configured it).
    enabled: bool
    #: This document's company has an accounting folder set.
    root_configured: bool
    #: Incoming only: where the document would be filed from without an
    #: upload — "onedrive" (moved out of the intake folder), "mail", or null.
    document_source: Optional[str] = None


class FilingSummaryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    queued: int
    failed: int


def _out(f: AccountingFiling, should_be_at: Optional[str] = None) -> FilingOut:
    return FilingOut(
        id=f.id, tenant_id=f.tenant_id, kind=f.kind, action=f.action, target=f.target,
        status=f.status, error=f.error, invoice_id=f.invoice_id,
        incoming_invoice_id=f.incoming_invoice_id, payment_id=f.payment_id,
        created_at=f.created_at, done_at=f.done_at, dismissed_at=f.dismissed_at,
        should_be_at=should_be_at,
    )


async def _state(session: AsyncSession, perms: Permissions, document, incoming: bool) -> FilingStateOut:
    await accounting_filing.sync(session)
    column = AccountingFiling.incoming_invoice_id if incoming else AccountingFiling.invoice_id
    rows = (await session.exec(
        select(AccountingFiling)
        .where(column == document.id)
        .where(tenant_scope(AccountingFiling, perms))
        .order_by(AccountingFiling.id)
    )).all()
    tenant = await session.get(Tenant, document.tenant_id)
    # Computed HERE and not in `/open` or `/summary`: a file sitting in last
    # month's folder is not a failure, it is the tail of a correction, and a
    # correction is made on this page. The header counts are for jobs that
    # went wrong.
    return FilingStateOut(
        filings=[_out(f, await accounting_filing.misfiled_target(session, f)) for f in rows],
        enabled=accounting_filing.outbox_root() is not None,
        root_configured=accounting_filing.accounting_root(tenant) is not None,
        document_source=(
            await accounting_filing.document_source(session, document) if incoming else None
        ),
    )


@router.get("/summary", response_model=FilingSummaryOut)
async def filing_summary(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Counts for the Finance header: anything still waiting, anything failed.

    A failure somebody has left as it is drops out of the count (FIL-DISMISS),
    or the header carries it forever and stops being read.
    """
    await accounting_filing.sync(session)
    rows = (await session.exec(
        select(AccountingFiling.status)
        .where(AccountingFiling.status.in_([STATUS_QUEUED, STATUS_FAILED]))  # type: ignore[attr-defined]
        .where(AccountingFiling.dismissed_at.is_(None))  # type: ignore[union-attr]
        .where(tenant_scope(AccountingFiling, perms))
    )).all()
    return FilingSummaryOut(
        queued=sum(1 for s in rows if s == STATUS_QUEUED),
        failed=sum(1 for s in rows if s == STATUS_FAILED),
    )


@router.get("/open", response_model=list[FilingOut])
async def open_filings(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Every filing still waiting or failed, newest first.

    THE COUNTS ALONE WERE NOT ENOUGH, and the gap had a measured victim. A
    filing used to be reachable only through the document it belongs to, which
    works for the invoices and receipts that have a page — and not at all for
    the year's expense sheet, which belongs to no document and therefore
    appeared on no screen. `/summary` could count it; nothing could name it or
    retry it. On 2026-12-11 the sheet's filing sat failed for ninety minutes
    while OneDrive held a lock on the file, and the only thing that eventually
    cleared it was somebody recording an unrelated expense.

    Capped: this is a header warning, not a log. If there are more than fifty
    open jobs the problem is the outbox, not the list.

    A failure left as it is drops out here too (FIL-DISMISS). It stays on the
    document's own page, which is where the whole history of a filing lives.
    """
    await accounting_filing.sync(session)
    rows = (await session.exec(
        select(AccountingFiling)
        .where(AccountingFiling.status.in_([STATUS_QUEUED, STATUS_FAILED]))  # type: ignore[attr-defined]
        .where(AccountingFiling.dismissed_at.is_(None))  # type: ignore[union-attr]
        .where(tenant_scope(AccountingFiling, perms))
        # Failed first: a queued job is probably about to go on its own, a
        # failed one is waiting for a person. Ascending gets that for free,
        # "failed" sorting before "queued", and the test says so out loud so
        # that renaming a status cannot quietly reverse the list.
        .order_by(AccountingFiling.status, AccountingFiling.id.desc())  # type: ignore[attr-defined]
        .limit(50)
    )).all()
    return [_out(f) for f in rows]


@router.get("/invoice/{invoice_id}", response_model=FilingStateOut)
async def invoice_filings(
    invoice_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    inv = await session.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "Invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    return await _state(session, perms, inv, incoming=False)


@router.get("/incoming/{incoming_invoice_id}", response_model=FilingStateOut)
async def incoming_filings(
    incoming_invoice_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    inv = await session.get(IncomingInvoice, incoming_invoice_id)
    if not inv:
        raise HTTPException(404, "Incoming invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    return await _state(session, perms, inv, incoming=True)


@router.post("/incoming/{incoming_invoice_id}/upload", response_model=FilingStateOut, status_code=201)
async def upload_for_incoming(
    incoming_invoice_id: int,
    file: UploadFile = File(...),
    proof_of_payment: bool = Form(False),
    paid_on: Optional[date] = Form(None),
    payment_id: Optional[int] = Form(None),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """File a document chosen in the payment dialog.

    `proof_of_payment` false: the supplier invoice itself, into Creditors of
    the invoice's month. True: a POP, into 05_Proof_of_Payments of the month
    the money moved (`paid_on`).
    """
    inv = await session.get(IncomingInvoice, incoming_invoice_id)
    if not inv:
        raise HTTPException(404, "Incoming invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    if payment_id is not None:
        payment = await session.get(Payment, payment_id)
        if payment is None or payment.incoming_invoice_id != inv.id:
            raise HTTPException(400, "That payment does not belong to this invoice.")
    data = await file.read(accounting_filing.MAX_UPLOAD_BYTES + 1)
    try:
        filing = await accounting_filing.file_upload(
            session, inv, proof_of_payment=proof_of_payment,
            filename=file.filename or "document", data=data, paid_on=paid_on,
            payment_id=payment_id, user_id=user.id,
        )
    except accounting_filing.FilingRefused as exc:
        raise HTTPException(400, str(exc))
    await session.commit()
    accounting_filing.publish([filing])
    await session.refresh(inv)
    return await _state(session, perms, inv, incoming=True)


@router.post("/{filing_id}/retry", response_model=FilingOut)
async def retry_filing(
    filing_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    filing = await session.get(AccountingFiling, filing_id)
    if not filing:
        raise HTTPException(404, "Filing not found")
    assert_tenant_allowed(filing.tenant_id, perms)

    if filing.kind in SHEET_KINDS and filing.status == STATUS_FAILED:
        """A year's sheet is the one filing nobody can upload again.

        Every other failed job holds a file somebody chose, and `retry` tells
        them so when the outbox copy is gone: "Upload it again." For
        a sheet the ERP builds that sentence names an action that does not
        exist — the file is derived from the database and there is no door in
        the app to hand one over. The old answer, before this route learned
        the difference, was to record an unrelated expense and let the rebuild
        happen as a side effect.

        So a retry of the sheet BUILDS IT AGAIN from the rows as they are now.
        That is also the better answer when the file is still there: the sheet
        is derived data, and a rebuild can only be more current than the copy
        that failed to go out.
        """
        year = accounting_filing.sheet_year(filing)
        if year is not None:
            if filing.kind in (KIND_PROFIT_LOSS_SHEET, KIND_RENTAL_SHEET):
                sheet = profit_loss_sheet if filing.kind == KIND_PROFIT_LOSS_SHEET else rental_payments_sheet
                rebuilt = await sheet.rebuild(
                    session, tenant=await session.get(Tenant, filing.tenant_id),
                    year=year, user_id=user.id,
                )
            else:
                rebuilt = await expenses.rebuild_sheet(
                    session, tenant_id=filing.tenant_id, year=year, user_id=user.id
                )
            if rebuilt is None:
                raise HTTPException(
                    409,
                    "The sheet could not be built again. Check that this company "
                    "has an accounting folder set.",
                )
            await session.commit()
            accounting_filing.publish([rebuilt])
            return _out(rebuilt)

    try:
        filing = await accounting_filing.retry(session, filing)
    except accounting_filing.FilingRefused as exc:
        raise HTTPException(409, str(exc))
    return _out(filing)


@router.post("/{filing_id}/relocate", response_model=FilingOut)
async def relocate_filing(
    filing_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Move an already filed document into the folder its date now names.

    What this is for: correcting the date on a slip changed which month it
    belongs to, and the file had already gone to the old month. Before this
    route the ERP had no way to say so and no way to fix it. The year's sheet
    was equally wrong and is now rebuilt without asking, because it is derived
    from the rows; this is not, so it is a button.

    A BUTTON RATHER THAN A SIDE EFFECT, deliberately (the operator, 2026-12-13).
    Moving a document inside the accountants' folder is the one thing the ERP
    does to a file somebody else may already have booked against, and a `PUT`
    that silently rearranges their folders is a `PUT` nobody can audit. The
    screen says which folder it will move to before anything happens.
    """
    filing = await session.get(AccountingFiling, filing_id)
    if not filing:
        raise HTTPException(404, "Filing not found")
    assert_tenant_allowed(filing.tenant_id, perms)
    try:
        filing = await accounting_filing.relocate(session, filing)
    except accounting_filing.FilingRefused as exc:
        raise HTTPException(409, str(exc))
    return _out(filing, await accounting_filing.misfiled_target(session, filing))


@router.post("/{filing_id}/dismiss", response_model=FilingOut)
async def dismiss_filing(
    filing_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Leave a failed filing as it is, and take it out of the open count.

    The failure this exists for cannot be retried away. "A different file
    named X is already in that folder" means a person filed the document by
    hand, and the host script refuses to overwrite anything that is not the
    year's sheet - deliberately, because a scanned invoice is evidence. So the
    job is permanently refused, and before this route the Finance header kept
    saying so on every page, forever.

    Hiding it is not the same as pretending it worked: the row keeps its
    status and its error on the document's page, and a later retry brings it
    straight back into the count.
    """
    filing = await session.get(AccountingFiling, filing_id)
    if not filing:
        raise HTTPException(404, "Filing not found")
    assert_tenant_allowed(filing.tenant_id, perms)
    try:
        filing = await accounting_filing.dismiss(session, filing, user_id=user.id)
    except accounting_filing.FilingRefused as exc:
        raise HTTPException(409, str(exc))
    return _out(filing)
