"""Central permission registry (Session 12 — RBAC).

Rights are a SECOND axis next to `tenant_id`, not a replacement for it:

    tenant axis  — WHICH COMPANY's rows a user may touch (user_tenant_permissions)
    module axis  — WHICH MODULE a user may open at all   (user_module_permissions)

Both are enforced server-side. Hiding a sidebar entry is cosmetics; the gate
that counts is `require_module()` in `app/api/v1/deps.py`, wired once per router
in `app/api/v1/router.py` so the mapping route -> module is auditable in ONE
place instead of scattered across twelve modules.

Everything in this file is the single source of truth for both ends: the
frontend reads the very same registry through `GET /auth/me` and
`GET /users/permission-registry`, so a module can never be gated one way in the
API and another way in the UI.
"""

from dataclasses import dataclass
from typing import Final

from sqlalchemy import or_

# ── Module registry ──────────────────────────────────────────────────────────
# Cut along the sidebar (the operator’s scope-sync choice 2026-07-25, D48): one entry
# per top-level navigation item. Admin surfaces (user management, company
# settings, integrations) are NOT modules — they stay behind `role == "admin"`,
# which predates this session and already works.
#
# "pos" is registered on purpose although no POS routes exist yet: it is the
# module the whole session was triggered by ("ein user der nur das POS
# bedient"). Registering it now means the future POS session only has to wire
# its router, not touch the permission model.
#
# "knowledge" is the one entry with no sidebar item of its own, added 2026-07-26
# (D63) after the operator tested a real limited account. The knowledge base was gated
# by `require_any_module()`, meaning ANY single module opened it: a user with
# read-only Contacts saw proof-of-payment documents, supplier invoices and
# access numbers through the auto-match on a contact page. The KB is not a
# "support surface" the way global settings are, it is the company's entire
# document store, so it needs a key of its own rather than a side effect of
# holding something else. It sits next to contacts because that is where it
# surfaces in the UI.
#
# "collaboration" (Session 22-A, 2026-07-31) is the channels surface. It gets a
# key of its own rather than riding on "dashboard" for the reason D63 spelled
# out: a channel can carry an invoice, a booking and a pasted note, so opening
# one is opening company content, and that has to be a deliberate grant. Its
# user-facing name is "Streams" since the 22-B feedback round; the KEY stays
# `collaboration` because renaming it would mean rewriting every stored
# permission row to change a label.
#
# "board" (22-B feedback round, D137) was NOT a key in 22-A: the board rode on
# "dashboard" because moving a card is a write on the tasks router. the operator asked
# to separate the two, and the honest separation needed a narrow write path of
# its own (`PUT /tasks/{id}/board`) so the key is not a half key that can show
# lanes and move nothing. What deliberately did NOT move is creating and editing
# a task: those stay on "dashboard", because a full task editor reachable from a
# board-only grant would be the second door onto everyone's task list that D135
# warned about. A board-only account moves cards; it does not author them.
#
# "marketing" (Session MK-1, 2026-08-16) holds the newsletter subscribers, their
# channels and their consent. The key is `marketing` rather than `newsletter`
# because the module is meant to grow past the mailing list — the newsletter is
# its first surface, not its definition. It is also the first module that is
# excluded from the broad presets; see PRESET_EXCLUDED below for why.
#
# "housekeeping" (HK-2, 2026-12-25) is the plan for whoever cleans: calendar and
# week sheet with the booking notes. It is a key of its own because no level of
# "rentals" fits — "manage" sends guest mail, "view" still reads booking values,
# payments and every guest's contact. It has ONE read route
# (`api/v1/housekeeping_plan.py`), so "view" and "manage" are the same here.
MODULES: Final[dict[str, str]] = {
    "dashboard": "Dashboard",
    "board": "Board",
    "mail": "Mail",
    "collaboration": "Streams",
    "contacts": "Contacts",
    "knowledge": "Knowledge base",
    "finance": "Finance",
    "rentals": "Rentals",
    "housekeeping": "Housekeeping",
    "staff": "Staff",
    "pos": "POS",
    "marketing": "Marketing",
}

# ── Modules the broad presets do NOT hand out ────────────────────────────────
# `full_access` and `service_readonly` are comprehensions over MODULES, so a new
# key rides along automatically. That is the right default for a module the whole
# team is meant to have — and the wrong one here.
#
# the operator’s decision 6 of the MK-1 scope sync (2026-08-15): marketing stays
# "sichtbar nur für the operator, bis alles getestet ist". Without this list, applying
# either preset ONCE would hand a colleague the module and give the the bot service
# account a read on a list of 96 e-mail addresses with their consent state —
# neither by anyone's decision, just as a side effect of a checkbox somewhere
# else. Existing rows are untouched either way: presets are never consulted when
# checking a request (see PRESETS below), only when one is newly applied.
#
# ⚠️ WHEN THIS DISAPPEARS — REVISED IN MK-2 TEIL B (the operator, 2026-08-17).
#
# This used to read "with MK-2, the session that builds the sending path", and
# docs/ROADMAP.md named removing this list as part of that session's acceptance.
# MK-2 Teil B built the sending path and left the list STANDING, which is a
# change to the acceptance and belongs written down rather than merely done.
#
# The reason: the exception was decided when this module held nothing but
# addresses. With a send path behind it, `full_access` means something else than
# it did. Applying the preset once would give somebody the ability to write to
# 92 people — as a side effect of assigning them a company, which is what that
# preset is usually clicked for.
#
# NEW END, and it is a condition rather than a date: **when a second person is
# meant to hold this module.** On that day the list goes, and with it the two
# PRESET_DESCRIPTIONS sentences below and
# `test_neither_broad_preset_hands_out_marketing`. Until then, whoever needs the
# module gets it with one checkbox — the module list in the rights editor comes
# from the backend (api/v1/users.py:480-494) and `marketing` is already in it.
#
# "housekeeping" is here for a plainer reason and without an end date: it is a
# narrower view of what "rentals" already shows. Whoever holds the broad presets
# has the full calendar, and would only get a second menu entry with less in it.
PRESET_EXCLUDED: Final[frozenset[str]] = frozenset({"marketing", "housekeeping"})

# ── Levels ───────────────────────────────────────────────────────────────────
# Two levels (D43), not a full CRUD verb matrix: with three to six users a
# read/write split covers every real case ("the accountant needs Finance",
# "she should see it but not touch it") while keeping the admin UI readable.
# Destructive/configuration actions keep their existing `admin_user` guard —
# that is effectively a third level and it already exists.
LEVELS: Final[tuple[str, ...]] = ("view", "manage")

_RANK: Final[dict[str, int]] = {"view": 1, "manage": 2}

# Plain reads need "view", everything else needs "manage". Deriving the level
# from the HTTP method is what makes a single router-level dependency possible;
# the alternative (annotating ~250 endpoints by hand) is exactly the "checked in
# twelve different ways" failure mode this session exists to avoid.
SAFE_METHODS: Final[frozenset[str]] = frozenset({"GET", "HEAD", "OPTIONS"})


def level_for_method(method: str) -> str:
    """Required level for an HTTP method. POST/PUT/PATCH/DELETE all need write.

    Deliberate consequence: read-ish POSTs (`POST /mail/poll`,
    `POST /mail/{id}/ai-draft`, `POST /bank/import?dry_run=true`) require
    "manage" too. That is the safe direction to err in — a view-only user simply
    cannot trigger them.
    """
    return "view" if method.upper() in SAFE_METHODS else "manage"


def satisfies(held: str | None, required: str) -> bool:
    """Does the level a user holds cover the level a route requires?"""
    return _RANK.get(held or "", 0) >= _RANK[required]


# ── Presets ──────────────────────────────────────────────────────────────────
# D42: presets are a STARTING POINT, never a stored role. Applying one writes
# the module rows it describes; the admin may then tick individual modules on or
# off. What is persisted is always the module list, which keeps the operator’s original
# wording true ("anklickbar, welcher user welches modul") without making him
# click twelve boxes for the fourth bookkeeper.
#
# `users.role_preset` records which preset was applied last. It is a LABEL for
# the admin UI and audit ("who is a bookkeeper?"), never consulted when checking
# a request — see `require_module()`.
PRESETS: Final[dict[str, dict[str, str]]] = {
    "full_access": {
        module: "manage" for module in MODULES if module not in PRESET_EXCLUDED
    },
    # Neither of these gets "knowledge": the whole point of D63 is that reaching
    # the document store is now a deliberate grant, not something that rides
    # along with a narrow role. An admin can tick it on per user.
    # Neither of these gets "board" either: it shows every company task the
    # holder may see, which is not something a bookkeeper or a CRM-only account
    # needs in order to do its job. Ticking it on per user stays one click.
    "accountant": {"dashboard": "view", "contacts": "view", "finance": "manage"},
    "crm_only": {"dashboard": "view", "contacts": "manage"},
    "pos_operator": {"pos": "manage"},
    # HK-2: whoever cleans. "view", and there is nothing behind "manage" either.
    "housekeeping": {"housekeeping": "view"},
    # An employee login gets NO module at all: its whole world is the /me
    # self-area, which is not a module and is gated by the employee link
    # instead (D47). Assigning modules on top is allowed — a supervisor can be
    # both an employee and a Rentals user.
    "employee": {},
    # D49 (2026-07-25): what the the bot bot runs as. Read on everything, write
    # on nothing. Chosen over the narrower "only what the bridge needs today"
    # so future bot features never need a rights change — the trade the operator
    # accepted is that the bot can READ payroll and bank data, which it already
    # could, and which `docs/the bot-bridge.md` covers with "the bot bereitet
    # vor, der Mensch sendet".
    "service_readonly": {
        module: "view" for module in MODULES if module not in PRESET_EXCLUDED
    },
}

# ── Menu defaults per preset (FB6) ───────────────────────────────────────────
# the operator: "welche module will man im menu haben. bspw. alles was über das
# dashboard erreichbar ist muss nicht zwingend ins menu, so wird es kürzer."
#
# READ THIS FIRST, because it is the one thing that could go wrong here:
# **these are display defaults, not rights.** They never reach `Permissions`,
# `require_module` or any query. They are served to the frontend, which resolves
# them into a sidebar; the same account still reaches every one of these screens
# by URL, and the route and the API both check as before. A hidden entry is a
# shorter menu, never a closed door — the D63/SEC-B-18 sentence, one layer up.
#
# PATHS, not module keys, because the sidebar is not a list of modules: Settings
# and My page are entries without one, and Dashboard and Board share `dashboard`
# resp. `board` (D137).
#
# Only `full_access` carries defaults, and that is deliberate. A narrow preset
# already has few entries — hiding one of a POS operator's single entry would
# leave them with a menu of nothing, so every other preset starts fully visible
# and the person may hide what they like. `role_preset` stays what
# `PRESETS` documents it as: a label, never consulted when checking a request.
# It is consulted HERE, where the question is what to draw, not what to allow.
PRESET_NAV_HIDDEN: Final[dict[str, list[str]]] = {
    # the operator’s pick in the FB6 scope sync. Both are reachable without the entry:
    # knowledge surfaces through contact cards, channel pins and the mail draft
    # context; POS has its own till widget on the dashboard.
    "full_access": ["/knowledge", "/pos"],
}


def nav_hidden_default_for(role_preset: str | None) -> list[str]:
    """Menu entries hidden by DEFAULT for this preset (FB6).

    A function rather than two dict lookups, because `UserOut` is built in two
    places (`/auth/me` and every endpoint in users.py that returns the user) and
    two copies of a default is how a default starts disagreeing with itself.

    An unknown or missing preset means nothing hidden — the safe direction: the
    worst case is a longer menu, never a missing entry somebody was looking for.
    """
    return list(PRESET_NAV_HIDDEN.get(role_preset or "", []))


PRESET_LABELS: Final[dict[str, str]] = {
    "full_access": "Full access",
    "accountant": "Accountant",
    "crm_only": "CRM only",
    "pos_operator": "POS operator",
    "housekeeping": "Housekeeping",
    "employee": "Employee (self-service only)",
    "service_readonly": "Service account (read-only)",
}

# Both broad presets carry the PRESET_EXCLUDED caveat in their text, and both of
# them do because a description that lies is worse than none: an admin picking
# "Full access" would otherwise be told they granted every module and find one
# missing. Correcting one of the two would be the half-correction this repo has
# its own lesson about.
PRESET_DESCRIPTIONS: Final[dict[str, str]] = {
    "full_access": (
        "Every module except Marketing and Housekeeping (which shows part of Rentals), "
        "with write access. "
        "What all three directors have today."
    ),
    "accountant": "Finance read and write, contacts and dashboard read-only.",
    "crm_only": "Contacts read and write, dashboard read-only.",
    "pos_operator": "Point of sale only.",
    "housekeeping": (
        "Booking calendar and week sheet with the booking notes, read-only. "
        "No amounts, no guest contact details, no mail."
    ),
    "employee": "No modules. Sees only their own leave, balance and review under My page.",
    "service_readonly": (
        "Reads every module except Marketing and Housekeeping (which shows part of Rentals), "
        "writes nothing. For a bot that reads through the API."
    ),
}

# The role that `service_readonly` exists for. A user carrying it is capped at
# "view" no matter what its permission rows say — see `Permissions.has()`.
SERVICE_ROLE: Final[str] = "service"


def is_valid_module(module: str) -> bool:
    return module in MODULES


def is_valid_level(level: str) -> bool:
    return level in LEVELS


# ── Resolved rights ──────────────────────────────────────────────────────────
# Lives here rather than in the API layer so services (the calendar aggregator,
# the dashboard widgets) can take it as a parameter without importing from
# app.api. The FastAPI dependency that BUILDS one is in app/api/v1/deps.py.


@dataclass(frozen=True)
class Permissions:
    """A user's rights on both axes, resolved once per request."""

    user_id: int
    is_admin: bool
    #: module key -> "view" | "manage". A missing key means no access at all.
    modules: dict[str, str]
    #: companies this user may work in. Empty means none.
    tenant_ids: frozenset[int]
    #: employee records this login IS (employees.user_account_id) — the /me area.
    employee_ids: tuple[int, ...]
    #: `users.role == "service"` — a machine account (the the bot bot). D49.
    is_service: bool = False
    #: the request authenticated with a read-scoped `api_tokens` row rather than
    #: a browser session (Session 20). The USER may well hold write rights; this
    #: particular credential does not.
    is_read_only: bool = False

    def has(self, module: str, level: str = "view") -> bool:
        # D49: a service account is capped at read, structurally. Storing
        # view-only rows would have been enough on a good day; this makes the
        # guarantee hold on a bad one too — an admin ticking "manage" for the
        # bot in the users screen, a preset applied by mistake, or a future
        # backfill migration repeating the Session-12 one that put every
        # existing account on full access. "The bot cannot write" should not
        # depend on nobody ever clicking wrong.
        #
        # Session 20 adds the same cap one level down, on the CREDENTIAL: a
        # personal API token carries its user's identity but never their write
        # rights. Note this is the second of two gates, not the only one —
        # `auth_context()` already refused the request on the HTTP method, which
        # is what also covers the admin-only surfaces no module gate reaches.
        if (self.is_service or self.is_read_only) and level != "view":
            return False
        return satisfies(self.modules.get(module), level)

    def any_module(self) -> bool:
        return bool(self.modules)

    def may_use_tenant(self, tenant_id: int | None) -> bool:
        return tenant_id is not None and tenant_id in self.tenant_ids


def tenant_scope(model, perms: Permissions):
    """SQLAlchemy filter clause restricting a model to the caller's companies.

    Applied unconditionally, even for users who hold every company (where it is
    semantically a no-op): a "has all tenants, skip the filter" shortcut is one
    forgotten branch away from a leak. The `{-1}` fallback makes a user with no
    companies match nothing instead of producing invalid SQL.

    For a table whose `tenant_id` is NULLABLE, use `tenant_scope_or_global`:
    this clause drops NULL rows, because `IN` is never true for NULL.
    """
    return model.tenant_id.in_(perms.tenant_ids or {-1})


def tenant_scope_or_global(model, perms: Permissions):
    """`tenant_scope`, plus rows that belong to NO single company.

    The union D131 introduced for channels, extracted here in the 22-B feedback
    round when tasks and projects gained the same shape (D138). NULL means "not
    about one company" — a global channel, a task that is simply not a company
    matter — and such a row is visible to anyone who may see the table at all.

    It is a SEPARATE function rather than a flag on `tenant_scope` on purpose:
    which of the two a table needs is a property of that table's schema, and a
    boolean argument at ~30 call sites is a boolean somebody will eventually
    pass wrong. Picking the wrong function here fails loudly in the other
    direction too — using this one on a NOT NULL column simply adds a branch
    that never matches.
    """
    return or_(model.tenant_id == None, model.tenant_id.in_(perms.tenant_ids or {-1}))  # noqa: E711
