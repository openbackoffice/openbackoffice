"""Jurisdiction packages: the labour and tax law a company's staff module follows.

NI-4 (2026-09-26). Until here South African law was written into the code:
public holidays subtracted from every leave quota, the BCEA leave types behind
one button, UIF/SARS fields and exports, contract and certificate templates
citing the BCEA, Rand on every payslip figure, and a 15 % VAT literal in four
places. On a Swiss installation all of that applied silently.

── What a package is (the operator, 2026-09-26) ──────────────────────────────────

A property of the COMPANY (`tenants.jurisdiction`), not of the installation:
one installation may hold a South African company and a Swiss person. The
value is a code in `REGISTRY`, or NULL for "no jurisdiction". There is no
plugin system and no interface for a package nobody writes — but a second
country would be one file next to `za.py` and one line in `REGISTRY`.

── A company WITHOUT a jurisdiction (decision (a)) ──────────────────────────

Staff stays usable, and no country's rules are applied:

    leave counting      no public holidays subtracted, no statutory gates
                        (sick 1/26, family after four months); leave types are
                        created by hand, the cycle mechanics stay available
    money               the company's currency (`regional.effective_currency`)
                        — true for every company, a package does not set it
    documents           contract, certificates and the information form are
                        refused: a contract citing the wrong law is worse than
                        none
    registrations       no SARS export, no UIF task, no ID check digit
    VAT                 the company must enter its own rate before it may
                        switch VAT on

The frontend reads the same answer from `/tenants/basic` and hides the
South-African screens; the server refuses them regardless (CLAUDE.md §4:
hiding is not a permission).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional


@dataclass(frozen=True)
class Jurisdiction:
    code: str
    #: "South Africa" — the country, as the UI names it.
    name: str
    #: "South African" — for "South African citizens", "your South African ID".
    adjective: str
    #: "BCEA/UIF/SARS" — the statutes a user recognises, shown next to the name.
    statutes: str
    #: ISO country code for the `holidays` package: the days that never count
    #: as leave taken. The CALENDAR layer is the installation's own choice
    #: (`core/regional.py`) and does not read this.
    holiday_country: str
    #: Default VAT rate as a fraction (0.15). A company may enter its own.
    vat_rate: Decimal
    #: The leave types "Seed defaults" creates for a company of this country.
    leave_type_template: tuple[dict, ...]
    #: Contract clause 6: types whose entitlement is a statute, not a figure.
    statutory_entitlement_text: dict[str, str] = field(default_factory=dict)
    #: Sick leave over a 36-month cycle without a fixed figure gets this many
    #: days per working day of the week (BCEA s22(2): six weeks' worth).
    #: None = the leave type's own figure applies.
    sick_days_per_working_day: Optional[int] = None
    #: Statutory availability gates in the leave engine (sick 1/26 during the
    #: first six months, family responsibility after four months).
    leave_gates: bool = False
    #: The scanner's `document_kind` whose check digit and birth date are
    #: verified ("sa_id"). None = no national ID rule is known.
    national_id_kind: Optional[str] = None
    #: Tax and social-insurance registration of employees (ZA: the SARS/UIF
    #: fields, the SARS export, the UIF task). False = none of it exists.
    tax_registrations: bool = False
    #: Onboarding task for a contributing employee: (title, description).
    registration_task: Optional[tuple[str, str]] = None

    @property
    def label(self) -> str:
        return f"{self.name} ({self.statutes})"

    @property
    def staff_notice(self) -> str:
        return f"Staff is configured for {self.label}."


def _registry() -> dict[str, Jurisdiction]:
    from app.jurisdictions import za

    return {za.PACKAGE.code: za.PACKAGE}


REGISTRY: dict[str, Jurisdiction] = _registry()

#: Shown in Staff for a company without a jurisdiction.
NO_JURISDICTION_NOTICE = (
    "No jurisdiction is set for this company, so no country's labour rules are "
    "applied: no public holidays in leave counting, no statutory leave types, "
    "no employment documents."
)


def get(code: Optional[str]) -> Optional[Jurisdiction]:
    return REGISTRY.get(code) if code else None


def of_tenant(tenant) -> Optional[Jurisdiction]:
    """The package a company follows, or None. Takes the tenant row or None."""
    return get(getattr(tenant, "jurisdiction", None)) if tenant is not None else None


def validate_code(code: Optional[str]) -> Optional[str]:
    """Normalised code or None; ValueError for a code no package exists for."""
    code = (code or "").strip().upper() or None
    if code is not None and code not in REGISTRY:
        raise ValueError(f"No jurisdiction package for {code}")
    return code


def suggest_for_holiday_country(country: Optional[str]) -> Optional[str]:
    """First-run proposal: the installation's holiday country, if a package
    for it exists (ZA -> ZA), else none."""
    code = (country or "").strip().upper()
    return code if code in REGISTRY else None


# ── VAT ──────────────────────────────────────────────────────────────────────

#: Largest rate accepted as a fraction (Hungary's 27 % is the EU's highest).
VAT_RATE_MAX = Decimal("0.5")


def effective_vat_rate(tenant) -> Optional[Decimal]:
    """The company's own rate, else its jurisdiction's, else None.

    Whether VAT is charged at all is `tenant.vat_enabled` — the user's statement
    that the company is registered. This only answers "at what rate"."""
    own = getattr(tenant, "vat_rate", None) if tenant is not None else None
    if own is not None:
        return Decimal(own)
    package = of_tenant(tenant)
    return package.vat_rate if package else None


def stored_vat_rate_label(stored: Optional[Decimal], tenant) -> str:
    """The label for a document already written: the rate stored with it; a
    row from before NI-4 the backfill did not reach falls back to the
    company's current rate."""
    return vat_rate_label(stored if stored is not None else effective_vat_rate(tenant))


def vat_rate_label(rate: Optional[Decimal]) -> str:
    """0.15 -> "15%", 0.081 -> "8.1%". Empty for no rate."""
    if rate is None:
        return ""
    percent = (Decimal(rate) * 100).quantize(Decimal("0.01")).normalize()
    return f"{percent:f}%"
