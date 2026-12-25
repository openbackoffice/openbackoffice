"""Expense tracking: the category list, and what a card slip was paid with (EXP-1).

the operator, 2026-12-11: "aktuell ist es ein bisschen ein black hole, wir geben
einfach aus." Reinigungsmaterial, Kaffee, Seifen, Welcome-Pralinen — paid with
a card at the till, filed nowhere, summed never.

WHERE AN EXPENSE LIVES, and why there is no `expenses` table: a recorded
expense IS an `IncomingInvoice` with `document_kind = "payment_slip"`, settled
as paid in one step. That is the row the bot's Telegram receipt already creates
(BOT-BELEG-1), so the scan, the OneDrive filing into
`03_Purchase_Receipts_Slips`, the payment trail and the tenant rules all exist.
A second table would have meant a second ledger that agrees with the first only
as long as somebody maintains both — and the bot's belege would have stayed in
the other one. the operator’s decision in the same scope-sync: "das kann gerne bei
invoices mit dabei sein, einfach standardmässig ausgeblendet weil ja immer
direkt bezahlt — soll nicht unsere in- und outcoming invoices dashboard
cluttern." Hence `GET /incoming-invoices` hides payment slips unless asked.

What is new is the two things an expense needs and an invoice does not: WHAT
KIND of spending it was, and WHOSE money went out.
"""
from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel

#: The starter list, in code. the operator chose a fixed list over a maintained one
#: so that a month's sums cannot be split by two spellings of the same thing,
#: with the door open for a category that is genuinely missing — added once
#: through `POST /expenses/categories`, selectable for everyone afterwards.
#: Keys are stored, labels are shown; renaming a label never touches history.
DEFAULT_EXPENSE_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("cleaning_supplies", "Cleaning supplies"),
    ("housekeeping_services", "Housekeeping services"),
    ("guest_supplies", "Guest supplies"),
    ("groceries_kitchen", "Groceries and kitchen"),
    ("repairs_maintenance", "Repairs and maintenance"),
    ("garden_grounds", "Garden and grounds"),
    ("tools_equipment", "Tools and equipment"),
    ("rent_lease", "Rent and lease"),
    ("utilities", "Utilities"),
    ("fuel_travel", "Fuel and travel"),
    ("office_admin", "Office and admin"),
    ("fees_licences", "Fees and licences"),
    ("insurance", "Insurance"),
    ("marketing", "Marketing"),
    ("staff_welfare", "Staff welfare"),
    ("other", "Other"),
)

#: Shown for an expense that predates the field, or one the bot booked from a
#: photograph without being told what it was for. Never stored.
UNCATEGORISED_LABEL = "Uncategorised"

#: Whose money left. Structured rather than free text, because "what is still
#: owed to a colleague" is a question a list has to be able to answer — the human
#: string on the payment row (`payments.paid_by`) is derived from this, the way
#: a counterparty address on an invoice is a snapshot of the document.
PAID_WITH_COMPANY_CARD = "company_card"
PAID_WITH_CASH = "cash"
PAID_WITH_PRIVATE_CARD = "private_card"
PAID_WITH = {
    PAID_WITH_COMPANY_CARD: "Company card",
    PAID_WITH_CASH: "Cash",
    PAID_WITH_PRIVATE_CARD: "Private card",
}
#: The two that leave somebody out of pocket. A reimbursement workflow is
#: deliberately NOT part of EXP-1 (the operator: "nur Zahlart festhalten"); this is
#: what the list filters on in the meantime.
PAID_WITH_ADVANCED = (PAID_WITH_CASH, PAID_WITH_PRIVATE_CARD)


def paid_by_label(paid_with: Optional[str], person: Optional[str]) -> Optional[str]:
    """The sentence that goes onto the payment row, e.g. "Private card (a colleague)"."""
    label = PAID_WITH.get(paid_with or "")
    if label is None:
        return None
    person = (person or "").strip()
    return f"{label} ({person})" if person else label


class ExpenseCategory(SQLModel, table=True):
    """A category somebody added because the fixed list was missing one.

    Global on purpose, not per company: both companies buy cleaning materials,
    and a category that exists for one and not the other would make the two
    sheets incomparable. `key` is generated from the label once and then frozen,
    because it is what the expense rows store.
    """
    __tablename__ = "expense_categories"

    id: Optional[int] = Field(default=None, primary_key=True)
    key: str = Field(unique=True, index=True)
    label: str
    created_at: datetime = Field(default_factory=datetime.utcnow)
    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
