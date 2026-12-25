import logging
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Request,
    Response,
    status,
)
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete as sa_delete
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.core.instance import disabled_modules
from app.core.permissions import nav_hidden_default_for
from app.core.rate_limit import FailureThrottle, FixedWindowRateLimiter
from app.core.secrets import (
    SecretDecryptionError,
    decrypt_totp_secret,
    encrypt_totp_secret,
)
from app.core.security import (
    verify_password,
    create_access_token,
    create_refresh_token,
    hash_password,
    hash_opaque_token,
    hash_refresh_token,
    verify_refresh_token,
    decode_token,
    generate_reset_token,
    hash_reset_token,
    password_strength_errors,
)
from app.models.totp import TotpRecoveryCode, TotpTrustedDevice
from app.models.user import User
from app.api.v1.deps import Permissions, current_user, user_permissions
from app.services import system_email, totp as totp_service
from app.services.email import send_password_reset_email, PASSWORD_RESET_EXPIRES_HOURS
from app.services.totp_breakglass import clear_totp
from app.services.uploads import avatar_url

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

# ── Sign-in throttling (Session 24-PRE-2) ────────────────────────────────────
# the operator’s scope-sync choice: five wrong passwords inside fifteen minutes, then
# fifteen minutes off. Enforced on BOTH axes at once, because either alone has a
# hole: per-account only lets one machine work through every address in the
# company, per-IP only lets a botnet work on one account.
#
# The two axes also answer differently, and that asymmetry is the design:
#
#   * a blocked IP gets an explicit "too many attempts, wait N seconds". It
#     reveals nothing about accounts — the attacker already knows how many times
#     they typed — and it is the branch a real person hits, because somebody
#     mistyping their own password five times trips their own IP as well.
#   * a blocked ACCOUNT gets the ordinary "Incorrect email or password". Saying
#     "this account is locked" would confirm the address is registered, which is
#     precisely what `/auth/forgot-password` already refuses to do.
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 15 * 60

#: Where the failure counters survive a restart (SEC-A-13). Under /app/data,
#: which is the host-persisted bind mount avatars and invoice PDFs already use,
#: so it outlives both the container and the nightly reboot.
#:
#: Disabled under pytest on purpose. The suite fires hundreds of deliberate bad
#: logins, and a file that carried them between runs would make the FIRST test
#: of the next run fail for something the previous run did — the kind of failure
#: that gets blamed on the test it lands in rather than on the run before it.
LOGIN_THROTTLE_STORE = (
    None
    if os.getenv("PYTEST_CURRENT_TEST") or os.getenv("BF2_DISABLE_THROTTLE_STORE")
    else Path("/app/data/login-throttle.json")
)

login_throttle = FailureThrottle(
    max_failures=LOGIN_MAX_FAILURES,
    window_seconds=LOGIN_WINDOW_SECONDS,
    store_path=LOGIN_THROTTLE_STORE,
)

#: A real bcrypt hash of a value nobody can supply, checked when the address is
#: unknown so that branch costs the same as the one that finds an account
#: (SEC-A-04). Computed once at import — bcrypt is deliberately slow, and paying
#: for it on every failed login would be a small denial-of-service of our own.
#: The password it hashes is random per process, so it can never be guessed into
#: matching.
DUMMY_HASH = hash_password(generate_reset_token())

# The two token-shaped surfaces next to the login. Their own buckets, per the
# rule in app/core/rate_limit.py: an attacker grinding reset tokens must not be
# able to lock the sign-in form, and vice versa.
#
# `/auth/forgot-password` always answers 200, so without a limit it is a free
# mail cannon pointed at any address somebody guesses. `/auth/reset-password`
# takes a 256-bit token and is the one place in the app where guessing a secret
# gets you an account.
forgot_password_limit = FixedWindowRateLimiter(
    max_requests=5,
    window_seconds=15 * 60,
    message="Too many password-reset requests — please wait a few minutes",
)
reset_password_limit = FixedWindowRateLimiter(
    max_requests=10,
    window_seconds=15 * 60,
    message="Too many attempts — please wait a few minutes",
)


def _client_ip(request: Request) -> str:
    """Uvicorn runs with `--proxy-headers`, so behind Caddy this is the real
    client rather than the proxy. Unknown clients share one bucket, which is
    the conservative direction."""
    return request.client.host if request.client else "unknown"


def _ip_key(request: Request) -> str:
    return f"ip:{_client_ip(request)}"


def _account_key(email: str) -> str:
    """Lower-cased so five attempts spread over a colleague@… and a colleague@… still add
    up to one account's worth of guessing."""
    return f"account:{email.strip().lower()}"


# ── Second factor (Session SEC-2FA) ──────────────────────────────────────────
# Voluntary for everyone, admins included (the operator 2026-08-07). Three constants,
# each with a reason rather than a round number:
#
#   * the PENDING token bridges "password accepted" to "code accepted". Five
#     minutes is long enough to fetch a phone from the next room and short
#     enough that a token left in a closed laptop's memory is worthless.
#   * a TRUSTED device may skip the code for seven days (the operator 2026-08-08,
#     scope-sync: "ja, aber für 7 tage merken"). Seven, not thirty: with the
#     auto-logout from FB1 a code every morning is what makes people turn 2FA
#     off, and a week still means every device re-proves itself regularly.
#   * the cookie is HttpOnly, which is the point of putting the trust in a
#     cookie rather than in localStorage next to the access token (D-SEC4):
#     page-level script cannot read it back out.
TOTP_PENDING_MINUTES = 5
TRUSTED_DEVICE_DAYS = 7
TRUSTED_DEVICE_COOKIE = "bf2_trusted_device"
TRUSTED_DEVICE_COOKIE_PATH = "/api/v1/auth"


class TokenResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class LoginResponse(BaseModel):
    """Superset of `TokenResponse`: the ordinary sign-in fills the token fields
    and leaves `totp_required` false, exactly as before this session.

    A second factor turns the login into two requests, and the honest way to say
    that is a distinct field rather than an error code — nothing has failed. The
    tokens stay absent until the code is in: half-signing somebody in and hoping
    the frontend asks the second question would make the second factor a UI
    convention instead of a gate.
    """

    model_config = ConfigDict(extra="forbid")

    access_token: str | None = None
    refresh_token: str | None = None
    token_type: str = "bearer"
    #: True means: password accepted, now post `totp_token` + a code to
    #: /auth/login/totp. Never true on a wrong password — see the login handler.
    totp_required: bool = False
    totp_token: str | None = None


class UserOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    email: str
    name: str
    role: str
    default_tenant_id: int | None
    avatar_url: str | None = None
    # Signature sources (Session 7 added the columns, Session 8 the UI) —
    # the frontend renders the signature preview from these.
    job_title: str | None = None
    phone: str | None = None
    # Session 12 (RBAC). The frontend gates its sidebar and routes from exactly
    # these fields, i.e. from the same rows the backend gate reads — UI and API
    # cannot disagree about what a user may open. Hiding a nav item is NOT the
    # permission; every route is checked server-side regardless.
    modules: dict[str, str] = {}          # module key -> 'view' | 'manage'
    #: NI-2 b: modules this INSTALLATION has switched off. Not a right of the
    #: user; lets a page explain a refusal correctly.
    modules_switched_off: list[str] = []
    allowed_tenant_ids: list[int] = []    # companies this user may work in
    #: Personnel records this login IS — non-empty means the /me area exists.
    employee_ids: list[int] = []
    #: The CRM person this login IS (D52). NULL until the user first saves
    #: contact details. Not to be confused with `employee_ids`: that is a
    #: personnel file (tenant-bound, class 4), this is a contact card everyone
    #: may read.
    person_id: int | None = None
    # Appearance (14-D). Shipped on /auth/me rather than fetched separately so
    # the app knows how to paint itself in the same round trip that tells it who
    # is logged in — one less state where the screen is briefly wrong.
    theme: str = "dark"
    text_scale: int = 125
    #: Minutes of inactivity before this device signs itself out; null = off
    #: (FB10 Teil 2b). Rides on /auth/me because the client-side timer needs it
    #: from the first render — fetched separately it would be missing for
    #: exactly as long as the session is youngest.
    auto_logout_minutes: Optional[int] = None
    #: Sidebar order as nav paths; null = the built-in order (22-B feedback).
    nav_order: Optional[list[str]] = None
    #: BOT-1b (blueprint E101): the morning-list time the messenger bot reads.
    messenger_reminder: str = "07:30"
    #: Sidebar entries this user has hidden, as paths (FB6). **NULL is not "none
    #: hidden"** — it means the user has never decided, so the frontend follows
    #: `nav_hidden_default` below. An empty list means they decided on
    #: everything visible.
    nav_hidden: Optional[list[str]] = None
    #: The default for THIS user's role preset (`PRESET_NAV_HIDDEN`), resolved
    #: here so the sidebar needs one round trip and no admin-only endpoint —
    #: `/users/permission-registry` is admin-only and every login draws a menu.
    #: Shipped even when `nav_hidden` is set, because the editor offers "back to
    #: the default for your role" and has to know what that is.
    #:
    #: DISPLAY ONLY. It is the one place `role_preset` is read at all, and
    #: reading it here does not make it a rights input: `Permissions` never sees
    #: this field, and every route keeps checking as before.
    nav_hidden_default: list[str] = []
    #: Whether this account has a second factor (SEC-2FA). Here rather than only
    #: on /auth/totp/status for the same reason `theme` is here: the profile
    #: screen should not need a second round trip to know what to draw. The
    #: detail (codes left, devices) still comes from the status endpoint.
    totp_enabled: bool = False


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: str


class ForgotPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str


class ResetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str
    new_password: str


@router.post("/login", response_model=LoginResponse)
async def login(
    request: Request,
    form: OAuth2PasswordRequestForm = Depends(),
    session: AsyncSession = Depends(get_session),
):
    ip_key = _ip_key(request)
    account_key = _account_key(form.username)

    if login_throttle.blocked(ip_key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                "Too many sign-in attempts from this device. Try again in "
                f"{login_throttle.retry_after_seconds(ip_key) // 60 + 1} minutes."
            ),
        )

    result = await session.exec(select(User).where(User.email == form.username))
    user = result.first()

    # SEC-A-04: verify SOMETHING even when the address is unknown, so both
    # branches cost one bcrypt round. Without this the reply came back in 13 ms
    # for an unknown address and 437 ms for a known one — a 34-fold difference
    # that turns this endpoint into an address oracle. Status and body were
    # already identical; the wall clock was the leak, and since the lockout
    # counts per ACCOUNT, enumerating first lets an attacker spend their five
    # guesses on addresses that exist.
    if not user or not user.password_hash:
        verify_password(form.password, DUMMY_HASH)
        login_throttle.record_failure(ip_key)
        login_throttle.record_failure(account_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
        )

    if not verify_password(form.password, user.password_hash):
        login_throttle.record_failure(ip_key)
        login_throttle.record_failure(account_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
        )
    # Checked AFTER the password, deliberately: a locked account that answers
    # differently to the right password than to a wrong one is an oracle for
    # both the address and the password.
    #
    # And it COUNTS like a wrong password (F5). The answer was already the same,
    # but only wrong passwords filled the caller's own IP bucket: whoever kept
    # trying one candidate and never ran into the 429 had found the password.
    if login_throttle.blocked(account_key):
        login_throttle.record_failure(ip_key)
        login_throttle.record_failure(account_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
        )
    if not user.is_active:
        # Left specific on purpose. It does reveal that the address exists, and
        # that predates this session — but the alternative turns the one support
        # question a three-person team actually gets ("why can't I log in?")
        # into a mystery, and an attacker who reaches this branch already knows
        # the password.
        login_throttle.record_failure(ip_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This account has been deactivated",
        )

    # ── Second factor, if this account has one ──────────────────────────────
    #
    # EVERYTHING above this line runs identically whether or not the account has
    # TOTP, and that ordering is the design: a wrong password never reaches this
    # branch, so the login cannot be used to ask "does this address have a
    # second factor?" — which would also answer "does this address exist?".
    #
    # The counters are deliberately NOT cleared yet. Password-right-code-wrong
    # must keep costing attempts, or the code step would have an unlimited
    # budget while the password step is capped at five.
    if user.totp_enabled_at:
        if await _trusted_device_valid(request, user, session):
            # This browser proved a code within the last seven days. Same
            # signed-in state as below; the skip is the whole feature.
            pass
        else:
            pending = generate_reset_token()
            user.totp_pending_token_hash = hash_opaque_token(pending)
            user.totp_pending_expires_at = datetime.utcnow() + timedelta(
                minutes=TOTP_PENDING_MINUTES
            )
            session.add(user)
            await session.commit()
            return LoginResponse(totp_required=True, totp_token=pending)

    return await _issue_tokens(user, session, ip_key, account_key)


async def _issue_tokens(
    user: User, session: AsyncSession, ip_key: str, account_key: str
) -> LoginResponse:
    """The last step of every successful sign-in, one factor or two."""
    # A successful sign-in wipes the slate on both axes: four fumbles followed
    # by the right password must not leave the next mistake one away from a
    # lockout.
    login_throttle.clear(ip_key)
    login_throttle.clear(account_key)

    access = create_access_token(str(user.id))
    refresh = create_refresh_token(str(user.id))

    # Store hash of refresh token for rotation validation. sha256, not bcrypt —
    # see hash_refresh_token in core/security.py for what bcrypt's 72-byte
    # truncation did to this comparison (SEC-A-08).
    user.refresh_token_hash = hash_refresh_token(refresh)
    # A consumed pending token is dead, whichever way the sign-in completed.
    user.totp_pending_token_hash = None
    user.totp_pending_expires_at = None
    session.add(user)
    await session.commit()

    return LoginResponse(access_token=access, refresh_token=refresh)


# ── TOTP: helpers shared by the login step and the self-service endpoints ────


async def _trusted_device_valid(
    request: Request, user: User, session: AsyncSession
) -> bool:
    """Does this browser hold an unexpired trust cookie for THIS user?

    Bound to the user id as well as the token, so a cookie minted for one
    account can never carry another one past the code step.
    """
    raw = request.cookies.get(TRUSTED_DEVICE_COOKIE)
    if not raw:
        return False
    row = (
        await session.exec(
            select(TotpTrustedDevice).where(
                TotpTrustedDevice.token_hash == hash_opaque_token(raw),
                TotpTrustedDevice.user_id == user.id,
            )
        )
    ).first()
    if not row:
        return False
    if row.expires_at < datetime.utcnow():
        # Expired rows are removed on sight rather than by a timer: the login is
        # the only thing that ever reads them, so it is also the only place that
        # needs to care, and there is no host mechanism to install (23-X).
        await session.delete(row)
        await session.commit()
        return False
    return True


async def _remember_device(
    response: Response, request: Request, user: User, session: AsyncSession
) -> None:
    token = generate_reset_token()
    session.add(
        TotpTrustedDevice(
            user_id=user.id,
            token_hash=hash_opaque_token(token),
            user_agent=(request.headers.get("user-agent") or "")[:200] or None,
            expires_at=datetime.utcnow() + timedelta(days=TRUSTED_DEVICE_DAYS),
        )
    )
    response.set_cookie(
        TRUSTED_DEVICE_COOKIE,
        token,
        max_age=TRUSTED_DEVICE_DAYS * 24 * 3600,
        httponly=True,
        samesite="lax",
        # Follows the scheme the request actually arrived on. Behind Caddy
        # (`--proxy-headers`) that is https, so production gets a Secure cookie;
        # plain-http dev would silently drop one, and a trusted device that
        # never works is worse than none.
        secure=request.url.scheme == "https",
        path=TRUSTED_DEVICE_COOKIE_PATH,
    )


async def _forget_devices(user: User, session: AsyncSession) -> None:
    await session.exec(
        sa_delete(TotpTrustedDevice).where(TotpTrustedDevice.user_id == user.id)
    )


def _totp_secret(user: User) -> str:
    """Decrypt, or refuse the whole request.

    Fails CLOSED on purpose: after a SECRET_KEY rotation the stored secret is
    unreadable, and the only two honest answers are "refuse" or "let everyone in
    without a second factor". This picks refuse and points at break-glass, which
    is why recovery.md documents re-enrolment as part of a rotation.
    """
    try:
        return decrypt_totp_secret(user.totp_secret_enc or "")
    except SecretDecryptionError as exc:
        logger.error("TOTP secret unreadable for user %s: %s", user.id, exc)
        raise HTTPException(
            status_code=503,
            detail=(
                "Two-factor authentication is temporarily unavailable for this "
                "account. Contact the administrator (break-glass procedure)."
            ),
        ) from exc


async def _consume_recovery_code(
    user: User, raw: str, session: AsyncSession
) -> bool:
    """Spend one unused recovery code, or return False.

    Codes are looked up by digest, so a wrong code costs one indexed query and
    reveals nothing. `used_at` stays as the protocol the prompt asks for.
    """
    digest = hash_opaque_token(totp_service.normalize_recovery_code(raw))
    row = (
        await session.exec(
            select(TotpRecoveryCode).where(
                TotpRecoveryCode.user_id == user.id,
                TotpRecoveryCode.code_hash == digest,
                TotpRecoveryCode.used_at == None,  # noqa: E711
                TotpRecoveryCode.invalidated_at == None,  # noqa: E711
            )
        )
    ).first()
    if not row:
        return False
    row.used_at = datetime.utcnow()
    session.add(row)
    logger.warning(
        "Recovery code consumed for user %s (%s)", user.id, user.email
    )
    return True


#: What a refused second factor was: plain wrong, or right but already spent.
#: Only ever used to choose the wording — both refuse.
CODE_ALREADY_USED = (
    "That code has already been used. Wait for the next one in your app."
)
CODE_INCORRECT = "Incorrect code"


async def _verify_second_factor(
    user: User, code: str, session: AsyncSession
) -> tuple[bool, str]:
    """One entry point for "is this a valid second factor?" — six digits are
    tried as TOTP, anything else as a recovery code. Returns (ok, message).

    the operator’s scope-sync answer (2026-08-08): a recovery code counts EVERYWHERE a
    code counts, including disabling. Otherwise somebody whose phone is gone
    burns code after code signing in and still ends up needing break-glass to
    get back to a normal account.
    """
    # Somebody pasted their whole list of recovery codes. Answered BEFORE any
    # counting, and deliberately as a 400 rather than a failed attempt: this
    # cannot be a lucky guess at a secret, so it must not eat one of the five
    # tries — otherwise a couple of paste mistakes lock a person out for fifteen
    # minutes, which is precisely the failure this whole session is built to
    # avoid. It reveals nothing either; the check reads the caller's own input.
    if totp_service.looks_like_more_than_one_code(code):
        raise HTTPException(
            status_code=400,
            detail=(
                "That looks like more than one recovery code. Enter a single "
                "code, for example ABCDE-FGHJK."
            ),
        )

    if totp_service.looks_like_totp_code(code):
        secret = _totp_secret(user)
        counter = totp_service.verify_totp(secret, code, user.totp_last_counter)
        if counter is None:
            if totp_service.matches_ignoring_replay(secret, code):
                return False, CODE_ALREADY_USED
            return False, CODE_INCORRECT
        # Replay guard: this exact code can never be used again, not even
        # within its own 30-second window (RFC 6238 §5.2).
        user.totp_last_counter = counter
        session.add(user)
        return True, ""
    if await _consume_recovery_code(user, code, session):
        return True, ""
    return False, CODE_INCORRECT


async def _issue_recovery_codes(user: User, session: AsyncSession) -> list[str]:
    """Invalidate whatever is outstanding, then mint a fresh set.

    Old rows are marked, not deleted — "this code was superseded on the 8th" and
    "this code was spent on the 8th" are different facts, and only rows keep
    them apart.
    """
    outstanding = (
        await session.exec(
            select(TotpRecoveryCode).where(
                TotpRecoveryCode.user_id == user.id,
                TotpRecoveryCode.used_at == None,  # noqa: E711
                TotpRecoveryCode.invalidated_at == None,  # noqa: E711
            )
        )
    ).all()
    now = datetime.utcnow()
    for row in outstanding:
        row.invalidated_at = now
        session.add(row)

    codes = totp_service.generate_recovery_codes()
    for code in codes:
        session.add(
            TotpRecoveryCode(
                user_id=user.id,
                code_hash=hash_opaque_token(
                    totp_service.normalize_recovery_code(code)
                ),
            )
        )
    return codes


async def _require_password(
    user: User, password: str, request: Request, session: AsyncSession
) -> None:
    """Every change to somebody's second factor costs their password.

    the operator’s scope-sync answer (2026-08-08): enabling too, not just disabling.
    The access token lives in localStorage (D-SEC4), so a hijacked page could
    otherwise arm TOTP for the victim and lock them out of their own account —
    a denial of service that needs break-glass to undo.

    Wrong guesses land in the SAME buckets the login form uses, so this cannot
    become the unthrottled way to test passwords.
    """
    ip_key = _ip_key(request)
    account_key = _account_key(user.email)
    if login_throttle.blocked(ip_key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                "Too many attempts from this device. Try again in "
                f"{login_throttle.retry_after_seconds(ip_key) // 60 + 1} minutes."
            ),
        )
    if not user.password_hash or not verify_password(password, user.password_hash):
        login_throttle.record_failure(ip_key)
        login_throttle.record_failure(account_key)
        raise HTTPException(status_code=400, detail="Incorrect password")
    login_throttle.clear(ip_key)
    login_throttle.clear(account_key)


class TotpLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    totp_token: str
    #: Six digits, or a recovery code. One field, because the person typing has
    #: one thing in front of them and the server can tell the two apart.
    code: str
    trust_device: bool = False


@router.post("/login/totp", response_model=LoginResponse)
async def login_totp(
    request: Request,
    response: Response,
    body: TotpLoginRequest,
    session: AsyncSession = Depends(get_session),
):
    """Second step of a two-factor sign-in.

    Reached only with a pending token, i.e. only by somebody who already got the
    password right. That is what lets this endpoint answer specifically ("code
    incorrect") without becoming an oracle: it tells an attacker nothing they
    did not already have.

    It shares the login's failure buckets, and that is the point of doing it
    here rather than with a limiter of its own — five wrong codes cost the same
    as five wrong passwords. Without it a six-digit code would be the one
    credential in the app you may grind at leisure.
    """
    ip_key = _ip_key(request)
    if login_throttle.blocked(ip_key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                "Too many sign-in attempts from this device. Try again in "
                f"{login_throttle.retry_after_seconds(ip_key) // 60 + 1} minutes."
            ),
        )

    user = (
        await session.exec(
            select(User).where(
                User.totp_pending_token_hash == hash_opaque_token(body.totp_token)
            )
        )
    ).first()
    if (
        not user
        or not user.totp_pending_expires_at
        or user.totp_pending_expires_at < datetime.utcnow()
        or not user.totp_enabled_at
        or not user.is_active
    ):
        login_throttle.record_failure(ip_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This sign-in has expired. Start again.",
        )

    account_key = _account_key(user.email)
    ok, message = await _verify_second_factor(user, body.code, session)
    if not ok:
        login_throttle.record_failure(ip_key)
        login_throttle.record_failure(account_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=message
        )
    # Checked after the code for the same reason the login checks it after the
    # password: a lockout that answers differently to a RIGHT code is an oracle.
    #
    # The commit is load-bearing on this refusing branch — the code was just
    # SPENT (a recovery row marked used, or the replay counter advanced), and
    # rolling that back would hand the attempt back for free.
    #
    # Counted like a wrong code, for the reason given in `login` (F5).
    if login_throttle.blocked(account_key):
        login_throttle.record_failure(ip_key)
        login_throttle.record_failure(account_key)
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=CODE_INCORRECT
        )

    if body.trust_device:
        await _remember_device(response, request, user, session)

    return await _issue_tokens(user, session, ip_key, account_key)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    body: RefreshRequest,
    session: AsyncSession = Depends(get_session),
):
    try:
        payload = decode_token(body.refresh_token)
        if payload.get("type") != "refresh":
            raise ValueError
        user_id = int(payload["sub"])
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid refresh token")

    user = await session.get(User, user_id)
    if not user or not user.refresh_token_hash:
        raise HTTPException(status_code=401, detail="Invalid refresh token")

    # SEC-A-14: the same check `auth_context` makes. Without it this route kept
    # minting fresh tokens for an account an admin had switched off. Nothing
    # leaked, because every DATA route refuses the resulting access token — but
    # that made this line harmless only for as long as the other one holds, and
    # "safe because somewhere else thinks of it" is not a property worth keeping.
    if not user.is_active:
        raise HTTPException(status_code=401, detail="Invalid refresh token")

    if not verify_refresh_token(body.refresh_token, user.refresh_token_hash):
        raise HTTPException(status_code=401, detail="Refresh token reuse detected")

    access = create_access_token(str(user.id))
    new_refresh = create_refresh_token(str(user.id))
    user.refresh_token_hash = hash_refresh_token(new_refresh)
    session.add(user)
    await session.commit()

    return TokenResponse(access_token=access, refresh_token=new_refresh)


@router.post("/logout")
async def logout(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    user.refresh_token_hash = None
    session.add(user)
    await session.commit()
    return {"ok": True}


@router.get("/me", response_model=UserOut)
async def me(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    return UserOut(
        id=user.id,
        email=user.email,
        name=user.name,
        role=user.role,
        default_tenant_id=user.default_tenant_id,
        avatar_url=avatar_url(user.avatar_path),
        job_title=user.job_title,
        phone=user.phone,
        modules=perms.modules,
        allowed_tenant_ids=sorted(perms.tenant_ids),
        modules_switched_off=disabled_modules(),
        employee_ids=list(perms.employee_ids),
        person_id=user.person_id,
        theme=user.theme,
        text_scale=user.text_scale,
        auto_logout_minutes=user.auto_logout_minutes,
        nav_order=user.nav_order,
        messenger_reminder=user.messenger_reminder,
        nav_hidden=user.nav_hidden,
        nav_hidden_default=nav_hidden_default_for(user.role_preset),
        totp_enabled=user.totp_enabled_at is not None,
    )


# ── TOTP self-service (Settings → Profile → Security) ────────────────────────
#
# There is deliberately NO admin endpoint anywhere in this block. the operator,
# 2026-08-07: an admin reset button would be the master key to every second
# factor in the system, reachable from outside the moment the tunnel opens. The
# only way back into a locked-out account is break-glass on the box, which needs
# a shell — see docs/recovery.md. Admins can SEE who has TOTP on (users.py), and
# that is the whole of their involvement.


class TotpPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str


class TotpEnableRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str
    code: str


class TotpSetupResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: Base32, for typing in by hand when the camera route fails.
    secret: str
    otpauth_uri: str
    qr_svg: str


class TotpStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    enabled_at: datetime | None = None
    recovery_codes_remaining: int = 0
    trusted_devices: int = 0


class RecoveryCodesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: Shown ONCE. Only digests are stored, so this response is the single
    #: moment these strings exist anywhere outside the user's own notes.
    codes: list[str]


@router.get("/totp/status", response_model=TotpStatusResponse)
async def totp_status(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    if not user.totp_enabled_at:
        return TotpStatusResponse(enabled=False)
    remaining = (
        await session.exec(
            select(TotpRecoveryCode).where(
                TotpRecoveryCode.user_id == user.id,
                TotpRecoveryCode.used_at == None,  # noqa: E711
                TotpRecoveryCode.invalidated_at == None,  # noqa: E711
            )
        )
    ).all()
    devices = (
        await session.exec(
            select(TotpTrustedDevice).where(
                TotpTrustedDevice.user_id == user.id,
                TotpTrustedDevice.expires_at > datetime.utcnow(),
            )
        )
    ).all()
    return TotpStatusResponse(
        enabled=True,
        enabled_at=user.totp_enabled_at,
        recovery_codes_remaining=len(remaining),
        trusted_devices=len(devices),
    )


@router.post("/totp/setup", response_model=TotpSetupResponse)
async def totp_setup(
    request: Request,
    body: TotpPasswordRequest,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Mint a secret and show it. Does NOT switch anything on.

    Storing the secret before it is proven is what makes the verify step
    possible at all, and leaving `totp_enabled_at` NULL is what keeps an
    abandoned setup harmless: the login never looks at the secret alone.
    """
    if user.totp_enabled_at:
        raise HTTPException(
            400, "Two-factor authentication is already on. Turn it off first."
        )
    await _require_password(user, body.password, request, session)

    secret = totp_service.generate_secret()
    user.totp_secret_enc = encrypt_totp_secret(secret)
    session.add(user)
    await session.commit()

    uri = totp_service.provisioning_uri(secret, user.email)
    return TotpSetupResponse(
        secret=secret, otpauth_uri=uri, qr_svg=totp_service.qr_svg(uri)
    )


@router.post("/totp/enable", response_model=RecoveryCodesResponse)
async def totp_enable(
    request: Request,
    body: TotpEnableRequest,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Arm the second factor — but only against a code the user just produced.

    The gate is the entire point: a factor switched on without a round trip
    through the authenticator app locks its owner out on the first typo, and the
    only way back would be the break-glass procedure this design keeps for real
    emergencies.
    """
    if user.totp_enabled_at:
        raise HTTPException(400, "Two-factor authentication is already on.")
    if not user.totp_secret_enc:
        raise HTTPException(400, "Start the setup first.")
    await _require_password(user, body.password, request, session)

    secret = _totp_secret(user)
    counter = totp_service.verify_totp(secret, body.code, None)
    if counter is None:
        raise HTTPException(400, "That code is not correct. Check the app and try again.")

    user.totp_enabled_at = datetime.utcnow()
    user.totp_last_counter = counter
    codes = await _issue_recovery_codes(user, session)
    session.add(user)
    await session.commit()
    logger.info("TOTP enabled for user %s (%s)", user.id, user.email)
    return RecoveryCodesResponse(codes=codes)


@router.post("/totp/recovery-codes", response_model=RecoveryCodesResponse)
async def totp_regenerate_recovery_codes(
    request: Request,
    body: TotpEnableRequest,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """A fresh set, which retires the old one. Costs a password AND a code, the
    same as turning the factor off — a new set makes every printed copy of the
    old one useless, so it deserves the same proof."""
    if not user.totp_enabled_at:
        raise HTTPException(400, "Two-factor authentication is not on.")
    await _require_password(user, body.password, request, session)
    ok, message = await _verify_second_factor(user, body.code, session)
    if not ok:
        raise HTTPException(400, message)

    codes = await _issue_recovery_codes(user, session)
    await session.commit()
    return RecoveryCodesResponse(codes=codes)


@router.post("/totp/disable")
async def totp_disable(
    request: Request,
    body: TotpEnableRequest,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Switch it off. Password AND a valid code — a hijacked session must not be
    able to quietly remove the factor that would have stopped it.

    A recovery code counts here (the operator, 2026-08-08). Without that, losing the
    phone would mean the account can only ever be REPAIRED by break-glass, even
    while unused recovery codes are sitting in the user's wallet.
    """
    if not user.totp_enabled_at:
        raise HTTPException(400, "Two-factor authentication is not on.")
    await _require_password(user, body.password, request, session)
    ok, message = await _verify_second_factor(user, body.code, session)
    if not ok:
        raise HTTPException(400, message)

    await clear_totp(user, session)
    await session.commit()
    logger.info("TOTP disabled for user %s (%s)", user.id, user.email)
    return {"ok": True}


@router.delete("/totp/trusted-devices")
async def totp_forget_trusted_devices(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Every remembered browser has to ask for a code again.

    No password: this only ever ADDS friction, and the one moment it is really
    needed — a laptop left on a train — is the moment nobody wants to be asked
    for one more thing.
    """
    await _forget_devices(user, session)
    await session.commit()
    return {"ok": True}


async def _issue_password_reset(email: str) -> None:
    """Mint the token and send the mail, off the request's clock.

    Runs as a BackgroundTask with its OWN session: the request-scoped one is
    closed by the time this executes.
    """
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        user = (await session.exec(select(User).where(User.email == email))).first()
        if not (user and user.is_active and user.password_hash):
            return
        token = generate_reset_token()
        user.password_reset_token_hash = hash_reset_token(token)
        user.password_reset_expires_at = datetime.utcnow() + timedelta(
            hours=PASSWORD_RESET_EXPIRES_HOURS
        )
        session.add(user)
        await session.commit()
        try:
            send_password_reset_email(
                user.email, user.name, token, await system_email.resolve(session)
            )
        except Exception:
            logger.exception("Password reset email dispatch failed for %s", user.email)


@router.post("/forgot-password", dependencies=[Depends(forgot_password_limit)])
async def forgot_password(
    body: ForgotPasswordRequest,
    background: BackgroundTasks,
):
    """
    Always returns 200 regardless of whether the email matches an account —
    a differing response would let a caller enumerate registered emails.

    SEC-A-05: the body always matched, but the TIMING did not, and the docstring
    above was making a promise the handler broke. Measured before the fix:

        known address    median 2095.8 ms
        unknown address  median    6.8 ms   -> 308-fold

    The gap was the work itself — look up, mint a token, commit, then try SMTP
    synchronously inside the request. In production it is worse than in dev,
    because there the mail actually goes somewhere. So this endpoint now does
    NOTHING except hand the address to a background task: no query, no branch,
    no commit before the response. Both answers cost the same because both do
    the same, which is nothing.

    The rate limit stays. It caps the volume; it never capped the oracle.
    """
    background.add_task(_issue_password_reset, body.email)
    return {"ok": True, "message": "If that email is registered, a reset link has been sent."}


@router.post("/reset-password", dependencies=[Depends(reset_password_limit)])
async def reset_password(
    body: ResetPasswordRequest,
    session: AsyncSession = Depends(get_session),
):
    errors = password_strength_errors(body.new_password)
    if errors:
        raise HTTPException(400, f"Password needs: {', '.join(errors)}")

    token_hash = hash_reset_token(body.token)
    result = await session.exec(
        select(User).where(User.password_reset_token_hash == token_hash)
    )
    user = result.first()

    if (
        not user
        or not user.password_reset_expires_at
        or user.password_reset_expires_at < datetime.utcnow()
    ):
        raise HTTPException(400, "This reset link is invalid or has expired")

    user.password_hash = hash_password(body.new_password)
    user.password_reset_token_hash = None
    user.password_reset_expires_at = None
    user.refresh_token_hash = None  # force re-login everywhere after a reset
    # TOTP is deliberately UNTOUCHED here. A reset link arrives by mail, and the
    # mailbox lives in this same system — if it cleared the second factor, the
    # factor would only ever be as strong as the mail account, which is the
    # D175 counter-example the prompt names. Somebody who has lost both password
    # and phone resets the password, then signs in with a recovery code.
    session.add(user)
    await session.commit()
    return {"ok": True}
