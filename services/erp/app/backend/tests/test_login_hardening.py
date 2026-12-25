"""Session 24-PRE-2 — sign-in lockout and the invitation flow.

The lockout half is worth spelling out because it is easy to build the wrong
thing: a rate limit on `/auth/login` would count SUCCESSFUL sign-ins too and
punish somebody with three devices. What earns a lockout is five wrong
passwords, so the counter is a failure counter, and a correct password wipes it.

The invitation half exists so nobody has to hand a colleague a password —
including the admin, who under the old flow had to invent one and say it out
loud.
"""
import email as email_stdlib

import pytest
from httpx import AsyncClient

from app.api.v1 import auth
from app.services import email as email_service
from app.services import invitation_template, system_email
from tests.conftest import auth_headers, create_user_via_api

WRONG = {"username": "lockout_probe@example.com", "password": "definitely-wrong"}


async def _attempt(client: AsyncClient, username: str, password: str):
    return await client.post(
        "/api/v1/auth/login", data={"username": username, "password": password}
    )


def _move_to_another_device() -> None:
    """Clear the device counters, leaving the account counters full.

    Reaches into the throttle's dict rather than naming an address, because the
    test client's IP is whatever httpx's ASGI transport decides and hard-coding
    it made this test pass for the wrong reason once already.
    """
    for key in [k for k in auth.login_throttle._failures if k.startswith("ip:")]:
        auth.login_throttle.clear(key)


def _mail_text(raw_message: str) -> str:
    """The readable body of a captured MIME message.

    Not a plain substring search on `as_string()`: the parts are
    base64-transfer-encoded, so a search for the link finds nothing and the
    assertion fails on a mail that is perfectly correct.
    """
    parsed = email_stdlib.message_from_string(raw_message)
    chunks = []
    for part in parsed.walk():
        if part.get_content_maintype() == "multipart":
            continue
        payload = part.get_payload(decode=True)
        if payload:
            chunks.append(payload.decode("utf-8", errors="replace"))
    return "\n".join(chunks)


# ── Lockout ─────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_five_wrong_passwords_lock_the_device_out(client: AsyncClient):
    for _ in range(auth.LOGIN_MAX_FAILURES):
        r = await _attempt(client, WRONG["username"], WRONG["password"])
        assert r.status_code == 401, r.text
        assert r.json()["detail"] == "Incorrect email or password"

    r = await _attempt(client, WRONG["username"], WRONG["password"])
    assert r.status_code == 429, r.text
    # The IP branch may say so out loud: it reveals nothing about accounts, and
    # it is the branch a real person mistyping their own password lands on.
    assert "Too many sign-in attempts" in r.json()["detail"]


@pytest.mark.asyncio
async def test_a_locked_account_still_answers_generically(
    client: AsyncClient, admin_user, tenants
):
    """The whole reason the account axis answers differently from the IP axis.

    Five failures against one address, then the RIGHT password from a different
    device. It must be refused — and refused with the same words a wrong
    password gets, or the message confirms the address is registered.
    """
    umber, _ = tenants
    await create_user_via_api(
        client, auth_headers(admin_user), umber.id, "locked_target@example.com"
    )

    for _ in range(auth.LOGIN_MAX_FAILURES):
        assert (await _attempt(client, "locked_target@example.com", "nope")).status_code == 401

    # Clear only the device counter, leaving the account counter full — this is
    # what "an attacker moved to another machine" looks like.
    _move_to_another_device()

    r = await _attempt(client, "locked_target@example.com", "TestPass123")
    assert r.status_code == 401, r.text
    assert r.json()["detail"] == "Incorrect email or password"


@pytest.mark.asyncio
async def test_the_right_password_wipes_the_slate(
    client: AsyncClient, admin_user, tenants
):
    """Four fumbles then success must not leave the next mistake one away from a
    lockout."""
    umber, _ = tenants
    await create_user_via_api(
        client, auth_headers(admin_user), umber.id, "slate_wipe@example.com"
    )

    for _ in range(auth.LOGIN_MAX_FAILURES - 1):
        assert (await _attempt(client, "slate_wipe@example.com", "nope")).status_code == 401
    assert (await _attempt(client, "slate_wipe@example.com", "TestPass123")).status_code == 200

    # Four more wrong ones would trip the limit if the counter had survived.
    for _ in range(auth.LOGIN_MAX_FAILURES - 1):
        r = await _attempt(client, "slate_wipe@example.com", "nope")
        assert r.status_code == 401, r.text


@pytest.mark.asyncio
async def test_case_differences_share_one_account_bucket(
    client: AsyncClient, admin_user, tenants
):
    """Five attempts spread over a colleague@ and a colleague@ still add up to one
    account's worth of guessing."""
    umber, _ = tenants
    await create_user_via_api(
        client, auth_headers(admin_user), umber.id, "casefold@example.com"
    )
    for spelling in ("casefold@example.com", "CaseFold@Example.com") * 3:
        await _attempt(client, spelling, "nope")

    _move_to_another_device()
    r = await _attempt(client, "casefold@example.com", "TestPass123")
    assert r.status_code == 401, r.text


@pytest.mark.asyncio
async def test_forgot_password_is_rate_limited(client: AsyncClient):
    """It answers 200 no matter what, so without a limit it is a mail cannon
    aimed at any address somebody guesses."""
    for _ in range(5):
        r = await client.post(
            "/api/v1/auth/forgot-password", json={"email": "nobody@example.com"}
        )
        assert r.status_code == 200, r.text
    r = await client.post(
        "/api/v1/auth/forgot-password", json={"email": "nobody@example.com"}
    )
    assert r.status_code == 429, r.text


@pytest.mark.asyncio
async def test_reset_password_is_rate_limited(client: AsyncClient):
    """The one place where guessing a secret gets you an account."""
    for _ in range(10):
        r = await client.post(
            "/api/v1/auth/reset-password",
            json={"token": "0" * 43, "new_password": "GuessGuess123"},
        )
        assert r.status_code == 400, r.text
    r = await client.post(
        "/api/v1/auth/reset-password",
        json={"token": "0" * 43, "new_password": "GuessGuess123"},
    )
    assert r.status_code == 429, r.text


# ── Invitation ──────────────────────────────────────────────────────────────

@pytest.fixture
def captured_mail(monkeypatch):
    """Catch outgoing system mail instead of sending it.

    `system_email_never_leaves_the_suite` in conftest makes the real path throw;
    monkeypatch unwinds in reverse, so this patch wins for the tests that opt in.
    """
    sent: list[dict] = []

    def capture(config, to_address, message):
        sent.append({"to": to_address, "body": message.as_string()})

    monkeypatch.setattr(system_email, "send_via", capture)
    monkeypatch.setattr(email_service, "send_via", capture)
    # ⚠️ This used to read `assert system_email.env_config().configured`, with a
    # comment explaining that the dev container carries real SMTP credentials
    # and that asserting was better than forcing. It was the wrong trade and it
    # collected on 2026-09-10: `SMTP_HOST` was emptied by hand while the mail
    # incident was being contained, and these five tests ERRORED — on a machine
    # where nothing was broken, over a credential they never needed.
    #
    # Worse, the failure printed the object it asserted on, so the live password
    # of `erp@umberworks.example` went into the pytest output five times in that
    # run. (Fixed separately: the secrets carry `repr=False` now.)
    #
    # `system_email_is_fake_but_complete` in conftest makes the configuration
    # true-but-false for every test, so the assertion still holds — it just no
    # longer holds because of what is in somebody's `.env`.
    assert system_email.env_config().configured, (
        "conftest's `system_email_is_fake_but_complete` should guarantee this"
    )
    return sent


@pytest.mark.asyncio
async def test_invitation_creates_a_passwordless_account_and_mails_a_link(
    client: AsyncClient, admin_user, tenants, captured_mail
):
    umber, _ = tenants
    r = await client.post(
        "/api/v1/users",
        headers=auth_headers(admin_user),
        json={
            "email": "invitee@example.com",
            "name": "New Colleague",
            "default_tenant_id": umber.id,
            "send_invitation": True,
        },
    )
    assert r.status_code == 201, r.text

    assert len(captured_mail) == 1
    assert captured_mail[0]["to"] == "invitee@example.com"
    body = _mail_text(captured_mail[0]["body"])
    assert "reset-password?token=" in body
    # The invitee's own name still comes from {{name}}.
    assert "New Colleague" in body
    # NI-1: the repo's suggestion names no person and no address — the
    # inviter and the app URL come from placeholders. (the bot's own text,
    # the operator’s 24-ONB copy, lives in its database since d1f4a2c7e9b3.)
    assert admin_user.name in body
    from app.core.config import settings

    assert settings.frontend_base_url in body
    assert "192.168." not in body

    # An un-accepted invitation is simply an account that cannot be signed into.
    r = await _attempt(client, "invitee@example.com", "anything-at-all")
    assert r.status_code == 401, r.text


@pytest.mark.asyncio
async def test_invitation_link_sets_the_password_and_signs_in(
    client: AsyncClient, admin_user, tenants, captured_mail
):
    """End to end on the real reset route — proving the invitation reuses it
    rather than introducing a second token type."""
    umber, _ = tenants
    r = await client.post(
        "/api/v1/users",
        headers=auth_headers(admin_user),
        json={
            "email": "invitee_accepts@example.com",
            "name": "Accepting Colleague",
            "default_tenant_id": umber.id,
            "send_invitation": True,
        },
    )
    assert r.status_code == 201, r.text

    # From the PLAIN-TEXT part, where the link stands alone on its own line —
    # the HTML part wraps it in an href and the token would come back with a
    # quote attached.
    text_body = _mail_text(captured_mail[0]["body"])
    token = next(
        line.split("token=")[1].strip()
        for line in text_body.splitlines()
        if "reset-password?token=" in line and "<" not in line
    )

    r = await client.post(
        "/api/v1/auth/reset-password",
        json={"token": token, "new_password": "ChosenByMe123"},
    )
    assert r.status_code == 200, r.text

    r = await _attempt(client, "invitee_accepts@example.com", "ChosenByMe123")
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_password_and_invitation_are_mutually_exclusive(
    client: AsyncClient, admin_user, tenants
):
    """Neither means an account nobody can sign into; both means the admin
    handled a password anyway, which is the thing this feature removes."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    for payload in (
        {"email": "neither@example.com", "name": "N", "default_tenant_id": umber.id},
        {
            "email": "both@example.com",
            "name": "B",
            "default_tenant_id": umber.id,
            "password": "TestPass123",
            "send_invitation": True,
        },
    ):
        r = await client.post("/api/v1/users", headers=headers, json=payload)
        assert r.status_code == 400, r.text


@pytest.mark.asyncio
async def test_resending_an_invitation_replaces_the_link(
    client: AsyncClient, admin_user, tenants, captured_mail
):
    """The reason this route exists: a link sent before a holiday is dead when
    the person gets back, and the alternative is an admin typing a password for
    somebody else."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, headers, umber.id, "resend@example.com", full_access=False
    )

    r = await client.post(f"/api/v1/users/{created['id']}/invite", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["sent_to"] == "resend@example.com"
    first = captured_mail[0]["body"]

    r = await client.post(f"/api/v1/users/{created['id']}/invite", headers=headers)
    assert r.status_code == 200, r.text
    assert len(captured_mail) == 2
    # Newest link wins — same token type, so the old one is simply overwritten.
    assert captured_mail[1]["body"] != first


@pytest.mark.asyncio
async def test_invitation_refused_without_a_mailbox(
    client: AsyncClient, admin_user, tenants, monkeypatch
):
    """Checked BEFORE the account is created. Otherwise a failed send leaves a
    login nobody can use and nobody was told about."""
    umber, _ = tenants

    async def unconfigured(session):
        return system_email.SystemEmailConfig(
            host="", port=25, user="", password="", from_email="", from_name="",
            use_tls=False,
        )

    monkeypatch.setattr(system_email, "resolve", unconfigured)
    from app.api.v1 import users as users_router

    monkeypatch.setattr(users_router.system_email, "resolve", unconfigured)

    r = await client.post(
        "/api/v1/users",
        headers=auth_headers(admin_user),
        json={
            "email": "no_mailbox@example.com",
            "name": "Nobody",
            "default_tenant_id": umber.id,
            "send_invitation": True,
        },
    )
    assert r.status_code == 400, r.text
    assert "system mailbox" in r.json()["detail"].lower()

    # And no half-created account was left behind.
    r = await client.get("/api/v1/users", headers=auth_headers(admin_user))
    assert all(u["email"] != "no_mailbox@example.com" for u in r.json())


@pytest.mark.asyncio
async def test_deactivated_accounts_are_not_invited(
    client: AsyncClient, admin_user, tenants, captured_mail
):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, headers, umber.id, "deactivated_invite@example.com", full_access=False
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}", headers=headers, json={"is_active": False}
    )
    assert r.status_code == 200, r.text

    r = await client.post(f"/api/v1/users/{created['id']}/invite", headers=headers)
    assert r.status_code == 400, r.text
    assert captured_mail == []


# ── The invitation text is a record (Session 24-ONB) ─────────────────────────


@pytest.mark.asyncio
async def test_invitation_template_defaults_to_the_repo_suggestion(
    client: AsyncClient, admin_user
):
    r = await client.get("/api/v1/settings/invitation-email", headers=auth_headers(admin_user))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["customised"] is False
    assert data["subject"] == invitation_template.SUGGESTED_SUBJECT
    # The preview is rendered by the sending code, so it already carries the
    # shell — including the button the body cannot contain.
    assert 'class="button"' in data["preview_html"]
    assert "reset-password?token=EXAMPLE" in data["preview_html"]


@pytest.mark.asyncio
async def test_saved_text_is_what_actually_gets_sent(
    client: AsyncClient, admin_user, tenants, captured_mail
):
    """The whole point of the feature: edit the copy, and the next invitation
    carries it. Also pins that {{placeholders}} still substitute in a
    hand-written body."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    r = await client.put(
        "/api/v1/settings/invitation-email",
        headers=headers,
        json={
            "subject": "Willkommen, {{name}}",
            "body_html": "<p>Hi {{name}}, {{inviter_name}} invited you.</p>",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["customised"] is True

    r = await client.post(
        "/api/v1/users",
        headers=headers,
        json={
            "email": "custom_copy@example.com",
            "name": "Ada",
            "default_tenant_id": umber.id,
            "send_invitation": True,
        },
    )
    assert r.status_code == 201, r.text
    body = _mail_text(captured_mail[-1]["body"])
    assert "Ada invited you" not in body          # {{inviter_name}} is not {{name}}
    assert f"{admin_user.name} invited you" in body
    assert "Hi Ada," in body
    # The link is appended by the shell, so a body that never mentions it still
    # produces a usable invitation. This is the guarantee that replaces
    # validating for {{reset_link}}.
    assert "reset-password?token=" in body

    # Reset puts the suggestion back rather than storing a copy of it.
    r = await client.delete("/api/v1/settings/invitation-email", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["customised"] is False
    assert r.json()["subject"] == invitation_template.SUGGESTED_SUBJECT


@pytest.mark.asyncio
async def test_a_misspelt_placeholder_is_refused_at_save_time(
    client: AsyncClient, admin_user
):
    """Same guard as the guest templates: it renders as nothing, and the person
    who would notice is the new colleague reading "Hi ,"."""
    r = await client.put(
        "/api/v1/settings/invitation-email",
        headers=auth_headers(admin_user),
        json={"subject": "Hi {{nmae}}", "body_html": "<p>ok {{name}}</p>"},
    )
    assert r.status_code == 422, r.text
    assert "{{nmae}}" in r.json()["detail"]


@pytest.mark.asyncio
async def test_the_shipped_suggestion_uses_only_fillable_placeholders(admin_user):
    """A typo in the repo copy would reach every future colleague, and no
    save-time check runs on it because nobody saves it."""
    assert invitation_template.unknown_placeholders(
        invitation_template.SUGGESTED_SUBJECT,
        invitation_template.SUGGESTED_BODY_HTML,
    ) == []


@pytest.mark.asyncio
async def test_editing_the_invitation_is_admin_only(client: AsyncClient, fern42_user):
    """It is outgoing correspondence in the company's name."""
    headers = auth_headers(fern42_user)
    assert (await client.get("/api/v1/settings/invitation-email", headers=headers)).status_code == 403
    put = await client.put(
        "/api/v1/settings/invitation-email",
        headers=headers,
        json={"subject": "x", "body_html": "<p>y</p>"},
    )
    assert put.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("password", ["TestPass123", "nope"])
async def test_a_locked_account_charges_the_device_for_every_attempt(
    client: AsyncClient, admin_user, tenants, password
):
    """F5: the words were the same, the bookkeeping was not.

    Only wrong passwords filled the caller's own bucket. So during a lockout the
    right one could be told apart: repeat a candidate, and if the 429 never
    comes, it was correct. Both parameters must therefore end the same way.
    """
    umber, _ = tenants
    email = f"lockout_oracle_{password.lower()}@example.com"
    await create_user_via_api(client, auth_headers(admin_user), umber.id, email)
    for _ in range(auth.LOGIN_MAX_FAILURES):
        assert (await _attempt(client, email, "wrong")).status_code == 401
    _move_to_another_device()

    answers = [
        (await _attempt(client, email, password)).status_code
        for _ in range(auth.LOGIN_MAX_FAILURES + 1)
    ]
    assert answers == [401] * auth.LOGIN_MAX_FAILURES + [429]
