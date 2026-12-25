"""South Africa: BCEA leave, UIF/SARS registrations, 15 % VAT.

Every value here was somewhere else before NI-4 and is unchanged by the move —
the bot's two companies carry `jurisdiction = 'ZA'` (migration `a4c8e2f1d7b9`)
and read exactly what the code used to hard-wire. The four corrections in
docs/ROADMAP-STAFF-PHASE2.md (SARS AA88, BCEA sick leave, the hire-date
cycle, family leave not pro-rated) are the reason these figures look the way
they do; read them before changing one.
"""
from decimal import Decimal

from app.jurisdictions import Jurisdiction
from app.models.leave_type import (
    ACCRUAL_CREDIT_BASED,
    ACCRUAL_CYCLE_12,
    ACCRUAL_CYCLE_36,
    ACCRUAL_UNTRACKED,
)

# BCEA-aligned defaults (Basic Conditions of Employment Act), per tenant —
# editable afterwards. Every cycle runs from the employee's hire date, never
# from 1 January (Session 4d). Sick carries no fixed figure: its pot is derived
# from the tenant's working week (30 days on a 5-day week, 36 on a 6-day one).
LEAVE_TYPE_TEMPLATE: tuple[dict, ...] = (
    {"code": "annual", "name_display": "Annual leave", "default_days_per_cycle": Decimal("21"), "accrual_mode": ACCRUAL_CYCLE_12},
    {"code": "sick", "name_display": "Sick leave", "default_days_per_cycle": None, "accrual_mode": ACCRUAL_CYCLE_36},
    {"code": "family_responsibility", "name_display": "Family responsibility leave", "default_days_per_cycle": Decimal("3"), "accrual_mode": ACCRUAL_CYCLE_12},
    # Session 24-ONB. the operator found the gap by comparing the generated contract
    # with the signed one: clause 6 promised "Maternity Leave, 4 months unpaid,
    # per BCEA" from a HARD-CODED table row, while no such leave type existed.
    #
    # `untracked` is deliberate, not a shortcut (the operator’s call): BCEA §25 grants
    # four consecutive months per BIRTH, which is an EVENT, not a cycle. None of
    # the accrual modes model an event, and inventing one would put a speculative
    # branch into the engine 4d had to repair.
    {"code": "maternity", "name_display": "Maternity leave", "default_days_per_cycle": None, "accrual_mode": ACCRUAL_UNTRACKED},
    {"code": "unpaid", "name_display": "Unpaid leave", "default_days_per_cycle": None, "accrual_mode": ACCRUAL_UNTRACKED},
    # 4h: spending earned public-holiday/Sunday credits (no per-cycle figure).
    {"code": "time_off_in_lieu", "name_display": "Time off in lieu", "default_days_per_cycle": None, "accrual_mode": ACCRUAL_CREDIT_BASED},
)

#: Consulted by contract clause 6 BEFORE the accrual-mode branch, because these
#: types are `untracked` in the engine — and "Unpaid, by agreement" would be a
#: materially wrong thing to print next to Maternity Leave in a signed contract.
#: BCEA §25 grants four consecutive months; the employer does not pay it, the
#: employee claims UIF.
STATUTORY_ENTITLEMENT_TEXT = {
    "maternity": "4 consecutive months, unpaid by the Employer (BCEA s25; UIF may be claimed)",
}

PACKAGE = Jurisdiction(
    code="ZA",
    name="South Africa",
    adjective="South African",
    statutes="BCEA/UIF/SARS",
    holiday_country="ZA",
    vat_rate=Decimal("0.15"),
    leave_type_template=LEAVE_TYPE_TEMPLATE,
    statutory_entitlement_text=STATUTORY_ENTITLEMENT_TEXT,
    # BCEA s22(2): 30 days on a 5-day week, 36 on a 6-day week.
    sick_days_per_working_day=6,
    leave_gates=True,
    national_id_kind="sa_id",
    tax_registrations=True,
    registration_task=(
        "UIF registration",
        "Hand the employee information form to the accountant for UIF registration (uFiling).",
    ),
)
