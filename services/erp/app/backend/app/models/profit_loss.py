"""What a paid document is, in profit and loss (FIN-PL-1, 2026-12-19).

Most paid documents simply count: an invoice a customer paid is income, a bill
we paid is an expense. A few are money that moved without anybody earning or
spending it, and one case is money that was counted already. The document says
so in `profit_loss_treatment` (on `invoices` and on `incoming_invoices`), and
services/profit_loss.py shows those amounts in their own block under the
result instead of dropping them.
"""

#: An explicit "this counts", for the one case where the default is not "it
#: counts": a bill the rentals module booked as an investment.
COUNTED = "counted"

#: key -> label. Every key here means "not part of profit and loss".
NOT_COUNTED: dict[str, str] = {
    "investment": "Investment",
    "loan": "Loan",
    "private": "Private or owner",
    "transfer": "Transfer between own accounts",
    # A booking platform keeps its commission from the payout AND sends an
    # invoice for it. The payout already carries the fee as an expense.
    "already_deducted": "Already deducted from a payout",
}

TREATMENTS = (COUNTED, *NOT_COUNTED)
