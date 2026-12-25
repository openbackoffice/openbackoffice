"""Own companies as CRM cards (D168) + the letterhead the scanner already read (D171)

Two unrelated columns sets in one revision because they ship in one session:

  * `tenants.crm_company_id` — the CRM company card that IS this tenant, plus a
    backfill that creates (or adopts) one per tenant.
  * `incoming_invoices.counterparty_*` — supplier address, VAT number,
    registration number, email and phone. The scanner has returned these since
    Session 15; nothing ever stored them, which is why "add this supplier to the
    CRM" opened an empty form on a document that had every field printed on it.

Backfill rule for the card: match an existing company of the same name under the
same tenant before creating one. tenant A has almost certainly been billing tenant B
through a hand-made card already, and a second one would split its invoices,
notes and relationships across two records that look identical in the list.
An adopted card has its Settings-owned fields OVERWRITTEN from the tenant, and
the migration prints every value it replaces — the rule "Company Settings owns
these fields" has to hold from the first minute, but nothing may vanish without
the operator seeing it.

Revision ID: e4c8a71b95d3
Revises: b7d3e05a91c4
Create Date: 2026-08-02
"""
from alembic import op
import sqlalchemy as sa


revision = "e4c8a71b95d3"
down_revision = "b7d3e05a91c4"
branch_labels = None
depends_on = None


#: company column -> tenant column. Mirrors services/tenant_crm.SYNCED_FIELDS;
#: repeated rather than imported because a migration must keep working when the
#: application code around it has moved on.
SYNCED = {
    "registration": "registration_no",
    "vat_number": "vat_number",
    "primary_address": "physical_address",
    "primary_email": "invoice_email",
}


def upgrade() -> None:
    op.add_column("tenants", sa.Column("crm_company_id", sa.Integer(), nullable=True))
    op.create_index("ix_tenants_crm_company_id", "tenants", ["crm_company_id"])
    op.create_foreign_key(
        "fk_tenants_crm_company_id", "tenants", "companies", ["crm_company_id"], ["id"]
    )

    for column in (
        "counterparty_address",
        "counterparty_vat_number",
        "counterparty_registration_no",
        "counterparty_email",
        "counterparty_phone",
    ):
        op.add_column("incoming_invoices", sa.Column(column, sa.String(), nullable=True))

    _backfill_tenant_cards()
    _backfill_employee_listings()


def _backfill_tenant_cards() -> None:
    conn = op.get_bind()
    tenants = conn.execute(
        sa.text(
            "SELECT id, name, display_name, legal_name, registration_no, vat_number, "
            "physical_address, invoice_email FROM tenants ORDER BY id"
        )
    ).mappings().all()

    for t in tenants:
        card_name = (t["legal_name"] or t["display_name"] or t["name"] or "").strip()
        if not card_name:
            print(f"[e4c8a71b95d3] tenant {t['id']} has no name at all — skipped")
            continue

        wanted = {col: t[tenant_col] for col, tenant_col in SYNCED.items()}

        existing = conn.execute(
            sa.text(
                "SELECT id, name, registration, vat_number, primary_address, primary_email "
                "FROM companies WHERE lower(name) = lower(:name) AND tenant_id = :tid "
                "ORDER BY id LIMIT 1"
            ),
            {"name": card_name, "tid": t["id"]},
        ).mappings().first()

        if existing:
            for col, new_value in wanted.items():
                old_value = existing[col]
                if (old_value or None) != (new_value or None):
                    print(
                        f"[e4c8a71b95d3] adopted card #{existing['id']} "
                        f"({card_name}): {col} {old_value!r} -> {new_value!r} "
                        "(now maintained in Settings → Company)"
                    )
            conn.execute(
                sa.text(
                    "UPDATE companies SET registration = :registration, "
                    "vat_number = :vat_number, primary_address = :primary_address, "
                    "primary_email = :primary_email, status = 'active', "
                    "updated_at = now() WHERE id = :id"
                ),
                {**wanted, "id": existing["id"]},
            )
            company_id = existing["id"]
        else:
            company_id = conn.execute(
                sa.text(
                    "INSERT INTO companies (tenant_id, name, registration, vat_number, "
                    "primary_address, primary_email, status, created_at, updated_at) "
                    "VALUES (:tid, :name, :registration, :vat_number, :primary_address, "
                    ":primary_email, 'active', now(), now()) RETURNING id"
                ),
                {**wanted, "tid": t["id"], "name": card_name},
            ).scalar_one()
            print(f"[e4c8a71b95d3] created CRM card #{company_id} for {card_name}")

        conn.execute(
            sa.text("UPDATE tenants SET crm_company_id = :cid WHERE id = :tid"),
            {"cid": company_id, "tid": t["id"]},
        )


def _backfill_employee_listings() -> None:
    """List the employees who were recorded BEFORE this feature existed.

    Without it the company cards ship empty and stay empty until somebody edits
    each personnel file — a feature whose whole point is "colleagues who cannot
    open Settings can see who works here" would have nothing to show on the day
    it arrives.

    Only fills gaps: a person who already has ANY relationship to the card is
    left exactly as they are, so a hand-curated "Director" is never demoted to
    their job title. Same rule as `tenant_crm.ensure_membership`, and the reason
    it is repeated here rather than imported is the usual one — a migration must
    keep working when the code around it has moved on.
    """
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT e.crm_person_id AS person_id, t.crm_company_id AS company_id, "
            "       e.position AS position "
            "  FROM employees e "
            "  JOIN tenants t ON t.id = e.tenant_id "
            " WHERE e.crm_person_id IS NOT NULL "
            "   AND t.crm_company_id IS NOT NULL "
            "   AND NOT EXISTS ( "
            "         SELECT 1 FROM relationships r "
            "          WHERE r.person_id = e.crm_person_id "
            "            AND r.company_id = t.crm_company_id) "
        )
    ).mappings().all()

    seen: set[tuple[int, int]] = set()
    created = 0
    for row in rows:
        key = (row["person_id"], row["company_id"])
        # An employee can hold two personnel files at the same company only in
        # theory, but the NOT EXISTS above cannot see rows this loop just added.
        if key in seen:
            continue
        seen.add(key)
        conn.execute(
            sa.text(
                "INSERT INTO relationships (person_id, company_id, role) "
                "VALUES (:person_id, :company_id, :role)"
            ),
            {
                "person_id": row["person_id"],
                "company_id": row["company_id"],
                "role": (row["position"] or "").strip() or "Employee",
            },
        )
        created += 1
    if created:
        print(f"[e4c8a71b95d3] listed {created} existing employee(s) on their company card")


def downgrade() -> None:
    # The company ROWS are deliberately left behind. They are ordinary CRM
    # contacts by the time this runs — they may carry notes, tags, relationships
    # and be referenced by invoices — so deleting them would destroy data a
    # schema rollback has no business touching. Only the link goes.
    op.drop_constraint("fk_tenants_crm_company_id", "tenants", type_="foreignkey")
    op.drop_index("ix_tenants_crm_company_id", table_name="tenants")
    op.drop_column("tenants", "crm_company_id")
    for column in (
        "counterparty_phone",
        "counterparty_email",
        "counterparty_registration_no",
        "counterparty_vat_number",
        "counterparty_address",
    ):
        op.drop_column("incoming_invoices", column)
