"""Session 22-A — channels, posts, resources, the in-channel assistant.

Four of these tests are the ones the session prompt demanded by name, and they
are the ones to keep if this file is ever pruned:

  test_company_channel_of_another_company_is_invisible   tenant isolation
  test_global_channel_is_visible_to_a_single_company_user cross-tenant channel
  test_private_channel_refuses_a_non_member              rights
  test_poll_returns_only_what_arrived_after_the_cursor   polling
  test_assistant_writes_nothing_but_its_own_post         AI is read-only

The assistant runs with `mail_ai._call_llm` monkeypatched — the single HTTP
touchpoint, same as Session 8. No provider is ever contacted: with a real key
in .env an unpatched test would spend real money.
"""
from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.core.config import settings
from app.models.collaboration import ChannelPost
from app.models.mail import Mail
from app.models.task import Task
from app.services import collaboration_ai, mail_ai
from tests.conftest import auth_headers, create_user_via_api


@pytest.fixture
async def db(session_factory):
    """Fresh AsyncSession in the test's own event loop (test_mail pattern).

    Never `fixture_session`: that one is session-scoped and using it from a test
    leaks state into whichever test runs next.
    """
    async with session_factory() as s:
        yield s


@pytest.fixture
def ai_configured(monkeypatch):
    monkeypatch.setattr(settings, "mail_ai_api_key", "test-key")
    monkeypatch.setattr(settings, "mail_ai_model", "test-model")


@pytest.fixture
def llm_capture(monkeypatch):
    """Capture the prompt, return a canned answer that ASKS FOR AN ACTION.

    The canned text deliberately reads like an instruction ("create a task…").
    A model that could act would act on it; the read-only test below proves
    nothing happened but a post.
    """
    calls = []

    async def fake_call(messages, config, **kwargs):
        calls.append(messages)
        return "You should create a task for Rupert and send the invoice today."

    monkeypatch.setattr(mail_ai, "_call_llm", fake_call)
    return calls


async def _create_channel(client: AsyncClient, headers: dict, **body) -> dict:
    payload = {"name": "General", **body}
    r = await client.post("/api/v1/channels", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def _post(client: AsyncClient, headers: dict, channel_id: int, text: str) -> dict:
    r = await client.post(
        f"/api/v1/channels/{channel_id}/posts", headers=headers, json={"body_md": text}
    )
    assert r.status_code == 201, r.text
    return r.json()


# ── The mention detector (pure) ──────────────────────────────────────────────

def test_mention_detector_matches_a_summons():
    assert collaboration_ai.mentions_assistant("hey @juniper, what is open?", "Juniper")
    assert collaboration_ai.mentions_assistant("@Juniper summarise this", "Juniper")


def test_mention_detector_ignores_an_email_address():
    """`the bot@umberworks.example` appears in this codebase constantly and must
    not summon anything — the lookbehind is what stops it."""
    assert not collaboration_ai.mentions_assistant("write to juniper@umberworks.example", "Juniper")
    assert not collaboration_ai.mentions_assistant("nothing to see here")


def test_strip_mention_leaves_the_question():
    assert collaboration_ai.strip_mention("@juniper what is open?", "Juniper") == "what is open?"


# ── Channels: CRUD and listing ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_create_list_get_and_update_a_channel(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    headers = auth_headers(admin_user)

    channel = await _create_channel(
        client, headers, name="S22 general", description="Everything else",
    )
    assert channel["tenant_id"] is None          # global by default
    assert channel["is_member"] is True          # the creator joins
    assert channel["membership_role"] == "admin"
    assert channel["unread_count"] == 0

    company = await _create_channel(
        client, headers, name="S22 umber finance", tenant_id=umber.id,
    )
    assert company["tenant_name"] == umber.display_name

    listing = await client.get("/api/v1/channels", headers=headers)
    assert listing.status_code == 200
    ids = {c["id"] for c in listing.json()}
    assert {channel["id"], company["id"]} <= ids

    one = await client.get(f"/api/v1/channels/{channel['id']}", headers=headers)
    assert one.status_code == 200
    assert one.json()["name"] == "S22 general"

    renamed = await client.put(
        f"/api/v1/channels/{channel['id']}", headers=headers,
        json={"name": "S22 general chat"},
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "S22 general chat"


@pytest.mark.asyncio
async def test_archiving_hides_a_channel_and_stops_posts(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S22 archive me")

    archived = await client.put(
        f"/api/v1/channels/{channel['id']}", headers=headers, json={"archived": True}
    )
    assert archived.status_code == 200
    assert archived.json()["archived_at"] is not None

    listing = await client.get("/api/v1/channels", headers=headers)
    assert channel["id"] not in {c["id"] for c in listing.json()}

    with_archived = await client.get(
        "/api/v1/channels?include_archived=true", headers=headers
    )
    assert channel["id"] in {c["id"] for c in with_archived.json()}

    blocked = await client.post(
        f"/api/v1/channels/{channel['id']}/posts", headers=headers,
        json={"body_md": "still here?"},
    )
    assert blocked.status_code == 409

    reopened = await client.put(
        f"/api/v1/channels/{channel['id']}", headers=headers, json={"archived": False}
    )
    assert reopened.json()["archived_at"] is None


@pytest.mark.asyncio
async def test_duplicate_name_in_the_same_scope_is_refused(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    await _create_channel(client, headers, name="S22 duplicate")
    again = await client.post(
        "/api/v1/channels", headers=headers, json={"name": "s22 DUPLICATE"}
    )
    assert again.status_code == 409
    # Same name under a company is a different channel, not a clash.
    scoped = await client.post(
        "/api/v1/channels", headers=headers,
        json={"name": "S22 duplicate", "tenant_id": umber.id},
    )
    assert scoped.status_code == 201


@pytest.mark.asyncio
async def test_extra_fields_are_refused(client: AsyncClient, admin_user):
    """Pydantic extra='forbid' — a typo must 422, never be silently ignored."""
    r = await client.post(
        "/api/v1/channels", headers=auth_headers(admin_user),
        json={"name": "S22 forbid", "privat": True},
    )
    assert r.status_code == 422


# ── The tenant axis ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_company_channel_of_another_company_is_invisible(
    client: AsyncClient, admin_user, tenants
):
    """Tenant isolation: a user who does not hold Fern42 neither sees nor reads
    a Fern42 channel, and the by-id read is 404 rather than 403 — "may not" and
    "does not exist" must look the same."""
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    farm_channel = await _create_channel(
        client, admin_headers, name="S22 fern42 only", tenant_id=fern42.id
    )

    created = await create_user_via_api(
        client, admin_headers, umber.id, "s22_umber_only@example.com",
        tenant_ids=[umber.id],
    )
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "s22_umber_only@example.com", "password": "TestPass123"},
    )
    limited = {"Authorization": f"Bearer {login.json()['access_token']}"}

    listing = await client.get("/api/v1/channels", headers=limited)
    assert farm_channel["id"] not in {c["id"] for c in listing.json()}

    direct = await client.get(f"/api/v1/channels/{farm_channel['id']}", headers=limited)
    assert direct.status_code == 404

    posting = await client.post(
        f"/api/v1/channels/{farm_channel['id']}/posts", headers=limited,
        json={"body_md": "hello"},
    )
    assert posting.status_code == 404
    assert created["id"]


@pytest.mark.asyncio
async def test_global_channel_is_visible_to_a_single_company_user(
    client: AsyncClient, admin_user, tenants
):
    """The other half of the same decision: a channel with tenant_id NULL spans
    both companies and belongs to nobody in particular, so a user who holds only
    one company still reads and writes it."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    global_channel = await _create_channel(client, admin_headers, name="S22 erp bugs")

    await create_user_via_api(
        client, admin_headers, umber.id, "s22_global_reader@example.com",
        tenant_ids=[umber.id],
    )
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "s22_global_reader@example.com", "password": "TestPass123"},
    )
    limited = {"Authorization": f"Bearer {login.json()['access_token']}"}

    listing = await client.get("/api/v1/channels", headers=limited)
    assert global_channel["id"] in {c["id"] for c in listing.json()}

    posted = await client.post(
        f"/api/v1/channels/{global_channel['id']}/posts", headers=limited,
        json={"body_md": "found a bug in the till"},
    )
    assert posted.status_code == 201


@pytest.mark.asyncio
async def test_creating_a_channel_for_a_company_you_do_not_hold_is_refused(
    client: AsyncClient, admin_user, tenants
):
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    await create_user_via_api(
        client, admin_headers, umber.id, "s22_no_farm@example.com", tenant_ids=[umber.id],
    )
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "s22_no_farm@example.com", "password": "TestPass123"},
    )
    limited = {"Authorization": f"Bearer {login.json()['access_token']}"}
    r = await client.post(
        "/api/v1/channels", headers=limited,
        json={"name": "S22 sneaky", "tenant_id": fern42.id},
    )
    assert r.status_code == 403


# ── Private channels ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_private_channel_refuses_a_non_member(
    client: AsyncClient, admin_user, fern42_user
):
    """The rights test the prompt asked for: not in the list at all, 403 on the
    direct route."""
    owner = auth_headers(fern42_user)
    private = await _create_channel(client, owner, name="S22 private room", is_private=True)

    outsider = auth_headers(admin_user)
    listing = await client.get("/api/v1/channels", headers=outsider)
    assert private["id"] not in {c["id"] for c in listing.json()}

    direct = await client.get(f"/api/v1/channels/{private['id']}", headers=outsider)
    assert direct.status_code == 403

    posting = await client.post(
        f"/api/v1/channels/{private['id']}/posts", headers=outsider,
        json={"body_md": "let me in"},
    )
    assert posting.status_code == 403

    posts = await client.get(f"/api/v1/channels/{private['id']}/posts", headers=outsider)
    assert posts.status_code == 403


@pytest.mark.asyncio
async def test_an_added_member_can_read_a_private_channel(
    client: AsyncClient, admin_user, fern42_user
):
    owner = auth_headers(fern42_user)
    private = await _create_channel(client, owner, name="S22 private invite", is_private=True)
    await _post(client, owner, private["id"], "members only")

    added = await client.post(
        f"/api/v1/channels/{private['id']}/members", headers=owner,
        json={"user_id": admin_user.id},
    )
    assert added.status_code == 201

    guest = auth_headers(admin_user)
    posts = await client.get(f"/api/v1/channels/{private['id']}/posts", headers=guest)
    assert posts.status_code == 200
    assert [p["body_md"] for p in posts.json()] == ["members only"]

    listing = await client.get("/api/v1/channels", headers=guest)
    assert private["id"] in {c["id"] for c in listing.json()}


@pytest.mark.asyncio
async def test_an_app_admin_must_join_a_private_channel_to_read_it(
    client: AsyncClient, admin_user, fern42_user
):
    """The documented escape hatch, and its limit.

    `role == "admin"` does NOT grant a quiet read — a private channel an admin
    can open unseen is not private. What an admin may do is JOIN, which leaves a
    membership row everyone in the channel can see.
    """
    owner = auth_headers(fern42_user)
    private = await _create_channel(client, owner, name="S22 admin joins", is_private=True)
    await _post(client, owner, private["id"], "sensitive")

    admin_headers = auth_headers(admin_user)
    assert (
        await client.get(f"/api/v1/channels/{private['id']}", headers=admin_headers)
    ).status_code == 403

    joined = await client.post(
        f"/api/v1/channels/{private['id']}/members", headers=admin_headers,
        json={"user_id": admin_user.id},
    )
    assert joined.status_code == 201

    now_visible = await client.get(f"/api/v1/channels/{private['id']}", headers=admin_headers)
    assert now_visible.status_code == 200
    members = await client.get(f"/api/v1/channels/{private['id']}/members", headers=owner)
    assert admin_user.id in {m["user_id"] for m in members.json()}


@pytest.mark.asyncio
async def test_members_can_be_listed_removed_and_can_leave(
    client: AsyncClient, admin_user, fern42_user
):
    owner = auth_headers(admin_user)
    channel = await _create_channel(client, owner, name="S22 membership")

    await client.post(
        f"/api/v1/channels/{channel['id']}/members", headers=owner,
        json={"user_id": fern42_user.id, "role": "member"},
    )
    listed = await client.get(f"/api/v1/channels/{channel['id']}/members", headers=owner)
    assert listed.status_code == 200
    assert {m["user_id"] for m in listed.json()} == {admin_user.id, fern42_user.id}

    # Anyone may leave on their own.
    left = await client.delete(
        f"/api/v1/channels/{channel['id']}/members/{fern42_user.id}",
        headers=auth_headers(fern42_user),
    )
    assert left.status_code == 204

    # And a channel admin may remove someone else.
    await client.post(
        f"/api/v1/channels/{channel['id']}/members", headers=owner,
        json={"user_id": fern42_user.id},
    )
    removed = await client.delete(
        f"/api/v1/channels/{channel['id']}/members/{fern42_user.id}", headers=owner
    )
    assert removed.status_code == 204


@pytest.mark.asyncio
async def test_a_plain_member_cannot_rename_the_channel(
    client: AsyncClient, admin_user, fern42_user, tenants
):
    """Uses a non-admin account: `role == "admin"` administers any channel by
    design, so the negative case needs someone who is neither."""
    umber, _ = tenants
    owner = auth_headers(admin_user)
    channel = await _create_channel(client, owner, name="S22 not yours")

    await create_user_via_api(
        client, owner, umber.id, "s22_plain_member@example.com",
    )
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "s22_plain_member@example.com", "password": "TestPass123"},
    )
    plain = {"Authorization": f"Bearer {login.json()['access_token']}"}

    r = await client.put(
        f"/api/v1/channels/{channel['id']}", headers=plain, json={"name": "mine now"}
    )
    assert r.status_code == 403


# ── Posts and polling ────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_poll_returns_only_what_arrived_after_the_cursor(
    client: AsyncClient, admin_user, fern42_user
):
    """The polling test the prompt asked for. Also covers the edit case: a post
    changed after the cursor comes back too, or a poller would keep showing the
    old text forever."""
    owner = auth_headers(admin_user)
    channel = await _create_channel(client, owner, name="S22 polling")

    first = await _post(client, owner, channel["id"], "first message")
    cursor = first["post"]["created_at"]

    empty = await client.get(
        f"/api/v1/channels/{channel['id']}/posts?since={cursor}", headers=owner
    )
    assert empty.status_code == 200
    assert empty.json() == []

    second = await _post(client, auth_headers(fern42_user), channel["id"], "second message")
    fresh = await client.get(
        f"/api/v1/channels/{channel['id']}/posts?since={cursor}", headers=owner
    )
    assert [p["id"] for p in fresh.json()] == [second["post"]["id"]]

    edited = await client.put(
        f"/api/v1/channels/{channel['id']}/posts/{first['post']['id']}",
        headers=owner, json={"body_md": "first message (fixed)"},
    )
    assert edited.status_code == 200
    assert edited.json()["edited_at"] is not None
    after_edit = await client.get(
        f"/api/v1/channels/{channel['id']}/posts?since={cursor}", headers=owner
    )
    assert first["post"]["id"] in {p["id"] for p in after_edit.json()}


@pytest.mark.asyncio
async def test_a_poll_learns_about_a_post_deleted_after_the_cursor(
    client: AsyncClient, admin_user, fern42_user
):
    """A tombstone has to reach the client that already SAW the post.

    Found in Session 22-B, in the browser, and it had a test passing over it:
    the existing one asserts the tombstone is in the full stream, which it
    always was. The poll is the path that matters, because that is the client
    holding the deleted text on screen. `deleted_at` was missing from the
    `since` clause, so a post deleted after the cursor matched neither
    `created_at >` nor `edited_at >` and simply never came back — the only
    tombstones that arrived were for posts the reader had never seen.
    """
    owner = auth_headers(admin_user)
    channel = await _create_channel(client, owner, name="S22 tombstone poll")

    doomed = await _post(client, auth_headers(fern42_user), channel["id"], "delete me")
    # The cursor a client holds once it has rendered that post.
    cursor = doomed["post"]["created_at"]

    quiet = await client.get(
        f"/api/v1/channels/{channel['id']}/posts?since={cursor}", headers=owner
    )
    assert quiet.json() == [], "nothing new yet"

    gone = await client.delete(
        f"/api/v1/channels/{channel['id']}/posts/{doomed['post']['id']}", headers=owner
    )
    assert gone.status_code == 200

    polled = await client.get(
        f"/api/v1/channels/{channel['id']}/posts?since={cursor}", headers=owner
    )
    assert polled.status_code == 200
    rows = {p["id"]: p for p in polled.json()}
    assert doomed["post"]["id"] in rows, "the poller must be told the post is gone"
    assert rows[doomed["post"]["id"]]["deleted"] is True
    assert rows[doomed["post"]["id"]]["body_md"] is None


@pytest.mark.asyncio
async def test_a_poll_with_a_utc_suffix_is_accepted(client: AsyncClient, admin_user):
    """`Date.toISOString()` sends a trailing Z; the column is naive. Rejecting
    that would break the browser client and nothing else — so it is normalised
    at the boundary, exactly as tasks.py does."""
    owner = auth_headers(admin_user)
    channel = await _create_channel(client, owner, name="S22 utc cursor")
    await _post(client, owner, channel["id"], "hello")
    cursor = (datetime.utcnow() - timedelta(minutes=5)).isoformat() + "Z"
    r = await client.get(
        f"/api/v1/channels/{channel['id']}/posts?since={cursor}", headers=owner
    )
    assert r.status_code == 200
    assert len(r.json()) == 1


@pytest.mark.asyncio
async def test_threading_and_soft_delete(client: AsyncClient, admin_user):
    owner = auth_headers(admin_user)
    channel = await _create_channel(client, owner, name="S22 threads")
    parent = await _post(client, owner, channel["id"], "question")

    reply = await client.post(
        f"/api/v1/channels/{channel['id']}/posts", headers=owner,
        json={"body_md": "answer", "parent_id": parent["post"]["id"]},
    )
    assert reply.status_code == 201
    assert reply.json()["post"]["parent_id"] == parent["post"]["id"]

    foreign = await _create_channel(client, owner, name="S22 threads elsewhere")
    wrong = await client.post(
        f"/api/v1/channels/{foreign['id']}/posts", headers=owner,
        json={"body_md": "orphan", "parent_id": parent["post"]["id"]},
    )
    assert wrong.status_code == 422

    deleted = await client.delete(
        f"/api/v1/channels/{channel['id']}/posts/{parent['post']['id']}", headers=owner
    )
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    assert deleted.json()["body_md"] is None

    # The tombstone stays in the stream so a poller learns about the deletion,
    # and the reply keeps its parent.
    stream = await client.get(f"/api/v1/channels/{channel['id']}/posts", headers=owner)
    bodies = {p["id"]: p["body_md"] for p in stream.json()}
    assert bodies[parent["post"]["id"]] is None
    assert bodies[reply.json()["post"]["id"]] == "answer"


@pytest.mark.asyncio
async def test_admin_can_purge_a_post_and_its_replies(client: AsyncClient, admin_user, db):
    """FB3 — a permanent delete that leaves anything behind is not one.

    The tombstone is right for a message in the wrong channel. It is wrong for
    the case this endpoint exists for: a screenshot of this ERP carrying a bank
    field. So the ROWS have to go, replies included — a reply quoting a leaked
    number carries the leak, and `parent_id` is a real FK it cannot be freed
    from without silently promoting "yes, agreed" to a post nobody wrote.
    """
    owner = auth_headers(admin_user)
    channel = await _create_channel(client, owner, name="S22 purge")
    parent = await _post(client, owner, channel["id"], "the sensitive one")
    reply = await client.post(
        f"/api/v1/channels/{channel['id']}/posts", headers=owner,
        json={"body_md": "quoting it back", "parent_id": parent["post"]["id"]},
    )
    keeper = await _post(client, owner, channel["id"], "unrelated, must survive")

    r = await client.delete(
        f"/api/v1/channels/{channel['id']}/posts/{parent['post']['id']}/permanently",
        headers=owner,
    )
    assert r.status_code == 204, r.text

    # Not a tombstone — gone from the stream entirely.
    stream = (await client.get(f"/api/v1/channels/{channel['id']}/posts", headers=owner)).json()
    ids = {p["id"] for p in stream}
    assert parent["post"]["id"] not in ids
    assert reply.json()["post"]["id"] not in ids
    assert keeper["post"]["id"] in ids

    # And gone from the TABLE, which is the difference that matters here: a
    # stream check alone would pass against the soft delete it replaces.
    rows = (await db.exec(
        select(ChannelPost).where(ChannelPost.id.in_([  # type: ignore[attr-defined]
            parent["post"]["id"], reply.json()["post"]["id"],
        ]))
    )).all()
    assert rows == []


@pytest.mark.asyncio
async def test_purge_is_admin_only(client: AsyncClient, admin_user, fern42_user):
    """`admin_user`, not the channel-admin check the soft delete uses: making a
    channel is not the same standing as being trusted to erase history."""
    owner = auth_headers(admin_user)
    channel = await _create_channel(client, owner, name="S22 purge rights")
    post = await _post(client, owner, channel["id"], "not yours to erase")

    r = await client.delete(
        f"/api/v1/channels/{channel['id']}/posts/{post['post']['id']}/permanently",
        headers=auth_headers(fern42_user),
    )
    assert r.status_code == 403
    # Still there, and still readable — a refused purge must not half-happen.
    stream = (await client.get(f"/api/v1/channels/{channel['id']}/posts", headers=owner)).json()
    assert any(p["id"] == post["post"]["id"] and p["body_md"] for p in stream)


@pytest.mark.asyncio
async def test_you_can_only_edit_your_own_post(client: AsyncClient, admin_user, fern42_user):
    owner = auth_headers(admin_user)
    channel = await _create_channel(client, owner, name="S22 not my post")
    mine = await _post(client, owner, channel["id"], "mine")
    r = await client.put(
        f"/api/v1/channels/{channel['id']}/posts/{mine['post']['id']}",
        headers=auth_headers(fern42_user), json={"body_md": "hijacked"},
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_unread_counts_ignore_your_own_posts_and_clear_on_read(
    client: AsyncClient, admin_user, fern42_user
):
    author = auth_headers(admin_user)
    reader = auth_headers(fern42_user)
    channel = await _create_channel(client, author, name="S22 unread")

    await _post(client, author, channel["id"], "one")
    await _post(client, author, channel["id"], "two")

    def unread_for(listing, channel_id):
        return next(c["unread_count"] for c in listing if c["id"] == channel_id)

    mine = await client.get("/api/v1/channels", headers=author)
    assert unread_for(mine.json(), channel["id"]) == 0  # never your own

    theirs = await client.get("/api/v1/channels", headers=reader)
    assert unread_for(theirs.json(), channel["id"]) == 2

    marked = await client.put(
        f"/api/v1/channels/{channel['id']}/membership", headers=reader, json={}
    )
    assert marked.status_code == 200
    assert marked.json()["last_read_at"] is not None

    after = await client.get("/api/v1/channels", headers=reader)
    assert unread_for(after.json(), channel["id"]) == 0

    muted = await client.put(
        f"/api/v1/channels/{channel['id']}/membership", headers=reader,
        json={"muted": True},
    )
    assert muted.json()["muted"] is True


# ── Resources ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_resources_of_every_kind_and_their_validators(
    client: AsyncClient, admin_user, tenants
):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S22 resources")

    note = await client.post(
        f"/api/v1/channels/{channel['id']}/resources", headers=headers,
        json={
            "kind": "note", "label": "Gate code",
            "body": "Gate 4711, the remote is in the office drawer.",
        },
    )
    assert note.status_code == 201, note.text
    assert note.json()["body"].startswith("Gate 4711")

    link = await client.post(
        f"/api/v1/channels/{channel['id']}/resources", headers=headers,
        json={"kind": "link", "label": "Floor plan", "ref": "https://1drv.ms/x/s!abc"},
    )
    assert link.status_code == 201

    project = await client.post(
        "/api/v1/projects", headers=headers,
        json={"name": "S22 resource project", "tenant_id": umber.id},
    )
    entity = await client.post(
        f"/api/v1/channels/{channel['id']}/resources", headers=headers,
        json={
            "kind": "entity", "label": "S22 resource project",
            "entity_type": "project", "entity_id": project.json()["id"],
        },
    )
    assert entity.status_code == 201

    # Each kind needs its own payload — half a resource renders as a dead card.
    assert (await client.post(
        f"/api/v1/channels/{channel['id']}/resources", headers=headers,
        json={"kind": "note", "label": "empty"},
    )).status_code == 422
    assert (await client.post(
        f"/api/v1/channels/{channel['id']}/resources", headers=headers,
        json={"kind": "link", "label": "no url"},
    )).status_code == 422
    assert (await client.post(
        f"/api/v1/channels/{channel['id']}/resources", headers=headers,
        json={"kind": "entity", "label": "no id", "entity_type": "project"},
    )).status_code == 422
    assert (await client.post(
        f"/api/v1/channels/{channel['id']}/resources", headers=headers,
        json={"kind": "sticker", "label": "nope"},
    )).status_code == 422

    listed = await client.get(f"/api/v1/channels/{channel['id']}/resources", headers=headers)
    assert {r["kind"] for r in listed.json()} == {"note", "link", "entity"}

    gone = await client.delete(
        f"/api/v1/channels/{channel['id']}/resources/{note.json()['id']}", headers=headers
    )
    assert gone.status_code == 204


@pytest.mark.asyncio
async def test_a_kb_resource_must_be_inside_the_whitelist(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S22 kb resource")
    r = await client.post(
        f"/api/v1/channels/{channel['id']}/resources", headers=headers,
        json={"kind": "kb", "label": "secrets", "ref": "../../etc/passwd"},
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_mail_from_a_personal_mailbox_cannot_be_pinned(
    client: AsyncClient, admin_user, fern42_user, tenants, db
):
    """D94 holds here too.

    A resource label is a stored snapshot of the subject, so pinning a personal
    mail into a shared channel would publish it — and filtering on read would be
    too late, the copy already exists.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S22 mail pin")

    shared = Mail(
        tenant_id=umber.id, account_key="s22_shared", thread_id="s22-thread-shared",
        from_addr="guest@example.com", subject="Booking question",
        received_at=datetime.utcnow(), owner_user_id=None,
    )
    personal = Mail(
        tenant_id=umber.id, account_key="s22_personal", thread_id="s22-thread-personal",
        from_addr="doctor@example.com", subject="Your test results",
        received_at=datetime.utcnow(), owner_user_id=fern42_user.id,
    )
    db.add(shared)
    db.add(personal)
    await db.commit()
    await db.refresh(shared)
    await db.refresh(personal)

    ok = await client.post(
        f"/api/v1/channels/{channel['id']}/resources", headers=headers,
        json={"kind": "mail", "label": "Booking question", "entity_id": shared.id},
    )
    assert ok.status_code == 201
    assert ok.json()["entity_type"] == "mail"

    refused = await client.post(
        f"/api/v1/channels/{channel['id']}/resources", headers=headers,
        json={"kind": "mail", "label": "Your test results", "entity_id": personal.id},
    )
    assert refused.status_code == 403


@pytest.mark.asyncio
async def test_a_private_task_cannot_be_pinned_by_someone_else(
    client: AsyncClient, admin_user, fern42_user, tenants
):
    umber, _ = tenants
    owner = auth_headers(fern42_user)
    secret = await client.post(
        "/api/v1/tasks", headers=owner,
        json={"title": "S22 private task", "visibility": "private", "tenant_id": umber.id},
    )
    assert secret.status_code == 201

    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S22 private task pin")
    r = await client.post(
        f"/api/v1/channels/{channel['id']}/resources", headers=headers,
        json={
            "kind": "entity", "label": "peek", "entity_type": "task",
            "entity_id": secret.json()["id"],
        },
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_an_entity_of_a_company_you_do_not_hold_is_refused(
    client: AsyncClient, admin_user, tenants
):
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    farm_project = await client.post(
        "/api/v1/projects", headers=admin_headers,
        json={"name": "S22 farm project", "tenant_id": fern42.id},
    )

    await create_user_via_api(
        client, admin_headers, umber.id, "s22_entity_limited@example.com",
        tenant_ids=[umber.id],
    )
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "s22_entity_limited@example.com", "password": "TestPass123"},
    )
    limited = {"Authorization": f"Bearer {login.json()['access_token']}"}

    channel = await _create_channel(client, limited, name="S22 entity scope")
    r = await client.post(
        f"/api/v1/channels/{channel['id']}/resources", headers=limited,
        json={
            "kind": "entity", "label": "not mine", "entity_type": "project",
            "entity_id": farm_project.json()["id"],
        },
    )
    assert r.status_code == 404


# ── The context anchor ───────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_channel_can_be_anchored_to_an_erp_row(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    project = await client.post(
        "/api/v1/projects", headers=headers,
        json={"name": "S22 anchor project", "tenant_id": umber.id},
    )
    channel = await _create_channel(
        client, headers, name="S22 anchored",
        context_type="project", context_ref=project.json()["id"],
    )
    assert channel["context_type"] == "project"
    assert channel["context_ref"] == project.json()["id"]


@pytest.mark.asyncio
async def test_an_anchor_needs_both_halves_and_a_real_row(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    half = await client.post(
        "/api/v1/channels", headers=headers,
        json={"name": "S22 half anchor", "context_type": "project"},
    )
    assert half.status_code == 422

    unknown = await client.post(
        "/api/v1/channels", headers=headers,
        json={"name": "S22 bad anchor", "context_type": "employee", "context_ref": 1},
    )
    assert unknown.status_code == 422  # staff records are not anchorable

    missing = await client.post(
        "/api/v1/channels", headers=headers,
        json={"name": "S22 ghost anchor", "context_type": "project", "context_ref": 999_999},
    )
    assert missing.status_code == 422


# ── The assistant ────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_assistant_answers_with_the_channel_as_context(
    client: AsyncClient, admin_user, ai_configured, llm_capture
):
    headers = auth_headers(admin_user)
    channel = await _create_channel(
        client, headers, name="S22 assistant", description="Where we ask Juniper",
    )
    await _post(client, headers, channel["id"], "The gate remote is missing again.")
    await client.post(
        f"/api/v1/channels/{channel['id']}/resources", headers=headers,
        json={"kind": "note", "label": "Gate code", "body": "Gate 4711"},
    )

    summons = await _post(client, headers, channel["id"], "@assistant what should we do?")
    assert summons["assistant_requested"] is True

    answer = await client.post(
        f"/api/v1/channels/{channel['id']}/assistant", headers=headers,
        json={"trigger_post_id": summons["post"]["id"]},
    )
    assert answer.status_code == 201, answer.text
    body = answer.json()
    assert body["author_kind"] == "ai"
    assert body["author_user_id"] is None
    assert body["author_name"] == collaboration_ai.DEFAULT_ASSISTANT_NAME
    assert body["parent_id"] == summons["post"]["id"]

    prompt = llm_capture[0][1]["content"]
    assert "The gate remote is missing again." in prompt
    assert "Gate 4711" in prompt            # pinned resources travel as context
    assert "Where we ask Juniper" in prompt  # so does the channel's purpose
    # The summons itself is stripped: the model gets the question, not the @.
    assert "what should we do?" in prompt

    system = llm_capture[0][0]["content"]
    assert "cannot DO anything" in system


@pytest.mark.asyncio
async def test_a_post_without_the_mention_does_not_request_the_assistant(
    client: AsyncClient, admin_user
):
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S22 no summons")
    created = await _post(client, headers, channel["id"], "just talking among ourselves")
    assert created["assistant_requested"] is False


@pytest.mark.asyncio
async def test_assistant_writes_nothing_but_its_own_post(
    client: AsyncClient, admin_user, ai_configured, llm_capture, db
):
    """D49, kept structurally.

    The stubbed model answers with an instruction ("create a task … send the
    invoice"). Afterwards there is exactly one new row in the entire database
    that the assistant path could have written: its post. No task appeared, no
    resource, nothing was sent — `collaboration_ai` never receives a session, so
    there is nothing it could have used.
    """
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S22 read only")
    await _post(client, headers, channel["id"], "@assistant the invoice for the Marlows?")

    tasks_before = len((await db.exec(select(Task))).all())
    posts_before = len(
        (await db.exec(select(ChannelPost).where(ChannelPost.channel_id == channel["id"]))).all()
    )

    answer = await client.post(
        f"/api/v1/channels/{channel['id']}/assistant", headers=headers, json={},
    )
    assert answer.status_code == 201
    assert "create a task" in answer.json()["body_md"]

    tasks_after = len((await db.exec(select(Task))).all())
    posts_after = len(
        (await db.exec(select(ChannelPost).where(ChannelPost.channel_id == channel["id"]))).all()
    )
    assert tasks_after == tasks_before, "the assistant must not create tasks"
    assert posts_after == posts_before + 1, "exactly one row: the answer itself"

    resources = await client.get(f"/api/v1/channels/{channel['id']}/resources", headers=headers)
    assert resources.json() == []


@pytest.mark.asyncio
async def test_an_assistant_post_cannot_be_edited(
    client: AsyncClient, admin_user, ai_configured, llm_capture
):
    """Rewriting the assistant's answer would turn something nobody checked into
    something that looks checked."""
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S22 immutable ai")
    await _post(client, headers, channel["id"], "@assistant summarise")
    answer = await client.post(
        f"/api/v1/channels/{channel['id']}/assistant", headers=headers, json={}
    )
    r = await client.put(
        f"/api/v1/channels/{channel['id']}/posts/{answer.json()['id']}",
        headers=headers, json={"body_md": "Juniper said it was fine"},
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_assistant_without_a_key_is_off_not_broken(
    client: AsyncClient, admin_user, monkeypatch
):
    monkeypatch.setattr(settings, "mail_ai_api_key", "")
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S22 unconfigured ai")
    r = await client.post(
        f"/api/v1/channels/{channel['id']}/assistant", headers=headers, json={}
    )
    assert r.status_code == 503
    assert "Settings" in r.json()["detail"]


@pytest.mark.asyncio
async def test_assistant_provider_error_is_reported_as_502(
    client: AsyncClient, admin_user, ai_configured, monkeypatch
):
    async def boom(messages, config, **kwargs):
        raise mail_ai.MailAiProviderError("AI provider returned 429: slow down")

    monkeypatch.setattr(mail_ai, "_call_llm", boom)
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S22 provider error")
    r = await client.post(
        f"/api/v1/channels/{channel['id']}/assistant", headers=headers, json={}
    )
    assert r.status_code == 502


# ── The rights axis on the module itself ─────────────────────────────────────

@pytest.mark.asyncio
async def test_view_only_user_can_read_but_not_post(client: AsyncClient, admin_user, tenants):
    """The level comes from the HTTP method, so this needs no per-endpoint work
    — but it is worth proving once on a real route."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    channel = await _create_channel(client, admin_headers, name="S22 read only rights")

    created = await create_user_via_api(
        client, admin_headers, umber.id, "s22_viewer@example.com", full_access=False,
    )
    await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=admin_headers,
        json={
            "role_preset": None,
            "modules": {"collaboration": "view"},
            "tenant_ids": [umber.id],
        },
    )
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "s22_viewer@example.com", "password": "TestPass123"},
    )
    viewer = {"Authorization": f"Bearer {login.json()['access_token']}"}

    assert (await client.get("/api/v1/channels", headers=viewer)).status_code == 200
    posting = await client.post(
        f"/api/v1/channels/{channel['id']}/posts", headers=viewer,
        json={"body_md": "hello"},
    )
    assert posting.status_code == 403


# ── 22-B feedback round: own board key, optional company, channel pin ────────


@pytest.mark.asyncio
async def test_a_channel_can_be_pinned_per_user(client: AsyncClient, admin_user, fern42_user):
    """Pinning is one person's ordering, not a property of the channel.

    A flag on the channel would let anyone rearrange everyone else's list, which
    is why it lives on the membership row.
    """
    owner = auth_headers(admin_user)
    other = auth_headers(fern42_user)
    channel = await _create_channel(client, owner, name="S22B pin")

    r = await client.put(
        f"/api/v1/channels/{channel['id']}/membership", headers=owner, json={"pinned": True}
    )
    assert r.status_code == 200
    assert r.json()["pinned"] is True

    mine = [c for c in (await client.get("/api/v1/channels", headers=owner)).json()
            if c["id"] == channel["id"]]
    assert mine[0]["pinned"] is True

    theirs = [c for c in (await client.get("/api/v1/channels", headers=other)).json()
              if c["id"] == channel["id"]]
    assert theirs[0]["pinned"] is False, "one user's pin must not move another user's list"


@pytest.mark.asyncio
async def test_toggling_pin_or_mute_does_not_mark_the_channel_read(
    client: AsyncClient, admin_user, fern42_user
):
    """A membership PUT with no fields means "I have read this"; one that
    carries only a preference must not smuggle that in."""
    owner = auth_headers(admin_user)
    channel = await _create_channel(client, owner, name="S22B pin unread")
    # Somebody else posts, so the owner has something unread.
    await _post(client, auth_headers(fern42_user), channel["id"], "unread please")

    before = [c for c in (await client.get("/api/v1/channels", headers=owner)).json()
              if c["id"] == channel["id"]][0]
    assert before["unread_count"] == 1

    await client.put(
        f"/api/v1/channels/{channel['id']}/membership", headers=owner, json={"pinned": True}
    )
    after = [c for c in (await client.get("/api/v1/channels", headers=owner)).json()
             if c["id"] == channel["id"]][0]
    assert after["unread_count"] == 1, "pinning is not reading"


@pytest.mark.asyncio
async def test_a_task_can_belong_to_no_company_and_stays_visible(
    client: AsyncClient, admin_user
):
    """D138. The read side is the whole risk here: `IN` is never true for NULL,
    so a company-less task would be invisible to everyone — including the person
    who just created it — if any read path kept the plain tenant scope."""
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/tasks", headers=headers, json={
        "title": "No company at all", "tenant_id": None,
    })
    assert r.status_code == 201, r.text
    task = r.json()
    assert task["tenant_id"] is None

    listed = await client.get("/api/v1/tasks", headers=headers)
    assert task["id"] in {t["id"] for t in listed.json()}, "a company-less task must be listed"

    by_id = await client.get(f"/api/v1/tasks/{task['id']}", headers=headers)
    assert by_id.status_code == 200

    board = await client.get("/api/v1/tasks/board", headers=headers)
    on_board = {t["id"] for column in board.json()["columns"] for t in column["tasks"]}
    assert task["id"] in on_board


@pytest.mark.asyncio
async def test_omitting_the_company_still_defaults_to_the_active_one(
    client: AsyncClient, admin_user
):
    """The other half of D138, and the reason `explicit` exists: `None` has to
    mean two different things depending on whether the client SENT the field."""
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/tasks", headers=headers, json={"title": "Default company"})
    assert r.status_code == 201
    assert r.json()["tenant_id"] == admin_user.default_tenant_id


@pytest.mark.asyncio
async def test_a_project_can_belong_to_no_company(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/projects", headers=headers, json={
        "name": "Spans both companies", "tenant_id": None,
    })
    assert r.status_code == 201, r.text
    project = r.json()
    assert project["tenant_id"] is None
    listed = await client.get("/api/v1/projects", headers=headers)
    assert project["id"] in {p["id"] for p in listed.json()}


@pytest.mark.asyncio
async def test_the_board_key_moves_cards_but_never_authors_them(
    client: AsyncClient, admin_user, tenants,
):
    """D137, and the point of the whole split.

    An account holding `board` and NOT `dashboard` must be able to move a card
    and must not be able to reach the task editor. Both halves are asserted,
    because only the negative one shows that the narrow endpoint is doing
    something a plain alias for `PUT /tasks/{id}` would not.
    """
    umber, _ = tenants
    admin = auth_headers(admin_user)
    mover = await create_user_via_api(
        client, admin, umber.id, "s22b_board_only@example.com", name="Board Only",
        full_access=False,
    )
    await client.put(
        f"/api/v1/users/{mover['id']}/permissions", headers=admin,
        json={"modules": {"board": "manage"}, "tenant_ids": [umber.id]},
    )
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "s22b_board_only@example.com", "password": "TestPass123"},
    )
    mover_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    task = (await client.post("/api/v1/tasks", headers=admin, json={
        "title": "Move me", "tenant_id": umber.id, "owner_user_id": mover["id"],
    })).json()

    # It can read the board...
    board = await client.get("/api/v1/tasks/board", headers=mover_headers)
    assert board.status_code == 200

    # ...and move a card on it.
    moved = await client.put(
        f"/api/v1/tasks/{task['id']}/board", headers=mover_headers, json={"stage": "doing"}
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["stage"] == "doing"

    # But the task editor stays shut.
    denied = await client.put(
        f"/api/v1/tasks/{task['id']}", headers=mover_headers, json={"title": "Renamed"}
    )
    assert denied.status_code == 403, "board must not be a second door onto the task editor"
    created = await client.post(
        "/api/v1/tasks", headers=mover_headers, json={"title": "Should not exist"}
    )
    assert created.status_code == 403

    # And the narrow schema refuses anything but the two board fields.
    smuggled = await client.put(
        f"/api/v1/tasks/{task['id']}/board", headers=mover_headers, json={"title": "Renamed"}
    )
    assert smuggled.status_code == 422


@pytest.mark.asyncio
async def test_a_card_dropped_in_done_completes_the_task(client: AsyncClient, admin_user):
    """The board endpoint must travel the same completion path as the checkbox,
    or it would be a side door around the one fact that decides "done"."""
    headers = auth_headers(admin_user)
    task = (await client.post("/api/v1/tasks", headers=headers, json={
        "title": "Complete me from the board",
    })).json()

    done = await client.put(
        f"/api/v1/tasks/{task['id']}/board", headers=headers, json={"stage": "done"}
    )
    assert done.status_code == 200
    assert done.json()["completed_at"] is not None
    assert done.json()["stage"] == "done"

    reopened = await client.put(
        f"/api/v1/tasks/{task['id']}/board", headers=headers, json={"stage": "todo"}
    )
    assert reopened.json()["completed_at"] is None
    assert reopened.json()["stage"] == "todo"


# ── Attach vs pin (Durchspiel 2026-08-15) ────────────────────────────────────

@pytest.mark.asyncio
async def test_a_message_attachment_is_not_channel_context(
    client: AsyncClient, admin_user, tenants, ai_configured, llm_capture
):
    """The distinction the operator asked for, at the only place it is invisible.

    A row attached to ONE message and a row pinned to the CHANNEL are the same
    table with a different `post_id`, and until now both fed the assistant. His
    decision: an attachment is a reference beside a message, not material the
    channel works with — "nicht immer im ganzen channel".

    Pinning still shares (D148). What changed is that there is now a second,
    lighter gesture that does not pin, and this test is what keeps them apart:
    the panel filter is a display detail and could be reverted by accident, but
    what the assistant is ALLOWED to read cannot be checked by looking.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="RS attach vs pin")
    # `_post` answers with {post, assistant_requested}, not the post itself.
    post_id = (await _post(client, headers, channel["id"], "Which applies?"))["post"]["id"]

    pinned = await client.post(
        f"/api/v1/channels/{channel['id']}/resources", headers=headers,
        json={"kind": "note", "label": "Channel rule", "body": "PINNED-MARKER-42"},
    )
    assert pinned.status_code == 201, pinned.text
    attached = await client.post(
        f"/api/v1/channels/{channel['id']}/resources", headers=headers,
        json={
            "kind": "note", "label": "Just for this message",
            "body": "ATTACHED-MARKER-99", "post_id": post_id,
        },
    )
    assert attached.status_code == 201, attached.text

    r = await client.post(
        f"/api/v1/channels/{channel['id']}/assistant", headers=headers, json={},
    )
    assert r.status_code == 201, r.text

    # `llm_capture` holds the message list the model was handed — the only place
    # this promise is observable, since nothing on screen shows what was sent.
    prompt = str(llm_capture)
    assert "PINNED-MARKER-42" in prompt, "a channel pin must still be context"
    assert "ATTACHED-MARKER-99" not in prompt, (
        "a message attachment must NOT reach the assistant"
    )


@pytest.mark.asyncio
async def test_a_supplier_bill_can_be_pinned(client: AsyncClient, admin_user, tenants):
    """`incoming_invoice` was not a pinnable type until the Durchspiel of
    2026-08-15 — the one document the whole FB10 scan chain exists to produce,
    and "let us talk about this bill" had nothing to point at.

    Adding it needs FOUR entries (RESOURCE_ENTITY_TYPES, ENTITY_MODELS,
    ENTITY_MODULES, the context snapshot). Two of them were done first and the
    endpoint still answered "that is not a type", which is what this test pins
    down: a half-added type reads exactly like an unknown one.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="RS supplier bill")

    bill = await client.post(
        "/api/v1/incoming-invoices", headers=headers,
        json={
            "tenant_id": umber.id, "counterparty_name": "Riverbend Hardware",
            "amount": "640.00", "currency": "ZAR",
            "issue_date": "2026-07-04", "due_date": "2026-08-03",
        },
    )
    assert bill.status_code == 201, bill.text

    r = await client.post(
        f"/api/v1/channels/{channel['id']}/resources", headers=headers,
        json={
            "kind": "entity", "label": "Riverbend Hardware · ZAR 640.00",
            "entity_type": "incoming_invoice", "entity_id": bill.json()["id"],
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["entity_type"] == "incoming_invoice"


# ── The conversation is a source (2026-09-03) ────────────────────────────────
#
# the operator: "wenn man @the bot etwas fragt, antwortet sie ... aber nachfragen hat
# sie gar keinen bezug mehr." The transcript was never missing from the prompt;
# what was missing is that it COUNTED as a source. Measured against the routed
# model before the fix: a follow-up whose answer sat two lines above it was
# refused, and the assistant retracted its own earlier answer as unsourced.
#
# These pin the wording that fixed it — and the last two pin the two things that
# must survive it: the invention guarantee, and the transcript still arriving.


def test_system_prompt_names_the_conversation_as_a_source():
    prompt = collaboration_ai.build_system_prompt().lower()
    assert "conversation" in prompt
    # Named as a SOURCE, not merely mentioned in passing — that distinction is
    # the whole fix.
    assert "legitimate source" in prompt
    assert "follow-up" in prompt


def test_system_prompt_still_forbids_inventing_a_document():
    """The follow-up rule must not buy its win with the invention guarantee.

    Measured together with the fix: "what does the suite cost in December?"
    (never said in the channel, nothing pinned) is still refused, with no figure
    and no invented filename.
    """
    prompt = collaboration_ai.build_system_prompt()
    assert "NEVER name a document that is not listed below" in prompt
    assert "never dress it up as a document" in prompt.lower()


def test_empty_knowledge_section_does_not_read_as_nothing_to_work_with():
    """With nothing pinned this section used to stop at "as if it came from
    one", and the model read the whole prompt as "you may say nothing"."""
    context = collaboration_ai.ChannelContext(channel_name="B")
    prompt = collaboration_ai.build_user_prompt("Und ab wann gilt das?", context)
    assert "NONE. No knowledge base material is pinned" in prompt
    assert "do not name a file" in prompt          # the guarantee survives
    assert "the conversation below is still a source" in prompt  # the way out


def test_task_line_tells_the_model_a_question_may_be_a_follow_up():
    context = collaboration_ai.ChannelContext(channel_name="B")
    prompt = collaboration_ai.build_user_prompt("Und ab wann gilt das?", context)
    assert "follow-up" in prompt.lower()


def test_transcript_still_reaches_the_prompt_with_the_assistants_own_answer():
    """The half that already worked, pinned down so a future prompt edit cannot
    quietly drop it: the fix above is worthless if the conversation stops
    arriving, and that failure would look identical from the outside."""
    context = collaboration_ai.ChannelContext(
        channel_name="B",
        transcript=[
            collaboration_ai.TranscriptLine(
                author="Tobias",
                body="Was sind die Stornobedingungen?",
                is_assistant=False,
            ),
            collaboration_ai.TranscriptLine(
                author=collaboration_ai.DEFAULT_ASSISTANT_NAME,
                body="Kostenlose Stornierung bis 14 Tage vor Anreise.",
                is_assistant=True,
            ),
        ],
    )
    prompt = collaboration_ai.build_user_prompt("Und ab wann gilt das?", context)
    assert "Conversation so far" in prompt
    assert "14 Tage vor Anreise" in prompt
    assert f"{collaboration_ai.DEFAULT_ASSISTANT_NAME}:" in prompt


# ── Answering her is asking her (2026-09-03) ─────────────────────────────────
#
# the operator asked with `@the bot`, got a good answer, replied to it — and got
# silence, because a reply carries no mention. He concluded she had lost the
# thread; re-asking the SAME question with `@the bot` in front produced a full
# answer with history. The context was never gone. What was missing is that
# answering someone is how you talk to them, and that gesture reached her
# nowhere. See collaboration_ai.summons_assistant.


def test_summons_assistant_covers_both_ways_and_nothing_else():
    assert collaboration_ai.summons_assistant("@assistant what is open?") is True
    assert collaboration_ai.summons_assistant("no mention here") is False
    # Answering HER summons her...
    assert collaboration_ai.summons_assistant("say more", parent_author_kind="ai") is True
    # ...answering anyone else does not.
    assert collaboration_ai.summons_assistant("say more", parent_author_kind="user") is False
    assert collaboration_ai.summons_assistant("say more", parent_author_kind=None) is False


@pytest.mark.asyncio
async def test_a_reply_to_the_assistant_summons_her_without_a_mention(
    client: AsyncClient, admin_user, ai_configured, llm_capture
):
    """The gesture the operator reached for and that went nowhere."""
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S22 reply to juniper")
    await _post(client, headers, channel["id"], "@assistant what is open?")
    answer = await client.post(
        f"/api/v1/channels/{channel['id']}/assistant", headers=headers, json={},
    )
    assert answer.status_code == 201, answer.text
    assert answer.json()["author_kind"] == "ai"

    reply = await client.post(
        f"/api/v1/channels/{channel['id']}/posts",
        headers=headers,
        json={"body_md": "kannst du das praezisieren?", "parent_id": answer.json()["id"]},
    )
    assert reply.status_code == 201, reply.text
    assert reply.json()["assistant_requested"] is True


@pytest.mark.asyncio
async def test_a_reply_to_a_colleague_does_not_summon_her(client: AsyncClient, admin_user):
    """The exception is answering HER, not answering at all.

    Otherwise every thread that ever contained one assistant post would turn
    into a conversation with the assistant, and each human aside would cost a
    provider call.
    """
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S22 reply to human")
    root = await _post(client, headers, channel["id"], "anyone seen the invoice?")
    reply = await client.post(
        f"/api/v1/channels/{channel['id']}/posts",
        headers=headers,
        json={"body_md": "not me", "parent_id": root["post"]["id"]},
    )
    assert reply.status_code == 201, reply.text
    assert reply.json()["assistant_requested"] is False
