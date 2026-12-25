"""Session 27 — the bot proposes, a person accepts.

THE FIRST HALF OF THIS FILE IS A SECURITY PROMISE, NOT A FEATURE TEST.

The bot could not write before this session, and it still cannot. What changed
is that it may now ASK. Every test under "The promise" measures that the asking
did not become a writing: a `propose` token opens exactly one path and is
refused everywhere else, including on the two endpoints of this very feature.
If one of them goes red, the finding is that the scope leaked — not that the
test needs adjusting.

The trap these guard against is concrete rather than theoretical. Before Session
27 both caps were phrased as `if scope == "read"` (`auth_context` for the method,
`user_permissions` for `is_read_only`). Adding ANY second scope value to that
shape would have let a token fall through both conditions and write everywhere,
admin-only routes included. `TOKEN_WRITE_PATHS` inverted them to deny-by-default;
`test_propose_token_is_refused_everywhere_except_its_one_path` is what keeps them
that way.
"""
from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.models.agent_suggestion import SUGGESTIONS_PER_TOKEN_PER_DAY, AgentSuggestion
from app.models.crm_note import CrmNote
from tests.conftest import auth_headers, create_user_via_api
from tests.test_bridge import bearer


async def _issue(client: AsyncClient, admin_headers: dict, user_id: int,
                 scope: str, label: str) -> str:
    r = await client.post(
        "/api/v1/api-tokens", headers=admin_headers,
        json={"user_id": user_id, "label": label, "scope": scope},
    )
    assert r.status_code == 201, r.text
    assert r.json()["scope"] == scope
    return r.json()["token"]


async def _fresh_login(
    client: AsyncClient, admin_headers: dict, tenant_id: int,
    email: str, modules: dict,
) -> tuple[dict, int]:
    """A brand-new account with exactly these modules, plus its login headers.

    Used by the two tests that read the BELL. The bell caps each source at
    `MAX_ITEMS_PER_SOURCE` and keeps the oldest items, so on a shared fixture
    user those tests pass alone and fail in the full file — the queue is full of
    the earlier tests' suggestions by the time they run. A dedicated account is
    isolated by construction rather than by running order.
    """
    created = await create_user_via_api(
        client, admin_headers, tenant_id, email, full_access=False
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=admin_headers,
        json={"role_preset": None, "modules": modules, "tenant_ids": [tenant_id]},
    )
    assert r.status_code == 200, r.text
    login = await client.post(
        "/api/v1/auth/login", data={"username": email, "password": "TestPass123"}
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}, created["id"]


async def _person(client: AsyncClient, headers: dict, tenant_id: int,
                  last_name: str = "Klein") -> dict:
    r = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Susanne", "last_name": last_name, "tenant_id": tenant_id,
    })
    assert r.status_code == 201, r.text
    return r.json()


async def _suggest(client: AsyncClient, headers: dict, person_id: int,
                   content: str = "Lunch: wants a workshop in September.") -> dict:
    r = await client.post("/api/v1/suggestions", headers=headers, json={
        "target_type": "person", "target_id": person_id, "content": content,
    })
    assert r.status_code == 201, r.text
    return r.json()


# ── The promise ──────────────────────────────────────────────────────────────


async def test_a_read_token_cannot_even_propose(client: AsyncClient, admin_user, tenants):
    """The Session 20 credential is untouched by Session 27.

    A `read` token gained nothing from this session. If it could file a
    suggestion, the new path would have widened the OLD scope rather than
    introducing a new one.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)
    person = await _person(client, headers, umber.id, "ReadScope")
    token = await _issue(client, headers, admin_user.id, "read", "S27 read only")

    r = await client.post("/api/v1/suggestions", headers=bearer(token), json={
        "target_type": "person", "target_id": person["id"], "content": "nope",
    })
    assert r.status_code == 403
    assert "read-only" in r.json()["detail"].lower()


async def test_propose_token_is_refused_everywhere_except_its_one_path(
    client: AsyncClient, admin_user, tenants
):
    """The whole session in one test: ONE path opens, nothing else moves.

    The routes below are picked because they fail differently: a module-gated
    write, an admin-only write that no module gate covers, a token mint (which
    would be self-replication), and the CRM note this feature is ABOUT — the one
    a reader would most expect a "propose" token to be allowed to write.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)
    person = await _person(client, headers, umber.id, "ProposeScope")
    token = await _issue(client, headers, admin_user.id, "propose", "S27 propose")

    refused = {
        "task": await client.post(
            "/api/v1/tasks", headers=bearer(token), json={"title": "by a bot"}),
        "settings": await client.put(
            "/api/v1/settings/google_cal_ics_url",
            headers=bearer(token), json={"value": "https://evil.example/x.ics"}),
        "mint": await client.post(
            "/api/v1/api-tokens", headers=bearer(token),
            json={"user_id": admin_user.id, "label": "Self-replication"}),
        "note": await client.post(
            f"/api/v1/persons/{person['id']}/notes",
            headers=bearer(token), json={"content": "straight into the CRM"}),
        "person": await client.post(
            "/api/v1/persons", headers=bearer(token),
            json={"first_name": "A", "last_name": "B", "tenant_id": umber.id}),
    }
    for name, response in refused.items():
        assert response.status_code == 403, f"{name} was not refused: {response.text}"
        assert "propose" in response.json()["detail"].lower()

    # ...and reading is unchanged, so the briefing the bot already had still works.
    assert (await client.get("/api/v1/bridge/briefing", headers=bearer(token))).status_code == 200

    # The one path that IS open.
    allowed = await client.post("/api/v1/suggestions", headers=bearer(token), json={
        "target_type": "person", "target_id": person["id"], "content": "may I?",
    })
    assert allowed.status_code == 201, allowed.text


async def test_a_token_can_never_accept_its_own_suggestion(
    client: AsyncClient, admin_user, tenants
):
    """The reason accepting lives in the browser.

    If the bot could accept, the human's approval would be something the CALLER
    asserts rather than something the ERP observes — and the caller is the party
    that wants the write. the bot is an LLM reading mail, documents and KB text,
    i.e. text that can carry instructions; what it shows a reader and what it
    sends are two different strings unless a credential it does not hold binds
    them.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)
    person = await _person(client, headers, umber.id, "NoSelfAccept")
    token = await _issue(client, headers, admin_user.id, "propose", "S27 no self-accept")

    filed = await _suggest(client, bearer(token), person["id"])

    for path in ("accept", "dismiss"):
        r = await client.post(
            f"/api/v1/suggestions/{filed['id']}/{path}", headers=bearer(token)
        )
        assert r.status_code == 403, f"{path} was reachable with a token: {r.text}"

    # Nothing was written, and the suggestion is still open for a human.
    assert (await client.get(
        f"/api/v1/persons/{person['id']}/history", headers=headers
    )).json()["entries"] == []


async def test_the_module_axis_still_caps_a_token_at_view(
    client: AsyncClient, admin_user, tenants
):
    """`is_read_only` is now true for EVERY token, not only read-scoped ones.

    This is the second half of the pre-27 trap: had it stayed `scope == "read"`,
    a propose token would have carried its user's full module rights and the
    single allowed path would have been the only thing in the way.
    """
    from app.api.v1.deps import TOKEN_WRITE_PATHS, token_may_write

    assert TOKEN_WRITE_PATHS["read"] == frozenset(), "the read scope must write nothing"
    assert TOKEN_WRITE_PATHS["propose"] == frozenset(
        {("POST", "/api/v1/suggestions")}
    ), "propose must open exactly one path"
    # SO-2 Teil C added a third scope. Listed here so a scope that quietly grows
    # a second entry has to walk past this line; what `publish` may do, and the
    # half that matters — that it may do nothing else — is T-E6.
    # XE-1 added the two X-engagement card paths (the operator, scope sync 2026-10-10);
    # 2026-12-16 took them away again with the X search, so the scope got
    # NARROWER — the one direction that needs no second thought here.
    # MEET-1 added the "Minutes ready" ack (2026-10-15).
    assert TOKEN_WRITE_PATHS["publish"] == frozenset({
        ("POST", "/api/v1/content/publications"),
        ("POST", "/api/v1/meeting-notices/ack"),
        # WA-FWD-1 (2026-10-25): the same ack for a forwarded WhatsApp message.
        ("POST", "/api/v1/whatsapp/notices/ack"),
    }), "publish must open exactly these three paths"
    assert token_may_write("propose", "POST", "/api/v1/content/publications") is False
    assert token_may_write("publish", "POST", "/api/v1/suggestions") is False

    # Deny by default: a scope nobody has defined writes nothing at all.
    assert token_may_write("something-new", "POST", "/api/v1/tasks") is False
    assert token_may_write("something-new", "GET", "/api/v1/tasks") is True
    assert token_may_write("propose", "POST", "/api/v1/suggestions/1/accept") is False
    # Trailing slashes must not become a second, unlisted door.
    assert token_may_write("propose", "POST", "/api/v1/suggestions/") is True
    assert token_may_write("read", "POST", "/api/v1/suggestions") is False


# ── The new way, end to end ──────────────────────────────────────────────────


async def test_file_appear_accept_and_never_accept_twice(
    client: AsyncClient, admin_user, tenants
):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    person = await _person(client, headers, umber.id, "EndToEnd")
    token = await _issue(client, headers, admin_user.id, "propose", "S27 end to end")

    filed = await _suggest(client, bearer(token), person["id"], "Wants a workshop.")
    assert filed["origin"] == "bridge"
    assert filed["resolved_at"] is None
    assert filed["target_name"] == "Susanne EndToEnd"

    # It appears in the queue...
    queue = (await client.get("/api/v1/suggestions", headers=headers)).json()
    assert filed["id"] in {s["id"] for s in queue}

    # ...and no CRM note exists yet. A suggestion is not a note.
    assert (await client.get(
        f"/api/v1/persons/{person['id']}/history", headers=headers
    )).json()["entries"] == []

    accepted = await client.post(
        f"/api/v1/suggestions/{filed['id']}/accept", headers=headers
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["resolved_action"] == "accepted"
    assert accepted.json()["resolved_via"] == "web"
    assert accepted.json()["resulting_id"] is not None

    # The real row exists, with the reviewed text CHARACTER FOR CHARACTER.
    entries = (await client.get(
        f"/api/v1/persons/{person['id']}/history", headers=headers
    )).json()["entries"]
    assert len(entries) == 1
    assert entries[0]["content"] == "Wants a workshop."
    # ...and it says where it came from: two facts, not one summary.
    assert entries[0]["proposed_via"] == "bridge"
    assert entries[0]["accepted_via"] == "web"

    # A second acceptance writes NOTHING. The guard is the `resolved_at IS NULL`
    # predicate inside the UPDATE, so this holds under a double click too.
    again = await client.post(
        f"/api/v1/suggestions/{filed['id']}/accept", headers=headers
    )
    assert again.status_code == 409
    entries = (await client.get(
        f"/api/v1/persons/{person['id']}/history", headers=headers
    )).json()["entries"]
    assert len(entries) == 1, "the second acceptance created a duplicate note"

    # And it has left the open queue by itself — no status to update.
    queue = (await client.get("/api/v1/suggestions", headers=headers)).json()
    assert filed["id"] not in {s["id"] for s in queue}


async def test_dismissing_leaves_no_domain_row(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    person = await _person(client, headers, umber.id, "Dismissed")
    token = await _issue(client, headers, admin_user.id, "propose", "S27 dismiss")
    filed = await _suggest(client, bearer(token), person["id"], "Not worth keeping.")

    r = await client.post(f"/api/v1/suggestions/{filed['id']}/dismiss", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["resolved_action"] == "dismissed"
    # `resulting_id` staying NULL IS the evidence. There is nothing else to check.
    assert r.json()["resulting_id"] is None

    assert (await client.get(
        f"/api/v1/persons/{person['id']}/history", headers=headers
    )).json()["entries"] == []

    # Dismissed is resolved: it cannot then be accepted.
    late = await client.post(f"/api/v1/suggestions/{filed['id']}/accept", headers=headers)
    assert late.status_code == 409


async def test_an_account_without_contacts_sees_and_accepts_nothing(
    client: AsyncClient, admin_user, tenants
):
    """Both directions, because a 403 on its own proves nothing.

    Without the positive counter-probe this test would pass just as happily if
    the route were broken for everyone — the D-B2b lesson from the SEC-B-18 fix.
    """
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    person = await _person(client, admin_headers, umber.id, "ModuleAxis")
    token = await _issue(client, admin_headers, admin_user.id, "propose", "S27 module axis")
    filed = await _suggest(client, bearer(token), person["id"])

    created = await create_user_via_api(
        client, admin_headers, umber.id, "s27_no_contacts@example.com", full_access=False
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=admin_headers,
        json={"role_preset": None, "modules": {"dashboard": "view"}, "tenant_ids": [umber.id]},
    )
    assert r.status_code == 200, r.text
    login = await client.post("/api/v1/auth/login", data={
        "username": "s27_no_contacts@example.com", "password": "TestPass123",
    })
    stranger = {"Authorization": f"Bearer {login.json()['access_token']}"}

    assert (await client.get("/api/v1/suggestions", headers=stranger)).status_code == 403
    assert (await client.post(
        f"/api/v1/suggestions/{filed['id']}/accept", headers=stranger
    )).status_code == 403

    # Counter-probe: with the module, the same account gets in again. Read-only
    # is enough to LOOK, and deliberately not enough to accept.
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=admin_headers,
        json={"role_preset": None,
              "modules": {"dashboard": "view", "contacts": "view"},
              "tenant_ids": [umber.id]},
    )
    assert r.status_code == 200, r.text
    assert (await client.get("/api/v1/suggestions", headers=stranger)).status_code == 200
    assert (await client.post(
        f"/api/v1/suggestions/{filed['id']}/accept", headers=stranger
    )).status_code == 403, "contacts:view must not be enough to write a note"

    # ...and with write access it is a 404 rather than a 403: the queue is
    # personal, so somebody else's row is indistinguishable from one that never
    # existed. Which is the next test.
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=admin_headers,
        json={"role_preset": None,
              "modules": {"dashboard": "view", "contacts": "manage"},
              "tenant_ids": [umber.id]},
    )
    assert r.status_code == 200, r.text
    assert (await client.post(
        f"/api/v1/suggestions/{filed['id']}/accept", headers=stranger
    )).status_code == 404


async def test_the_queue_is_personal(client: AsyncClient, admin_user, fern42_user, tenants):
    """A token names a HUMAN (D115), so the queue it fills is that human's."""
    umber, _ = tenants
    mine = auth_headers(admin_user)
    theirs = auth_headers(fern42_user)
    person = await _person(client, mine, umber.id, "PersonalQueue")
    token = await _issue(client, mine, admin_user.id, "propose", "S27 personal")
    filed = await _suggest(client, bearer(token), person["id"])

    others = (await client.get("/api/v1/suggestions", headers=theirs)).json()
    assert filed["id"] not in {s["id"] for s in others}
    assert filed["id"] in {
        s["id"] for s in (await client.get("/api/v1/suggestions", headers=mine)).json()
    }


async def test_a_suggestion_without_a_company_stays_visible(
    client: AsyncClient, admin_user, tenants, session_factory
):
    """Falle 3 aus CLAUDE.md §4, measured rather than trusted.

    `tenant_id` is nullable here (D138 shape). Read with the plain
    `tenant_scope`, `IN` is never true for NULL and the row would vanish for
    EVERYONE — including the person it was filed for. The row is written
    directly because the endpoint always inherits a company from the contact;
    what is under test is the READ.
    """
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    person = await _person(client, admin_headers, umber.id, "NoCompany")
    headers, owner_id = await _fresh_login(
        client, admin_headers, umber.id, "s27_orphan@example.com",
        {"dashboard": "view", "contacts": "manage"},
    )

    async with session_factory() as db:
        row = AgentSuggestion(
            created_by_user_id=owner_id,
            origin="bridge",
            kind="note",
            target_type="person",
            target_id=person["id"],
            content="Filed against no company at all.",
            tenant_id=None,
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        orphan_id = row.id

    queue = (await client.get("/api/v1/suggestions", headers=headers)).json()
    assert orphan_id in {s["id"] for s in queue}, "a company-less suggestion disappeared"

    bell = (await client.get("/api/v1/notifications", headers=headers)).json()
    keys = {
        item["key"]
        for source in bell["sources"]
        for item in source["items"]
    }
    assert f"suggestion:{orphan_id}" in keys


async def test_the_tenant_axis_applies_to_the_target_contact(
    client: AsyncClient, admin_user, tenants
):
    """Proposing against a company the caller may not see is a 404, not a hint."""
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    farm_person = await _person(client, admin_headers, fern42.id, "Fern42Only")

    created = await create_user_via_api(
        client, admin_headers, umber.id, "s27_umber_only@example.com", full_access=False
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=admin_headers,
        json={"role_preset": None, "modules": {"contacts": "manage"}, "tenant_ids": [umber.id]},
    )
    assert r.status_code == 200, r.text
    token = await _issue(client, admin_headers, created["id"], "propose", "S27 umber only")

    r = await client.post("/api/v1/suggestions", headers=bearer(token), json={
        "target_type": "person", "target_id": farm_person["id"], "content": "peek",
    })
    assert r.status_code == 404


async def test_the_daily_cap_bounds_a_looping_bot(client: AsyncClient, admin_user, tenants):
    """Not a rights check — a blast radius. The bot has no test suite; this is
    what stands between a loop in it and a full queue overnight."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    person = await _person(client, headers, umber.id, "DailyCap")
    token = await _issue(client, headers, admin_user.id, "propose", "S27 cap")

    for i in range(SUGGESTIONS_PER_TOKEN_PER_DAY):
        await _suggest(client, bearer(token), person["id"], f"note {i}")

    over = await client.post("/api/v1/suggestions", headers=bearer(token), json={
        "target_type": "person", "target_id": person["id"], "content": "one too many",
    })
    assert over.status_code == 429
    assert str(SUGGESTIONS_PER_TOKEN_PER_DAY) in over.json()["detail"]

    # A browser session is a person clicking and is deliberately not capped.
    assert (await client.post("/api/v1/suggestions", headers=headers, json={
        "target_type": "person", "target_id": person["id"], "content": "typed by hand",
    })).status_code == 201


async def test_a_pending_suggestion_shows_in_the_bell_and_leaves_when_resolved(
    client: AsyncClient, admin_user, tenants
):
    """A suggestion is a STATE, so it disappears by itself — the 23-A shape."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    person = await _person(client, admin_headers, umber.id, "BellSource")
    headers, owner_id = await _fresh_login(
        client, admin_headers, umber.id, "s27_bell_owner@example.com",
        {"dashboard": "view", "contacts": "manage"},
    )
    token = await _issue(client, admin_headers, owner_id, "propose", "S27 bell")
    filed = await _suggest(client, bearer(token), person["id"])

    bell = (await client.get("/api/v1/notifications", headers=headers)).json()
    source = next(s for s in bell["sources"] if s["key"] == "suggestions")
    assert source["available"] is True
    assert source["module"] == "contacts"
    assert f"suggestion:{filed['id']}" in {i["key"] for i in source["items"]}

    await client.post(f"/api/v1/suggestions/{filed['id']}/dismiss", headers=headers)
    bell = (await client.get("/api/v1/notifications", headers=headers)).json()
    source = next(s for s in bell["sources"] if s["key"] == "suggestions")
    assert f"suggestion:{filed['id']}" not in {i["key"] for i in source["items"]}


async def test_the_bell_reports_a_missing_module_rather_than_an_empty_list(
    client: AsyncClient, admin_user, tenants
):
    """"You may not see this" and "there is nothing" must not look alike."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, admin_headers, umber.id, "s27_bell_no_contacts@example.com",
        full_access=False,
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=admin_headers,
        json={"role_preset": None, "modules": {"dashboard": "view"}, "tenant_ids": [umber.id]},
    )
    assert r.status_code == 200, r.text
    login = await client.post("/api/v1/auth/login", data={
        "username": "s27_bell_no_contacts@example.com", "password": "TestPass123",
    })
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    bell = (await client.get("/api/v1/notifications", headers=headers)).json()
    source = next(s for s in bell["sources"] if s["key"] == "suggestions")
    assert source["available"] is False
    assert source["items"] == []


async def test_an_ordinary_note_carries_no_provenance(
    client: AsyncClient, admin_user, tenants
):
    """The counter-probe for the origin mark: a typed note must look typed."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    person = await _person(client, headers, umber.id, "TypedByHand")
    r = await client.post(f"/api/v1/persons/{person['id']}/notes", headers=headers,
                          json={"content": "I typed this myself."})
    assert r.status_code == 201, r.text

    entry = (await client.get(
        f"/api/v1/persons/{person['id']}/history", headers=headers
    )).json()["entries"][0]
    assert entry["proposed_via"] is None
    assert entry["accepted_via"] is None


async def test_deleting_a_contact_takes_its_suggestions_with_it(
    client: AsyncClient, admin_user, tenants
):
    """Found while cleaning up the dev box, not by reading the code.

    `agent_suggestions` is a polymorphic child with no FK, like `crm_notes` and
    `contact_tags` beside it in the delete path. Without the cleanup it orphans
    silently — and an orphan here is not harmless, because the queue resolves
    each row's contact for display, so ONE dead pointer used to 404 the whole
    list for its owner. Both halves are measured: the row goes, and the list
    survives regardless.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)
    person = await _person(client, headers, umber.id, "ToBeDeleted")
    token = await _issue(client, headers, admin_user.id, "propose", "S27 orphan")
    filed = await _suggest(client, bearer(token), person["id"])

    deleted = await client.delete(f"/api/v1/persons/{person['id']}", headers=headers)
    assert deleted.status_code == 204, deleted.text

    queue = await client.get("/api/v1/suggestions", headers=headers)
    assert queue.status_code == 200, queue.text
    assert filed["id"] not in {s["id"] for s in queue.json()}

    # And the bell survives the same way.
    assert (await client.get("/api/v1/notifications", headers=headers)).status_code == 200


async def test_a_revoked_token_is_401_on_both_bridge_paths(
    client: AsyncClient, admin_user, tenants
):
    """A withdrawn credential is refused cleanly, never with a 500.

    Added 2026-08-11 alongside the briefing hotfix. It is NOT the cause of that
    incident — the log shows the same `ValidationError` a few minutes later with
    the new, valid token, so the revocation was coincidental timing. It is
    checked anyway because it was momentarily suspected, and "we looked and it
    was fine" is worth a test rather than a memory: the token swap is now a
    routine operation, and a bot that gets a 500 instead of a 401 cannot tell
    "my credential is gone" from "the ERP is broken".

    Both paths, because they fail at different depths: the briefing is a plain
    read, and `POST /suggestions` additionally passes through the write-path
    check in `token_may_write` — which must never be reached with a token that
    does not resolve.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)
    person = await _person(client, headers, umber.id, "RevokedToken")

    created = await client.post("/api/v1/api-tokens", headers=headers, json={
        "user_id": admin_user.id, "label": "S27 to be revoked", "scope": "propose",
    })
    assert created.status_code == 201, created.text
    token = bearer(created.json()["token"])

    assert (await client.get("/api/v1/bridge/briefing", headers=token)).status_code == 200

    revoked = await client.post(
        f"/api/v1/api-tokens/{created.json()['id']}/revoke", headers=headers
    )
    assert revoked.status_code == 200, revoked.text

    assert (await client.get("/api/v1/bridge/briefing", headers=token)).status_code == 401
    refused = await client.post("/api/v1/suggestions", headers=token, json={
        "target_type": "person", "target_id": person["id"], "content": "after revocation",
    })
    assert refused.status_code == 401, refused.text


async def test_an_unknown_scope_cannot_be_issued(client: AsyncClient, admin_user):
    """The scope list is the outer edge: a value nobody wrote down does not exist."""
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/api-tokens", headers=headers, json={
        "user_id": admin_user.id, "label": "Invented", "scope": "write",
    })
    assert r.status_code == 400
