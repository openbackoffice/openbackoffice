"""Session 23-X — annotated screenshots posted into a channel.

The three tests that carry the design, and the ones to keep if this file is
ever pruned:

  test_screenshot_of_a_private_channel_is_refused_to_a_non_member
      the picture is behind the SAME gate as the text. This is the whole
      security argument for not putting these on the public /media mount.
  test_resource_endpoint_refuses_to_create_an_image
      `ref` is a filename the serving endpoint reads from disk. It may only
      ever be GENERATED, never accepted from a caller.
  test_deleting_the_post_takes_the_screenshot_with_it
      a tombstone that still served its picture would have deleted the words
      and kept the evidence.

Every test here writes through `screenshots.SCREENSHOTS_DIR`, which
`conftest.screenshots_stay_in_tmp` redirects into tmp_path. Without that, a
suite run would litter the real artefact tree — see the fixture's docstring.
"""
import struct
import zlib

import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.models.collaboration import ChannelResource
from app.services import screenshots
from tests.conftest import auth_headers, create_user_via_api


def _png(width: int = 8, height: int = 8) -> bytes:
    """A real, decodable PNG built by hand.

    Not a bytes literal that merely starts with the magic number: the endpoint
    is allowed to grow a "can this be decoded" check, and a fake would then fail
    for a reason that has nothing to do with what each test is about.
    """
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    raw = b"".join(b"\x00" + b"\xff\x00\x00" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


async def _create_channel(client: AsyncClient, headers: dict, **body) -> dict:
    r = await client.post(
        "/api/v1/channels", headers=headers, json={"name": "S23X channel", **body}
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _post_screenshot(
    client: AsyncClient, headers: dict, channel_id: int, **fields
) -> tuple[int, dict]:
    data = {"body_md": "The bell overlaps the breadcrumb", **fields}
    r = await client.post(
        f"/api/v1/channels/{channel_id}/screenshot",
        headers=headers,
        data=data,
        files={"file": ("shot.png", _png(), "image/png")},
    )
    return r.status_code, (r.json() if r.headers.get("content-type", "").startswith("application/json") else {})


@pytest.fixture
async def db(session_factory):
    async with session_factory() as s:
        yield s


# ── The happy path ───────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_posting_a_screenshot_creates_one_post_and_one_image(
    client: AsyncClient, admin_user
):
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S23X bugs")

    status, body = await _post_screenshot(client, headers, channel["id"])
    assert status == 201, body

    assert body["post"]["body_md"].startswith("The bell overlaps the breadcrumb")
    assert body["resource"]["kind"] == "image"
    assert body["resource"]["post_id"] == body["post"]["id"]
    # Bare filename, never a path — that is the invariant the read side leans on.
    assert "/" not in body["resource"]["ref"] and "\\" not in body["resource"]["ref"]

    # And the bytes come back.
    r = await client.get(
        f"/api/v1/channels/{channel['id']}/images/{body['resource']['id']}", headers=headers
    )
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.content == _png()
    # See the endpoint: a cacheable response is keyed by URL and knows nothing
    # about who fetched it, so on a shared browser profile the next person gets
    # the bytes without the server being asked. Measured in the browser during
    # 23-X, where a token-less fetch answered 200 from cache and 401 with the
    # cache bypassed.
    assert r.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_context_line_is_appended_not_trusted_as_the_message(
    client: AsyncClient, admin_user
):
    """The client sends where it was; the server decides how that is rendered.

    It matters that the footer is DISTINCT from the reporter's words: a bug
    report is read by a person deciding what to reproduce, and "/finance · dark
    · 125%" is a fact about the capture, not a sentence someone wrote.
    """
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S23X context")

    status, body = await _post_screenshot(
        client, headers, channel["id"], context="/finance?status=open · dark · 125% · 1440×900"
    )
    assert status == 201
    text = body["post"]["body_md"]
    assert text.startswith("The bell overlaps the breadcrumb")
    # Inline code, because the stream escapes raw HTML: the first version of
    # this used `<sub>` and printed the tags verbatim in the channel.
    assert "`/finance?status=open · dark · 125% · 1440×900`" in text
    assert "<sub>" not in text


@pytest.mark.asyncio
async def test_a_route_with_an_underscore_survives_the_footer(
    client: AsyncClient, admin_user
):
    """Why backticks and not `_italics_`.

    An underscore in a path or query string would end the emphasis early and
    render half the line as prose. A backtick cannot occur in a URL, and the one
    place it could arrive from is the client, which is why it is stripped.
    """
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S23X underscore")
    _, body = await _post_screenshot(
        client, headers, channel["id"], context="/staff?tab=leave_balance ` dark"
    )
    text = body["post"]["body_md"]
    # The underscore is intact and the whole line sits inside one code span —
    # which is the property that matters. (The stripped backtick leaves the two
    # spaces that surrounded it; cosmetic, and only reachable by sending one
    # deliberately.)
    assert "leave_balance" in text
    assert text.rstrip().endswith("`") and text.count("`") == 2


@pytest.mark.asyncio
async def test_an_image_may_now_be_posted_without_words(client: AsyncClient, admin_user):
    """FB5 REVERSED this. It used to be a 422, and the reason was sound: this
    endpoint was the Report tool's sink, where a screenshot with no caption is
    a puzzle for whoever picks the bug up.

    Then a colleague took a screenshot with his own tool and found the channel
    composer would not take it at all ("der streams channel erlaubt gar keine
    medien"), so the composer now posts through here too — and in a
    CONVERSATION, an image after three lines of context is the message. The
    caption rule did not disappear, it moved to the surface it belongs to: the
    Report dialog still refuses to post without one, client-side.

    The endpoint keeps its other refusals (a non-image, an archived channel, a
    channel the caller is not in). This one was about editorial quality, not
    integrity, and editorial rules belong where the editing happens.
    """
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S23X wordless")
    status, body = await _post_screenshot(client, headers, channel["id"], body_md="   ")
    assert status == 201
    assert body["post"]["body_md"] == ""
    # The picture is what carries the message, so it still has to be there.
    assert body["resource"]["kind"] == "image"


@pytest.mark.asyncio
async def test_a_non_image_upload_is_refused(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S23X pdf")
    r = await client.post(
        f"/api/v1/channels/{channel['id']}/screenshot",
        headers=headers,
        data={"body_md": "here you go"},
        files={"file": ("invoice.pdf", b"%PDF-1.7 not an image", "application/pdf")},
    )
    assert r.status_code == 400
    assert "PNG" in r.json()["detail"]


# ── The channel boundary is the picture's boundary ───────────────────────────

@pytest.mark.asyncio
async def test_screenshot_of_a_private_channel_is_refused_to_a_non_member(
    client: AsyncClient, admin_user, tenants
):
    """The point of the whole design: a screenshot of this ERP can hold a bank
    field or a salary, so it is never on the public /media mount that avatars
    use. It is streamed by a route that resolves the channel first — which means
    a private channel's images are as private as its posts, through the same
    check rather than through a second one that could drift."""
    umber, _ = tenants
    owner = auth_headers(admin_user)
    channel = await _create_channel(client, owner, name="S23X private", is_private=True)
    status, body = await _post_screenshot(client, owner, channel["id"])
    assert status == 201

    await create_user_via_api(
        client, owner, umber.id, "s23x_outsider@example.com", tenant_ids=[umber.id]
    )
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "s23x_outsider@example.com", "password": "TestPass123"},
    )
    outsider = {"Authorization": f"Bearer {login.json()['access_token']}"}

    r = await client.get(
        f"/api/v1/channels/{channel['id']}/images/{body['resource']['id']}", headers=outsider
    )
    assert r.status_code == 403

    # And they cannot put one in either.
    status, _ = await _post_screenshot(client, outsider, channel["id"])
    assert status == 403


@pytest.mark.asyncio
async def test_screenshot_of_another_companys_channel_is_invisible(
    client: AsyncClient, admin_user, tenants
):
    """404, not 403 — a company channel the caller may not hold must be
    indistinguishable from one that does not exist (the module's own rule)."""
    umber, fern42 = tenants
    owner = auth_headers(admin_user)
    channel = await _create_channel(client, owner, name="S23X farm only", tenant_id=fern42.id)
    status, body = await _post_screenshot(client, owner, channel["id"])
    assert status == 201

    await create_user_via_api(
        client, owner, umber.id, "s23x_umber_only@example.com", tenant_ids=[umber.id]
    )
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "s23x_umber_only@example.com", "password": "TestPass123"},
    )
    limited = {"Authorization": f"Bearer {login.json()['access_token']}"}

    r = await client.get(
        f"/api/v1/channels/{channel['id']}/images/{body['resource']['id']}", headers=limited
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_an_image_id_from_another_channel_is_not_served(
    client: AsyncClient, admin_user
):
    """Both ids are checked against each other, not just the resource id."""
    headers = auth_headers(admin_user)
    a = await _create_channel(client, headers, name="S23X a")
    b = await _create_channel(client, headers, name="S23X b")
    _, body = await _post_screenshot(client, headers, a["id"])

    r = await client.get(
        f"/api/v1/channels/{b['id']}/images/{body['resource']['id']}", headers=headers
    )
    assert r.status_code == 404


# ── `ref` may only ever be generated ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_resource_endpoint_refuses_to_create_an_image(
    client: AsyncClient, admin_user
):
    """`ref` is what the serving endpoint turns into a filesystem read.

    Through this endpoint it would be caller-supplied. Refused outright rather
    than sanitised: there is no legitimate caller, so the honest answer is that
    the door does not exist. (`services/screenshots.py` re-applies `Path().name`
    on read as well; this is the first of the two barriers.)
    """
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S23X forge")
    r = await client.post(
        f"/api/v1/channels/{channel['id']}/resources",
        headers=headers,
        json={"kind": "image", "label": "totally normal", "ref": "../../../etc/passwd"},
    )
    assert r.status_code == 422
    assert "screenshot" in r.json()["detail"].lower()


@pytest.mark.asyncio
async def test_a_traversal_ref_written_directly_reads_nothing(
    client: AsyncClient, admin_user, db
):
    """The second barrier, measured with the first one bypassed.

    The row is inserted straight into the database — the shape a future bug, a
    migration or a careless script could produce. `screenshot_file` still
    resolves it inside the screenshots directory, so the read finds nothing.
    """
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S23X traversal")
    row = ChannelResource(
        channel_id=channel["id"],
        kind="image",
        label="forged",
        ref="../../../../etc/hostname",
        created_by_user_id=admin_user.id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)

    r = await client.get(
        f"/api/v1/channels/{channel['id']}/images/{row.id}", headers=headers
    )
    assert r.status_code == 404


# ── Lifecycle ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_deleting_the_post_takes_the_screenshot_with_it(
    client: AsyncClient, admin_user
):
    """A tombstone stops serving the body. The picture IS the body here, so
    deleting a post must not leave the evidence on screen."""
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S23X tombstone")
    _, body = await _post_screenshot(client, headers, channel["id"])

    r = await client.delete(
        f"/api/v1/channels/{channel['id']}/posts/{body['post']['id']}", headers=headers
    )
    assert r.status_code == 200
    assert r.json()["deleted"] is True

    r = await client.get(
        f"/api/v1/channels/{channel['id']}/images/{body['resource']['id']}", headers=headers
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_unpinning_an_image_deletes_the_file(client: AsyncClient, admin_user):
    """Otherwise every removed screenshot stays on disk unreachable, and the
    nightly artefact archive carries it forever."""
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S23X cleanup")
    _, body = await _post_screenshot(client, headers, channel["id"])

    on_disk = screenshots.screenshot_file(body["resource"]["ref"])
    assert on_disk is not None and on_disk.exists()

    r = await client.delete(
        f"/api/v1/channels/{channel['id']}/resources/{body['resource']['id']}",
        headers=headers,
    )
    assert r.status_code == 204
    assert not on_disk.exists()


@pytest.mark.asyncio
async def test_screenshot_does_not_mark_the_channel_unread_for_its_author(
    client: AsyncClient, admin_user
):
    """Posting is reading — the same rule `create_post` follows. A reporter
    whose own bug report lights up their own badge learns to ignore the badge."""
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S23X unread")
    await _post_screenshot(client, headers, channel["id"])

    r = await client.get("/api/v1/channels", headers=headers)
    mine = next(c for c in r.json() if c["id"] == channel["id"])
    assert mine["unread_count"] == 0


@pytest.mark.asyncio
async def test_an_archived_channel_takes_no_screenshots(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S23X archived")
    r = await client.put(
        f"/api/v1/channels/{channel['id']}",
        headers=headers,
        json={"archived": True},
    )
    assert r.status_code == 200
    status, _ = await _post_screenshot(client, headers, channel["id"])
    assert status == 409


@pytest.mark.asyncio
async def test_images_are_listed_as_resources_with_their_post(
    client: AsyncClient, admin_user, db
):
    """The stream renders them inline by matching `post_id` against this list,
    so the link has to be in the response, not only in the database."""
    headers = auth_headers(admin_user)
    channel = await _create_channel(client, headers, name="S23X listing")
    _, body = await _post_screenshot(client, headers, channel["id"])

    r = await client.get(f"/api/v1/channels/{channel['id']}/resources", headers=headers)
    assert r.status_code == 200
    images = [row for row in r.json() if row["kind"] == "image"]
    assert len(images) == 1
    assert images[0]["post_id"] == body["post"]["id"]

    stored = (
        await db.exec(select(ChannelResource).where(ChannelResource.id == images[0]["id"]))
    ).first()
    assert stored is not None and stored.kind == "image"
