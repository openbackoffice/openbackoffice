import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Iterable, Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel import select

from app.core.database import get_session
from app.core.instance import module_enabled
from app.core.permissions import (
    MODULES,
    SAFE_METHODS,
    SERVICE_ROLE,
    Permissions,
    level_for_method,
    tenant_scope,
    tenant_scope_or_global,
)
from app.core.security import decode_token, hash_reset_token
from app.models.api_token import ApiToken
from app.models.employee import Employee
from app.models.user import User
from app.models.user_permission import UserModulePermission, UserTenantPermission
from app.services.permission_loading import load_permissions

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")

# How stale `api_tokens.last_used_at` may get. Stamping on every single request
# would turn each bot read into a write; a minute's resolution answers the only
# question the column exists for ("is this token still in use?") at a fraction
# of the cost.
LAST_USED_RESOLUTION = timedelta(minutes=1)

# ── What a token scope may WRITE (Session 27) ────────────────────────────────
# Deny by default: a request with a non-safe method is refused unless its
# (METHOD, PATH) pair is listed for the token's scope. An unknown scope maps to
# the empty set and therefore writes nothing.
#
# READ THIS BEFORE ADDING A SCOPE, because the shape is the point. Until Session
# 27 this was a single branch, `if row.scope == "read" and method not in
# SAFE_METHODS`, and it was correct only as long as "read" was the ONLY scope —
# the moment a second value existed, a token carrying it fell straight through
# the condition and could have written ANYWHERE, admin-only routes included. The
# same trap sat one line down in `user_permissions`, where `is_read_only` was
# also derived from `scope == "read"`, so the module-axis cap would have lifted
# too. Two gates, both phrased as "if read", both opening on a value nobody had
# added yet.
#
# So a scope now names what it MAY do rather than what it may not. Adding a
# third scope cannot silently widen anything: an entry that is not written here
# does not exist.
#
# PATHS ARE ABSOLUTE and include the /api/v1 mount (see main.py) — matched
# against `request.url.path`, not against a router prefix, because the router
# prefix is not what a request carries.
#
# Verified 2026-08-10 that dev and production agree on that string: uvicorn runs
# without `--root-path` in both stacks, and Caddy uses `reverse_proxy` rather
# than `handle_path`, so nothing strips a prefix on the way in. **Anyone adding
# a root path or a path-stripping proxy breaks this list silently** — the bot
# would keep working in dev and start getting 403 in production, which is the
# worst shape a bug can have. If that day comes, match on the ROUTE rather than
# the raw path.
TOKEN_WRITE_PATHS: dict[str, frozenset[tuple[str, str]]] = {
    # The Session 20 credential. Reads everything its user may read, writes
    # nothing at all. Unchanged, and it must stay this shape.
    "read": frozenset(),
    # Session 27. Exactly ONE path, and deliberately not "may POST": the bot may
    # ASK for a CRM note, and nothing else anywhere. Accepting is not in here
    # and never will be — that happens in a browser session, so the ERP knows
    # from its own credential that a human agreed rather than being told so by
    # the caller that wants the write.
    "propose": frozenset({("POST", "/api/v1/suggestions")}),
    # SO-2 Teil C. ONE path at first (XE-1 added two, below), and it is the first entry in this
    # table that writes a DOMAIN row: a planned channel becomes a published or a
    # failed one. Everything about that is argued in `models/api_token.py`.
    #
    # ⚠️ **The path is STATIC, and it had to be.** The obvious shape,
    # `POST /content/items/{id}/published`, cannot work here at all: this table
    # is matched against `request.url.path` as an exact string, so the request
    # would arrive as `/api/v1/content/items/42/published`, match nothing, and
    # answer 403 on the one path the scope exists to open. The item id therefore
    # travels in the BODY. Anyone reaching for a path parameter in a future
    # scope meets the same wall — the alternative is matching on the ROUTE, the
    # same rework the root-path warning above calls for.
    #
    # XE-1 had added two X-engagement paths here (`engage/outbox/ack`,
    # `engage/decisions`); both went with the X search on 2026-12-16. The scope
    # is narrower for it, which is the right direction for a credential that
    # lives in a bot process.
    "publish": frozenset({
        ("POST", "/api/v1/content/publications"),
        # MEET-1: the bot records that "Minutes ready" reached Telegram. Writes
        # one timestamp on a recording the token's user may see; nothing else.
        ("POST", "/api/v1/meeting-notices/ack"),
        # WA-FWD-1: the same for a forwarded WhatsApp message. One timestamp.
        ("POST", "/api/v1/whatsapp/notices/ack"),
    }),
    # WA-FWD-1 (2026-10-25). The credential that lives on the tenant B phone, in
    # the forwarding app. ONE path, and — unlike every scope above — no reads
    # at all: see `TOKEN_WRITE_ONLY_SCOPES` right below.
    "whatsapp": frozenset({("POST", "/api/v1/whatsapp/inbound")}),
    # BOT-1a (D198). The messenger bot's per-user credential, minted by pairing.
    # Reads exactly what its user may read and writes no domain row. Writing (a
    # CRM draft from a voice message) is BOT-1c and gets its paths here by its
    # own decision, not by widening this one in passing.
    #
    # BOT-1b (D199) opens ONE path: asking the assistant a free question. It
    # writes the caller's own job row and nothing else; every read the answer
    # makes goes back through the routes with this same read-only token.
    #
    # BOT-1c (D200) opens the voice-draft paths: upload a voice message (the
    # ERP drafts it), report the card's message id, and the decision. The
    # decision is the ONE place a token accepts anything, by an explicit
    # operator decision; `api/v1/bot_drafts.py` says why and how it is bound
    # to its chat, account, message and nonce. Two of them carry an id, so
    # they are patterns (`TOKEN_WRITE_PATTERNS`), each anchored whole.
    "bot": frozenset({("POST", "/api/v1/bot/ask"), ("POST", "/api/v1/bot/drafts")}),
}

#: Write paths with an id in them, per scope, matched with `fullmatch`. Kept
#: apart from `TOKEN_WRITE_PATHS` so that a plain path stays a plain string
#: comparison, and only these few are patterns.
TOKEN_WRITE_PATTERNS: dict[str, tuple[tuple[str, "re.Pattern[str]"], ...]] = {
    "bot": (
        ("POST", re.compile(r"/api/v1/bot/drafts/[0-9]{1,12}/shown")),
        ("POST", re.compile(r"/api/v1/bot/drafts/[0-9]{1,12}/decision")),
    ),
}

# Scopes whose token may do NOTHING but its listed paths — not even read.
#
# ⚠️ WA-FWD-1 is the first scope for which "the read half is the same" was the
# wrong default, and it is worth saying why rather than just listing it. Every
# token so far sat in a file on the box, next to the bot that uses it. This one
# sits on a PHONE that leaves the house, in an app from F-Droid, and its whole
# job is to push. Under the old rule a lost phone would have meant the operator’s
# complete read view of the ERP — every contact, invoice and payslip — for
# whoever found it, until somebody remembered the token. Here it means: they
# can post fake WhatsApp notices until it is revoked.
TOKEN_WRITE_ONLY_SCOPES = frozenset({"whatsapp"})


def token_may_write(scope: str, method: str, path: str) -> bool:
    """May a token with this scope perform this exact request?

    Safe methods are allowed for every scope except the write-only ones —
    the read half of every other scope is the same. Everything else must be
    listed in `TOKEN_WRITE_PATHS`.
    """
    if method.upper() in SAFE_METHODS and scope not in TOKEN_WRITE_ONLY_SCOPES:
        return True
    path = path.rstrip("/") or "/"
    if (method.upper(), path) in TOKEN_WRITE_PATHS.get(scope, frozenset()):
        return True
    return any(m == method.upper() and p.fullmatch(path)
               for m, p in TOKEN_WRITE_PATTERNS.get(scope, ()))


@dataclass(frozen=True)
class AuthContext:
    """Who is calling, and with WHICH credential.

    The distinction matters since Session 20: the same user can arrive through
    a browser session (full rights) or through a personal API token (read only).
    Both `current_user` and `user_permissions` derive from this one dependency,
    so FastAPI resolves it once per request and the two can never disagree about
    which credential was used.
    """

    user: User
    #: None for a browser session; the row that authenticated an API call.
    api_token: Optional[ApiToken] = None


async def _user_from_jwt(token: str, session: AsyncSession) -> Optional[User]:
    try:
        payload = decode_token(token)
        if payload.get("type") != "access":
            return None
        user_id = payload.get("sub")
        if user_id is None:
            return None
    except JWTError:
        return None
    return await session.get(User, int(user_id))


async def _api_token_row(token: str, session: AsyncSession) -> Optional[ApiToken]:
    row = (
        await session.exec(
            select(ApiToken).where(
                ApiToken.token_hash == hash_reset_token(token),
                ApiToken.revoked_at == None,  # noqa: E711
            )
        )
    ).first()
    return row


async def auth_context(
    request: Request,
    token: str = Depends(oauth2_scheme),
    session: AsyncSession = Depends(get_session),
) -> AuthContext:
    credentials_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    user = await _user_from_jwt(token, session)
    if user is not None:
        if not user.is_active:
            raise credentials_error
        return AuthContext(user=user)

    # Not a JWT — try a personal API token (Session 20, the the bot bridge).
    row = await _api_token_row(token, session)
    if row is None:
        raise credentials_error
    user = await session.get(User, row.user_id)
    if user is None or not user.is_active:
        # Deactivating a person must silence their bot too, without anyone
        # having to remember to revoke the token separately.
        raise credentials_error

    # The write cap, applied HERE rather than only in `require_module`, because
    # the module gate does not cover every route: `PUT /settings/{key}`, user
    # management and tenant management hang off `admin_user` instead. Gating on
    # the credential catches all of them at once and cannot be forgotten by a
    # router added later.
    #
    # Deliberate consequence, same trade as `level_for_method`: read-ish POSTs
    # (`POST /mail/poll`, `POST /bank/import?dry_run=true`) are refused too.
    # That is the safe direction to err in.
    if not token_may_write(row.scope, request.method, request.url.path):
        # Two messages, because they are two different situations for whoever is
        # reading a bot log at midnight: a read token can change nothing at all,
        # a propose token is on the wrong path. Neither names the allowed path —
        # a refusal is not the place to publish the map.
        if row.scope in ("read", "bot"):
            detail = "This API token is read-only, so it cannot change anything."
        elif row.scope in TOKEN_WRITE_ONLY_SCOPES:
            detail = "This API token may only deliver notifications, so it cannot read or change anything."
        else:
            detail = "This API token may only propose, so it cannot change anything here."
        raise HTTPException(status_code=403, detail=detail)

    now = datetime.utcnow()
    if row.last_used_at is None or now - row.last_used_at > LAST_USED_RESOLUTION:
        row.last_used_at = now
        session.add(row)
        await session.commit()

    return AuthContext(user=user, api_token=row)


async def current_user(ctx: AuthContext = Depends(auth_context)) -> User:
    return ctx.user


async def admin_user(user: User = Depends(current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin required")
    return user


# ── Session 12: module + tenant permissions ──────────────────────────────────
# `role == "admin"` deliberately does NOT imply access to every module. the operator’s
# wording was "vielleicht einen admin-user der nur das crm braucht" — admin is a
# VERB level (may manage users and company settings, may destroy a row for good),
# not a module key. The two are independent on purpose, and nobody can lock
# themselves out with it: Settings and user management hang off `admin_user`, not
# off a module, so an admin who strips their own modules can always grant them
# back.
#
# ⚠️ **WHAT THAT VERB LEVEL IS NOT, since the 2026-09-18 permission round.** This
# comment used to open its list of admin verbs with "may approve leave", and that
# example was the whole bug. a colleague holds `full_access` and `role == "user"`: the
# module axis said yes, `admin_user` said no, and he was left with a leave screen
# whose only working button was "Withdraw". An `admin_user` gate on a business
# route is a SECOND rights axis stacked on the module one — undeclared, absent
# from `/auth/me`, invisible in the rights editor, and therefore impossible for
# the admin granting `full_access` to reason about. That is precisely the
# "checked in twelve different ways" failure Session 12 exists to prevent; it was
# merely hiding one level down.
#
# **The line the operator drew in that round, and the test to apply before reaching for
# this dependency on a business route:**
#
#     Does this action RUN the module, or ADMINISTER the system?
#
#     runs it   -> the module axis. Deciding leave, closing a review, setting the
#                  13th cheque, recording a hire. `require_module` already
#                  derives "manage" from the method, so nothing else is needed.
#     admins it -> `admin_user`. Users, companies, tokens, settings; HR
#                  CONFIGURATION (leave types, quota policies, peak seasons);
#                  and every irreversible delete.
#
# The delete half is affordable only because each of those routes has a gentler
# sibling a `manage` holder already has — deactivate an employee, a property or a
# contact, cancel a booking, tombstone a post. A NEW delete route without such a
# sibling moves the line by omission, so it needs the question asked again rather
# than the nearest existing route copied.


async def user_permissions(
    ctx: AuthContext = Depends(auth_context),
    session: AsyncSession = Depends(get_session),
) -> Permissions:
    """Load both permission axes for the caller.

    FastAPI caches a dependency per request, so a route that gates on a module
    AND filters by allowed tenants still runs these two queries only once.

    Session 23-A moved the loading itself into
    `app/services/permission_loading.py` so the weekly digest — which runs on the
    scheduler with no request in sight — resolves a user's rights through the
    same code path a browser does. This wrapper contributes the one thing only a
    request knows: whether the caller arrived on a token at all.

    **Session 27 widened this from `scope == "read"` to "any token", and that is
    a tightening, not a loosening.** The old form was the second half of the trap
    described at `TOKEN_WRITE_PATHS`: a `propose` token would have come back with
    `is_read_only=False` and therefore its user's FULL module rights, so the one
    path the scope opens would have been the only thing standing between the bot
    and every write in the system. Now the module axis caps every token at
    "view", and the single write path is opened where it belongs — in
    `TOKEN_WRITE_PATHS`, one gate, one list.

    The consequence is deliberate and the suggestions router is built for it:
    `POST /suggestions` is gated at `level="view"`, because proposing is not a
    write to anything a module protects.
    """
    return await load_permissions(
        session,
        ctx.user,
        is_read_only=ctx.api_token is not None,
    )


def require_module(module: str, *, level: str | None = None) -> Callable:
    """Gate an entire router on a module. Wired ONCE per router in router.py.

    The required level is derived from the HTTP method (GET/HEAD/OPTIONS need
    "view", everything else needs "manage") unless a fixed `level` is passed.
    That is what allows one dependency to cover a whole router instead of ~250
    hand-annotated endpoints, which is precisely the drift this session exists
    to prevent.
    """
    if module not in MODULES:
        raise ValueError(f"Unknown module: {module}")  # wiring bug, fail at import

    async def _dependency(
        request: Request,
        perms: Permissions = Depends(user_permissions),
    ) -> Permissions:
        required = level or level_for_method(request.method)
        if not perms.has(module, required):
            label = MODULES[module]
            if not module_enabled(module):
                # NI-2 b: an admin holding every right still lands here, and
                # "No access" would send them to the users screen to look for
                # a right that is there.
                detail = f"The {label} module is switched off on this installation."
            elif perms.has(module, "view"):
                detail = f"Read-only access to {label}. This action needs write permission."
            else:
                detail = f"No access to the {label} module"
            raise HTTPException(status_code=403, detail=detail)
        return perms

    return _dependency


def require_module_enabled(module: str) -> Callable:
    """404 while `module` is switched off on this installation (NI-2 b, N3).

    For the routers that belong to a module but cannot use `require_module`,
    because nobody is signed in or the caller's right is an employee link
    rather than a module row: the kiosk, the magic-link self-service, the
    onboarding link and skills check, and "My page". Without this, switching
    Staff off would leave a working time clock on the wall — the back door
    CLAUDE.md §4 calls "hiding the sidebar is not a permission".

    404, not 403: there is no account to lack a right, and a public URL of a
    feature that is off should look like one that does not exist.

    Deliberately NOT on the newsletter unsubscribe/confirm routes or the public
    receipt (the operator, NI-2 b scope sync): both are promises already made to
    people outside, they only read or narrow existing rows, and an unsubscribe
    has to work whatever the installation has switched off.
    """
    if module not in MODULES:
        raise ValueError(f"Unknown module: {module}")  # wiring bug, fail at import

    async def _dependency() -> None:
        if not module_enabled(module):
            raise HTTPException(status_code=404, detail="Not found")

    return _dependency


def require_any_module() -> Callable:
    """Gate shared support routers (global settings read, the the bot bridge).

    These carry company data but belong to no single module, so they are open to
    anyone who may open at least one module. A self-service-only employee login
    holds no modules and is therefore refused (D46).

    **What this gate does NOT do**, corrected 2026-08-06 after SEC-A-02 measured
    it: it is not what protects the secret Google-Calendar ICS URL. The docstring
    said so for a year, and the sentence was load-bearing in the wrong way — it
    read like a check and was a coincidence. "Holds at least one module" excludes
    exactly the accounts with none; an account with read-only Contacts sailed
    through and received the same 16 settings values as the admin.

    The ICS URL is now protected where it lives, per key, by `may_read_setting`
    in `api/v1/settings.py`. This gate is the outer one: it keeps a
    self-service-only login off the surface altogether, which is worth having and
    is all it ever did.

    The knowledge base used to sit behind this too and no longer does — it has
    had its own module key since D63, for the same reason in miniature.
    """

    async def _dependency(perms: Permissions = Depends(user_permissions)) -> Permissions:
        if not perms.any_module():
            raise HTTPException(
                status_code=403,
                detail="No modules assigned to this account",
            )
        return perms

    return _dependency


# ── Tenant axis helpers ──────────────────────────────────────────────────────
# Cross-tenant modules (CRM, Tasks/Dashboard, Rentals, Mail) do not filter by
# the ACTIVE company — that is by design and documented in architecture.md. They
# must still respect which companies a user may see at all, so their list
# queries filter on this set and their by-id reads check membership.
#
# For the three directors the set contains every tenant, so the added IN clause
# is semantically a no-op. It is applied unconditionally anyway: a "user has all
# tenants, skip the filter" shortcut is one forgotten branch away from a leak.


def allowed_tenant_ids(perms: Permissions) -> frozenset[int]:
    return perms.tenant_ids


def assert_tenant_allowed(tenant_id: int, perms: Permissions) -> None:
    """404 (not 403) on a by-id read of a company the user may not see.

    404 keeps this indistinguishable from "row does not exist", matching how the
    tenant-bound modules already behave and avoiding an enumeration oracle.

    For a table whose `tenant_id` is NULLABLE use `assert_tenant_allowed_or_global`:
    `None not in perms.tenant_ids` is TRUE, so this function would 404 on every
    row that belongs to no single company — including one the caller just wrote.
    """
    if tenant_id not in perms.tenant_ids:
        raise HTTPException(status_code=404, detail="Not found")


def assert_tenant_allowed_or_global(tenant_id: int | None, perms: Permissions) -> None:
    """`assert_tenant_allowed`, but NULL means "no single company" and is fine.

    The by-id counterpart of `tenant_scope_or_global` (D131 for channels, D138
    for tasks and projects).
    """
    if tenant_id is None:
        return
    assert_tenant_allowed(tenant_id, perms)


def resolve_requested_tenants(
    requested: Iterable[int] | None, perms: Permissions
) -> frozenset[int]:
    """Intersect an explicit ?tenant= selection with what the user may see."""
    if requested is None:
        return perms.tenant_ids
    return frozenset(requested) & perms.tenant_ids


def require_jurisdiction(tenant, what: str):
    """The company's jurisdiction package, or 409 naming what needs one (NI-4).

    For the documents and registrations that only exist under a country's
    labour law — a contract, a certificate of service, a tax export. Hiding the
    button is the frontend's courtesy; this is the rule (CLAUDE.md §4)."""
    from app import jurisdictions

    package = jurisdictions.of_tenant(tenant)
    if package is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{what} needs a jurisdiction, and this company has none. "
            "Set one in Company settings, or keep this document outside the system.",
        )
    return package
