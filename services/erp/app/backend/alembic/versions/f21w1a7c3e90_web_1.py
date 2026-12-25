"""tenant B-WEB-1: company-site sign-ups, the welcome mail, blog by pull request.

Revision ID: f21w1a7c3e90
Revises: d4a7c2e9f1b3
Create Date: 2026-11-09

Schema:
  * newsletter_intake.site          which site's form a sign-up came from
  * newsletter_campaigns.automation a standing campaign's event ('welcome'),
                                    one per company (partial unique index)

Data:
  * the welcome campaign, seeded ONLY where the installation names a marketing
    company (app_settings `marketing_tenant_key`, renamed here from
    `brevo_tenant_key`; the bot: tenant B). The wording is
    Brevo workflow #7 verbatim (DE + EN, read 2026-11-05, archived in OneDrive
    tenant B-relaunch/brevo/), minus "View in browser": the shell brings the
    footer with address and unsubscribe link. the operator, scope sync 2026-11-09:
    "Brevo-Text so übernehmen". Editable afterwards in Marketing → Compose.
    The mailbox is the one the company's last sent campaign went out through
    (the bot: newsletter@), so no account key is written into this file.
"""
from datetime import datetime

import sqlalchemy as sa
from alembic import op

revision = "f21w1a7c3e90"
down_revision = "d4a7c2e9f1b3"
branch_labels = None
depends_on = None

WELCOME_SUBJECT_EN = "Welcome {{first_name}}"
WELCOME_SUBJECT_DE = "Willkommen {{first_name}}"
WELCOME_BODY_EN = (
    "<p><strong>Welcome on board at tenant B!</strong></p>\n"
    "<p>Thanks for signing up for news around our projects. "
    "We're just as thrilled as you are!</p>\n"
    "<p>Get in touch if you have a question or anything else that you'd like to tell us.</p>\n"
    "<p>tenant B, the town</p>"
)
WELCOME_BODY_DE = (
    "<p><strong>Willkommen an Bord bei tenant B!</strong></p>\n"
    "<p>Danke, dass Du Dich für Neuigkeiten rund um unsere Projekte angemeldet hast. "
    "Wir freuen uns genauso wie Du.</p>\n"
    "<p>Melde Dich einfach, wenn Du eine Frage hast oder uns sonst etwas sagen möchtest.</p>\n"
    "<p>tenant B, the town</p>"
)


def _seed_welcome(conn) -> None:
    key = conn.execute(
        sa.text("SELECT value FROM app_settings WHERE key = 'marketing_tenant_key'")
    ).scalar()
    if not key:
        return
    tenant_id = conn.execute(
        sa.text("SELECT id FROM tenants WHERE name = :k"), {"k": key}
    ).scalar()
    if tenant_id is None:
        return
    channel_id = conn.execute(
        sa.text(
            "SELECT id FROM newsletter_channels WHERE tenant_id = :t AND key = 'default'"
        ),
        {"t": tenant_id},
    ).scalar()
    if channel_id is None:
        return
    account = conn.execute(
        sa.text(
            "SELECT sent_from_account_key FROM newsletter_campaigns "
            "WHERE tenant_id = :t AND status = 'sent' AND sent_from_account_key IS NOT NULL "
            "ORDER BY finished_at DESC NULLS LAST, id DESC LIMIT 1"
        ),
        {"t": tenant_id},
    ).scalar()
    now = datetime.utcnow()
    conn.execute(
        sa.text(
            "INSERT INTO newsletter_campaigns "
            "(tenant_id, channel_id, subject_en, subject_de, body_en, body_de, status, "
            " automation, sent_from_account_key, created_at, updated_at) "
            "VALUES (:t, :c, :se, :sd, :be, :bd, 'automation', 'welcome', :a, :now, :now)"
        ),
        {
            "t": tenant_id, "c": channel_id,
            "se": WELCOME_SUBJECT_EN, "sd": WELCOME_SUBJECT_DE,
            "be": WELCOME_BODY_EN, "bd": WELCOME_BODY_DE,
            "a": account, "now": now,
        },
    )


def upgrade() -> None:
    op.add_column("newsletter_intake", sa.Column("site", sa.String(), nullable=True))
    op.add_column(
        "newsletter_campaigns", sa.Column("automation", sa.String(), nullable=True)
    )
    op.create_index(
        "ix_newsletter_campaigns_automation", "newsletter_campaigns", ["automation"]
    )
    op.create_index(
        "uq_newsletter_campaign_automation",
        "newsletter_campaigns",
        ["tenant_id", "automation"],
        unique=True,
        postgresql_where=sa.text("automation IS NOT NULL"),
    )
    # The marketing company is no longer "the company the Brevo list is pulled
    # into": Brevo is gone (tenant B-WEB-1), the value stays (NL-WEB-1 and
    # "Add subscriber" file into it). Renamed, not dropped.
    op.execute(
        "UPDATE app_settings SET key = 'marketing_tenant_key' WHERE key = 'brevo_tenant_key'"
    )
    _seed_welcome(op.get_bind())

    # The article's second half for the company site (models/content.py).
    op.add_column("content_items", sa.Column("site_slug", sa.String(length=80), nullable=True))
    op.add_column("content_items", sa.Column("title_de", sa.String(length=500), nullable=True))
    op.add_column(
        "content_items",
        sa.Column("body_de", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column("content_items", sa.Column("excerpt_en", sa.String(length=600), nullable=True))
    op.add_column("content_items", sa.Column("excerpt_de", sa.String(length=600), nullable=True))

    conn = op.get_bind()
    _wordpress_rows_to_website(conn)
    _arming_wordpress_to_website(conn)


def _slug_of(permalink: str):
    """'https://tenant-b.example/en/wind-of-change/' → 'wind-of-change'; None for
    '?p=123' drafts and anything that is not a plain slug."""
    import re
    from urllib.parse import urlsplit

    if not permalink:
        return None
    parts = urlsplit(permalink)
    if parts.query:
        return None
    segments = [s for s in parts.path.split("/") if s]
    if not segments:
        return None
    slug = segments[-1].lower()
    return slug if re.match(r"^[a-z0-9]+(?:-[a-z0-9]+)*$", slug) else None


def _wordpress_rows_to_website(conn) -> None:
    """The catalogue's WordPress rows become rows of the new channel, matched by
    slug, so the first pull of /blog/feed.json finds them instead of creating
    the same ten articles a second time (prompt, package 4).

    Only rows that can be matched move: a published post whose permalink ends
    in a slug, and a planned row (no external id yet). A WordPress DRAFT pushed
    from the ERP (`?p=123`) stays on channel 'wordpress' as history; nothing
    reads that channel any more, so it is neither updated nor marked deleted.
    The external id becomes the slug; the WordPress post id is dropped, it
    identifies nothing on the new site (so the downgrade restores the channel
    name but not the old ids)."""
    rows = conn.execute(
        sa.text(
            "SELECT id, status, permalink FROM content_publications "
            "WHERE channel = 'wordpress'"
        )
    ).fetchall()
    taken = {
        r[0] for r in conn.execute(
            sa.text("SELECT external_id FROM content_publications WHERE channel = 'website'")
        ).fetchall()
    }
    for row_id, status, permalink in rows:
        if status == "planned":
            conn.execute(
                sa.text("UPDATE content_publications SET channel = 'website' WHERE id = :i"),
                {"i": row_id},
            )
            continue
        if status not in ("published", "deleted"):
            continue
        slug = _slug_of(permalink or "")
        if slug is None or slug in taken:
            continue
        taken.add(slug)
        conn.execute(
            sa.text(
                "UPDATE content_publications SET channel = 'website', external_id = :s "
                "WHERE id = :i"
            ),
            {"s": slug, "i": row_id},
        )


def _arming_wordpress_to_website(conn) -> None:
    """The arming channel 'wordpress' is now 'website' (same machine, same job:
    the company site), and 'brevo' is gone. Carrying the entry over keeps an
    armed box armed through the deploy."""
    import json

    raw = conn.execute(
        sa.text("SELECT value FROM app_settings WHERE key = 'instance_arming'")
    ).scalar()
    if not raw:
        return
    try:
        state = json.loads(raw)
    except ValueError:
        return
    channels = state.get("channels") or {}
    if "wordpress" in channels and "website" not in channels:
        channels["website"] = channels["wordpress"]
    channels.pop("wordpress", None)
    channels.pop("brevo", None)
    state["channels"] = channels
    listed = state.get("channels_in_use")
    if isinstance(listed, list):
        listed = ["website" if c == "wordpress" else c for c in listed if c != "brevo"]
        state["channels_in_use"] = list(dict.fromkeys(listed))
    conn.execute(
        sa.text("UPDATE app_settings SET value = :v WHERE key = 'instance_arming'"),
        {"v": json.dumps(state)},
    )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "UPDATE content_publications SET channel = 'wordpress' WHERE channel = 'website'"
        )
    )
    for column in ("excerpt_de", "excerpt_en", "body_de", "title_de", "site_slug"):
        op.drop_column("content_items", column)
    conn.execute(
        sa.text(
            "DELETE FROM newsletter_campaign_sends WHERE campaign_id IN "
            "(SELECT id FROM newsletter_campaigns WHERE automation IS NOT NULL)"
        )
    )
    conn.execute(sa.text("DELETE FROM newsletter_campaigns WHERE automation IS NOT NULL"))
    op.drop_index("uq_newsletter_campaign_automation", table_name="newsletter_campaigns")
    op.drop_index("ix_newsletter_campaigns_automation", table_name="newsletter_campaigns")
    op.drop_column("newsletter_campaigns", "automation")
    op.drop_column("newsletter_intake", "site")
    op.execute(
        "UPDATE app_settings SET key = 'brevo_tenant_key' WHERE key = 'marketing_tenant_key'"
    )
