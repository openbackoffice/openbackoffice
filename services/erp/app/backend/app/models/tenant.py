from decimal import Decimal
from typing import Optional
from sqlalchemy import Column, ForeignKey, Integer, JSON, Numeric
from sqlmodel import Field, SQLModel


class Tenant(SQLModel, table=True):
    __tablename__ = "tenants"

    id: Optional[int] = Field(default=None, primary_key=True)
    # The slug. Part of file paths (invoice archive, POS exports) and of mailbox
    # keys, so it is derived from the display name on creation and frozen once
    # anything has used it (NI-2, `services/tenant_admin.slug_locked`).
    name: str = Field(unique=True, index=True)
    display_name: str
    # NI-0 N2: a person is a tenant too ("Mandant 2: Person the operator"). Only a
    # label and a set of defaults today — a person's invoices work the same.
    kind: str = Field(default="company")  # company | person
    # The brand colour the whole accent is derived from at runtime
    # (`frontend/src/lib/themeMath.js`). NULL = the neutral default accent.
    accent_color: Optional[str] = None
    # Optional second brand tone for graphics and the badge's 400 step. NULL =
    # derived from accent_color. It exists so an installation that HAS a second
    # brand colour keeps it exactly rather than an approximation of it.
    accent_color_deep: Optional[str] = None
    settings: Optional[dict] = Field(default=None, sa_column=Column(JSON))
    # NI-2 b2: this company's currency where it differs from the installation's
    # (`core/regional`). NULL = the installation's. Read through
    # `regional.effective_currency`, never directly: a NULL here is not "no
    # currency". Applies to what is WRITTEN from now on and to what is shown;
    # a stored invoice keeps the currency it was issued in.
    currency: Optional[str] = Field(default=None, max_length=3)
    # NI-4: the labour and tax law this company's staff module follows — a
    # code in `app/jurisdictions.REGISTRY` ("ZA"), NULL = none, and then no
    # country's rules are applied (see the package docstring).
    jurisdiction: Optional[str] = Field(default=None, max_length=8)

    # The CRM company card that IS this tenant (D168, 2026-08-02). the operator:
    # "tenant B ist ja ein Debitor für tenant A und umgekehrt. Denn nicht alle haben
    # zugriff auf die company settings, aber firmendaten und öffentlich
    # angelegte angestellte sollen dort nutzbar sein."
    #
    # Company Settings stays the single owner of the shared fields — the CRM
    # renders them read-only (services/tenant_crm.SYNCED_FIELDS). Same shape as
    # `users.person_id` (D52): one owner means the sync can run on every save
    # without a conflict story.
    #
    # `use_alter=True` for the same reason it is on `users.person_id`:
    # `companies.tenant_id` already points at `tenants`, so this column closes a
    # CIRCULAR foreign key. Postgres does not mind (both sides nullable), but
    # SQLAlchemy's create_all — which is how the TEST database is built — cannot
    # topologically sort two mutually dependent tables and raises
    # CircularDependencyError before a single test runs.
    crm_company_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("companies.id", use_alter=True, name="fk_tenants_crm_company_id"),
            nullable=True,
            index=True,
        ),
    )

    # Invoice configuration — used to render invoice PDFs and generate invoice numbers.
    # invoice_prefix: single-letter tenant code embedded in invoice numbers, e.g. INVU..., INVF...
    invoice_prefix: Optional[str] = None
    legal_name: Optional[str] = None
    registration_no: Optional[str] = None
    vat_number: Optional[str] = None
    vat_enabled: bool = Field(default=False)  # tenant B is not VAT-registered — no VAT line, title "INVOICE" not "TAX INVOICE"
    # NI-4: the company's own VAT rate as a fraction (0.081); NULL = the default
    # of its jurisdiction (`jurisdictions.effective_vat_rate`). Whether VAT is
    # charged at all is `vat_enabled` above.
    vat_rate: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(6, 4), nullable=True))
    physical_address: Optional[str] = None
    postal_address: Optional[str] = None
    invoice_email: Optional[str] = None
    invoice_due_days: int = Field(default=30)
    late_payment_note: Optional[str] = None
    # `logos/<file>` under /app/data, served at /media/logos (NI-2). Written by
    # the upload route only — see services/branding.py for the one resolver.
    logo_path: Optional[str] = None
    # the test box-1 ②: the logo printed on documents (invoices, receipts, HR PDFs),
    # which sit on WHITE paper. NULL = `logo_path` is printed, as before. The
    # app logo is previewed and shown on the dark theme; a mark drawn for that
    # is often invisible on paper, so a company may keep one of each.
    logo_document_path: Optional[str] = None

    # Own bank account — where customers pay invoices issued by this tenant
    bank_name: Optional[str] = None
    bank_account_holder: Optional[str] = None
    bank_account_number: Optional[str] = None
    bank_branch_name: Optional[str] = None
    bank_branch_code: Optional[str] = None
    bank_swift_bic: Optional[str] = None
