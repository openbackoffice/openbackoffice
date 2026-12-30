"""API router assembly — and, since Session 12, the single authoritative map of
route -> module.

Every business router below is wired to exactly one module key here. That is on
purpose: a rights model that each module bolts on for itself ends up checked
twelve different ways and cannot be audited. One file, one list, greppable.

The required level is derived from the HTTP method inside `require_module`
(reads need "view", writes need "manage"), so a router only names its module.

Not gated by a module, deliberately:
  auth            login/refresh/logout/me — the caller has no rights yet
  users, tenants  self-service (/me/...) plus admin-only management, already
                  guarded by `admin_user`; a user with zero modules must still
                  be able to change their own password
  me              the self-service area of an employee login (Session 12) —
                  gated by the employee link itself, not by a module
  public, self,   unauthenticated by design (4b kiosk, 4f magic link, and the
  receipts,       16-B guest receipt link, GS-BTC guest pay page — the holder
  pay, hk         has no account at all; HK-1 housekeeping link)
  settings        shared support surface — `require_any_module()` instead
  notifications   the header bell, on every screen including one an account with
                  zero modules can reach; each SOURCE checks its own module
                  inside instead (Session 23-A)

The knowledge base USED to sit in that last group and no longer does; it has its
own module key since D63. See the comment at its include below.
"""
from fastapi import APIRouter, Depends

from app.api.v1 import auth, tasks, cockpit, persons, companies, tags, kb, trash
from app.api.v1 import relationships, history, invoices, users, tenants
from app.api.v1 import settings as settings_router
from app.api.v1 import calendar as calendar_router
from app.api.v1 import calendars as calendars_router
from app.api.v1 import accounting_filings, bank, document_intake, incoming_invoices, payments, staff
from app.api.v1 import expenses as expenses_router
from app.api.v1 import profit_loss as profit_loss_router
from app.api.v1 import leave, staff_reviews, staff_inbox, thirteenth_cheque, public
from app.api.v1 import staff_certificates, staff_employment_end, staff_hr_forms, staff_onboarding_review
from app.api.v1 import staff_access_tokens, self_service, self_competency, self_onboarding, receipts
from app.api.v1 import pay_public, invoice_pay_public, housekeeping_public, housekeeping_plan
from app.api.v1 import properties, bookings, checklists
from app.api.v1 import mail, mail_blocks, pos
from app.api.v1 import booking_imports, guest_automation, indemnity as indemnity_api, inventory
from app.api.v1 import rental_payments as rental_payments_api  # RENT-FIN-1
from app.api.v1 import rental_documents as rental_documents_api  # RENT-FIN-2
from app.api.v1 import dashboard
from app.api.v1 import api_tokens, bridge, suggestions
from app.api.v1 import messenger as messenger_router
from app.api.v1 import assistant_learnings as assistant_learnings_router
from app.api.v1 import bot_assistant as bot_assistant_router
from app.api.v1 import bot_drafts as bot_drafts_router
from app.api.v1 import collaboration, projects
from app.api.v1 import content, marketing, marketing_campaigns, newsletter_public
from app.api.v1 import content_interviews, content_website
from app.api.v1 import meetings
from app.api.v1 import whatsapp
from app.api.v1 import notifications
from app.api.v1 import search as search_router
from app.api.v1 import me as me_router
from app.api.v1 import instance as instance_router
from app.api.v1 import host_updates as host_updates_router
from app.api.v1 import branding as branding_router
from app.api.v1 import setup as setup_router
from app.api.v1.deps import require_any_module, require_module, require_module_enabled

api_router = APIRouter()

# Shorthands so the wiring below reads as a table.
DASHBOARD = [Depends(require_module("dashboard"))]
BOARD = [Depends(require_module("board"))]
MAIL = [Depends(require_module("mail"))]
CONTACTS = [Depends(require_module("contacts"))]
KNOWLEDGE = [Depends(require_module("knowledge"))]
FINANCE = [Depends(require_module("finance"))]
RENTALS = [Depends(require_module("rentals"))]
# HK-2: its own key, AND rentals switched on — the plan is rentals data, so an
# installation without rentals has no such door (same as the checklist link).
HOUSEKEEPING = [Depends(require_module("housekeeping")), Depends(require_module_enabled("rentals"))]
STAFF = [Depends(require_module("staff"))]
POS = [Depends(require_module("pos"))]
COLLABORATION = [Depends(require_module("collaboration"))]
MARKETING = [Depends(require_module("marketing"))]
ANY_MODULE = [Depends(require_any_module())]
# NI-2 b: the routes of Staff that no module row guards (no sign-in, or an
# employee link instead of a right). 404 while Staff is switched off.
STAFF_ENABLED = [Depends(require_module_enabled("staff"))]

api_router.include_router(auth.router)

# Dashboard module — the aggregation surface. Tasks and the calendar live on the
# dashboard since the 2026-07-14 UI consolidation, so they share its key.
# The BOARD router goes FIRST, and both parts of that matter. It carries
# `/tasks/board` and `/tasks/{id}/board`, so it must be registered before
# `tasks.router` or the `/tasks/{task_id}` route swallows the literal path
# (architecture.md rule) — and it carries its own module key, so it must not be
# folded into the DASHBOARD line below.
#
# D137 (22-B feedback round) split this off from DASHBOARD on the operator’s request.
# Session 22-A had put it here with the note that gating the board on
# Collaboration would open a second door onto everyone's tasks; that reasoning
# still holds and is why the split needed a NARROW write path
# (`PUT /tasks/{id}/board`, two fields) rather than simply moving the whole
# tasks router. Creating and editing tasks stays on DASHBOARD below.
api_router.include_router(tasks.board_router, dependencies=BOARD)
api_router.include_router(projects.router, dependencies=BOARD)

api_router.include_router(tasks.router, dependencies=DASHBOARD)
# Same gate as the tasks router above, and that is load-bearing rather than
# convenient: tasks are the only rows the trash holds today. See the module
# docstring — a second table archiving here makes DASHBOARD the wrong answer.
api_router.include_router(trash.router, dependencies=DASHBOARD)
api_router.include_router(cockpit.router, dependencies=DASHBOARD)
api_router.include_router(calendar_router.router, dependencies=DASHBOARD)
# "view" for writing too: a personal calendar is a setting of one's own profile,
# not a change to anybody's data. Shared ones ask for an admin inside.
api_router.include_router(
    calendars_router.router, dependencies=[Depends(require_module("dashboard", level="view"))]
)
api_router.include_router(dashboard.router, dependencies=DASHBOARD)

# Contacts module (CRM).
# Registered BEFORE persons.router: its literal path /persons/relationship-roles
# must win over the dynamic /persons/{person_id} route (matched in include order).
api_router.include_router(relationships.persons_router, dependencies=CONTACTS)
api_router.include_router(persons.router, dependencies=CONTACTS)
# Address book for the mail composer. Contacts, not Mail: it answers out of the
# CRM tables, and a sub-router follows the DATA — a mail-only account gets no
# suggestions rather than a read on contacts it may not see.
api_router.include_router(persons.address_router, dependencies=CONTACTS)
api_router.include_router(companies.router, dependencies=CONTACTS)
api_router.include_router(tags.router, dependencies=CONTACTS)

# Finance module.
api_router.include_router(invoices.router, dependencies=FINANCE)
api_router.include_router(bank.router, dependencies=FINANCE)
api_router.include_router(incoming_invoices.router, dependencies=FINANCE)
# Expenses (EXP-1) — the payment_slip half of incoming invoices, with its own
# screen so a R80 till slip does not sit in the creditors list.
api_router.include_router(expenses_router.router, dependencies=FINANCE)
api_router.include_router(profit_loss_router.router, dependencies=FINANCE)
# Payments (D80) — three routers because they hang off two documents plus a
# by-id delete; all three are Finance, level from the method as everywhere else.
api_router.include_router(payments.router, dependencies=FINANCE)
api_router.include_router(payments.incoming_router, dependencies=FINANCE)
api_router.include_router(payments.payments_router, dependencies=FINANCE)
api_router.include_router(accounting_filings.router, dependencies=FINANCE)  # FIN-FILE-1
# Watched-folder intake (Session 25). Finance, even though the folder CRUD inside
# is additionally `admin_user`: the folder decides which company's books a draft
# lands in, so an admin who may not open Finance has no business pointing one.
api_router.include_router(document_intake.router, dependencies=FINANCE)

api_router.include_router(users.router)
api_router.include_router(tenants.router)
api_router.include_router(me_router.router, dependencies=STAFF_ENABLED)
# Settings → Instance (SAFE-1b). Guards itself: the status and the arm/disarm
# verbs are `admin_user`, the banner is `current_user` — the banner has to reach
# people without Settings rights too, they are the ones wondering why no mail
# arrives.
# UPD-1: Settings → Instance → Updates. Its own router, included BEFORE the
# instance router so `/instance/updates/{target}` is never read as a channel.
# Admin per route, and starting additionally LAN/Tailscale only.
api_router.include_router(host_updates_router.router)
api_router.include_router(instance_router.router)
# NI-2: GET is public (login page), writes are admin — gated per route.
api_router.include_router(branding_router.router)
# NI-2 b: first run. Public, and open only while no account exists — the
# route checks that itself, inside the transaction that creates the admin.
api_router.include_router(setup_router.router)
# Personal API tokens (Session 20). Issuing a credential is an admin verb like
# user management, not a module — the router guards itself with `admin_user`.
api_router.include_router(api_tokens.router)
# Messenger pairing (BOT-1a, D198). No module gate: pairing is about the
# caller's own credential, like API tokens. The bot process authenticates with
# the shared secret, a person with a browser session; see the module docstring.
api_router.include_router(messenger_router.router)
api_router.include_router(settings_router.router, dependencies=ANY_MODULE)

# Notifications (Session 23-A) — NO module gate, and not `require_any_module()`
# either. The bell is in the header of every screen, so an employee login with
# zero modules loads it too; gating it here would make the header error for the
# accounts least able to do anything about it. Each SOURCE checks its own
# backing module inside `build_feed` and reports `available: false` rather than
# an empty list, which is the Session 12 rule for aggregation surfaces applied
# one level in. The settings routes are self-service on the caller's own
# account, like `PATCH /users/me/appearance`.
api_router.include_router(notifications.router)

# the bot bridge (Session 20) — an aggregation surface, so it follows the rule
# from Session 12: NOT gated on one module. `require_any_module()` keeps a
# self-service-only employee login out, and each half of the briefing then
# checks its own backing module (dashboard for tasks, rentals for bookings)
# inside the handler. Gating the whole thing on "dashboard" would have handed
# booking data to a user who may not open Rentals.
api_router.include_router(bridge.router, dependencies=ANY_MODULE)

# Global search (SUCHE-1) — the same shape as the bridge above: an aggregation
# surface, so the router only keeps zero-module logins out and every SOURCE in
# `search.SOURCES` names its own module, checked before it runs.
api_router.include_router(search_router.router, dependencies=ANY_MODULE)

# BOT-1b (D199): free questions to the messenger assistant. The same aggregation
# shape as the bridge and the search: zero-module logins stay out here, and every
# read the answer makes goes through the route that owns the data, with the
# caller's own token (`services/bot_assistant/capabilities.py`).
api_router.include_router(bot_assistant_router.router, dependencies=ANY_MODULE)

# BOT-1c (D200): a voice message to a CRM draft, saved by a tap in the chat.
# Gated at "view" because every token is capped there; what the PERSON may
# write (contacts: manage, the contact's company, dashboard for tasks) is
# checked in the route with the user's rights uncapped, as the browser would.
api_router.include_router(bot_drafts_router.router,
                          dependencies=[Depends(require_module("contacts", level="view"))])

# the bot's suggestion queue (Session 27) — TWO routers on one prefix, and the
# split is the security boundary rather than tidiness.
#
# Creating is gated at `view`, not at the method-derived `manage`: since Session
# 27 every API token is capped at "view" on the module axis (`user_permissions`),
# and filing a suggestion writes nothing the Contacts module protects. The
# single write path a `propose` token may take is opened in ONE place,
# `TOKEN_WRITE_PATHS` in deps.py.
#
# Accepting and dismissing sit on the ordinary Contacts gate, so they need
# `manage` from the method rule — and no token can reach them at all, whatever
# its scope. The write that creates a CRM note is therefore always made by a
# browser session, which is how the ERP knows a human agreed instead of being
# told so by the caller that wants the write.
#
# Registration order does not matter here (`POST /suggestions` and
# `POST /suggestions/{id}/accept` cannot shadow one another), but the review
# router goes first anyway, matching the literal-before-dynamic house rule.
api_router.include_router(
    suggestions.review_router, dependencies=[Depends(require_module("contacts"))]
)
api_router.include_router(
    suggestions.router,
    dependencies=[Depends(require_module("contacts", level="view"))],
)

# Knowledge base — its OWN module since 2026-07-26 (D63), not `require_any_module`
# any more. Under the old gate a single granted module opened the entire document
# store: the operator’s test account held read-only Contacts and saw proof-of-payment
# documents and supplier invoices through the auto-match on a contact page.
# Search, file read and auto-match are GETs and need "view"; linking and
# unlinking are POST/DELETE and therefore need "manage", which falls out of the
# method rule without naming a level here.
api_router.include_router(kb.router, dependencies=KNOWLEDGE)

# LEARN-1 (D201): what the team taught the assistant, and what it could not
# answer. Shown and edited on the Knowledge page, so it carries that gate (view
# to read, manage to write). Which ROWS a reader gets is a second question, and
# the row answers it (`learning.readable`: company, modules, personal).
api_router.include_router(assistant_learnings_router.router, dependencies=KNOWLEDGE)

# Staff module — everything under the HR umbrella, including leave, reviews,
# the 13th cheque round, exit certificates, the triage inbox and magic-link
# management. An employee's OWN data is not here; it lives under /me.
api_router.include_router(staff.router, dependencies=STAFF)
api_router.include_router(leave.router, dependencies=STAFF)
api_router.include_router(staff_reviews.router, dependencies=STAFF)
api_router.include_router(thirteenth_cheque.router, dependencies=STAFF)
api_router.include_router(staff_certificates.router, dependencies=STAFF)
api_router.include_router(staff_employment_end.router, dependencies=STAFF)
api_router.include_router(staff_hr_forms.router, dependencies=STAFF)
api_router.include_router(staff_inbox.router, dependencies=STAFF)
api_router.include_router(staff_access_tokens.router, dependencies=STAFF)
# Session 26: the HR half of the onboarding link. Two of its GETs check `manage`
# INSIDE the handler — the method rule derives `view` for a GET, and that is the
# wrong level for an ID number and a photo of an ID book (same override as
# staff.employee_change_log).
api_router.include_router(staff_onboarding_review.router, dependencies=STAFF)

# Unauthenticated by design — no module gate can apply, there is no caller yet.
api_router.include_router(public.router, dependencies=STAFF_ENABLED)  # 4b kiosk submission
api_router.include_router(self_service.router, dependencies=STAFF_ENABLED)  # 4f magic-link routes
# Session 26: the onboarding wizard, a SECOND router on the same /self prefix.
# The split is size, not security — both call self_common for the one rule that
# decides whether a link is alive, and this one carries its own rate-limit bucket
# because a wizard costs ~20 requests where a leave request costs 3.
api_router.include_router(self_onboarding.router, dependencies=STAFF_ENABLED)
api_router.include_router(self_competency.router, dependencies=STAFF_ENABLED)
# 16-B: the guest's copy of a till receipt. Read-only and rate-limited; a module
# gate would be meaningless because the holder of the link has no account at all.
api_router.include_router(receipts.router)
# MK-2 Teil B: the newsletter unsubscribe link — a SECOND router on the
# `/marketing` prefix, and the only one of the three without a module gate. It
# has to be: `require_module` pulls a bearer requirement in behind it through
# `user_permissions → auth_context → oauth2_scheme`, and the person clicking
# this link has no account. Same shape as the three routers on `/self`.
api_router.include_router(newsletter_public.router)
# GS-BTC: the guest's Bitcoin pay page for a stay. Unauthenticated like the
# receipt link, but it OPENS invoices, so it carries the kiosk lessons
# (SEC-E-03) in the router itself: amount from the booking only, expiring
# token, rate limits. Gated on the rentals module being switched on, like the
# staff links are on staff, so an installation without rentals has no such door.
# INV-BTC-1: the same page for an outgoing invoice, under `/pay/invoice`.
# Registered FIRST so `/pay/invoice/{token}` can never be read as the stay
# page's `/pay/{token}/status` with a token named "invoice". Gated on finance:
# an installation without invoicing has no such door.
api_router.include_router(invoice_pay_public.router, dependencies=[Depends(require_module_enabled("finance"))])
api_router.include_router(pay_public.router, dependencies=[Depends(require_module_enabled("rentals"))])
# HK-1: the housekeeping page of a stay — whoever cleans ticks the list from
# a QR without an account. Same gate and shape as the pay page; it writes only
# ticks on the one stay its token names.
api_router.include_router(
    housekeeping_public.router, dependencies=[Depends(require_module_enabled("rentals"))]
)

# HK-2: the signed-in, read-only plan for whoever cleans. One GET; what it leaves
# out (amounts, contacts) is the point, see the module docstring.
api_router.include_router(housekeeping_plan.router, dependencies=HOUSEKEEPING)

# Rentals module (cross-tenant, CRM-style). Guest-communication automation is
# booking-driven and lives with it rather than with Mail.
api_router.include_router(properties.router, dependencies=RENTALS)
api_router.include_router(bookings.router, dependencies=RENTALS)
api_router.include_router(checklists.router, dependencies=RENTALS)
api_router.include_router(guest_automation.router, dependencies=RENTALS)
# GS-1: inventory lists and the online indemnity hang off rentals as well.
api_router.include_router(inventory.router, dependencies=RENTALS)
api_router.include_router(indemnity_api.router, dependencies=RENTALS)
api_router.include_router(booking_imports.router, dependencies=RENTALS)
api_router.include_router(rental_payments_api.router, dependencies=RENTALS)
api_router.include_router(rental_documents_api.router, dependencies=RENTALS)

# Before mail.router, whose /mail/{mail_id} would swallow the path.
api_router.include_router(mail_blocks.router, dependencies=MAIL)
api_router.include_router(mail.router, dependencies=MAIL)

# Collaboration module (Session 22-A) — channels, posts, pinned resources and
# the in-channel assistant. Its own key rather than a corner of Mail or the
# dashboard: a channel carries invoices, bookings and pasted notes, so opening
# one is opening company content and has to be granted deliberately (the D63
# lesson). Reads need "view" and posting needs "manage", which falls out of the
# method rule without naming a level here.
api_router.include_router(collaboration.router, dependencies=COLLABORATION)

# POS module (Session 16). The key was registered in Session 12 with no routes
# behind it precisely so this line would be all that was needed. Catalogue reads
# are GETs and need "view"; selling, voiding and editing the price list are
# POST/PUT/DELETE and therefore "manage" — which falls out of the method rule
# without naming a level, exactly as everywhere else.
api_router.include_router(pos.router, dependencies=POS)

# Marketing module (Session MK-1, sending path MK-2 Teil B) — newsletter
# subscribers, channels, consent, and since Teil B the campaigns that go out to
# them. Strictly tenant-bound like Staff: the consent someone gave to tenant B is
# not consent given to tenant A, so there is no cross-tenant view here.
# Reads need "view" and every write needs "manage", which falls out of the
# method rule without naming a level, exactly as everywhere else.
#
# TWO gated routers on one prefix, split by size the way `self_onboarding` sits
# beside `self_service`: subscriber CRUD in one file, the composer and the send
# path in the other. The campaign router goes FIRST so its literal
# `/campaigns/sending-accounts` is declared before its own `/campaigns/{id}`;
# the two routers cannot shadow each other, since no path is in both.
api_router.include_router(marketing_campaigns.router, dependencies=MARKETING)
api_router.include_router(marketing.router, dependencies=MARKETING)

# The content catalogue (SO-1) — what was published on the social channels and
# the blog, and the reusable images and videos behind it. A THIRD router on the
# same module key, and on its own `/content` prefix rather than under
# `/marketing`, because the two halves share rights but not subject matter.
#
# ⚠️ One key for both is a deliberate coupling with a price: whoever is given the
# catalogue can also read the subscriber list and its consent state. the operator chose
# that over a twelfth module key in the SO-1 scope sync; the alternative and the
# reasoning are recorded in `models/content.py`.
#
# ⚠️ **TWO includes since SO-2 Teil C, and the second one is the whole point.**
# `content.bridge_router` carries the bot's two routes — fetch what is due,
# record what came of it — and is mounted with an EXPLICIT `level="view"`, the
# same shape `suggestions.router` has for the same reason: every API token is
# capped at `view` on the module axis (`Permissions.has`, Session 20), so the
# `manage` that `require_module` derives from POST could never be reached by a
# credential. Mounting it at the default level would leave the route reachable
# by a browser session and by nothing else, which is precisely backwards.
#
# What keeps that from being a hole is one layer up: `TOKEN_WRITE_PATHS` names
# `POST /api/v1/content/publications` for the `publish` scope and for no other,
# so a `read` or `propose` token is refused in `auth_context()` before the
# module gate is ever consulted. The bridge router goes FIRST, matching the
# literal-before-dynamic house rule (`/content/due` and `/content/publications`
# are both literal; `/content/items/{id}` is not).
api_router.include_router(
    content.bridge_router,
    dependencies=[Depends(require_module("marketing", level="view"))],
)
# XE-1: the same two-router shape for X engagement. Mounted BEFORE
# `content.router` — all of its paths are literal under `/content/engage`, and
# literal-before-dynamic is the house rule even where nothing collides today.
# The bot's two POSTs are opened for the `publish` scope in `TOKEN_WRITE_PATHS`.
# INTERVIEW-1: interview articles. Same key and level rule as `content.router`;
# the bridge additionally requires Contacts `view` in the route itself (the
# recording is a CRM row). Mounted before `content.router`, literal paths first.
api_router.include_router(content_interviews.router, dependencies=MARKETING)
# tenant B-WEB-1: the company-site panel (German version, excerpts, pull request).
api_router.include_router(content_website.router, dependencies=MARKETING)
api_router.include_router(content.router, dependencies=MARKETING)

# Cross-linking sub-routers. These hang under /persons and /companies but serve
# another module's data, so they follow the DATA, not the URL prefix: a
# contacts-only user may open a contact and must not read its invoices.
api_router.include_router(relationships.companies_router, dependencies=CONTACTS)
api_router.include_router(relationships.rel_router, dependencies=CONTACTS)

api_router.include_router(history.persons_router, dependencies=CONTACTS)
api_router.include_router(history.companies_router, dependencies=CONTACTS)

# MEET-1: meeting recordings at a contact. Contacts, level from the method; the
# per-row tenant check and "only the recorder uploads" live in the handlers.
api_router.include_router(meetings.router, dependencies=CONTACTS)
# The bot's "Minutes ready" outbox. A SECOND router at `view`, because every
# API token is capped at view on the module axis; its one write (the ack) is
# opened in TOKEN_WRITE_PATHS, the XE-1 shape.
api_router.include_router(
    meetings.notices_router, dependencies=[Depends(require_module("contacts", level="view"))]
)

# WA-FWD-1: WhatsApp Business notifications from the tenant B phone. Same split
# as meetings: the phone and the bot arrive on tokens capped at view, so their
# router is gated at view and their two writes (inbound, ack) are opened in
# TOKEN_WRITE_PATHS; the CRM card's link/unlink take the method-derived level.
api_router.include_router(
    whatsapp.bot_router, dependencies=[Depends(require_module("contacts", level="view"))]
)
api_router.include_router(whatsapp.router, dependencies=CONTACTS)

api_router.include_router(invoices.persons_router, dependencies=FINANCE)
api_router.include_router(invoices.companies_router, dependencies=FINANCE)

api_router.include_router(incoming_invoices.persons_router, dependencies=FINANCE)
api_router.include_router(incoming_invoices.companies_router, dependencies=FINANCE)
