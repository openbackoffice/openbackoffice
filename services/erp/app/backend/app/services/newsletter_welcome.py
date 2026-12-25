"""The welcome mail for a new sign-up on the company site (tenant B-WEB-1).

Replaces Brevo workflow #7 ("Willkommensnachricht"): a person who signs up on
the company site gets one mail, in the language they chose, from the newsletter
mailbox.

HOW IT IS BUILT. The welcome mail is a CAMPAIGN, status 'automation',
`automation='welcome'`, one per company (seeded by migration
`f21w1a7c3e90` with the Brevo wording where the installation names a marketing
company). Each welcome is one row in the campaign's ledger
(`newsletter_campaign_sends`), queued here and sent by the ordinary newsletter
job. That one decision buys everything the campaign path already has, with no
second SMTP route (docs/mail-safety.md):

  * the outbound guard (`mail_outbound_allowed`) and the 'mail' arming channel
  * an unsubscribe token per mail, `List-Unsubscribe`, preference link
  * the 'sending'-before-SMTP rule: a crash never sends twice
  * the ledger, so "did Anna get her welcome mail" has an answer

DOUBLE-SEND. Two lines, the same as a campaign's. The row is created in the SAME
transaction as the subscriber change that earned it (`queue` adds, the intake
commits), so a crash leaves either both or neither. And
`UNIQUE(campaign_id, subscriber_id)` makes a second row for the same person
impossible: somebody who unsubscribes and signs up again does NOT get a second
welcome. A welcome is a greeting, not a receipt.

WHO GETS ONE (scope sync 2026-11-09): a sign-up on the company site that
created, reactivated or newly subscribed somebody. Not the guest website's
magazine sign-ups, not `(TEST`, never the existing list.
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.marketing import (
    NewsletterCampaign,
    NewsletterCampaignSend,
    NewsletterSubscriber,
)
from app.services.marketing import AUTOMATION_STATUS

logger = logging.getLogger(__name__)

WELCOME = "welcome"
#: The intake outcomes that earn a welcome (models/newsletter_intake.py).
WELCOMED_OUTCOMES = ("created", "reactivated", "subscribed")


async def welcome_campaign(
    session: AsyncSession, tenant_id: int
) -> Optional[NewsletterCampaign]:
    return (
        await session.exec(
            select(NewsletterCampaign).where(
                NewsletterCampaign.tenant_id == tenant_id,
                NewsletterCampaign.automation == WELCOME,
                NewsletterCampaign.status == AUTOMATION_STATUS,
            )
        )
    ).first()


async def queue(session: AsyncSession, sub: NewsletterSubscriber) -> Optional[int]:
    """Queue one welcome for `sub`. Adds to the session, the caller commits.

    Returns the ledger row id, or None when nothing was queued: the company has
    no welcome mail, or this person already has one (sent or not).
    """
    campaign = await welcome_campaign(session, sub.tenant_id)
    if campaign is None:
        logger.info(
            "Welcome mail: company %s has no welcome campaign, nothing queued for subscriber %s",
            sub.tenant_id, sub.id,
        )
        return None
    existing = (
        await session.exec(
            select(NewsletterCampaignSend.id).where(
                NewsletterCampaignSend.campaign_id == campaign.id,
                NewsletterCampaignSend.subscriber_id == sub.id,
            )
        )
    ).first()
    if existing is not None:
        return None
    row = NewsletterCampaignSend(
        campaign_id=campaign.id,
        subscriber_id=sub.id,
        email=sub.email,
        language_at_send=sub.language or "both",
        status="pending",
    )
    session.add(row)
    await session.flush()
    return row.id
