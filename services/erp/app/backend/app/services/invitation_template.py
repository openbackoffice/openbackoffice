"""The invitation mail as an EDITABLE record (Session 24-ONB).

the operator, on the day the first two colleagues were invited: "und dann auch direkt
die invitation-email bearbeitbar machen. Ich kenne das aus vielen saas lösungen".
He is right that it is the normal shape — and the text he wrote for it is far
better onboarding than the three sentences that were hard-coded before, which
is the actual argument: a welcome mail is copy, and copy belongs to the person
who runs the company, not to a Jinja file only one of us can edit.

The model is the guest templates' (D30/D129), deliberately, because it already
answers every question this raises:

    repo holds the SUGGESTED text  ->  database holds the LIVE text

`GUEST_TEMPLATES` in `rental_templates.py` is the precedent. A fresh checkout
and the test suite send a sensible mail with an empty database; the moment
somebody saves, the stored version shadows the suggestion; "Use suggested text"
loads the repo copy back into the editor without saving it. The same resolution
order as every credential in this project (Sessions 18/20/21), one layer up.

WHAT IS NOT EDITABLE, AND WHY
-----------------------------
The password link. The shell template appends the styled button and the
copy-paste fallback AFTER the body, exactly the way the guest mails append the
team signature. Validation would have been the obvious alternative — "reject a
body without {{reset_link}}" — and it is weaker for two reasons. The editor is
TipTap, which drops an `href="{{reset_link}}"` because that is not a valid URL,
so the one formatting the user would most want is also the one most likely to
be mangled; and an invitation whose link went missing is not a cosmetic fault,
it is a colleague who cannot get in and an admin who has no idea why. Making it
structurally impossible beats checking for it.

`{{reset_link}}` is still offered as a placeholder for anyone who wants to name
the URL inline as well. It is simply not the only thing keeping the mail usable.
"""
from datetime import datetime
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.app_setting import AppSetting
from app.services import placeholders

KEY_SUBJECT = "invitation_email_subject"
KEY_BODY = "invitation_email_body"

INVITATION_KEYS = (KEY_SUBJECT, KEY_BODY)

#: What the editor offers as insert chips and validates against on save.
#: Must stay in sync with `values()` below.
KNOWN_PLACEHOLDERS = [
    "name",
    "inviter_name",
    "app_url",
    "expires_in_days",
    "reset_link",
]

SUGGESTED_SUBJECT = "Welcome to OpenBackoffice"

#: The repo's SUGGESTION — neutral since NI-1, because every installation sends
#: it to its own people. It names no address, no person and no company: those
#: come from the placeholders. The text an installation actually sends is its own
#: (stored in `app_settings`); the bot's — the operator’s of 2026-08-03 — was moved into
#: its database by migration `d1f4a2c7e9b3`, so nothing changed there.
SUGGESTED_BODY_HTML = """\
<p>Hi {{name}},</p>

<p>{{inviter_name}} has invited you to our self-hosted business software.</p>

<p><strong>Address:</strong> <a href="{{app_url}}">{{app_url}}</a></p>

<p><strong>Your password is yours.</strong> The link at the end of this mail
lets you choose it, and it is good for {{expires_in_days}} days. Nobody else
sets it, and nobody else can read it.</p>

<p><strong>Forgotten it?</strong> "Forgot password?" on the sign-in page mails
you a fresh link.</p>

<p>A missing menu entry is a right you were not given, not a bug. Ask
{{inviter_name}} if you need more access.</p>

<p>Text size, light or dark: Settings, Profile, Appearance. The setting is saved
to your account, so it follows you to another computer.</p>
"""


def values(
    *, name: str, inviter_name: str, app_url: str, expires_in_days: int, reset_link: str
) -> dict[str, str]:
    """Placeholder values for one invitation. Keys mirror KNOWN_PLACEHOLDERS."""
    return {
        "name": name,
        "inviter_name": inviter_name,
        "app_url": app_url,
        "expires_in_days": str(expires_in_days),
        "reset_link": reset_link,
    }


def unknown_placeholders(*texts: str) -> list[str]:
    """Names the invitation cannot fill — rejected when the template is saved."""
    return placeholders.unknown_used(texts, KNOWN_PLACEHOLDERS)


async def load_stored(session: AsyncSession) -> dict[str, str]:
    result = await session.exec(
        select(AppSetting).where(AppSetting.key.in_(INVITATION_KEYS))  # type: ignore[attr-defined]
    )
    return {row.key: row.value for row in result.all()}


async def resolve(session: AsyncSession) -> tuple[str, str, bool]:
    """(subject, body_html, is_customised).

    `is_customised` is what the settings screen uses to decide whether to offer
    "Reset to the suggested text" — it says nothing about validity, only about
    where the text came from.
    """
    stored = await load_stored(session)
    subject = (stored.get(KEY_SUBJECT) or "").strip()
    body = (stored.get(KEY_BODY) or "").strip()
    customised = bool(subject or body)
    return (
        subject or SUGGESTED_SUBJECT,
        body or SUGGESTED_BODY_HTML,
        customised,
    )


async def save(
    session: AsyncSession, *, subject: str, body_html: str, user_id: Optional[int]
) -> None:
    """Upsert both keys. Callers validate first."""
    for key, value in ((KEY_SUBJECT, subject), (KEY_BODY, body_html)):
        setting = await session.get(AppSetting, key)
        if setting:
            setting.value = value
            setting.updated_at = datetime.utcnow()
            setting.updated_by_user_id = user_id
        else:
            setting = AppSetting(key=key, value=value, updated_by_user_id=user_id)
        session.add(setting)
    await session.commit()


async def reset(session: AsyncSession) -> None:
    """Drop the stored rows so the suggested text applies again.

    Deleting beats storing the suggestion, because the suggestion can improve
    in a later release and a reset copy would freeze the wording of the day it
    was pressed — the same reason `.env` stays a live fallback rather than
    being backfilled into the database.
    """
    for key in INVITATION_KEYS:
        setting = await session.get(AppSetting, key)
        if setting:
            await session.delete(setting)
    await session.commit()
