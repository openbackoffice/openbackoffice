"""Session SEC-2FA — TOTP as a voluntary second factor.

**Every measurement in this file asserts its own path.** That is the rule from
the B/1 fix round, where three checks passed because they had measured something
other than what they claimed (and Teil A once too). Here the trap is specific
and named in the prompt: a failed sign-in has TWO possible refusers, and a test
that only sees "401" cannot tell which one spoke. So every negative case pins
the ENDPOINT that refused:

    401 from /auth/login       -> the PASSWORD was refused
    401 from /auth/login/totp  -> the CODE was refused

and the positive counter-probe (D-B2b) is a first-class acceptance criterion,
not an afterthought: with voluntary 2FA the more important of the two cases is
that an account WITHOUT TOTP still signs in in one step.
"""
import time
from datetime import datetime, timedelta

import pyotp
import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.api.v1 import auth
from app.models.totp import TotpRecoveryCode, TotpTrustedDevice
from app.models.user import User
from tests.conftest import auth_headers, create_user_via_api

PASSWORD = "TotpTest123"


class Codes:
    """Successive DISTINCT valid codes for one secret, without sleeping.

    Needed because the server refuses a code at or below the last accepted
    time-step counter (RFC 6238 §5.2), so calling `pyotp.TOTP(s).now()` twice
    inside the same 30-second window correctly fails the second time — the
    first draft of this file did exactly that and read as a broken login.

    **Only the CURRENT and NEXT step are used, and dropping the previous one was
    a flake fix, not tidying.** The server accepts a window of ±1 step, so -1
    looks available — but it sits on the edge:

        client generates for base-1, a 30-second boundary passes in flight,
        server now has base+1 and accepts {base, base+1, base+2}
        -> the code is one step too old and is correctly refused

    The odds are roughly request-latency over 30 seconds, i.e. ~1% per call. In
    a single-file run that never showed; in the full suite (16 minutes, ~20
    enrolments) it turned up as one failing test with a message pointing at the
    product. Offsets 0 and +1 survive that crossing in both directions, so the
    helper is now boundary-safe rather than usually-fine.

    Two codes per secret is therefore the hard budget. A test that needs a third
    should use a RECOVERY code instead — those are outside the time window
    entirely, and D191 makes them valid everywhere a code is valid.
    """

    OFFSETS = (0, 1)

    def __init__(self, secret: str):
        self.secret = secret
        self.used = 0

    def next(self) -> str:
        assert self.used < len(self.OFFSETS), (
            "A test asked for a third distinct TOTP code inside one window. Use "
            "a recovery code for that step, or give the test its own account."
        )
        offset = self.OFFSETS[self.used]
        self.used += 1
        return pyotp.TOTP(self.secret).at(time.time() + offset * 30)


async def _enrol(client: AsyncClient, headers: dict, password: str = PASSWORD):
    """Walk the real setup -> enable path and return (Codes, recovery codes).

    Through the API on purpose (D-B2a: measure the real route, not a copy
    beside it) — a fixture that wrote `totp_enabled_at` directly would never
    exercise the verify-before-arming gate that this session exists to build.
    """
    setup = await client.post(
        "/api/v1/auth/totp/setup", headers=headers, json={"password": password}
    )
    assert setup.status_code == 200, setup.text
    codes = Codes(setup.json()["secret"])

    enable = await client.post(
        "/api/v1/auth/totp/enable",
        headers=headers,
        json={"password": password, "code": codes.next()},
    )
    assert enable.status_code == 200, enable.text
    return codes, enable.json()["codes"]


async def _login(client: AsyncClient, email: str, password: str = PASSWORD):
    return await client.post(
        "/api/v1/auth/login", data={"username": email, "password": password}
    )


async def _make_user(client: AsyncClient, admin_user, tenant_id: int, email: str):
    """Create an account and return headers for a signed-in session of it."""
    await create_user_via_api(
        client, auth_headers(admin_user), tenant_id, email, password=PASSWORD
    )
    first = await _login(client, email)
    assert first.status_code == 200, first.text
    return {"Authorization": f"Bearer {first.json()['access_token']}"}


# A handful of tests have to reach past the API — expiring a device, forcing a
# pending token stale, running the break-glass function. They open their OWN
# session from `session_factory` rather than borrowing `fixture_session`, which
# conftest reserves for fixture setup ("never shared with app").
#
# Not a style preference: writing on that session mid-test raised
# "attached to a different loop" from asyncpg at the END of the run, i.e. blamed
# on whichever test happened to be last. The first draft of this file did it and
# the error pointed at a break-glass test that was entirely innocent.


# ── The two headline cases ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_account_with_totp_signs_in_with_a_correct_code(
    client: AsyncClient, admin_user, tenants
):
    """Positive case: password -> code -> tokens."""
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_happy@example.com")
    codes, _recovery = await _enrol(client, headers)

    step_one = await _login(client, "totp_happy@example.com")
    assert step_one.status_code == 200
    body = step_one.json()
    # The password step no longer hands out tokens for this account…
    assert body["totp_required"] is True
    assert body["access_token"] is None
    assert body["totp_token"]

    step_two = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": body["totp_token"], "code": codes.next()},
    )
    assert step_two.status_code == 200, step_two.text
    assert step_two.json()["access_token"]
    assert step_two.json()["totp_required"] is False


@pytest.mark.asyncio
async def test_account_without_totp_still_signs_in_in_one_step(
    client: AsyncClient, admin_user, tenants
):
    """Positive counter-probe (D-B2b), and with voluntary 2FA the more important
    of the two: a fix that quietly made everybody take a second step would pass
    every negative test in this file and break the way all three people work."""
    umber, _ = tenants
    await create_user_via_api(
        client, auth_headers(admin_user), umber.id, "totp_absent@example.com",
        password=PASSWORD,
    )
    resp = await _login(client, "totp_absent@example.com")
    assert resp.status_code == 200
    body = resp.json()
    assert body["totp_required"] is False
    assert body["access_token"] and body["refresh_token"]
    assert body["totp_token"] is None


# ── The oracle: a wrong password must not reveal whether TOTP is on ──────────


@pytest.mark.asyncio
async def test_wrong_password_answers_identically_with_and_without_totp(
    client: AsyncClient, admin_user, tenants
):
    """The login must not become a "does this account have 2FA?" detector —
    which, for an address nobody knows, is also an account detector.

    Asserts the PATH: both refusals must come from /auth/login itself (the
    password step), never from a totp_required body that leaked the fact.
    """
    umber, _ = tenants
    on_headers = await _make_user(
        client, admin_user, umber.id, "totp_oracle_on@example.com"
    )
    await create_user_via_api(
        client, auth_headers(admin_user), umber.id, "totp_oracle_off@example.com",
        password=PASSWORD,
    )
    await _enrol(client, on_headers)

    with_totp = await _login(client, "totp_oracle_on@example.com", "WrongPass999")
    without_totp = await _login(client, "totp_oracle_off@example.com", "WrongPass999")

    assert with_totp.status_code == without_totp.status_code == 401
    assert with_totp.json() == without_totp.json()
    assert "totp" not in with_totp.text.lower()


@pytest.mark.asyncio
async def test_failed_login_attributes_the_refusal_to_password_or_code(
    client: AsyncClient, admin_user, tenants
):
    """The prompt's acceptance criterion, stated directly: a failed sign-in must
    show WHICH factor refused. It does so structurally — by which endpoint
    answers — not by a message an attacker could read at step one."""
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_which@example.com")
    await _enrol(client, headers)

    # (a) password wrong -> refused at step one, and step two is never reachable
    bad_password = await _login(client, "totp_which@example.com", "WrongPass999")
    assert bad_password.status_code == 401
    assert bad_password.json()["detail"] == "Incorrect email or password"

    # (b) password right, code wrong -> step one SUCCEEDS, step two refuses
    step_one = await _login(client, "totp_which@example.com")
    assert step_one.status_code == 200 and step_one.json()["totp_required"] is True
    bad_code = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": step_one.json()["totp_token"], "code": "000000"},
    )
    assert bad_code.status_code == 401
    assert bad_code.json()["detail"] == "Incorrect code"


# ── The throttle covers the code step too ────────────────────────────────────


@pytest.mark.asyncio
async def test_code_step_shares_the_login_lockout(
    client: AsyncClient, admin_user, tenants
):
    """Without this the six-digit code would be the one credential in the app
    you may grind at leisure, while the password beside it is capped at five.

    Asserts its path: the final attempt carries a code proven good elsewhere in
    this file, so only the lockout can be what refuses it.
    """
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_grind@example.com")
    codes, _recovery = await _enrol(client, headers)

    for _ in range(5):
        step_one = await _login(client, "totp_grind@example.com")
        assert step_one.status_code == 200
        wrong = await client.post(
            "/api/v1/auth/login/totp",
            json={"totp_token": step_one.json()["totp_token"], "code": "000000"},
        )
        assert wrong.status_code == 401

    step_one = await _login(client, "totp_grind@example.com")
    if step_one.status_code == 429:
        return  # the IP axis tripped first; either axis proves the point
    blocked = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": step_one.json()["totp_token"], "code": codes.next()},
    )
    assert blocked.status_code in (401, 429)


# ── Recovery codes ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_recovery_code_signs_in_once_and_then_never_again(
    client: AsyncClient, admin_user, tenants
):
    """Really redeemed against the real endpoint, not compared as a hash — the
    prompt asks for exactly that distinction."""
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_recovery@example.com")
    _codes, recovery = await _enrol(client, headers)
    assert len(recovery) == 10

    step_one = await _login(client, "totp_recovery@example.com")
    redeemed = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": step_one.json()["totp_token"], "code": recovery[0]},
    )
    assert redeemed.status_code == 200, redeemed.text
    assert redeemed.json()["access_token"]

    # Same code again — a second use is the whole thing recovery codes must not do.
    step_one = await _login(client, "totp_recovery@example.com")
    replay = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": step_one.json()["totp_token"], "code": recovery[0]},
    )
    assert replay.status_code == 401
    assert replay.json()["detail"] == "Incorrect code"

    # A DIFFERENT code from the same set still works, so the replay guard did
    # not just invalidate everything.
    step_one = await _login(client, "totp_recovery@example.com")
    other = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": step_one.json()["totp_token"], "code": recovery[1]},
    )
    assert other.status_code == 200


@pytest.mark.asyncio
async def test_recovery_code_is_case_and_dash_insensitive(
    client: AsyncClient, admin_user, tenants
):
    """Typed by a human off a piece of paper, so the shape of what they type is
    presentation, not identity."""
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_shape@example.com")
    _codes, recovery = await _enrol(client, headers)
    messy = recovery[0].lower().replace("-", " ")

    step_one = await _login(client, "totp_shape@example.com")
    resp = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": step_one.json()["totp_token"], "code": messy},
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.asyncio
async def test_pasting_the_whole_list_says_so_and_costs_no_attempt(
    client: AsyncClient, admin_user, tenants
):
    """the operator’s first walkthrough, reproduced (2026-08-08).

    The profile offers "Copy", which hands over all ten codes; the obvious next
    move is to paste that into the login field, where a single-line input joins
    the lines with spaces. What arrives looks like

        BHTPB-7EVGY DP6XJ-8FP4X 76TAC-UR84H …

    and the old answer was the same flat "Incorrect code" a wrong code gets.

    Two properties are asserted, and the second is the one that matters for
    somebody standing at a login screen: the reply NAMES the mistake, and it
    does **not** spend one of the five attempts. A handful of paste mistakes
    must not lock a person out for fifteen minutes.
    """
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_paste@example.com")
    _codes, recovery = await _enrol(client, headers)
    whole_list = " ".join(recovery)  # exactly what a browser paste produces

    for attempt in range(6):  # more than the five-failure budget, on purpose
        step_one = await _login(client, "totp_paste@example.com")
        assert step_one.status_code == 200, f"locked out on attempt {attempt}"
        resp = await client.post(
            "/api/v1/auth/login/totp",
            json={"totp_token": step_one.json()["totp_token"], "code": whole_list},
        )
        assert resp.status_code == 400
        assert "more than one recovery code" in resp.json()["detail"]

    # …and after six of them a real code still works, which is the proof that
    # nothing was counted against the account.
    step_one = await _login(client, "totp_paste@example.com")
    ok = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": step_one.json()["totp_token"], "code": recovery[0]},
    )
    assert ok.status_code == 200, ok.text


@pytest.mark.asyncio
async def test_dashes_instead_of_spaces_is_recognised_too(
    client: AsyncClient, admin_user, tenants
):
    """His second attempt: "die fehlenden Bindestriche ergänzt", i.e. every space
    replaced by a dash. Same paste, different punctuation — and normalisation
    strips both, so it must land on the same explanation rather than back on the
    flat refusal."""
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_dashes@example.com")
    _codes, recovery = await _enrol(client, headers)

    step_one = await _login(client, "totp_dashes@example.com")
    resp = await client.post(
        "/api/v1/auth/login/totp",
        json={
            "totp_token": step_one.json()["totp_token"],
            "code": "-".join(recovery),
        },
    )
    assert resp.status_code == 400
    assert "more than one recovery code" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_a_single_wrong_code_is_still_a_plain_refusal(
    client: AsyncClient, admin_user, tenants
):
    """The counter-probe to the two above: the new branch must only catch
    OVERLONG input. A single wrong code of the right shape still gets the
    ordinary 401, and still costs an attempt."""
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_onewrong@example.com")
    await _enrol(client, headers)

    step_one = await _login(client, "totp_onewrong@example.com")
    resp = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": step_one.json()["totp_token"], "code": "ZZZZZ-ZZZZZ"},
    )
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Incorrect code"


@pytest.mark.asyncio
async def test_regenerating_recovery_codes_kills_the_old_set(
    client: AsyncClient, admin_user, tenants
):
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_regen@example.com")
    codes, old_recovery = await _enrol(client, headers)

    regen = await client.post(
        "/api/v1/auth/totp/recovery-codes",
        headers=headers,
        json={"password": PASSWORD, "code": codes.next()},
    )
    assert regen.status_code == 200, regen.text
    new_recovery = regen.json()["codes"]
    assert set(new_recovery).isdisjoint(set(old_recovery))

    step_one = await _login(client, "totp_regen@example.com")
    stale = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": step_one.json()["totp_token"], "code": old_recovery[2]},
    )
    assert stale.status_code == 401

    step_one = await _login(client, "totp_regen@example.com")
    fresh = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": step_one.json()["totp_token"], "code": new_recovery[2]},
    )
    assert fresh.status_code == 200


# ── Enrolment gates ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_enable_refuses_a_wrong_code_and_stays_off(
    client: AsyncClient, admin_user, tenants
):
    """A factor armed without a round trip through the authenticator app locks
    its owner out on the first typo. Asserts the path: after the refusal the
    account must still sign in in ONE step."""
    umber, _ = tenants
    headers = await _make_user(
        client, admin_user, umber.id, "totp_badenable@example.com"
    )

    setup = await client.post(
        "/api/v1/auth/totp/setup", headers=headers, json={"password": PASSWORD}
    )
    assert setup.status_code == 200
    bad = await client.post(
        "/api/v1/auth/totp/enable",
        headers=headers,
        json={"password": PASSWORD, "code": "000000"},
    )
    assert bad.status_code == 400

    still_one_step = await _login(client, "totp_badenable@example.com")
    assert still_one_step.json()["totp_required"] is False
    assert still_one_step.json()["access_token"]


@pytest.mark.asyncio
async def test_setup_and_enable_require_the_password(
    client: AsyncClient, admin_user, tenants
):
    """the operator, 2026-08-08: enabling costs the password too. The access token
    lives in localStorage, so without this a hijacked page could arm somebody
    else's second factor and lock them out of their own account."""
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_pw@example.com")

    resp = await client.post(
        "/api/v1/auth/totp/setup", headers=headers, json={"password": "WrongPass999"}
    )
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Incorrect password"

    # And the refusal really was the password, not a missing setup: the same
    # call with the right one succeeds.
    ok = await client.post(
        "/api/v1/auth/totp/setup", headers=headers, json={"password": PASSWORD}
    )
    assert ok.status_code == 200


@pytest.mark.asyncio
async def test_totp_endpoints_require_a_signed_in_user(client: AsyncClient):
    for path in ("/api/v1/auth/totp/setup", "/api/v1/auth/totp/enable"):
        resp = await client.post(path, json={"password": PASSWORD, "code": "000000"})
        assert resp.status_code == 401, path
    assert (await client.get("/api/v1/auth/totp/status")).status_code == 401


# ── Turning it off ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_disable_needs_password_and_code_then_login_is_one_step(
    client: AsyncClient, admin_user, tenants
):
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_off@example.com")
    codes, _recovery = await _enrol(client, headers)

    wrong_code = await client.post(
        "/api/v1/auth/totp/disable",
        headers=headers,
        json={"password": PASSWORD, "code": "000000"},
    )
    assert wrong_code.status_code == 400
    # A wrong PASSWORD is refused before the code is even looked at, so the good
    # code passed here is not spent — which is why the real disable below still
    # has a code left in the same window.
    wrong_pw = await client.post(
        "/api/v1/auth/totp/disable",
        headers=headers,
        json={"password": "WrongPass999", "code": "000000"},
    )
    assert wrong_pw.status_code == 400
    assert wrong_pw.json()["detail"] == "Incorrect password"

    # Still on after both refusals — a half-applied disable would be the worst
    # of both worlds.
    assert (await _login(client, "totp_off@example.com")).json()["totp_required"] is True

    ok = await client.post(
        "/api/v1/auth/totp/disable",
        headers=headers,
        json={"password": PASSWORD, "code": codes.next()},
    )
    assert ok.status_code == 200, ok.text
    after = await _login(client, "totp_off@example.com")
    assert after.json()["totp_required"] is False
    assert after.json()["access_token"]


@pytest.mark.asyncio
async def test_disable_accepts_a_recovery_code(
    client: AsyncClient, admin_user, tenants
):
    """the operator, 2026-08-08: a recovery code counts everywhere a code counts.
    Otherwise a lost phone means the account can only ever be repaired by
    break-glass, while unused codes sit in the owner's wallet."""
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_offrec@example.com")
    _codes, recovery = await _enrol(client, headers)

    resp = await client.post(
        "/api/v1/auth/totp/disable",
        headers=headers,
        json={"password": PASSWORD, "code": recovery[0]},
    )
    assert resp.status_code == 200, resp.text
    assert (
        await _login(client, "totp_offrec@example.com")
    ).json()["totp_required"] is False


# ── Trusted devices ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_trusted_device_skips_the_code_and_disable_forgets_it(
    client: AsyncClient, admin_user, tenants
):
    """Seven days (the operator, 2026-08-08). Asserts its path: the skip must come
    from the COOKIE, so the same client without it is asked again."""
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_trust@example.com")
    codes, recovery = await _enrol(client, headers)

    step_one = await _login(client, "totp_trust@example.com")
    trusted = await client.post(
        "/api/v1/auth/login/totp",
        json={
            "totp_token": step_one.json()["totp_token"],
            "code": codes.next(),
            "trust_device": True,
        },
    )
    assert trusted.status_code == 200, trusted.text
    assert "bf2_trusted_device" in trusted.cookies

    # Same client, cookie jar carried along: no second step.
    again = await _login(client, "totp_trust@example.com")
    assert again.json()["totp_required"] is False
    assert again.json()["access_token"]

    # Turning TOTP off clears the remembered devices, so switching it back on
    # cannot inherit a trust granted under the old secret. Disabled with a
    # RECOVERY code — this is the third code this account needs, and recovery
    # codes are the ones not bounded by the 30-second window (see `Codes`).
    off = await client.post(
        "/api/v1/auth/totp/disable",
        headers=headers,
        json={"password": PASSWORD, "code": recovery[0]},
    )
    assert off.status_code == 200, off.text
    await _enrol(client, headers)
    assert (
        await _login(client, "totp_trust@example.com")
    ).json()["totp_required"] is True


@pytest.mark.asyncio
async def test_a_client_without_the_cookie_is_still_asked(
    client: AsyncClient, admin_user, tenants, session_factory
):
    """The other half of the trusted-device claim: the skip is a property of the
    BROWSER, not of the account. Measured with a second client that shares the
    app but not the cookie jar."""
    from httpx import ASGITransport

    from app.main import app

    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_cookie@example.com")
    codes, _recovery = await _enrol(client, headers)

    step_one = await _login(client, "totp_cookie@example.com")
    trusted = await client.post(
        "/api/v1/auth/login/totp",
        json={
            "totp_token": step_one.json()["totp_token"],
            "code": codes.next(),
            "trust_device": True,
        },
    )
    assert trusted.status_code == 200
    assert (
        await _login(client, "totp_cookie@example.com")
    ).json()["totp_required"] is False

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as stranger:
        resp = await stranger.post(
            "/api/v1/auth/login",
            data={"username": "totp_cookie@example.com", "password": PASSWORD},
        )
        assert resp.json()["totp_required"] is True


@pytest.mark.asyncio
async def test_expired_trusted_device_asks_for_a_code_again(
    client: AsyncClient, admin_user, tenants, session_factory
):
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_expired@example.com")
    codes, _recovery = await _enrol(client, headers)

    step_one = await _login(client, "totp_expired@example.com")
    await client.post(
        "/api/v1/auth/login/totp",
        json={
            "totp_token": step_one.json()["totp_token"],
            "code": codes.next(),
            "trust_device": True,
        },
    )
    assert (
        await _login(client, "totp_expired@example.com")
    ).json()["totp_required"] is False

    async with session_factory() as db:
        user = (
            await db.exec(
                select(User).where(User.email == "totp_expired@example.com")
            )
        ).first()
        device = (
            await db.exec(
                select(TotpTrustedDevice).where(TotpTrustedDevice.user_id == user.id)
            )
        ).first()
        device.expires_at = datetime.utcnow() - timedelta(minutes=1)
        db.add(device)
        await db.commit()

    resp = await _login(client, "totp_expired@example.com")
    assert resp.json()["totp_required"] is True


@pytest.mark.asyncio
async def test_forget_trusted_devices(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_forget@example.com")
    codes, _recovery = await _enrol(client, headers)

    step_one = await _login(client, "totp_forget@example.com")
    await client.post(
        "/api/v1/auth/login/totp",
        json={
            "totp_token": step_one.json()["totp_token"],
            "code": codes.next(),
            "trust_device": True,
        },
    )
    assert (
        await _login(client, "totp_forget@example.com")
    ).json()["totp_required"] is False

    resp = await client.delete("/api/v1/auth/totp/trusted-devices", headers=headers)
    assert resp.status_code == 200
    assert (
        await _login(client, "totp_forget@example.com")
    ).json()["totp_required"] is True


# ── Pending token ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_pending_token_is_single_use_and_expires(
    client: AsyncClient, admin_user, tenants, session_factory
):
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_pending@example.com")
    codes, _recovery = await _enrol(client, headers)

    step_one = await _login(client, "totp_pending@example.com")
    token = step_one.json()["totp_token"]
    ok = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": token, "code": codes.next()},
    )
    assert ok.status_code == 200
    # Replaying the pending token must not start a second session. Refused
    # before the code is examined, which is why a throwaway code is enough here.
    replay = await client.post(
        "/api/v1/auth/login/totp", json={"totp_token": token, "code": "000000"}
    )
    assert replay.status_code == 401

    step_one = await _login(client, "totp_pending@example.com")
    async with session_factory() as db:
        user = (
            await db.exec(
                select(User).where(User.email == "totp_pending@example.com")
            )
        ).first()
        user.totp_pending_expires_at = datetime.utcnow() - timedelta(minutes=1)
        db.add(user)
        await db.commit()
    # A throwaway code: an expired pending token is refused before the code is
    # examined at all, so spending a real one here would prove nothing.
    expired = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": step_one.json()["totp_token"], "code": "000000"},
    )
    assert expired.status_code == 401


@pytest.mark.asyncio
async def test_garbage_pending_token_is_refused(client: AsyncClient):
    resp = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": "not-a-real-token", "code": "123456"},
    )
    assert resp.status_code == 401


# ── Replay of a TOTP code inside its own window ──────────────────────────────


@pytest.mark.asyncio
async def test_same_totp_code_cannot_be_used_twice(
    client: AsyncClient, admin_user, tenants
):
    """RFC 6238 §5.2. A code observed over somebody's shoulder is worthless the
    moment it has been spent, rather than lasting until the window rolls.

    The message is part of the measurement: "already used" and "incorrect" are
    different situations for the person typing, and telling them apart is what
    keeps a correct-but-spent code from reading as a broken second factor. It
    leaks nothing — producing a code valid for this window already requires the
    secret.
    """
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_replay@example.com")
    codes, _recovery = await _enrol(client, headers)
    code = codes.next()

    step_one = await _login(client, "totp_replay@example.com")
    ok = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": step_one.json()["totp_token"], "code": code},
    )
    assert ok.status_code == 200

    step_one = await _login(client, "totp_replay@example.com")
    replay = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": step_one.json()["totp_token"], "code": code},
    )
    assert replay.status_code == 401
    assert "already been used" in replay.json()["detail"]

    # …while a code that was never valid says the ordinary thing.
    step_one = await _login(client, "totp_replay@example.com")
    nonsense = await client.post(
        "/api/v1/auth/login/totp",
        json={"totp_token": step_one.json()["totp_token"], "code": "000000"},
    )
    assert nonsense.json()["detail"] == "Incorrect code"


# ── The neighbours: what TOTP must NOT change ────────────────────────────────


@pytest.mark.asyncio
async def test_password_reset_does_not_clear_the_second_factor(
    client: AsyncClient, admin_user, tenants, monkeypatch
):
    """D175 as a counter-example, not a template: the reset link arrives by mail,
    and the mailbox lives in this same system. If a reset cleared TOTP, the
    second factor would only ever be as strong as the mail account."""
    umber, _ = tenants
    headers = await _make_user(client, admin_user, umber.id, "totp_reset@example.com")
    await _enrol(client, headers)

    captured = {}
    monkeypatch.setattr(
        "app.api.v1.auth.send_password_reset_email",
        lambda to_email, to_name, token, config=None: captured.update(token=token),
    )
    await client.post(
        "/api/v1/auth/forgot-password", json={"email": "totp_reset@example.com"}
    )
    resp = await client.post(
        "/api/v1/auth/reset-password",
        json={"token": captured["token"], "new_password": "ResetPassword456"},
    )
    assert resp.status_code == 200

    after = await client.post(
        "/api/v1/auth/login",
        data={"username": "totp_reset@example.com", "password": "ResetPassword456"},
    )
    assert after.status_code == 200
    assert after.json()["totp_required"] is True
    assert after.json()["access_token"] is None


@pytest.mark.asyncio
async def test_status_and_admin_list_report_the_fact(
    client: AsyncClient, admin_user, tenants
):
    """Admins see WHO has it on and have no way to change it — there is no
    endpoint to call. The absence is the feature (the operator 2026-08-07)."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, admin_headers, umber.id, "totp_visible@example.com", password=PASSWORD
    )
    first = await _login(client, "totp_visible@example.com")
    headers = {"Authorization": f"Bearer {first.json()['access_token']}"}

    before = await client.get("/api/v1/auth/totp/status", headers=headers)
    assert before.json() == {
        "enabled": False,
        "enabled_at": None,
        "recovery_codes_remaining": 0,
        "trusted_devices": 0,
    }

    await _enrol(client, headers)

    after = await client.get("/api/v1/auth/totp/status", headers=headers)
    assert after.json()["enabled"] is True
    assert after.json()["recovery_codes_remaining"] == 10
    assert (await client.get("/api/v1/auth/me", headers=headers)).json()[
        "totp_enabled"
    ] is True

    listing = await client.get("/api/v1/users", headers=admin_headers)
    assert listing.status_code == 200
    row = next(u for u in listing.json() if u["id"] == created["id"])
    assert row["totp_enabled"] is True


@pytest.mark.asyncio
async def test_purge_plan_treats_totp_rows_as_owned(
    client: AsyncClient, admin_user, tenants, session_factory
):
    """The two new tables carry NOT NULL user references, so without being
    listed as OWNED they would land in the purge's blocker bucket and make every
    account that ever switched 2FA on unpurgeable — with a message about rows no
    screen exposes. Measured through the real plan builder."""
    from app.services.user_purge import build_purge_plan

    umber, _ = tenants
    created = await create_user_via_api(
        client, auth_headers(admin_user), umber.id, "totp_purge@example.com",
        password=PASSWORD,
    )
    first = await _login(client, "totp_purge@example.com")
    await _enrol(client, {"Authorization": f"Bearer {first.json()['access_token']}"})

    async with session_factory() as db:
        plan = await build_purge_plan(created["id"], db)
    blocked_tables = {b["table"] for b in plan.blockers}
    assert "totp_recovery_codes" not in blocked_tables
    assert "totp_trusted_devices" not in blocked_tables
    assert "totp_recovery_codes" in {d["table"] for d in plan.deletes}


# ── Break-glass ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_break_glass_clears_totp_for_one_account(
    client: AsyncClient, admin_user, tenants, session_factory
):
    """The documented way back into a locked-out account. Runs the same function
    the shell script calls, so the two cannot drift.

    Asserts its path on both sides: the target signs in one-step afterwards, and
    a SECOND enrolled account is untouched — a break-glass that cleared everyone
    would be the admin master key this design refuses to build.
    """
    from app.services.totp_breakglass import clear_totp_for_email

    umber, _ = tenants
    for email in ("totp_glass@example.com", "totp_bystander@example.com"):
        headers = await _make_user(client, admin_user, umber.id, email)
        await _enrol(client, headers)

    async with session_factory() as db:
        result = await clear_totp_for_email("totp_glass@example.com", db)
    assert result["cleared"] is True

    freed = await _login(client, "totp_glass@example.com")
    assert freed.json()["totp_required"] is False
    assert freed.json()["access_token"]

    untouched = await _login(client, "totp_bystander@example.com")
    assert untouched.json()["totp_required"] is True

    # The freed account's recovery codes are dead too — a break-glass that left
    # them alive would be a back door with a shelf life.
    async with session_factory() as db:
        user = (
            await db.exec(select(User).where(User.email == "totp_glass@example.com"))
        ).first()
        live = (
            await db.exec(
                select(TotpRecoveryCode).where(
                    TotpRecoveryCode.user_id == user.id,
                    TotpRecoveryCode.used_at == None,  # noqa: E711
                    TotpRecoveryCode.invalidated_at == None,  # noqa: E711
                )
            )
        ).all()
    assert live == []


@pytest.mark.asyncio
async def test_break_glass_on_an_unknown_address_says_so(
    client: AsyncClient, session_factory
):
    from app.services.totp_breakglass import clear_totp_for_email

    async with session_factory() as db:
        result = await clear_totp_for_email("nobody-at-all@example.com", db)
    assert result["cleared"] is False
    assert "no account found" in result["message"].lower()


@pytest.mark.asyncio
async def test_break_glass_on_an_account_without_totp_says_so(
    client: AsyncClient, admin_user, tenants, session_factory
):
    """The other likely misfire at 23:00: right address, wrong diagnosis. Saying
    "nothing to clear" beats reporting success for a change that never happened.
    """
    from app.services.totp_breakglass import clear_totp_for_email

    umber, _ = tenants
    await create_user_via_api(
        client, auth_headers(admin_user), umber.id, "totp_noglass@example.com",
        password=PASSWORD,
    )
    async with session_factory() as db:
        result = await clear_totp_for_email("totp_noglass@example.com", db)
    assert result["cleared"] is False
    assert "does not have two-factor" in result["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("right", [True, False])
async def test_a_locked_account_charges_the_device_for_a_right_code_too(
    client: AsyncClient, admin_user, tenants, right
):
    """F5, second step. A right code against a locked account was refused with
    the words of a wrong one but cost the caller nothing, which told them."""
    umber, _ = tenants
    email = f"totp_oracle_{str(right).lower()}@example.com"
    headers = await _make_user(client, admin_user, umber.id, email)
    _codes, recovery = await _enrol(client, headers)
    step_one = await _login(client, email)
    for _ in range(auth.LOGIN_MAX_FAILURES):
        auth.login_throttle.record_failure(auth._account_key(email))
    assert not [k for k in auth.login_throttle._failures if k.startswith("ip:")]

    resp = await client.post(
        "/api/v1/auth/login/totp",
        json={
            "totp_token": step_one.json()["totp_token"],
            "code": recovery[0] if right else "ZZZZZ-ZZZZZ",
        },
    )
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Incorrect code"
    charged = [v for k, v in auth.login_throttle._failures.items() if k.startswith("ip:")]
    assert [len(v) for v in charged] == [1]
