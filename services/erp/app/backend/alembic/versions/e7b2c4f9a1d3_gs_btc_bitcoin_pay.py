"""GS-BTC: Bitcoin pay page for stays, Bitcoin discount at the till, NB notes.

Revision ID: e7b2c4f9a1d3
Revises: d5e1a7c3b9f2
Create Date: 2026-10-08

Schema:
  * booking_pay_links / booking_payments  — the guest's /pay/{token} link and
                                            the BTCPay invoices behind it
  * bookings.amount_prepaid               — paid outside the ERP (card deposit,
                                            platform, EFT)
  * booking_mail_imports.deposit_amount / payment_info
  * sales.discount_amount / discount_percent — the Bitcoin discount at the till
  * crm_notes.author_id NULLABLE + crm_notes.system_author — notes the system
    writes. The purge still treats a human's note as a blocker
    (user_purge.PRIVACY_BLOCKERS), so nullability changes nothing there.

Data, each step guarded so it cannot overwrite somebody's own work:
  1. Instance values `bitcoin_discount_percent = 10` and
     `bitcoin_lightning_max_amount = 1000` (the operator, 2026-10-07/08/09: 10 %,
     changed from the 2 % of 2026-10-07 in the Durchspiel round) — only where
     a tenant named `tenant B` exists and no row is there yet, the NI-1 rule:
     a fresh installation gets no business values from the repo.
  2. NightsBridge bookings whose channel is the raw label "own web site."
     become `direct` (the mapping was missing; measured on bookings 47/48).
  3. Every imported NightsBridge mail is parsed again for the deposit and the
     payment line; `amount_prepaid` is filled where it is still empty.
     Measured before writing this: NB-123113493 Booking.com pre-paid,
     NB-123128837 and NB-123131757 card deposit on the own site.
  4. The CRM booking note the import never wrote (Mats, Jonas, Ali —
     the operator, 2026-10-08) is added for every NightsBridge booking with a linked
     person and no note pointing at that booking, as "NightsBridge mail".
  5. The default guest templates become the operator’s own texts (his edits on the
     box of 2026-10-08, German in "Du"; rental_templates.GUEST_TEMPLATES) —
     but ONLY where a row is still byte-identical to a KNOWN earlier default:
     the GS-1 text (dev, fresh installs) or his box text of 2026-10-08 (the
     only change there is the leftover "Sie" in seven places). English and
     German are compared separately. Anything edited since stays as it is.
     The new manual template `bitcoin_payment` gets its default row.
     No Bitcoin in the ordinary mails (the operator, Durchspiel 2026-10-09).

Downgrade drops the schema; data written by steps 2-5 stays (it is data).
"""
import hashlib
from types import SimpleNamespace

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e7b2c4f9a1d3"
down_revision = "d5e1a7c3b9f2"
branch_labels = None
depends_on = None

MARKER = "EXISTS (SELECT 1 FROM tenants WHERE name = 'tenant B')"
INSTANCE_VALUES = {
    "bitcoin_discount_percent": "10",
    "bitcoin_lightning_max_amount": "1000",
}

#: sha256(subject + "\x1f" + body) of every KNOWN earlier default, per
#: language: the GS-1 repo text and the operator’s box text of 2026-10-08.
_KNOWN_HASHES = {
    "on_booking": {
        "en": {
            "fc1f239435513cdf824489a969061bbcd1e60a36c00f2891db77935444c13be4",
        },
        "de": {
            "a2f004b576f12460047c5cb61366900cc825464361e559b142cdb90aa5dd9c77",
            "d15be204378780bd5127bea6fe12059dedcccf5dafd244b77cce2e05d5fc9cb2",
        },
    },
    "before_7d": {
        "en": {
            "d6cf5d947317e44d3be92bda056d0cade0e8a78526862b1c82e8af05dde24863",
            "e873d3516e0e62f2b7bf27b3c0d882eb9a9d0d99ec1a4b552de9e257c5e97d77",
        },
        "de": {
            "80b8bd8293c9a1849505e42e97935c843f73e8ea83e4289590472aed5b5123ed",
            "d97611c12b38d4d646b1005a4ae1818a350c9bc935d62884f51ecbfdb01e8d96",
        },
    },
    "before_1d": {
        "en": {
            "2fb7fd8f1915054a1bd76b351c868acbcda4561c92220722338426c79bca3d02",
        },
        "de": {
            "1da4c85a46709c9a5c13ad79fdb7ce78e80cf9f86674849c1a65d79dcc1514f9",
            "adf5e80d33130c15a1274e161aa1f086334d0373bd2b3f884cedaee1bc536243",
        },
    },
    "during_stay": {
        "en": {
            "f4c85c9fd5e60175ec38ceb845fff35a01820cef51b43d00ac066af5273dcf72",
        },
        "de": {
            "2deb351de24a8d38ae91732239f8d1d0f062fadee42db75e2a582eeaf562c5c3",
            "fa2bf8236820e2fb88951b0302c2a9ba0492868b3f16a9af571068ac7ee07472",
        },
    },
    "after_3d": {
        "en": {
            "8f3620069a6d00cfd8696f0ff9dd2a355e6df20c88369ad55a000f0002093155",
        },
        "de": {
            "5dd88eae0ca23d1be59e7e3e0c1a43d38d425f88d4675786c7d301aac3b694a6",
            "834e3ffe6dc949f225a3c71599feefbf4ed0e67e003411576cec56b8426eb2db",
        },
    },
    "review_7d": {
        "en": {
            "d45a0a8ee90396ce74a0e51612c2e3a6ecc9ebb8f66162b12ff05b3a94a0a1a6",
            "dc03024ee441d69548615465dff964d38af2f0cd7e285e8239c8938ff0906f5e",
        },
        "de": {
            "648af82d3d886f501db47636c27d220f965cb186968fb723e7bbbbf723220e1b",
            "e9c9ca76d9a213b2e0d67d6cb33230b51f85386a58332e0bd311ff18c25e77e5",
        },
    },
    "indemnity_reminder": {
        "en": {
            "f7edbd598f4162f3b1db5238fda6e470810791cc127c72c19f754bd06bd36fa6",
        },
        "de": {
            "3ddfa78b21dc9193c67df80a2caa58c898cc5c78a8d6f35fe53629d243962b65",
            "9b5c027231f7b63f539bf60f23c4cc4d74b6c8d5c437e292b655a7f43b7005be",
        },
    },
}

NOTE_AUTHOR = "NightsBridge mail"


def upgrade() -> None:
    op.alter_column("crm_notes", "author_id", existing_type=sa.Integer(), nullable=True)
    op.add_column("crm_notes", sa.Column("system_author", sa.String(), nullable=True))

    op.add_column("bookings", sa.Column("amount_prepaid", sa.Numeric(12, 2), nullable=True))
    op.add_column("booking_mail_imports", sa.Column("deposit_amount", sa.Numeric(12, 2), nullable=True))
    op.add_column("booking_mail_imports", sa.Column("payment_info", sa.String(), nullable=True))

    op.add_column(
        "sales",
        sa.Column("discount_amount", sa.Numeric(12, 2), nullable=False, server_default="0"),
    )
    op.add_column("sales", sa.Column("discount_percent", sa.Numeric(5, 2), nullable=True))

    op.create_table(
        "booking_pay_links",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("booking_id", sa.Integer(), sa.ForeignKey("bookings.id"), nullable=False),
        sa.Column("nonce", sa.String(), nullable=False),
        sa.Column("token_hash", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("last_opened_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_booking_pay_links_tenant_id", "booking_pay_links", ["tenant_id"])
    op.create_index("ix_booking_pay_links_booking_id", "booking_pay_links", ["booking_id"])
    op.create_index("ix_booking_pay_links_token_hash", "booking_pay_links", ["token_hash"], unique=True)

    op.create_table(
        "booking_payments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("booking_id", sa.Integer(), sa.ForeignKey("bookings.id"), nullable=False),
        sa.Column("link_id", sa.Integer(), sa.ForeignKey("booking_pay_links.id"), nullable=True),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("currency", sa.String(), nullable=False),
        sa.Column("list_amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("discount_percent", sa.Numeric(5, 2), nullable=False),
        sa.Column("discount_amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("methods", sa.String(), nullable=False),
        sa.Column("invoice_id", sa.String(), nullable=True),
        sa.Column("remote_status", sa.String(), nullable=True),
        sa.Column("remote_additional_status", sa.String(), nullable=True),
        sa.Column("amount_btc", sa.Numeric(16, 8), nullable=True),
        sa.Column("amount_sats", sa.BigInteger(), nullable=True),
        sa.Column("payment_uri", sa.Text(), nullable=True),
        sa.Column("bolt11", sa.Text(), nullable=True),
        sa.Column("onchain_address", sa.String(), nullable=True),
        sa.Column("remote_payments", postgresql.JSONB(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("monitoring_expires_at", sa.DateTime(), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.String(), nullable=True),
        sa.Column("flag", sa.String(), nullable=True),
        sa.Column("settled_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_booking_payments_tenant_id", "booking_payments", ["tenant_id"])
    op.create_index("ix_booking_payments_booking_id", "booking_payments", ["booking_id"])
    op.create_index("ix_booking_payments_status", "booking_payments", ["status"])
    op.create_index("ix_booking_payments_invoice_id", "booking_payments", ["invoice_id"], unique=True)

    conn = op.get_bind()
    _seed_instance_values(conn)
    _fix_own_site_channel(conn)
    _reparse_payment_info(conn)
    _backfill_booking_notes(conn)
    _update_guest_templates(conn)


def _seed_instance_values(conn) -> None:
    for key, value in INSTANCE_VALUES.items():
        conn.execute(
            sa.text(
                f"INSERT INTO app_settings (key, value, updated_at) "
                f"SELECT :k, :v, now() WHERE {MARKER} "
                f"ON CONFLICT (key) DO NOTHING"
            ),
            {"k": key, "v": value},
        )


def _fix_own_site_channel(conn) -> None:
    conn.execute(sa.text(
        "UPDATE bookings SET channel = 'direct' "
        "WHERE source = 'nightsbridge_mail' AND lower(trim(channel)) IN ('own web site.', 'own web site')"
    ))


def _reparse_payment_info(conn) -> None:
    from app.services import nightsbridge_mail

    rows = conn.execute(sa.text(
        "SELECT i.id, i.booking_id, i.total_amount, m.subject, coalesce(m.body_html, m.body_text, '') "
        "FROM booking_mail_imports i JOIN mails m ON m.id = i.mail_id WHERE i.kind = 'new'"
    )).all()
    for import_id, booking_id, total, subject, body in rows:
        try:
            parsed = nightsbridge_mail.parse_mail(subject or "", body or "")
        except nightsbridge_mail.UnreadableBookingMail:
            continue
        conn.execute(
            sa.text("UPDATE booking_mail_imports SET deposit_amount = :d, payment_info = :p WHERE id = :id"),
            {"d": parsed.deposit_amount, "p": parsed.payment_info, "id": import_id},
        )
        prepaid = nightsbridge_mail.prepaid_of(SimpleNamespace(
            payment_info=parsed.payment_info, total_amount=total, deposit_amount=parsed.deposit_amount,
        ))
        if booking_id is not None and prepaid is not None:
            conn.execute(
                sa.text("UPDATE bookings SET amount_prepaid = :a WHERE id = :id AND amount_prepaid IS NULL"),
                {"a": prepaid, "id": booking_id},
            )


def _backfill_booking_notes(conn) -> None:
    from app.services import guest_crm

    rows = conn.execute(sa.text(
        "SELECT b.id, b.channel, b.check_in, b.check_out, b.crm_person_id, p.tenant_id, pr.name "
        "FROM bookings b JOIN persons p ON p.id = b.crm_person_id "
        "JOIN properties pr ON pr.id = b.property_id "
        "WHERE b.source = 'nightsbridge_mail'"
    )).all()
    for booking_id, channel, check_in, check_out, person_id, tenant_id, unit in rows:
        exists = conn.execute(
            sa.text(
                "SELECT 1 FROM crm_notes WHERE target_type = 'person' AND target_id = :pid "
                "AND content LIKE :link LIMIT 1"
            ),
            {"pid": person_id, "link": f"%(/rentals/bookings/{booking_id})%"},
        ).first()
        if exists:
            continue
        content = guest_crm._booking_note_content(
            SimpleNamespace(id=booking_id, channel=channel, check_in=check_in, check_out=check_out),
            SimpleNamespace(name=unit),
        )
        conn.execute(
            sa.text(
                "INSERT INTO crm_notes (tenant_id, target_type, target_id, content, author_id, "
                "system_author, created_at) VALUES (:t, 'person', :pid, :c, NULL, :a, now())"
            ),
            {"t": tenant_id, "pid": person_id, "c": content, "a": NOTE_AUTHOR},
        )


def _update_guest_templates(conn) -> None:
    from app.services.rental_templates import GUEST_TEMPLATES

    def digest(subject, body) -> str:
        return hashlib.sha256(f"{subject or ''}\x1f{body or ''}".encode()).hexdigest()

    for tpl in GUEST_TEMPLATES:
        row = conn.execute(
            sa.text(
                "SELECT id, subject, body_html, subject_de, body_html_de "
                "FROM guest_message_templates WHERE property_id IS NULL AND touchpoint = :tp"
            ),
            {"tp": tpl.touchpoint},
        ).first()
        if row is None:
            conn.execute(
                sa.text(
                    "INSERT INTO guest_message_templates (property_id, touchpoint, subject, "
                    "body_html, subject_de, body_html_de, created_at, updated_at) "
                    "VALUES (NULL, :tp, :s, :b, :sd, :bd, now(), now())"
                ),
                {"tp": tpl.touchpoint, "s": tpl.subject, "b": tpl.body_html,
                 "sd": tpl.subject_de or None, "bd": tpl.body_html_de or None},
            )
            continue
        known = _KNOWN_HASHES.get(tpl.touchpoint, {"en": set(), "de": set()})
        tpl_id, subject, body, subject_de, body_de = row
        if digest(subject, body) in known["en"]:
            conn.execute(
                sa.text(
                    "UPDATE guest_message_templates SET subject = :s, body_html = :b, "
                    "updated_at = now() WHERE id = :id"
                ),
                {"s": tpl.subject, "b": tpl.body_html, "id": tpl_id},
            )
        if digest(subject_de, body_de) in known["de"]:
            conn.execute(
                sa.text(
                    "UPDATE guest_message_templates SET subject_de = :s, body_html_de = :b, "
                    "updated_at = now() WHERE id = :id"
                ),
                {"s": tpl.subject_de, "b": tpl.body_html_de, "id": tpl_id},
            )


def downgrade() -> None:
    op.drop_index("ix_booking_payments_invoice_id", table_name="booking_payments")
    op.drop_index("ix_booking_payments_status", table_name="booking_payments")
    op.drop_index("ix_booking_payments_booking_id", table_name="booking_payments")
    op.drop_index("ix_booking_payments_tenant_id", table_name="booking_payments")
    op.drop_table("booking_payments")
    op.drop_index("ix_booking_pay_links_token_hash", table_name="booking_pay_links")
    op.drop_index("ix_booking_pay_links_booking_id", table_name="booking_pay_links")
    op.drop_index("ix_booking_pay_links_tenant_id", table_name="booking_pay_links")
    op.drop_table("booking_pay_links")
    op.drop_column("sales", "discount_percent")
    op.drop_column("sales", "discount_amount")
    op.drop_column("booking_mail_imports", "payment_info")
    op.drop_column("booking_mail_imports", "deposit_amount")
    op.drop_column("bookings", "amount_prepaid")
    # System-written notes have no author; NOT NULL cannot come back while they
    # exist, and deleting them would delete data. They are removed first.
    op.execute("DELETE FROM crm_notes WHERE author_id IS NULL")
    op.drop_column("crm_notes", "system_author")
    op.alter_column("crm_notes", "author_id", existing_type=sa.Integer(), nullable=False)
