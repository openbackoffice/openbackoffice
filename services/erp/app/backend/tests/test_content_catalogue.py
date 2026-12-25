"""SO-1 — der Post-Katalog, SO-2 Teil A — der Entwurf, Teil C — er geht raus.

The SO-2 gates are sections of their own at the foot of this file, each with its
own list: Teil A is T-D1…T-D12, Teil C is T-E1…T-E13. They live here rather than
in files of their own because they need the fixtures above — above all `wipe`,
which is what makes any count in any of the three halves mean something.

The gates this file holds:

  T-C1   the suite CANNOT reach Meta, X or WordPress, and `_safe_import` does
         not swallow the fixture that says so
  T-C2   one round posted to three channels becomes ONE item, grouped by shared
         image bytes rather than by clock
  T-C3   a text-only post stands alone — the grouping does not over-reach
  T-C4   a second run creates nothing and moves `checked_at` forward
  T-C5   a publication the channel stops returning is marked 'deleted', and only
         when that channel's fetch actually succeeded
  T-C6   the same photo on two channels becomes ONE asset
  T-C7   `/idea` material is identified by folder name; re-import creates nothing
  T-C8   bytes that do not carry their claimed signature are rejected
  T-C9   the OAuth 1.0a signature matches an INDEPENDENTLY computed value
  T-C10  tenant isolation on both list routes and by id
  T-C11  the module gate: without `marketing`, all four routes are 403
  T-C12  the pull job is registered with the scheduler
  T-C13  alt text arriving with the second copy of an asset is kept
  T-C14  the report distinguishes assets CREATED from assets REUSED
  T-C15  BOTH entry points say "not configured" — the manual one used to say
         "nothing new", which is a true-sounding sentence about a system that
         has never looked
  T-C16  the same photo from two CDNs is ONE asset and ONE round (SO-1-B: the
         first production import got 42 entries where ~13 rounds exist)
  T-C17  the perceptual threshold sits in the measured gap, and a flat image
         gets no perceptual hash at all
  T-C18  the LARGER re-encode replaces the smaller one, in place
  T-C19  the same photo a year later is NOT the same round
  T-C20  an unpublished article is a `draft` publication, not a `failed` one

**Its own company, wiped before each test** — the same reason `test_brevo_pull`
does it: the counts here only mean something against a known starting state, and
the session-scoped database carries rows from every other module's tests.

⚠️ **T-C9 is frozen against an outside oracle, not against this code.** The
expected signature was computed by `requests_oauthlib` on the box with the dummy
credentials below, so the test would catch a change in our implementation rather
than merely recording it. The same implementation was additionally proven live
against `GET /2/users/:id/tweets` (HTTP 200) before it was trusted.
"""
from datetime import datetime, timedelta
import io
import re
from typing import Optional

import httpx
import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlmodel import delete, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.models.content import (
    ContentAsset,
    ContentItem,
    ContentItemAsset,
    ContentPublication,
    ContentTag,
    ContentVoiceSpec,
)
from app.api.v1 import content as content_api
from app.models.tenant import Tenant
from app.services import (
    ai_client,
    content_ai,
    content_assets,
    content_import,
    content_sections,
    content_style_corpus,
)
from app.services.ai_provider import AiProviderConfig
from tests.conftest import auth_headers, create_user_via_api

TENANT_NAME = "content_catalogue_test"
OTHER_TENANT_NAME = "content_catalogue_other"


def png(seed: int, size: tuple[int, int] = (64, 64)) -> bytes:
    """A real PNG with real STRUCTURE, at any size, deterministic per seed.

    ⚠️ These used to be flat colour swatches, and SO-1-B is why they are not.
    A flat surface produces a difference hash of all zeros — every neighbour
    comparison comes out the same — so two unrelated plain images would sit at
    distance 0 and be folded into one another. `dhash()` now returns None for
    such a picture, but a fixture that cannot exercise the perceptual path at
    all is worse than useless here: it would go green while testing nothing.

    Built from an 8×8 grid of random-but-seeded grey values scaled up, so the
    SAME seed at a DIFFERENT size is the same motif — which is exactly the case
    the whole session exists for: Facebook returns 720×960 of the picture
    Instagram returns at 960×1280.
    """
    import random

    from PIL import Image

    rnd = random.Random(seed)
    base = Image.new("L", (8, 8))
    base.putdata([rnd.randrange(256) for _ in range(64)])
    buffer = io.BytesIO()
    base.resize(size, Image.LANCZOS).convert("RGB").save(buffer, format="PNG")
    return buffer.getvalue()


RED = png(1)
BLUE = png(2)
#: The same motif as RED, at the size another CDN would hand back.
RED_LARGE = png(1, (128, 128))

WHEN = datetime(2026, 8, 13, 15, 32)


def social(channel: str, external_id: str, *, text: str, media: list[str], minutes: int = 0):
    """One normalised record, the shape every fetcher returns."""
    return {
        "channel": channel,
        "kind": "social",
        "external_id": external_id,
        "permalink": f"https://example.invalid/{channel}/{external_id}",
        "text": text,
        "title": None,
        "published_at": WHEN + timedelta(minutes=minutes),
        "status": "published",
        "media": [{"url": f"https://example.invalid/img/{name}", "kind": "image", "alt": None}
                  for name in media],
    }


@pytest_asyncio.fixture
async def stub_fetch(monkeypatch):
    """Serve known bytes for the URLs the records above point at.

    Overrides the autouse guard on purpose — monkeypatch unwinds in reverse, so
    a test's own patch wins. That is the documented way to exercise the importer
    without leaving the suite.
    """
    bodies = {"red": RED, "blue": BLUE, "red-large": RED_LARGE}

    async def fake_fetch(url, *args, **kwargs):
        name = url.rsplit("/", 1)[-1]
        if name not in bodies:
            raise AssertionError(f"test asked for an unknown asset: {url}")
        return bodies[name], "image/png"

    monkeypatch.setattr(content_assets, "fetch", fake_fetch)
    return bodies


@pytest_asyncio.fixture
async def tenant_id(fixture_session: AsyncSession) -> int:
    tenant = (
        await fixture_session.exec(select(Tenant).where(Tenant.name == TENANT_NAME))
    ).first()
    if tenant is None:
        tenant = Tenant(name=TENANT_NAME, display_name="Content catalogue test")
        fixture_session.add(tenant)
        await fixture_session.commit()
        await fixture_session.refresh(tenant)
    return tenant.id


@pytest_asyncio.fixture
async def other_tenant_id(fixture_session: AsyncSession) -> int:
    tenant = (
        await fixture_session.exec(select(Tenant).where(Tenant.name == OTHER_TENANT_NAME))
    ).first()
    if tenant is None:
        tenant = Tenant(name=OTHER_TENANT_NAME, display_name="Content catalogue other")
        fixture_session.add(tenant)
        await fixture_session.commit()
        await fixture_session.refresh(tenant)
    return tenant.id


@pytest_asyncio.fixture(autouse=True)
async def wipe(fixture_session: AsyncSession, tenant_id: int, other_tenant_id: int):
    """Empty catalogue before every test, children first."""
    for tid in (tenant_id, other_tenant_id):
        items = (
            await fixture_session.exec(
                select(ContentItem.id).where(ContentItem.tenant_id == tid)
            )
        ).all()
        if items:
            await fixture_session.exec(
                delete(ContentItemAsset).where(ContentItemAsset.item_id.in_(items))
            )
            await fixture_session.exec(
                delete(ContentPublication).where(ContentPublication.item_id.in_(items))
            )
        await fixture_session.exec(delete(ContentItem).where(ContentItem.tenant_id == tid))
        await fixture_session.exec(delete(ContentAsset).where(ContentAsset.tenant_id == tid))
        # SO-2 Teil D. The approved tags are per company and a test that adds
        # one would otherwise hand it to the next test, which then counts wrong
        # — the same reason everything above is wiped.
        await fixture_session.exec(delete(ContentTag).where(ContentTag.tenant_id == tid))
        # BLOG-2. ⚠️ The voice specification is append-only, so a test that
        # saves one leaves a row that is not just noise for the next test but
        # changes its OUTCOME: "this company has no voice yet" is a refusal, and
        # a leftover version turns that gate green for the wrong reason.
        await fixture_session.exec(
            delete(ContentVoiceSpec).where(ContentVoiceSpec.tenant_id == tid)
        )
    await fixture_session.commit()
    yield
    # ⚠️ **Hand the shared session back with NO transaction open** (SO-2 Teil A).
    #
    # `fixture_session` is session-scoped. A test whose last act is a READ leaves
    # a transaction dangling on it, and the session-scoped teardown then has to
    # unwind that — at which point a loop mismatch between the engine and
    # pytest-asyncio's finalizer surfaces as `got Future attached to a different
    # loop`, reported as an ERROR against whichever test happened to be last.
    #
    # SO-1's tests all end with an HTTP call, so none of them ever reached it.
    # The draft gates below verify against the database afterwards, which is the
    # right thing for them to do — so the fixture takes the responsibility
    # rather than each of them remembering to.
    #
    # ⚠️ **`commit()` and NOT `rollback()`, and the difference is not cosmetic.**
    # `session_factory` sets `expire_on_commit=False`, so a commit closes the
    # transaction and expires nothing. A rollback expires the whole identity map
    # unconditionally — including the session-scoped `admin_user` — and the next
    # `auth_headers(admin_user)` then attempts a lazy load on an async session
    # from sync context. Tried it: seven SO-1 tests went red, none of them the
    # one at fault.
    await fixture_session.commit()


# ── T-C1 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_suite_cannot_reach_the_real_apis(
    fixture_session: AsyncSession, monkeypatch, tenant_id: int
):
    """T-C1: the guard fires, and the importer's error handling does not eat it.

    Both halves matter. A guard that a caller's `except Exception` swallows is
    not a guard — the suite would go green while authenticating against the real
    Fern42 page with a token that can post to it.
    """
    monkeypatch.setattr(settings, "content_facebook_token", "x")
    monkeypatch.setattr(settings, "content_facebook_page_id", "1")
    monkeypatch.setattr(settings, "content_tenant_key", TENANT_NAME)

    with pytest.raises(AssertionError, match="real content API"):
        await content_import.run_with_session(fixture_session, include_idea=False)


# ── T-C2 / T-C3 / T-C6 ───────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_one_round_on_three_channels_becomes_one_item(
    fixture_session: AsyncSession, tenant_id: int, stub_fetch
):
    """T-C2 + T-C6: grouped by image bytes, and the shared photo stored once.

    This is the shape SO-0 measured on 2026-08-13: Facebook, Instagram and X
    within two minutes of each other, same photo, different wording for X.
    """
    records = [
        social("facebook", "fb-1", text="The team at Fern42 is complete.", media=["red"]),
        social("instagram", "ig-1", text="The team at Fern42 is complete. #Fern42",
               media=["red"], minutes=1),
        social("x", "x-1", text="Team's complete. Sabrina arrived.", media=["red"], minutes=2),
    ]
    report = await content_import.apply_records(fixture_session, tenant_id, records)

    assert report["items_created"] == 1, report
    assert report["publications_created"] == 3, report

    items = (
        await fixture_session.exec(
            select(ContentItem).where(ContentItem.tenant_id == tenant_id)
        )
    ).all()
    assert len(items) == 1

    assets = (
        await fixture_session.exec(
            select(ContentAsset).where(ContentAsset.tenant_id == tenant_id)
        )
    ).all()
    assert len(assets) == 1, "the same photo on three channels is ONE catalogue entry"

    pubs = (
        await fixture_session.exec(
            select(ContentPublication).where(ContentPublication.item_id == items[0].id)
        )
    ).all()
    assert {p.channel for p in pubs} == {"facebook", "instagram", "x"}
    # The per-channel text is kept apart — X reads differently and both are true.
    assert {p.text for p in pubs} != {records[0]["text"]}


@pytest.mark.asyncio
async def test_a_text_only_post_stands_alone(
    fixture_session: AsyncSession, tenant_id: int, stub_fetch
):
    """T-C3: no shared bytes, no grouping — the reply to @elonmusk was its own thing."""
    records = [
        social("facebook", "fb-2", text="A photo post", media=["red"]),
        social("x", "x-2", text="@elonmusk South Africa, please", media=[], minutes=3),
        social("x", "x-3", text="Another photo", media=["blue"], minutes=4),
    ]
    report = await content_import.apply_records(fixture_session, tenant_id, records)
    assert report["items_created"] == 3, report


# ── T-C4 / T-C5 ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_second_run_creates_nothing(
    fixture_session: AsyncSession, tenant_id: int, stub_fetch
):
    """T-C4: idempotent through `UNIQUE (channel, external_id)`, and `checked_at` moves."""
    records = [social("facebook", "fb-3", text="Once", media=["red"])]
    await content_import.apply_records(fixture_session, tenant_id, records)

    first = (
        await fixture_session.exec(
            select(ContentPublication).where(ContentPublication.external_id == "fb-3")
        )
    ).first()
    seen_before = first.checked_at

    second = await content_import.apply_records(fixture_session, tenant_id, records)
    assert second["items_created"] == 0
    assert second["publications_created"] == 0
    assert second["publications_seen"] == 1

    await fixture_session.refresh(first)
    assert first.checked_at >= seen_before


@pytest.mark.asyncio
async def test_a_vanished_post_is_recorded_as_deleted(
    fixture_session: AsyncSession, tenant_id: int, stub_fetch
):
    """T-C5: the SO-0 finding, turned into a mechanism.

    Eight published posts had disappeared and nothing had noticed. Here the
    channel stops returning one, and the row stops claiming it is live.
    """
    await content_import.apply_records(
        fixture_session,
        tenant_id,
        [
            social("facebook", "fb-4", text="Still there", media=["red"]),
            social("facebook", "fb-5", text="Removed later", media=["blue"], minutes=5),
        ],
    )

    gone = await content_import._mark_missing_as_deleted(
        fixture_session, "facebook", {"fb-4"}
    )
    await fixture_session.commit()
    assert gone == 1

    rows = {
        p.external_id: p.status
        for p in (
            await fixture_session.exec(
                select(ContentPublication).where(ContentPublication.channel == "facebook")
            )
        ).all()
    }
    assert rows["fb-4"] == "published"
    assert rows["fb-5"] == "deleted"


@pytest.mark.asyncio
async def test_a_failed_fetch_never_marks_anything_deleted(
    fixture_session: AsyncSession, tenant_id: int, monkeypatch, stub_fetch
):
    """T-C5, second half: absence is only evidence when the listing was trustworthy.

    Without this the first Meta outage would bury the entire history under
    `status='deleted'` — a far worse error than missing a deletion, because it
    rewrites what the catalogue says about the past.
    """
    await content_import.apply_records(
        fixture_session, tenant_id, [social("facebook", "fb-6", text="Live", media=["red"])]
    )
    monkeypatch.setattr(settings, "content_tenant_key", TENANT_NAME)
    # Configured, or `_safe_import` stops at its own guard before ever reaching
    # the fetchers this test is about (see T-C15).
    monkeypatch.setattr(settings, "content_facebook_token", "x")
    monkeypatch.setattr(settings, "content_facebook_page_id", "1")

    async def boom():
        raise content_import.ContentImportError("Meta is down")

    monkeypatch.setattr(content_import, "fetch_facebook", boom)
    monkeypatch.setattr(content_import, "fetch_instagram", lambda: _empty())
    monkeypatch.setattr(content_import, "fetch_x", lambda: _empty())
    monkeypatch.setattr(content_import, "fetch_website", lambda config: _empty())

    report = await content_import.run_with_session(fixture_session, include_idea=False)
    assert "facebook" in report["errors"]
    assert report["deleted"] == {}

    row = (
        await fixture_session.exec(
            select(ContentPublication).where(ContentPublication.external_id == "fb-6")
        )
    ).first()
    assert row.status == "published"


async def _empty() -> list[dict]:
    return []


# ── T-C13 ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_alt_text_from_the_second_copy_is_kept(
    fixture_session: AsyncSession, tenant_id: int, stub_fetch
):
    """T-C13: Meta returns no alt text, `/idea` has one. Whoever brings it, it stays.

    Without this the order of the sources would silently decide whether the
    catalogue is searchable.
    """
    await content_import.apply_records(
        fixture_session, tenant_id, [social("facebook", "fb-7", text="No alt", media=["red"])]
    )
    record = social("instagram", "ig-7", text="With alt", media=["red"], minutes=1)
    record["media"][0]["alt"] = "Sunset over the valley"
    await content_import.apply_records(fixture_session, tenant_id, [record])

    assets = (
        await fixture_session.exec(
            select(ContentAsset).where(ContentAsset.tenant_id == tenant_id)
        )
    ).all()
    assert len(assets) == 1
    assert assets[0].alt_text == "Sunset over the valley"


# ── T-C14 ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_report_does_not_invent_files(
    fixture_session: AsyncSession, tenant_id: int, stub_fetch
):
    """T-C14: `assets_created` counts files WRITTEN, never files found again.

    Caught by reading the report rather than by a failing test: the first
    version counted every asset the importer got back, so a round whose photo
    was already in the catalogue reported new files that were never written —
    and that count is what the screen puts in a toast. One shared photo across
    three channels is one create and two reuses, not three creates.
    """
    report = await content_import.apply_records(
        fixture_session,
        tenant_id,
        [
            social("facebook", "fb-9", text="One", media=["red"]),
            social("instagram", "ig-9", text="Two", media=["red"], minutes=1),
            social("x", "x-9", text="Three", media=["red"], minutes=2),
        ],
    )
    assert report["assets_created"] == 1, report
    assert report["assets_reused"] == 2, report

    assets = (
        await fixture_session.exec(
            select(ContentAsset).where(ContentAsset.tenant_id == tenant_id)
        )
    ).all()
    assert len(assets) == report["assets_created"], "the count must match the table"


# ── T-C16 bis T-C20: der SO-1-B-Fix ──────────────────────────────────────────

def test_the_phash_threshold_sits_in_the_measured_gap():
    """T-C17: the constant is read off real data, and the shape is frozen here.

    Across all 8 778 pairs of the 133 images the first production import stored,
    the Hamming distances fell into two clumps with an empty gap: 0–8 (85 pairs,
    the same photo re-encoded by another CDN), NOTHING at 9, 10 or 11, then 12
    upwards. A later edit that "rounds it up to 10" would be moving a measured
    boundary on a hunch, and this test is what makes that visible.
    """
    assert content_assets.PHASH_MAX_DISTANCE == 8

    same = content_assets.dhash(RED)
    resized = content_assets.dhash(RED_LARGE)
    other = content_assets.dhash(BLUE)
    assert same and resized and other

    # The case the session exists for: one motif, two sizes.
    assert content_assets.phash_distance(same, resized) <= 8
    assert content_assets.looks_like(same, resized)
    # And the case that must NOT collapse.
    assert content_assets.phash_distance(same, other) > 8
    assert not content_assets.looks_like(same, other)


def test_a_flat_image_gets_no_perceptual_hash():
    """T-C17, second half: no structure, no claim.

    A plain surface hashes to all zeros because every neighbour comparison comes
    out the same, so two unrelated colour swatches would sit at distance 0. That
    is not a near-miss, it is the algorithm having nothing to say — and the
    honest answer is None, which sends the file down the exact-match path.
    """
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), (200, 40, 40)).save(buffer, format="PNG")
    assert content_assets.dhash(buffer.getvalue()) is None


@pytest.mark.asyncio
async def test_the_same_photo_from_two_cdns_is_one_asset(
    fixture_session: AsyncSession, tenant_id: int, stub_fetch
):
    """T-C16: the fix. This is what the first production import got wrong.

    SO-1 grouped on `sha256`, which is right for the upload side (the bot sends
    identical bytes to all three channels) and false for the read-back side,
    the only one this catalogue ever sees. Measured on 2026-08-13: the same four
    photos came back as 720×960 from Facebook, 960×1280 from Instagram and
    900×1200 from X — three hashes, one picture. Result: 42 entries where ~13
    rounds exist, and 133 files for ~48 photos.
    """
    records = [
        social("facebook", "fb-cdn-1", text="From Facebook", media=["red"]),
        social("instagram", "ig-cdn-1", text="From Instagram", media=["red-large"], minutes=1),
    ]
    report = await content_import.apply_records(fixture_session, tenant_id, records)

    assets = (
        await fixture_session.exec(
            select(ContentAsset).where(ContentAsset.tenant_id == tenant_id)
        )
    ).all()
    assert len(assets) == 1, "one photo, whatever each CDN re-encoded it to"
    assert report["assets_created"] == 1 and report["assets_reused"] == 1

    items = (
        await fixture_session.exec(
            select(ContentItem).where(ContentItem.tenant_id == tenant_id)
        )
    ).all()
    assert len(items) == 1, "and therefore ONE round, not two"


@pytest.mark.asyncio
async def test_the_larger_copy_wins(
    fixture_session: AsyncSession, tenant_id: int, stub_fetch
):
    """T-C18: the catalogue keeps the best copy, because reuse is the point.

    A 720×960 Facebook derivative is a poor thing to reach for when a 960×1280
    one came back a minute later. The row and its links survive; only the file
    and its measurements change.
    """
    await content_import.apply_records(
        fixture_session, tenant_id,
        [social("facebook", "fb-big-1", text="small first", media=["red"])],
    )
    small = (
        await fixture_session.exec(
            select(ContentAsset).where(ContentAsset.tenant_id == tenant_id)
        )
    ).first()
    assert small.width == 64
    small_ref = small.ref

    await content_import.apply_records(
        fixture_session, tenant_id,
        [social("instagram", "ig-big-1", text="large second", media=["red-large"], minutes=1)],
    )
    await fixture_session.refresh(small)
    assert small.width == 128, "the bigger re-encode replaced the file in place"
    assert content_assets.path_for(small.ref).exists()
    # And the smaller file it replaced is gone — after the commit, not before.
    assert not content_assets.path_for(small_ref).exists()


def _files_on_disk() -> list[str]:
    folder = content_assets.CONTENT_DIR
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


@pytest.mark.asyncio
async def test_a_failed_import_leaves_no_file_behind(
    session_factory, fixture_session: AsyncSession, tenant_id: int, stub_fetch, monkeypatch
):
    """CONTENT-ORPHANS: what filled production with 27 copies of one video.

    On 24./25.10.2026 the hourly import wrote an 18 MB video, then the INSERT
    failed (`origin_url` over 1000 characters), the run rolled back and the
    file stayed — every hour, 491 MB in the nightly backup before anyone
    looked. The failure here is the same one: a value too long for its column,
    raised by Postgres at the flush, after the file is on disk.
    """
    monkeypatch.setattr(content_import, "origin_url_of", lambda url: "x" * 2000)
    async with session_factory() as session:
        with pytest.raises(Exception, match="too long"):
            await content_import.apply_records(
                session, tenant_id,
                [social("instagram", "ig-orphan-1", text="never lands", media=["blue"])],
            )
        await session.rollback()

    assert _files_on_disk() == [], "the rolled-back run removed the file it wrote"
    rows = (
        await fixture_session.exec(
            select(ContentAsset).where(ContentAsset.tenant_id == tenant_id)
        )
    ).all()
    assert rows == []


@pytest.mark.asyncio
async def test_a_rolled_back_twin_keeps_its_old_file(
    session_factory, fixture_session: AsyncSession, tenant_id: int, stub_fetch, monkeypatch
):
    """The other half of the same hole: the twin branch deleted the OLD file
    before the commit. If the run then failed, the rollback put the old ref
    back into the row — pointing at a file that no longer existed."""
    await content_import.apply_records(
        fixture_session, tenant_id,
        [social("facebook", "fb-twin-rb-1", text="small first", media=["red"])],
    )
    small = (
        await fixture_session.exec(
            select(ContentAsset).where(ContentAsset.tenant_id == tenant_id)
        )
    ).one()
    small_ref = small.ref
    assert _files_on_disk() == [small_ref]

    # One run: the larger twin replaces the file in the row, then a second,
    # new picture fails at the INSERT and the whole run rolls back.
    monkeypatch.setattr(content_import, "origin_url_of", lambda url: "x" * 2000)
    async with session_factory() as session:
        with pytest.raises(Exception, match="too long"):
            await content_import.apply_records(
                session, tenant_id,
                [
                    social("instagram", "ig-twin-rb-1", text="large", media=["red-large"], minutes=1),
                    social("instagram", "ig-twin-rb-2", text="new", media=["blue"], minutes=2),
                ],
            )
        await session.rollback()

    await fixture_session.refresh(small)
    assert small.ref == small_ref, "the rollback restored the old ref"
    assert _files_on_disk() == [small_ref], (
        "the old file is still there for it, and the two new files are gone"
    )


@pytest.mark.asyncio
async def test_a_failed_upload_leaves_no_file_behind(
    client: AsyncClient, admin_user, tenant_id: int, monkeypatch
):
    """The upload route had the same order: file first, commit second. A failed
    INSERT — two identical uploads racing into `uq_content_asset_sha`, say —
    left the loser's file with no row. Forced here with a MIME longer than its
    column, written by the real `store_bytes` and refused by Postgres."""
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_orphan_upload@example.com",
    )
    real_store = content_assets.store_bytes

    def store_then_break(data, mime, *, files):
        stored = real_store(data, mime, files=files)
        assert _files_on_disk() == [stored["ref"]], "the file really was written"
        return {**stored, "mime": "image/" + "x" * 100}

    monkeypatch.setattr(content_assets, "store_bytes", store_then_break)
    with pytest.raises(Exception, match="too long"):
        await client.post(
            "/api/v1/content/assets",
            headers=headers,
            files={"file": ("orphan.png", BLUE, "image/png")},
        )
    assert _files_on_disk() == []


@pytest.mark.asyncio
async def test_a_successful_upload_keeps_its_file(
    client: AsyncClient, admin_user, tenant_id: int
):
    """The success half, which the failure tests cannot see: a route that
    commits the session some other way than `files.commit` leaves the block
    "uncommitted" and deletes the file it just stored under a live row."""
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_orphan_upload_ok@example.com",
    )
    response = await client.post(
        "/api/v1/content/assets",
        headers=headers,
        files={"file": ("kept.png", BLUE, "image/png")},
    )
    assert response.status_code == 201, response.text
    assert len(_files_on_disk()) == 1
    assert content_assets.path_for(_files_on_disk()[0]).stat().st_size > 0


def test_a_file_transaction_left_without_commit_removes_its_files(tmp_path):
    """The rule in one place: leaving the block without `commit` — an early
    return, a cancelled job — counts as a rollback."""
    with content_assets.FileTransaction() as files:
        stored = content_assets.store_bytes(RED, "image/png", files=files)
        assert content_assets.path_for(stored["ref"]).exists()
    assert not content_assets.path_for(stored["ref"]).exists()


@pytest.mark.asyncio
async def test_the_same_photo_next_year_is_not_the_same_round(
    fixture_session: AsyncSession, tenant_id: int, stub_fetch
):
    """T-C19: the window, and why the asset signal alone is not enough.

    Without it, reposting a picture next summer folds that post into last year's
    round — the grouping would get *stronger* over time and quietly wrong. The
    bound is measured: a round's channels answered within 3 minutes, and the
    rounds of 2026-06-23 sat 17 to 29 minutes apart.
    """
    await content_import.apply_records(
        fixture_session, tenant_id,
        [social("facebook", "fb-year-1", text="First time", media=["red"])],
    )
    later = social("instagram", "ig-year-1", text="A year later", media=["red-large"])
    later["published_at"] = WHEN + timedelta(days=365)
    await content_import.apply_records(fixture_session, tenant_id, [later])

    items = (
        await fixture_session.exec(
            select(ContentItem).where(ContentItem.tenant_id == tenant_id)
        )
    ).all()
    assert len(items) == 2, "same photo, different occasion"

    assets = (
        await fixture_session.exec(
            select(ContentAsset).where(ContentAsset.tenant_id == tenant_id)
        )
    ).all()
    assert len(assets) == 1, "but still only one copy of the picture"


@pytest.mark.asyncio
async def test_an_unpublished_article_is_a_draft_not_a_failure(
    fixture_session: AsyncSession, tenant_id: int, stub_fetch
):
    """T-C20: SO-1 filed the operator’s unpublished WordPress article as `failed`.

    Everything that was not published mapped onto `failed`, so the first
    production import claimed a broken publication where there was simply an
    article nobody had published yet. In a catalogue whose job is to answer "did
    that go out?", "it broke" is the wrong answer.
    """
    record = social("wordpress", "wp-draft-1", text="Not out yet", media=[])
    record.update(kind="blog", title="Fern42: Team finally complete", status="draft")
    await content_import.apply_records(fixture_session, tenant_id, [record])

    pub = (
        await fixture_session.exec(
            select(ContentPublication).where(
                ContentPublication.external_id == "wp-draft-1"
            )
        )
    ).first()
    assert pub.status == "draft"


# ── T-C7 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_idea_material_is_identified_by_folder(
    fixture_session: AsyncSession, tenant_id: int, tmp_path
):
    """T-C7: never published, so no external id — the folder name is the key."""
    folder = tmp_path / "2026-08-15_ruperts-birthday-party"
    folder.mkdir()
    (folder / "meta.md").write_text(
        "---\ndate: 2026-08-15\nsource: telegram\n---\n\n# Caption\n\n"
        "Ruperts Birthday Party with Friends and Neighbors\n",
        encoding="utf-8",
    )
    (folder / "images.json").write_text(
        '{"a.png": {"alt": "Friends on the lawn", "ocr_excerpt": ""}}', encoding="utf-8"
    )
    (folder / "a.png").write_bytes(RED)
    (tmp_path / "_stil-refs").mkdir()

    records = content_import.read_idea_items(str(tmp_path))
    assert len(records) == 1, "the underscore folder holds voice anchors, not material"
    assert records[0]["source_key"] == folder.name
    assert "Ruperts Birthday Party" in records[0]["text"]
    assert records[0]["media"][0]["alt"] == "Friends on the lawn"

    first = await content_import.apply_records(fixture_session, tenant_id, records)
    assert first["items_created"] == 1
    second = await content_import.apply_records(fixture_session, tenant_id, records)
    assert second["items_created"] == 0


@pytest.mark.asyncio
async def test_a_missing_idea_directory_is_not_an_error():
    """T-C7, second half: in dev the knowledge mount has no `blog-inbox` at all."""
    assert content_import.read_idea_items("/nonexistent/blog-inbox") == []


# ── T-C8 ─────────────────────────────────────────────────────────────────────

def test_bytes_must_carry_the_signature_they_claim():
    """T-C8: the control `uploads.py` calls SEC-A-10, applied to this store too.

    These files are served from an UNAUTHENTICATED mount on the application's own
    origin, so "the uploader said it was a PNG" is not a check.
    """
    with pytest.raises(content_assets.AssetRejected, match="signature"):
        content_assets.store_bytes(b"<html><script>alert(1)</script></html>", "image/png", files=content_assets.FileTransaction())
    with pytest.raises(content_assets.AssetRejected, match="unsupported"):
        content_assets.store_bytes(RED, "application/pdf", files=content_assets.FileTransaction())
    with pytest.raises(content_assets.AssetRejected, match="empty"):
        content_assets.store_bytes(b"", "image/png", files=content_assets.FileTransaction())

    stored = content_assets.store_bytes(RED, "image/png", files=content_assets.FileTransaction())
    assert stored["kind"] == "image"
    assert stored["width"] == 64 and stored["height"] == 64
    assert stored["ref"].endswith(".png") and "/" not in stored["ref"]
    # And the perceptual hash comes with it, since SO-1-B — sixteen hex digits.
    assert stored["phash"] and len(stored["phash"]) == 16


def test_a_video_over_the_cap_is_rejected():
    """T-C8, video half: the cap exists because /app/data is tarred every night."""
    oversized = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * (content_assets.MAX_VIDEO_BYTES + 1)
    with pytest.raises(content_assets.AssetRejected, match="cap is"):
        content_assets.store_bytes(oversized, "video/mp4", files=content_assets.FileTransaction())


# ── T-C9 ─────────────────────────────────────────────────────────────────────

def test_oauth1_signature_matches_an_independent_oracle(monkeypatch):
    """T-C9: frozen against `requests_oauthlib`, not against our own output.

    The expected value was computed on the box by the reference library with the
    dummy credentials below. A drift in our percent-encoding or parameter
    ordering changes it; a snapshot of our own behaviour would not have caught
    that, which is the whole point.
    """
    monkeypatch.setattr(settings, "content_x_api_key", "test-consumer-key")
    monkeypatch.setattr(settings, "content_x_api_secret", "test-consumer-secret")
    monkeypatch.setattr(settings, "content_x_access_token", "test-access-token")
    monkeypatch.setattr(settings, "content_x_access_secret", "test-access-secret")

    header = content_import.oauth1_header(
        "GET",
        "https://api.twitter.com/2/users/1000000000000000001/tweets",
        {
            "max_results": "100",
            "tweet.fields": "created_at,text,attachments",
            "expansions": "attachments.media_keys",
            "media.fields": "url,type,variants,alt_text",
        },
        nonce="0123456789abcdef0123456789abcdef",
        timestamp="1750000000",
    )
    assert 'oauth_signature="wUD4p9Aiq8Iy%2F%2BwWOlJfIzU0F%2Bo%3D"' in header
    assert 'oauth_signature_method="HMAC-SHA1"' in header
    assert 'oauth_version="1.0"' in header


def test_percent_encoding_covers_the_reserved_characters():
    """T-C9, second half: `/` and `~` are where a hand-rolled signer usually breaks.

    `urllib.parse.quote` leaves `/` alone by default, and RFC 5849 requires it
    encoded. `~` is the opposite trap — it is unreserved and must NOT be.
    """
    assert content_import._quote("a/b") == "a%2Fb"
    assert content_import._quote("a~b") == "a~b"
    assert content_import._quote("a b") == "a%20b"
    assert content_import._quote("a+b") == "a%2Bb"


# ── T-C10 / T-C11 ────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_catalogue_is_tenant_isolated(
    client: AsyncClient, fixture_session: AsyncSession, admin_user,
    tenant_id: int, other_tenant_id: int, stub_fetch,
):
    """T-C10: the mandatory isolation gate — another company's rows are invisible."""
    await content_import.apply_records(
        fixture_session, tenant_id, [social("facebook", "fb-8", text="Mine", media=["red"])]
    )
    await content_import.apply_records(
        fixture_session, other_tenant_id,
        [social("instagram", "ig-8", text="Theirs", media=["blue"])],
    )
    foreign = (
        await fixture_session.exec(
            select(ContentItem).where(ContentItem.tenant_id == other_tenant_id)
        )
    ).first()

    user = await create_user_via_api(
        client, auth_headers(admin_user), tenant_id,
        email="content_scoped@example.com", full_access=False,
    )
    perms = await client.put(
        f"/api/v1/users/{user['id']}/permissions",
        headers=auth_headers(admin_user),
        json={"modules": {"marketing": "manage"}, "tenant_ids": [tenant_id]},
    )
    assert perms.status_code == 200, perms.text

    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "content_scoped@example.com", "password": "TestPass123"},
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    listed = await client.get("/api/v1/content/items", headers=headers)
    assert listed.status_code == 200, listed.text
    bodies = {item["body"] for item in listed.json()["items"]}
    assert "Mine" in bodies
    assert "Theirs" not in bodies

    assets = await client.get("/api/v1/content/assets", headers=headers)
    assert assets.status_code == 200
    assert assets.json()["total"] == 1

    # And by id: "exists but not yours" is itself information, so 404 not 403.
    denied = await client.get(f"/api/v1/content/items/{foreign.id}", headers=headers)
    assert denied.status_code == 404


@pytest.mark.asyncio
async def test_every_route_is_behind_the_module_gate(
    client: AsyncClient, admin_user, tenant_id: int
):
    """T-C11: hiding the sidebar is not a permission — each route answers 403 itself."""
    user = await create_user_via_api(
        client, auth_headers(admin_user), tenant_id,
        email="content_nomodule@example.com", full_access=False,
    )
    granted = await client.put(
        f"/api/v1/users/{user['id']}/permissions",
        headers=auth_headers(admin_user),
        json={"modules": {"contacts": "manage"}, "tenant_ids": [tenant_id]},
    )
    assert granted.status_code == 200, granted.text

    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "content_nomodule@example.com", "password": "TestPass123"},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    for method, path in (
        ("get", "/api/v1/content/items"),
        ("get", "/api/v1/content/items/1"),
        ("get", "/api/v1/content/assets"),
        ("post", "/api/v1/content/pull"),
    ):
        response = await getattr(client, method)(path, headers=headers)
        assert response.status_code == 403, f"{method.upper()} {path} -> {response.status_code}"


@pytest.mark.asyncio
async def test_reading_needs_view_but_the_pull_needs_manage(
    client: AsyncClient, admin_user, tenant_id: int
):
    """T-C11, second half: the level falls out of the method, so prove both sides."""
    user = await create_user_via_api(
        client, auth_headers(admin_user), tenant_id,
        email="content_viewonly@example.com", full_access=False,
    )
    granted = await client.put(
        f"/api/v1/users/{user['id']}/permissions",
        headers=auth_headers(admin_user),
        json={"modules": {"marketing": "view"}, "tenant_ids": [tenant_id]},
    )
    assert granted.status_code == 200, granted.text

    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "content_viewonly@example.com", "password": "TestPass123"},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    assert (await client.get("/api/v1/content/items", headers=headers)).status_code == 200
    assert (await client.post("/api/v1/content/pull", headers=headers)).status_code == 403


# ── T-C12 ────────────────────────────────────────────────────────────────────

def test_the_pull_job_is_registered():
    """T-C12: `register_jobs` is only reached through lifespan, which tests never run.

    Same hole `test_b13_the_newsletter_job_is_registered` closes: without this
    the whole feature could be dead in production while every other gate here
    stayed green, because nothing would ever call it.
    """
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    from app.main import register_jobs

    scheduler = AsyncIOScheduler()
    register_jobs(scheduler)
    job = scheduler.get_job("content_pull")
    assert job is not None, [j.id for j in scheduler.get_jobs()]


@pytest.mark.asyncio
async def test_both_entry_points_report_not_configured(
    fixture_session: AsyncSession, monkeypatch, tenant_id: int
):
    """T-C15: the manual trigger must not answer "nothing new" (feedback round).

    Found by the operator pressing "Collect now" in dev. The check lived only in the
    scheduler entry point, so `run_with_session` walked straight past it: each
    fetcher returned an empty list because each checks its own credentials, the
    counts came back zero, and the screen said "Nothing new."

    ⚠️ That is the failure this module's own comments warn about, in the half
    nobody had tested. On production the credentials are still a Handgriff, so
    "Nothing new" reads as "the channels have nothing to give" — a sentence that
    sounds true about a system that has never once looked.
    """
    for key in ("content_facebook_token", "content_facebook_page_id",
                "content_x_api_key"):
        monkeypatch.setattr(settings, key, "")

    assert await content_import.run_content_pull_tick() == {"skipped": "not configured"}
    assert await content_import.run_with_session(
        fixture_session, include_idea=False
    ) == {"skipped": "not configured"}


@pytest.mark.asyncio
async def test_the_job_no_ops_while_nothing_is_configured(monkeypatch):
    """T-C12, second half: on production the credentials are still a Handgriff.

    A job that raised, or that never registered, would turn "not set up yet" into
    either noise every hour or a feature that stays dead until the next restart
    after the keys arrive. Session 18 named that failure; this is the answer to it.
    """
    monkeypatch.setattr(settings, "content_facebook_token", "")
    monkeypatch.setattr(settings, "content_facebook_page_id", "")
    monkeypatch.setattr(settings, "content_x_api_key", "")

    assert await content_import.run_content_pull_tick() == {"skipped": "not configured"}


# ═════════════════════════════════════════════════════════════════════════════
# Session SO-2 Teil A — the draft half.
#
# The gates this section holds:
#
#   T-D1  a draft — planned AND unplanned — stays out of "what went out", and
#         the entries that DID go out keep their order
#   T-D2  a draft planned for Facebook does not answer `?channel=facebook` in
#         the published view, but does in the draft view
#   T-D3  tenant isolation on every new route, including the two that reach
#         `content_publications` — a table with no `tenant_id` of its own
#   T-D4  an entry the importer owns answers 409, with a reason
#   T-D5  a plan in the past is 422; an unknown channel is 422, not 500
#   T-D6  the module gate, both levels — no `marketing` at all, and view-only
#   T-D7  scheduling twice leaves ONE row per channel, and a third call with a
#         different list REPLACES the set rather than adding to it
#   T-D8  the timezone convention, both directions, against stated numbers
#   T-D9  deleting a draft with planned rows is a 204 and leaves no orphans
#   T-D10 upload: bytes that are not what they claim are refused, the same file
#         twice is one row, and another company's library is unreachable
#   T-D11 assets attach to a draft in order, and position 0 is the preview
#
# ⚠️ These build their drafts through the ROUTES where the route is the subject,
# and directly in the database where the reading behaviour is (T-D1, T-D2). The
# second kind is not laziness: what those two measure is what a reader does with
# a row that exists, and going through the writer would make the test depend on
# two things at once.
# ═════════════════════════════════════════════════════════════════════════════


async def _drafting_headers(
    client: AsyncClient, admin_user, tenant_id: int, email: str, level: str = "manage"
) -> dict:
    """A user whose ACTIVE company is the catalogue's, with `marketing` at `level`.

    ⚠️ It cannot be `admin_user`: that fixture's `default_tenant_id` is Umber,
    and every write route takes the company from the caller rather than from the
    body. A draft created as admin would land in the wrong company and the
    `wipe` fixture would never clean it up.
    """
    user = await create_user_via_api(
        client, auth_headers(admin_user), tenant_id, email=email, full_access=False,
    )
    granted = await client.put(
        f"/api/v1/users/{user['id']}/permissions",
        headers=auth_headers(admin_user),
        json={"modules": {"marketing": level}, "tenant_ids": [tenant_id]},
    )
    assert granted.status_code == 200, granted.text
    login = await client.post(
        "/api/v1/auth/login", data={"username": email, "password": "TestPass123"},
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def _planned_rows(session: AsyncSession, item_id: int) -> list[tuple]:
    """The publication rows of one item, read as COLUMNS rather than entities.

    ⚠️ **This is not a style choice and it cost a debugging round.** These tests
    write through the API, which runs on its own session; `fixture_session` then
    holds stale copies of anything it has seen before, and a `select(Model)`
    returns the cached instance rather than the database row.

    The obvious fix, `fixture_session.expire_all()`, is WORSE than the problem:
    the session is session-scoped and `admin_user` lives in it, so expiring
    everything makes the very next `auth_headers(admin_user)` try a lazy load —
    which is a synchronous read on an async session, and it explodes in a test
    that has nothing to do with the one that called it. Seven tests failed that
    way and every one of them named the wrong culprit.

    A column select has no identity map to consult and always hits the database.
    """
    rows = (
        await session.exec(
            select(
                ContentPublication.channel,
                ContentPublication.status,
                ContentPublication.external_id,
                ContentPublication.published_at,
            )
            .where(ContentPublication.item_id == item_id)
            .order_by(ContentPublication.channel)
        )
    ).all()
    return [tuple(row) for row in rows]


async def _seed_draft(
    session: AsyncSession,
    tenant_id: int,
    *,
    body: str,
    scheduled_at=None,
    channels: tuple[str, ...] = (),
    occurred_at=None,
) -> ContentItem:
    """One hand-written draft, straight into the database."""
    item = ContentItem(
        tenant_id=tenant_id,
        kind="social",
        status="draft",
        source="manual",
        source_key=None,
        body=body,
        occurred_at=occurred_at or datetime(2026, 8, 20, 12, 0),
        scheduled_at=scheduled_at,
        scheduled_by_user_id=1 if scheduled_at else None,
    )
    session.add(item)
    await session.commit()
    await session.refresh(item)
    for channel in channels:
        session.add(
            ContentPublication(item_id=item.id, channel=channel, status="planned", text="")
        )
    await session.commit()
    return item


# ── T-D1 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_drafts_stay_out_of_what_went_out(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
    stub_fetch,
):
    """T-D1: the published view shows what was published, and only that.

    ⚠️ **This is the regression the whole of BLOCK 2 exists for.** A draft
    carries its creation time in `occurred_at` — the column is NOT NULL and the
    published timeline sorts on it — so an unfiltered view puts every new draft
    at position 1, ahead of everything that actually went out.

    BOTH kinds are checked. The scheduled one is the case a person pictures; the
    UNSCHEDULED one is the common case and the one a `scheduled_at IS NOT NULL`
    filter would have missed entirely.
    """
    await content_import.apply_records(
        fixture_session, tenant_id,
        [
            social("facebook", "fb-d1a", text="Older post", media=["red"]),
            social("instagram", "ig-d1b", text="Newer post", media=["blue"], minutes=90),
        ],
    )
    # ⚠️ Not `admin_user`: that fixture's companies are Umber and Fern42, and
    # this catalogue lives in a test company of its own — `tenant_scope` would
    # filter every row away and the test would go green against an empty list.
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_d1@example.com",
    )
    before = await client.get(
        "/api/v1/content/items", headers=headers, params={"limit": 200},
    )
    assert before.status_code == 200, before.text
    published_order = [item["id"] for item in before.json()["items"]]
    assert len(published_order) == 2

    # Both drafts are created LATER than either publication, so an unfiltered
    # timeline would put them first.
    await _seed_draft(
        fixture_session, tenant_id, body="Planned draft",
        scheduled_at=datetime(2027, 1, 5, 7, 0), channels=("facebook",),
        occurred_at=datetime(2026, 8, 21, 9, 0),
    )
    await _seed_draft(
        fixture_session, tenant_id, body="Unplanned draft",
        occurred_at=datetime(2026, 8, 21, 10, 0),
    )

    after = await client.get(
        "/api/v1/content/items", headers=headers, params={"limit": 200},
    )
    assert after.status_code == 200, after.text
    bodies = [item["body"] for item in after.json()["items"]]
    assert "Planned draft" not in bodies
    assert "Unplanned draft" not in bodies
    # And nothing that DID go out moved, in value or in order.
    assert [item["id"] for item in after.json()["items"]] == published_order
    assert after.json()["total"] == 2

    # The other half of the same switch: the draft view holds exactly the two.
    drafts = await client.get(
        "/api/v1/content/items",
        headers=headers,
        params={"drafts": "true", "limit": 200},
    )
    assert drafts.status_code == 200, drafts.text
    assert {item["body"] for item in drafts.json()["items"]} == {
        "Planned draft", "Unplanned draft",
    }
    # Soonest first, unplanned last — the order the composer reads in.
    assert drafts.json()["items"][0]["body"] == "Planned draft"
    assert drafts.json()["items"][0]["planned_channels"] == ["facebook"]
    assert drafts.json()["items"][1]["scheduled_at"] is None


# ── T-D2 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_planned_channel_is_not_a_channel_it_went_out_on(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
    stub_fetch,
):
    """T-D2: `?channel=facebook` means "reached Facebook" in the published view.

    The filter is a subquery on `content_publications` which, before this
    session, carried no condition on that table's own status. A `planned` row is
    an intention; answering "what went out on Facebook" with it is a lie the
    reader has no way to spot.
    """
    await content_import.apply_records(
        fixture_session, tenant_id,
        [social("facebook", "fb-d2", text="Really went out", media=["red"])],
    )
    await _seed_draft(
        fixture_session, tenant_id, body="Only planned",
        scheduled_at=datetime(2027, 2, 1, 6, 0), channels=("facebook",),
    )

    # ⚠️ **The decisive case, and the first version of this test did not have
    # it.** A mutation run proved the point: with only the draft above, removing
    # the status condition changed nothing, because the draft view switch
    # already keeps drafts out. The condition earns its place on a row that is
    # NOT a draft and still carries a planned publication — which is exactly
    # what Teil C will leave behind the moment one channel goes through and
    # another is still pending.
    half_out = ContentItem(
        tenant_id=tenant_id, kind="social", status="partial", source="manual",
        body="Half out", occurred_at=datetime(2026, 8, 15, 8, 0),
        scheduled_at=datetime(2027, 2, 2, 6, 0),
    )
    fixture_session.add(half_out)
    await fixture_session.commit()
    await fixture_session.refresh(half_out)
    fixture_session.add(
        ContentPublication(
            item_id=half_out.id, channel="x", status="published",
            external_id="x-half", text="went out on X",
            published_at=datetime(2026, 8, 15, 8, 0),
        )
    )
    fixture_session.add(
        ContentPublication(
            item_id=half_out.id, channel="instagram", status="planned", text="",
        )
    )
    await fixture_session.commit()

    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_d2@example.com",
    )

    published = await client.get(
        "/api/v1/content/items",
        headers=headers,
        params={"channel": "facebook", "limit": 200},
    )
    assert published.status_code == 200, published.text
    bodies = [item["body"] for item in published.json()["items"]]
    assert bodies == ["Really went out"]
    assert published.json()["total"] == 1

    # "What went out on Instagram" must not answer with something that is only
    # WAITING to go out on Instagram.
    on_instagram = await client.get(
        "/api/v1/content/items",
        headers=headers,
        params={"channel": "instagram", "limit": 200},
    )
    assert on_instagram.status_code == 200, on_instagram.text
    assert [item["body"] for item in on_instagram.json()["items"]] == []

    # And the same row DOES answer for the channel it really reached.
    on_x = await client.get(
        "/api/v1/content/items",
        headers=headers,
        params={"channel": "x", "limit": 200},
    )
    assert on_x.status_code == 200, on_x.text
    assert [item["body"] for item in on_x.json()["items"]] == ["Half out"]

    # In the draft view the same word means the other thing, and has to.
    drafts = await client.get(
        "/api/v1/content/items",
        headers=headers,
        params={"channel": "facebook", "drafts": "true", "limit": 200},
    )
    assert drafts.status_code == 200, drafts.text
    assert [item["body"] for item in drafts.json()["items"]] == ["Only planned"]


@pytest.mark.asyncio
async def test_a_failed_or_deleted_channel_row_still_answers_the_channel_filter(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
    stub_fetch,
):
    """T-D2, the other side: the fix must not narrow the filter to 'published'.

    `PUBLICATION_REALIZED_STATUSES` lists all four existing values on purpose. A
    round whose only Facebook row is `failed`, or a post that was removed after
    publishing, still belongs in the channel filter — `deleted` in particular is
    load-bearing history (SO-0 found eight such posts). Narrowing to
    `("published",)` would be a regression on real data.
    """
    await content_import.apply_records(
        fixture_session, tenant_id,
        [social("facebook", "fb-d2b", text="Removed later", media=["red"])],
    )
    row = (
        await fixture_session.exec(
            select(ContentPublication).where(ContentPublication.external_id == "fb-d2b")
        )
    ).first()
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_d2b@example.com",
    )
    for status in ("deleted", "failed", "draft"):
        row.status = status
        fixture_session.add(row)
        await fixture_session.commit()

        listed = await client.get(
            "/api/v1/content/items",
            headers=headers,
            params={"channel": "facebook", "limit": 200},
        )
        assert listed.status_code == 200, listed.text
        assert [item["body"] for item in listed.json()["items"]] == ["Removed later"], (
            f"status={status} fell out of the channel filter"
        )


# ── T-D3 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_another_company_cannot_touch_a_draft(
    client: AsyncClient, admin_user, fixture_session: AsyncSession,
    tenant_id: int, other_tenant_id: int,
):
    """T-D3: the mandatory isolation gate, on every route that writes.

    ⚠️ `/schedule` and `/unschedule` are checked one by one and that is the
    point of this test rather than a formality: `content_publications` carries
    NO `tenant_id` and hangs off the item only. A route that loaded the
    publication rows first and the item afterwards would pass every other check
    in this file and still write into another company.
    """
    foreign = await _seed_draft(fixture_session, other_tenant_id, body="Theirs")
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_scoped@example.com",
    )

    calls = [
        ("get", f"/api/v1/content/items/{foreign.id}", None),
        ("patch", f"/api/v1/content/items/{foreign.id}", {"body": "hijacked"}),
        ("post", f"/api/v1/content/items/{foreign.id}/schedule",
         {"scheduled_at": "2027-03-01T06:00:00", "channels": ["x"]}),
        ("post", f"/api/v1/content/items/{foreign.id}/unschedule", None),
        ("delete", f"/api/v1/content/items/{foreign.id}", None),
    ]
    for method, path, payload in calls:
        response = await getattr(client, method)(
            path, headers=headers, **({"json": payload} if payload else {})
        )
        # 404 and not 403: "exists but is not yours" is itself information.
        assert response.status_code == 404, f"{method.upper()} {path} -> {response.status_code}"

    # And nothing happened to it.
    await fixture_session.refresh(foreign)
    assert foreign.body == "Theirs"
    assert foreign.scheduled_at is None


# ── T-D4 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_an_imported_entry_cannot_be_edited(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
    stub_fetch,
):
    """T-D4: 409 on anything the importer owns, on every writing route.

    Not a matter of tidiness: `content_import` matches on `(channel,
    external_id)` and writes its own version back every hour, so an edit here
    would vanish without a trace. A refusal that says so is better than a change
    that does not last.
    """
    await content_import.apply_records(
        fixture_session, tenant_id,
        [social("x", "x-d4", text="From the channel", media=["red"])],
    )
    item = (
        await fixture_session.exec(
            select(ContentItem).where(ContentItem.tenant_id == tenant_id)
        )
    ).first()
    assert item.source == "import"
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_bot@example.com",
    )

    patched = await client.patch(
        f"/api/v1/content/items/{item.id}", headers=headers, json={"body": "rewritten"},
    )
    assert patched.status_code == 409, patched.text
    assert "importer" in patched.json()["detail"]

    for method, path, payload in (
        ("delete", f"/api/v1/content/items/{item.id}", None),
        ("post", f"/api/v1/content/items/{item.id}/schedule",
         {"scheduled_at": "2027-03-01T06:00:00", "channels": ["x"]}),
        ("post", f"/api/v1/content/items/{item.id}/unschedule", None),
    ):
        response = await getattr(client, method)(
            path, headers=headers, **({"json": payload} if payload else {})
        )
        assert response.status_code == 409, f"{method.upper()} {path} -> {response.status_code}"

    await fixture_session.refresh(item)
    assert item.body == "From the channel"


# ── T-D5 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_plan_in_the_past_and_an_unknown_channel_are_both_422(
    client: AsyncClient, admin_user, tenant_id: int,
):
    """T-D5: both refusals are 422 rather than 500 or a silent shrug.

    An unknown channel used to have a precedent in the other direction
    (`persons.py:335` drops the value quietly); this file is deliberately the
    opposite, because a channel that silently disappears from a draft is a post
    that never goes where it was meant to.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_422@example.com",
    )

    past = await client.post(
        "/api/v1/content/items",
        headers=headers,
        json={"body": "Too late", "scheduled_at": "2020-01-01T09:00:00"},
    )
    assert past.status_code == 422, past.text

    created = await client.post(
        "/api/v1/content/items", headers=headers, json={"body": "Fine"},
    )
    assert created.status_code == 201, created.text
    item_id = created.json()["id"]

    unknown = await client.post(
        f"/api/v1/content/items/{item_id}/schedule",
        headers=headers,
        json={"scheduled_at": "2027-04-01T06:00:00", "channels": ["tiktok"]},
    )
    assert unknown.status_code == 422, unknown.text

    bad_kind = await client.post(
        "/api/v1/content/items", headers=headers, json={"kind": "podcast", "body": "x"},
    )
    assert bad_kind.status_code == 422, bad_kind.text

    # `extra='forbid'` on every schema, per the house rule.
    stray = await client.post(
        "/api/v1/content/items", headers=headers, json={"body": "x", "tenant_id": 1},
    )
    assert stray.status_code == 422, stray.text


@pytest.mark.asyncio
async def test_an_overdue_draft_stays_editable(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-D5, the exception that had to be built in.

    The past check applies to a CHANGED plan time only. Otherwise a draft whose
    time has slipped by can never be touched again: a PATCH that fixes a typo
    and echoes the unchanged `scheduled_at` back would answer 422 — and leaving
    overdue drafts alone rather than failing them is the whole answer to "what
    happens when Teil C does not exist yet" (scope sync, 2026-08-21).
    """
    overdue = await _seed_draft(
        fixture_session, tenant_id, body="Missed it",
        scheduled_at=datetime(2020, 5, 1, 7, 0), channels=("x",),
    )
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_overdue@example.com",
    )

    echoed = await client.patch(
        f"/api/v1/content/items/{overdue.id}",
        headers=headers,
        json={"body": "Missed it, fixed", "scheduled_at": "2020-05-01T07:00:00"},
    )
    assert echoed.status_code == 200, echoed.text
    assert echoed.json()["body"] == "Missed it, fixed"
    assert echoed.json()["scheduled_at"].startswith("2020-05-01T07:00:00")

    # Moving it to a NEW time in the past is still refused.
    moved = await client.patch(
        f"/api/v1/content/items/{overdue.id}",
        headers=headers,
        json={"scheduled_at": "2019-01-01T07:00:00"},
    )
    assert moved.status_code == 422, moved.text


# ── T-D6 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_new_routes_are_behind_the_module_gate(
    client: AsyncClient, admin_user, tenant_id: int,
):
    """T-D6 ①: without `marketing`, every new route answers 403 itself."""
    user = await create_user_via_api(
        client, auth_headers(admin_user), tenant_id,
        email="content_so2a_nomodule@example.com", full_access=False,
    )
    granted = await client.put(
        f"/api/v1/users/{user['id']}/permissions",
        headers=auth_headers(admin_user),
        json={"modules": {"contacts": "manage"}, "tenant_ids": [tenant_id]},
    )
    assert granted.status_code == 200, granted.text
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "content_so2a_nomodule@example.com", "password": "TestPass123"},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    for method, path, payload in (
        ("post", "/api/v1/content/items", {"body": "x"}),
        ("patch", "/api/v1/content/items/1", {"body": "x"}),
        ("delete", "/api/v1/content/items/1", None),
        ("post", "/api/v1/content/items/1/schedule",
         {"scheduled_at": "2027-05-01T06:00:00", "channels": []}),
        ("post", "/api/v1/content/items/1/unschedule", None),
    ):
        response = await getattr(client, method)(
            path, headers=headers, **({"json": payload} if payload else {})
        )
        assert response.status_code == 403, f"{method.upper()} {path} -> {response.status_code}"

    upload = await client.post(
        "/api/v1/content/assets",
        headers=headers,
        files={"file": ("a.png", RED, "image/png")},
    )
    assert upload.status_code == 403, upload.text


@pytest.mark.asyncio
async def test_writing_needs_manage_but_reading_only_needs_view(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-D6 ②: view-only `marketing` reads the drafts and cannot write one.

    ⚠️ **This is the half that can actually go wrong.** Case ① inherits the gate
    from the router include and would be hard to break; the LEVEL, on the other
    hand, is derived from the HTTP method, and nothing in the route declares it.
    A route added with the wrong verb, or mounted somewhere else, loses the
    distinction without a single test going red anywhere else.
    """
    draft = await _seed_draft(fixture_session, tenant_id, body="Read only")
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_view@example.com", level="view",
    )

    readable = await client.get(
        "/api/v1/content/items", headers=headers, params={"drafts": "true"},
    )
    assert readable.status_code == 200, readable.text
    assert [item["body"] for item in readable.json()["items"]] == ["Read only"]

    for method, path, payload in (
        ("post", "/api/v1/content/items", {"body": "x"}),
        ("patch", f"/api/v1/content/items/{draft.id}", {"body": "x"}),
        ("delete", f"/api/v1/content/items/{draft.id}", None),
        ("post", f"/api/v1/content/items/{draft.id}/schedule",
         {"scheduled_at": "2027-05-01T06:00:00", "channels": []}),
        ("post", f"/api/v1/content/items/{draft.id}/unschedule", None),
    ):
        response = await getattr(client, method)(
            path, headers=headers, **({"json": payload} if payload else {})
        )
        assert response.status_code == 403, f"{method.upper()} {path} -> {response.status_code}"


# ── T-D7 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_scheduling_is_idempotent_and_replaces_the_channel_set(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-D7: twice is once, and a third call REPLACES rather than adds.

    Two mechanisms hold the first half — the route inserts only what is missing,
    and `uq_content_publication_planned` is a partial unique index. The index
    catches the path nobody has thought of; this test says why the rule exists.
    Without either, Teil C publishes the same post twice.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_sched@example.com",
    )
    created = await client.post(
        "/api/v1/content/items", headers=headers, json={"body": "Round one"},
    )
    assert created.status_code == 201, created.text
    item_id = created.json()["id"]

    payload = {"scheduled_at": "2027-06-01T06:30:00", "channels": ["facebook", "instagram"]}
    first = await client.post(
        f"/api/v1/content/items/{item_id}/schedule", headers=headers, json=payload,
    )
    assert first.status_code == 200, first.text
    second = await client.post(
        f"/api/v1/content/items/{item_id}/schedule", headers=headers, json=payload,
    )
    assert second.status_code == 200, second.text

    rows = await _planned_rows(fixture_session, item_id)
    assert len(rows) == 2, rows
    assert {channel for channel, _, _, _ in rows} == {"facebook", "instagram"}
    assert all(status == "planned" for _, status, _, _ in rows)
    # A planned row says nothing has happened yet, and says it in three columns.
    assert all(external is None and published is None for _, _, external, published in rows)

    third = await client.post(
        f"/api/v1/content/items/{item_id}/schedule",
        headers=headers,
        json={"scheduled_at": "2027-06-01T06:30:00", "channels": ["x"]},
    )
    assert third.status_code == 200, third.text
    assert third.json()["planned_channels"] == ["x"]

    rows = await _planned_rows(fixture_session, item_id)
    assert [channel for channel, _, _, _ in rows] == ["x"], (
        "the set was added to, not replaced"
    )

    # Unscheduling takes the plan AND its rows back, and is fine to repeat.
    for _ in range(2):
        undone = await client.post(
            f"/api/v1/content/items/{item_id}/unschedule", headers=headers,
        )
        assert undone.status_code == 200, undone.text
        assert undone.json()["scheduled_at"] is None
        assert undone.json()["planned_channels"] == []
        assert undone.json()["scheduled_by_user_id"] is None

    assert await _planned_rows(fixture_session, item_id) == []


@pytest.mark.asyncio
async def test_editing_a_draft_never_deletes_a_publication(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-D7, the sharp edge: replacement touches PLANNED rows and nothing else.

    A `published` row on the same channel is the record that something happened.
    A full replacement that took it with it would rewrite history because
    somebody edited a form — which is the failure this whole catalogue exists to
    prevent, arriving from the inside.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_keep@example.com",
    )
    created = await client.post(
        "/api/v1/content/items",
        headers=headers,
        json={"body": "Mixed", "channels": ["facebook"],
              "scheduled_at": "2027-07-01T06:00:00"},
    )
    assert created.status_code == 201, created.text
    item_id = created.json()["id"]

    # A published row for the SAME channel, as Teil C would eventually leave.
    fixture_session.add(
        ContentPublication(
            item_id=item_id, channel="facebook", status="published",
            external_id="fb-already", permalink="https://example.invalid/fb/already",
            text="went out", published_at=datetime(2026, 8, 1, 6, 0),
        )
    )
    await fixture_session.commit()

    replaced = await client.patch(
        f"/api/v1/content/items/{item_id}", headers=headers, json={"channels": ["x"]},
    )
    assert replaced.status_code == 200, replaced.text

    by_status = {
        (channel, status) for channel, status, _, _ in await _planned_rows(
            fixture_session, item_id
        )
    }
    assert ("facebook", "published") in by_status, "publication history was deleted"
    assert ("x", "planned") in by_status
    assert ("facebook", "planned") not in by_status


# ── T-D8 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_timezone_convention_holds_in_both_directions(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-D8: an offset is converted, a bare time is taken as UTC. With numbers.

    ⚠️ **The stated values are the test.** "Not silently shifted" permits three
    contradictory expectations, and a test written against the vaguer phrasing
    would simply record whatever the code happened to do:

      * `09:00+02:00` MUST be stored as `07:00` naive;
      * `09:00` with no offset MUST be stored as `09:00` naive.

    Without the conversion, a plan for nine in the morning goes out at eleven,
    and nothing says so until Teil C exists to send it.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_tz@example.com",
    )

    with_offset = await client.post(
        "/api/v1/content/items",
        headers=headers,
        json={"body": "SAST nine", "scheduled_at": "2027-08-22T09:00:00+02:00"},
    )
    assert with_offset.status_code == 201, with_offset.text
    stored = (
        await fixture_session.exec(
            select(ContentItem).where(ContentItem.id == with_offset.json()["id"])
        )
    ).first()
    assert stored.scheduled_at == datetime(2027, 8, 22, 7, 0), stored.scheduled_at
    assert stored.scheduled_at.tzinfo is None
    # And what comes back is what the database holds, not a second conversion.
    assert with_offset.json()["scheduled_at"] == "2027-08-22T07:00:00"

    without_offset = await client.post(
        "/api/v1/content/items",
        headers=headers,
        json={"body": "Bare nine", "scheduled_at": "2027-08-22T09:00:00"},
    )
    assert without_offset.status_code == 201, without_offset.text
    stored_bare = (
        await fixture_session.exec(
            select(ContentItem).where(ContentItem.id == without_offset.json()["id"])
        )
    ).first()
    assert stored_bare.scheduled_at == datetime(2027, 8, 22, 9, 0), stored_bare.scheduled_at
    assert without_offset.json()["scheduled_at"] == "2027-08-22T09:00:00"

    # The planner is recorded on the path that sets the time, not left NULL.
    assert with_offset.json()["scheduled_by_user_id"] is not None


# ── T-D9 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_deleting_a_planned_draft_leaves_nothing_behind(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-D9: 204, and no orphaned rows — measured, because there is no CASCADE.

    Neither foreign key onto `content_items` carries `ON DELETE CASCADE`
    (checked against `pg_constraint`, 2026-08-21), so the route deletes the
    children itself. Without that this is an IntegrityError on the ordinary
    path — a 500 for deleting a draft.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_del@example.com",
    )
    upload = await client.post(
        "/api/v1/content/assets",
        headers=headers,
        files={"file": ("shot.png", RED, "image/png")},
    )
    assert upload.status_code == 201, upload.text
    asset_id = upload.json()["id"]

    created = await client.post(
        "/api/v1/content/items",
        headers=headers,
        json={
            "body": "Doomed", "channels": ["facebook", "x"],
            "scheduled_at": "2027-09-01T06:00:00", "asset_ids": [asset_id],
        },
    )
    assert created.status_code == 201, created.text
    item_id = created.json()["id"]

    removed = await client.delete(f"/api/v1/content/items/{item_id}", headers=headers)
    assert removed.status_code == 204, removed.text

    # Column selects throughout, for the reason in `_planned_rows`.
    assert await _planned_rows(fixture_session, item_id) == []
    assert (
        await fixture_session.exec(
            select(ContentItemAsset.asset_id).where(ContentItemAsset.item_id == item_id)
        )
    ).all() == []
    assert (
        await fixture_session.exec(select(ContentItem.id).where(ContentItem.id == item_id))
    ).first() is None
    # The file itself survives: it is the library, and reuse is the point.
    assert (
        await fixture_session.exec(
            select(ContentAsset.id).where(ContentAsset.id == asset_id)
        )
    ).first() is not None


@pytest.mark.asyncio
async def test_only_drafts_can_be_deleted(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-D9, the guard beside it: a hand-written entry that WENT OUT is history."""
    item = await _seed_draft(fixture_session, tenant_id, body="Already out")
    item.status = "published"
    fixture_session.add(item)
    await fixture_session.commit()

    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_nodel@example.com",
    )
    refused = await client.delete(f"/api/v1/content/items/{item.id}", headers=headers)
    assert refused.status_code == 409, refused.text


# ── T-D10 ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_upload_checks_the_bytes_and_stores_one_row_per_file(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-D10: the upload route inherits the importer's checks and dedupes by bytes.

    ⚠️ Deduplication here is by SHA-256 only, unlike the importer, which also
    folds perceptual twins together. That belongs to reading a photo back from
    three CDNs; doing it on an upload would silently attach a DIFFERENT, older
    file because it looks similar — wrong for something a person did on purpose.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_up@example.com",
    )

    # Asking the uploader what they uploaded is not a check (SEC-A-10).
    lying = await client.post(
        "/api/v1/content/assets",
        headers=headers,
        files={"file": ("evil.png", b"<?php echo 1; ?>", "image/png")},
    )
    assert lying.status_code == 422, lying.text
    assert "signature" in lying.json()["detail"]

    refused_type = await client.post(
        "/api/v1/content/assets",
        headers=headers,
        files={"file": ("doc.pdf", b"%PDF-1.4 something", "application/pdf")},
    )
    assert refused_type.status_code == 422, refused_type.text

    first = await client.post(
        "/api/v1/content/assets",
        headers=headers,
        files={"file": ("a.png", RED, "image/png")},
        data={"alt_text": "A red-ish motif"},
    )
    assert first.status_code == 201, first.text
    assert first.json()["kind"] == "image"
    assert first.json()["origin"] == "upload"
    assert first.json()["url"].startswith("/media/content/")
    assert first.json()["alt_text"] == "A red-ish motif"

    # The same bytes again are the same row: `uq_content_asset_sha` forbids a
    # second, and handing back the existing one is the honest answer.
    again = await client.post(
        "/api/v1/content/assets",
        headers=headers,
        files={"file": ("copy-of-a.png", RED, "image/png")},
    )
    assert again.status_code == 201, again.text
    assert again.json()["id"] == first.json()["id"]

    # A different motif is a different row — the perceptual merge does NOT run.
    other = await client.post(
        "/api/v1/content/assets",
        headers=headers,
        files={"file": ("b.png", BLUE, "image/png")},
    )
    assert other.status_code == 201, other.text
    assert other.json()["id"] != first.json()["id"]

    # ⚠️ And RED_LARGE is the SAME motif at another size — the case the importer
    # folds together. Here it must stay its own row: an upload is a decision.
    larger = await client.post(
        "/api/v1/content/assets",
        headers=headers,
        files={"file": ("a-big.png", RED_LARGE, "image/png")},
    )
    assert larger.status_code == 201, larger.text
    assert larger.json()["id"] != first.json()["id"]

    rows = (
        await fixture_session.exec(
            select(ContentAsset).where(ContentAsset.tenant_id == tenant_id)
        )
    ).all()
    assert len(rows) == 3


@pytest.mark.asyncio
async def test_a_draft_cannot_reach_another_companys_library(
    client: AsyncClient, admin_user, fixture_session: AsyncSession,
    tenant_id: int, other_tenant_id: int,
):
    """T-D10, isolation: attaching a foreign asset is a 404, not a leak.

    `ContentItemAsset` has no `tenant_id` either. Without the explicit check,
    the id in the request body is the only thing deciding which company's file
    ends up on the draft.
    """
    stored = content_assets.store_bytes(BLUE, "image/png", files=content_assets.FileTransaction())
    foreign_asset = ContentAsset(tenant_id=other_tenant_id, origin="upload", **stored)
    fixture_session.add(foreign_asset)
    await fixture_session.commit()
    await fixture_session.refresh(foreign_asset)

    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_foreign@example.com",
    )
    denied = await client.post(
        "/api/v1/content/items",
        headers=headers,
        json={"body": "Borrowed", "asset_ids": [foreign_asset.id]},
    )
    assert denied.status_code == 404, denied.text


# ── T-D11 ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_assets_attach_in_order_and_the_first_is_the_preview(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-D11: the order is the payload, and it round-trips.

    Instagram carousels and X galleries are ordered, and `position` 0 is what
    becomes the tile's cover picture. A set that came back in insertion order by
    accident would look right until the day somebody reorders one.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_assets@example.com",
    )
    ids = []
    for name, blob in (("one.png", RED), ("two.png", BLUE), ("three.png", RED_LARGE)):
        uploaded = await client.post(
            "/api/v1/content/assets", headers=headers,
            files={"file": (name, blob, "image/png")},
        )
        assert uploaded.status_code == 201, uploaded.text
        ids.append(uploaded.json()["id"])

    created = await client.post(
        "/api/v1/content/items",
        headers=headers,
        json={"body": "With pictures", "asset_ids": [ids[2], ids[0], ids[1]]},
    )
    assert created.status_code == 201, created.text
    assert [a["id"] for a in created.json()["assets"]] == [ids[2], ids[0], ids[1]]

    reordered = await client.patch(
        f"/api/v1/content/items/{created.json()['id']}",
        headers=headers,
        json={"asset_ids": [ids[1], ids[2]]},
    )
    assert reordered.status_code == 200, reordered.text
    assert [a["id"] for a in reordered.json()["assets"]] == [ids[1], ids[2]]

    positions = (
        await fixture_session.exec(
            select(ContentItemAsset)
            .where(ContentItemAsset.item_id == created.json()["id"])
            .order_by(ContentItemAsset.position)
        )
    ).all()
    assert [(p.asset_id, p.position) for p in positions] == [(ids[1], 0), (ids[2], 1)]

    # Clearing is `[]` and is different from omitting the key.
    cleared = await client.patch(
        f"/api/v1/content/items/{created.json()['id']}",
        headers=headers,
        json={"asset_ids": []},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["assets"] == []


@pytest.mark.asyncio
async def test_the_whole_composer_form_is_an_acceptable_patch(
    client: AsyncClient, admin_user, tenant_id: int,
):
    """T-D12: the payload the SCREEN actually sends, field for field.

    ⚠️ **This gate exists because the suite could not see the bug it now
    holds.** Every other PATCH test here sends the two or three fields it cares
    about, so all of them passed while `kind` was missing from `DraftUpdate` —
    and `extra='forbid'` meant the composer, which posts the entire form,
    answered 422 on EVERY save. Editing a draft never worked once. It took
    clicking it in a browser to find, because a schema and its only caller are
    only ever compared where they meet.

    So this test sends the full shape rather than a convenient subset, and it is
    written to be updated in lockstep whenever the form grows a field.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_form@example.com",
    )
    created = await client.post(
        "/api/v1/content/items",
        headers=headers,
        json={
            "kind": "social", "title": None, "body": "First pass",
            "channels": [], "asset_ids": [], "scheduled_at": None,
        },
    )
    assert created.status_code == 201, created.text

    saved = await client.patch(
        f"/api/v1/content/items/{created.json()['id']}",
        headers=headers,
        json={
            "kind": "blog",
            "title": "Now an article",
            "body": "Second pass",
            "channels": ["website"],
            "asset_ids": [],
            "scheduled_at": "2027-11-05T06:00:00",
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["kind"] == "blog"
    assert saved.json()["title"] == "Now an article"
    assert saved.json()["planned_channels"] == ["website"]
    assert saved.json()["scheduled_at"] == "2027-11-05T06:00:00"

    # And an unknown kind is still refused rather than written.
    refused = await client.patch(
        f"/api/v1/content/items/{created.json()['id']}",
        headers=headers,
        json={"kind": "podcast"},
    )
    assert refused.status_code == 422, refused.text

    # ⚠️ Clearing the time keeps the channels. "Facebook and Instagram, when I
    # get to it" is an ordinary state of a draft, and an earlier version dropped
    # the selection here — silently, on the save the person just asked for.
    kept = await client.patch(
        f"/api/v1/content/items/{created.json()['id']}",
        headers=headers,
        json={"scheduled_at": None},
    )
    assert kept.status_code == 200, kept.text
    assert kept.json()["scheduled_at"] is None
    assert kept.json()["scheduled_by_user_id"] is None
    assert kept.json()["planned_channels"] == ["website"], "the channels were dropped"

    # `/unschedule` is the explicit "take it all back", and that one clears both.
    withdrawn = await client.post(
        f"/api/v1/content/items/{created.json()['id']}/unschedule", headers=headers,
    )
    assert withdrawn.status_code == 200, withdrawn.text
    assert withdrawn.json()["planned_channels"] == []


@pytest.mark.asyncio
async def test_a_draft_survives_the_process_it_was_written_in(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """The reason this session exists, as far as a test can carry it.

    ⚠️ **A unit test cannot prove the real claim** — that a draft outlives a
    restart — because the suite and the app share one process. What it CAN prove
    is the half that makes the other half true: the draft is in Postgres and not
    in anybody's memory, so a session that never saw the write still finds it.
    The restart itself is a hand-run gate (D-3 in the session prompt).
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2a_persist@example.com",
    )
    created = await client.post(
        "/api/v1/content/items",
        headers=headers,
        json={"body": "Survives", "channels": ["instagram"],
              "scheduled_at": "2027-10-01T05:00:00"},
    )
    assert created.status_code == 201, created.text

    row = (
        await fixture_session.exec(
            select(
                ContentItem.body,
                ContentItem.source,
                ContentItem.status,
                ContentItem.source_key,
                ContentItem.scheduled_at,
            ).where(ContentItem.id == created.json()["id"])
        )
    ).first()
    assert row is not None
    assert tuple(row) == (
        "Survives", "manual", "draft", None, datetime(2027, 10, 1, 5, 0),
    )


# ═════════════════════════════════════════════════════════════════════════════
# SO-2 Teil C — the bridge half: the bot fetches, posts, and reports back
#
#   T-E1   a view-capped CREDENTIAL reaches both bridge routes; a browser
#          session with `marketing: view` does too
#   T-E2   without `marketing`, both bridge routes are 403
#   T-E3   what is NOT due: a future plan, a plan-less draft, a draft with no
#          planned channel, an imported row
#   T-E4   the due boundary is naive UTC, with the target values written out
#   T-E5   the same report twice is ONE published row (the anti-double-post)
#   T-E6   the scope axis: `read` and `propose` are 403 on the write path,
#          `publish` is 200 — and 403 on every OTHER write path in the ERP
#   T-E7   tenant isolation: another company's item is 404
#   T-E8   partial: Facebook through, Instagram not, each row its own state
#   T-E9   the partial unique index after `planned -> published`: the same
#          channel can be planned again, and the published row survives it
#   T-E10  what a report may not say, and what it must carry
#   T-E11  every channel failed is `failed`, not `partial`; a failed channel may
#          be recorded again after a retry by hand
#   T-E12  past the 24-hour grace a draft is COUNTED, never handed out
#   T-E13  a hole this session OPENED: an entry that has gone out is no longer
#          a draft, on all four composer routes — and a channel already
#          attempted gets no second planned row beside it
#
# ⚠️ These verify against the database with COLUMN selects (`_planned_rows` and
# `_publication_rows`), never with `select(Model)`. The reason is written out at
# `_planned_rows`: the API writes on its own session, and `fixture_session`
# would hand back its cached copy of a row that has since changed.
# ═════════════════════════════════════════════════════════════════════════════


def just_due() -> datetime:
    """A plan time that is due NOW, and inside the 24-hour grace.

    ⚠️ **Not a fixed date, and that is the point.** The T-D gates seed
    `datetime(2020, 6, 1, 7, 0)` freely, because Teil A only ever ASKED whether
    a draft was overdue and never acted on it. Teil C has a window with two
    edges: a 2020 plan is six years past `OVERDUE_GRACE` and is correctly
    withheld. Three of these gates were written with 2020 dates and went red for
    exactly that reason, which is the window doing its job on its author.
    """
    return datetime.utcnow() - timedelta(minutes=5)


async def _publication_rows(session: AsyncSession, item_id: int) -> list[tuple]:
    """Every publication of one item as COLUMNS — channel, status, id, error."""
    rows = (
        await session.exec(
            select(
                ContentPublication.channel,
                ContentPublication.status,
                ContentPublication.external_id,
                ContentPublication.error,
            )
            .where(ContentPublication.item_id == item_id)
            .order_by(ContentPublication.channel)
        )
    ).all()
    return [tuple(row) for row in rows]


async def _item_row(session: AsyncSession, item_id: int) -> tuple:
    """One item's status and occurred_at, straight from the database."""
    row = (
        await session.exec(
            select(ContentItem.status, ContentItem.occurred_at).where(
                ContentItem.id == item_id
            )
        )
    ).first()
    return tuple(row)


async def _bot_token(
    client: AsyncClient, admin_user, tenant_id: int, email: str, scope: str = "publish",
) -> dict:
    """A credential the way the bot actually holds one: a token, not a login.

    The user behind it holds `marketing` at `manage`, and that is the honest
    setup rather than a convenient one — on production only the operator holds the key
    at all (measured 2026-08-22: `service_readonly` excludes `marketing` through
    `PRESET_EXCLUDED`, so the the bot service account would answer 403 here).
    What keeps the token narrow is therefore NOT the user's rights. It is the
    two caps this session leans on: `is_read_only` reduces the module axis to
    `view`, and `TOKEN_WRITE_PATHS` opens exactly one path.
    """
    user = await create_user_via_api(
        client, auth_headers(admin_user), tenant_id, email=email, full_access=False,
    )
    granted = await client.put(
        f"/api/v1/users/{user['id']}/permissions",
        headers=auth_headers(admin_user),
        json={"modules": {"marketing": "manage"}, "tenant_ids": [tenant_id]},
    )
    assert granted.status_code == 200, granted.text
    issued = await client.post(
        "/api/v1/api-tokens",
        headers=auth_headers(admin_user),
        json={"user_id": user["id"], "label": f"SO-2 C {scope}", "scope": scope},
    )
    assert issued.status_code == 201, issued.text
    assert issued.json()["scope"] == scope
    return {"Authorization": f"Bearer {issued.json()['token']}"}


def _report(item_id: int, *results: dict) -> dict:
    return {"item_id": item_id, "results": list(results)}


def _ok(channel: str, external_id: str, **extra) -> dict:
    return {
        "channel": channel,
        "status": "published",
        "external_id": external_id,
        "permalink": f"https://example.invalid/{channel}/{external_id}",
        **extra,
    }


def _bad(channel: str, error: str, **extra) -> dict:
    return {"channel": channel, "status": "failed", "error": error, **extra}


# ── T-E1 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_view_capped_credential_reaches_both_bridge_routes(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-E1: the whole session stands on this pair answering 200.

    ⚠️ **The interesting half is the POST.** `require_module` derives `manage`
    from the method, and `Permissions.has()` refuses `manage` to every token
    (`is_read_only`, Session 20) — so the route is reachable ONLY because
    `router.py` mounts `bridge_router` with an explicit `level="view"`. Mount it
    at the default and this test goes red while every browser-driven test in the
    file stays green, which is exactly the shape a rights bug likes.
    """
    from app.core.permissions import Permissions

    # The cap this route is built around, measured rather than assumed.
    capped = Permissions(
        user_id=1, is_admin=True, modules={"marketing": "manage"},
        tenant_ids=frozenset({tenant_id}), employee_ids=(), is_read_only=True,
    )
    assert capped.has("marketing", "view") is True
    assert capped.has("marketing", "manage") is False, (
        "a token must never reach `manage` — if this ever passes, the second "
        "include in router.py is no longer the only way in"
    )

    draft = await _seed_draft(
        fixture_session, tenant_id, body="Bot fetches this",
        scheduled_at=just_due(), channels=("x",),
    )
    token = await _bot_token(
        client, admin_user, tenant_id, "content_so2c_e1@example.com",
    )

    due = await client.get("/api/v1/content/due", headers=token)
    assert due.status_code == 200, due.text
    assert [item["id"] for item in due.json()["items"]] == [draft.id]
    assert due.json()["items"][0]["channels"] == ["x"]

    recorded = await client.post(
        "/api/v1/content/publications",
        headers=token,
        json=_report(draft.id, _ok("x", "tweet-1")),
    )
    assert recorded.status_code == 200, recorded.text

    # And a browser session holding `marketing: view` reads the same route.
    viewer = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2c_e1_view@example.com", level="view",
    )
    assert (await client.get("/api/v1/content/due", headers=viewer)).status_code == 200


# ── T-E2 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_bridge_routes_are_behind_the_module_gate(
    client: AsyncClient, admin_user, tenant_id: int,
):
    """T-E2: no `marketing`, no bridge — for a login and for a token alike."""
    user = await create_user_via_api(
        client, auth_headers(admin_user), tenant_id,
        email="content_so2c_e2@example.com", full_access=False,
    )
    granted = await client.put(
        f"/api/v1/users/{user['id']}/permissions",
        headers=auth_headers(admin_user),
        json={"modules": {"contacts": "manage"}, "tenant_ids": [tenant_id]},
    )
    assert granted.status_code == 200, granted.text
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "content_so2c_e2@example.com", "password": "TestPass123"},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    issued = await client.post(
        "/api/v1/api-tokens",
        headers=auth_headers(admin_user),
        json={"user_id": user["id"], "label": "SO-2 C no module", "scope": "publish"},
    )
    assert issued.status_code == 201, issued.text
    token = {"Authorization": f"Bearer {issued.json()['token']}"}

    for credential in (headers, token):
        assert (await client.get(
            "/api/v1/content/due", headers=credential
        )).status_code == 403
        assert (await client.post(
            "/api/v1/content/publications",
            headers=credential,
            json=_report(1, _ok("x", "nope")),
        )).status_code == 403


# ── T-E3 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_only_a_planned_draft_whose_time_has_come_is_due(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-E3: four rows that look due and are not, each for its own reason.

    ⚠️ The fourth is the one worth having. `status='draft'` is the column
    DEFAULT, so the importer writes it for anything it cannot call published —
    a criterion of `status='draft'` alone would hand the bot somebody's
    unpublished WordPress article to post (SO-1-B measured exactly one of those
    on production).
    """
    due = await _seed_draft(
        fixture_session, tenant_id, body="Due",
        scheduled_at=just_due(), channels=("facebook",),
    )
    await _seed_draft(
        fixture_session, tenant_id, body="Not yet",
        scheduled_at=datetime(2099, 6, 1, 7, 0), channels=("facebook",),
    )
    await _seed_draft(fixture_session, tenant_id, body="No plan time", channels=("facebook",))
    await _seed_draft(
        fixture_session, tenant_id, body="Planned for nothing",
        scheduled_at=just_due(), channels=(),
    )
    imported = ContentItem(
        tenant_id=tenant_id, kind="blog", status="draft", source="import",
        source_key="wp-77", body="Somebody's unpublished article",
        occurred_at=datetime(2020, 6, 1, 7, 0),
        scheduled_at=just_due(),
    )
    fixture_session.add(imported)
    await fixture_session.commit()
    await fixture_session.refresh(imported)
    fixture_session.add(
        ContentPublication(
            item_id=imported.id, channel="website", status="planned", text=""
        )
    )
    await fixture_session.commit()

    token = await _bot_token(
        client, admin_user, tenant_id, "content_so2c_e3@example.com",
    )
    listed = await client.get("/api/v1/content/due", headers=token)
    assert listed.status_code == 200, listed.text
    assert [item["body"] for item in listed.json()["items"]] == ["Due"]
    assert listed.json()["too_old"] == 0


# ── T-E4 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_due_boundary_is_naive_utc_with_the_values_written_out(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
    monkeypatch,
):
    """T-E4: 09:00 in Riverbend is 07:00 here, and it goes out at 07:00.

    ⚠️ **The target values are written out rather than derived**, because
    "not shifted" admits three contradictory readings and a test that computes
    its own expectation agrees with whatever the code does. A draft planned for
    `2027-03-15T09:00:00+02:00` is stored as `07:00` naive and must be:

        06:59 UTC -> NOT due      07:00 UTC -> due

    Comparing against Africa/Johannesburg local time instead would make the same
    draft due at 09:00 SAST, two hours late, and look right on every screen.
    """
    from app.api.v1 import content as content_api

    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2c_e4@example.com",
    )
    created = await client.post(
        "/api/v1/content/items",
        headers=headers,
        json={
            "body": "Nine in the morning, Riverbend time",
            "channels": ["x"],
            "scheduled_at": "2027-03-15T09:00:00+02:00",
        },
    )
    assert created.status_code == 201, created.text
    item_id = created.json()["id"]

    stored = (
        await fixture_session.exec(
            select(ContentItem.scheduled_at).where(ContentItem.id == item_id)
        )
    ).first()
    assert stored == datetime(2027, 3, 15, 7, 0), (
        f"the offset must be converted, not truncated — got {stored!r}"
    )

    token = await _bot_token(
        client, admin_user, tenant_id, "content_so2c_e4_bot@example.com",
    )

    monkeypatch.setattr(
        content_api, "naive_utc_now", lambda: datetime(2027, 3, 15, 6, 59)
    )
    early = await client.get("/api/v1/content/due", headers=token)
    assert early.status_code == 200, early.text
    assert [i["id"] for i in early.json()["items"]] == [], (
        "06:59 UTC is 08:59 in Riverbend — one minute too early"
    )

    monkeypatch.setattr(
        content_api, "naive_utc_now", lambda: datetime(2027, 3, 15, 7, 0)
    )
    on_time = await client.get("/api/v1/content/due", headers=token)
    assert [i["id"] for i in on_time.json()["items"]] == [item_id]
    assert on_time.json()["items"][0]["scheduled_at"].startswith("2027-03-15T07:00:00")


# ── T-E5 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_reporting_the_same_channel_twice_publishes_it_once(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-E5: the anti-double-post, and it has two halves.

    SO-0 measured that "posten" twice posts twice, so this is the property the
    whole write path exists to hold:

      1. a repeat report leaves ONE row, with the FIRST id and the first time —
         `published` is terminal and a later report cannot rewrite it;
      2. the item stops appearing in `/due` at all, so the bot is never offered
         the channel a second time. That second half is the one that actually
         prevents the duplicate; the first only keeps the record honest if
         something else already went wrong.
    """
    draft = await _seed_draft(
        fixture_session, tenant_id, body="Once and once only",
        scheduled_at=just_due(), channels=("x",),
    )
    token = await _bot_token(
        client, admin_user, tenant_id, "content_so2c_e5@example.com",
    )

    first = await client.post(
        "/api/v1/content/publications",
        headers=token,
        json=_report(draft.id, _ok("x", "tweet-first", text="Once and once only")),
    )
    assert first.status_code == 200, first.text
    first_published_at = first.json()["publications"][0]["published_at"]

    second = await client.post(
        "/api/v1/content/publications",
        headers=token,
        json=_report(draft.id, _ok("x", "tweet-SECOND", text="rewritten")),
    )
    assert second.status_code == 200, second.text

    assert await _publication_rows(fixture_session, draft.id) == [
        ("x", "published", "tweet-first", None)
    ], "the second report must not create a row and must not overwrite the first"
    assert second.json()["publications"][0]["published_at"] == first_published_at
    assert second.json()["publications"][0]["text"] == "Once and once only"

    # And the draft is gone from the fetch, which is what stops the second post.
    listed = await client.get("/api/v1/content/due", headers=token)
    assert [item["id"] for item in listed.json()["items"]] == []


# ── T-E6 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_scope_opens_one_path_and_closes_every_other(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-E6: **the second half is the one that matters.**

    That `publish` works on its own path proves the wiring. That it fails on
    every OTHER write path in the ERP proves the shape of `TOKEN_WRITE_PATHS` —
    and that is the half which was actually broken before Session 27, when the
    gate read `if scope == "read"` and any second scope fell straight through it
    into admin-only territory.
    """
    from app.api.v1.deps import TOKEN_WRITE_PATHS, token_may_write

    # XE-1 (2026-10-10) widened this scope on purpose, by the operator’s decision in
    # the scope sync: the X-engagement card paths rode on the same credential.
    # They left again on 2026-12-16 with the X search itself. Still an exact
    # list — any entry, in or out, has to walk past this line.
    # MEET-1 (2026-10-15) walked past it: the bot records that "Minutes ready"
    # reached Telegram, the XE-1 ack shape again (one timestamp, nothing public).
    assert TOKEN_WRITE_PATHS["publish"] == frozenset({
        ("POST", "/api/v1/content/publications"),
        ("POST", "/api/v1/meeting-notices/ack"),
        # WA-FWD-1 (2026-10-25): the same ack for a forwarded WhatsApp message.
        ("POST", "/api/v1/whatsapp/notices/ack"),
    }), "publish must open exactly these three paths"
    # Scopes are not cumulative in either direction.
    assert token_may_write("publish", "POST", "/api/v1/suggestions") is False
    assert token_may_write("propose", "POST", "/api/v1/content/publications") is False
    assert token_may_write("read", "POST", "/api/v1/content/publications") is False
    # And a path parameter cannot be listed here at all — the reason the item id
    # travels in the body (deps.py).
    assert token_may_write("publish", "POST", "/api/v1/content/items/1/published") is False

    draft = await _seed_draft(
        fixture_session, tenant_id, body="Scope check",
        scheduled_at=just_due(), channels=("x",),
    )
    body = _report(draft.id, _ok("x", "tweet-scope"))

    for scope in ("read", "propose"):
        refused = await _bot_token(
            client, admin_user, tenant_id,
            f"content_so2c_e6_{scope}@example.com", scope=scope,
        )
        # The reads still work: safe methods are the read half of every scope.
        assert (await client.get("/api/v1/content/due", headers=refused)).status_code == 200
        blocked = await client.post(
            "/api/v1/content/publications", headers=refused, json=body
        )
        assert blocked.status_code == 403, f"{scope} -> {blocked.status_code}"

    allowed = await _bot_token(
        client, admin_user, tenant_id, "content_so2c_e6_publish@example.com",
    )
    assert (await client.post(
        "/api/v1/content/publications", headers=allowed, json=body
    )).status_code == 200

    # Every other write surface in the ERP stays shut for the same credential —
    # including the drafting routes next door and an admin-only one no module
    # gate covers.
    for method, path, payload in (
        ("post", "/api/v1/content/items", {"body": "x"}),
        ("patch", f"/api/v1/content/items/{draft.id}", {"body": "x"}),
        ("delete", f"/api/v1/content/items/{draft.id}", None),
        ("post", f"/api/v1/content/items/{draft.id}/unschedule", None),
        ("post", "/api/v1/content/pull", None),
        ("post", "/api/v1/suggestions",
         {"target_type": "person", "target_id": 1, "content": "no"}),
        ("post", "/api/v1/tasks", {"title": "no"}),
    ):
        response = await getattr(client, method)(
            path, headers=allowed, **({"json": payload} if payload else {})
        )
        assert response.status_code == 403, f"{method.upper()} {path} -> {response.status_code}"


# ── T-E7 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_bot_token_cannot_record_another_companys_entry(
    client: AsyncClient, admin_user, fixture_session: AsyncSession,
    tenant_id: int, other_tenant_id: int,
):
    """T-E7: 404, not 403 — "exists but is not yours" is itself information."""
    theirs = await _seed_draft(
        fixture_session, other_tenant_id, body="Other company",
        scheduled_at=just_due(), channels=("x",),
    )
    token = await _bot_token(
        client, admin_user, tenant_id, "content_so2c_e7@example.com",
    )

    listed = await client.get("/api/v1/content/due", headers=token)
    assert [item["id"] for item in listed.json()["items"]] == []

    refused = await client.post(
        "/api/v1/content/publications",
        headers=token,
        json=_report(theirs.id, _ok("x", "tweet-leak")),
    )
    assert refused.status_code == 404, refused.text
    assert await _publication_rows(fixture_session, theirs.id) == [
        ("x", "planned", None, None)
    ]


# ── T-E8 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_one_channel_through_and_one_not_is_partial(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-E8: Facebook through, Instagram not — the case SO-0 measured live.

    Three things have to hold at once, and the ERP decides the third:

      * each publication row carries its OWN verdict, with the reason kept
        verbatim on the one that failed;
      * the item is `partial` — calling it `published` or `failed` would be a
        lie in one direction or the other (`models/content.py`);
      * the failed channel is NOT offered again. It needs a person, not a loop.
    """
    draft = await _seed_draft(
        fixture_session, tenant_id, body="Half a round",
        scheduled_at=just_due(), channels=("facebook", "instagram"),
    )
    token = await _bot_token(
        client, admin_user, tenant_id, "content_so2c_e8@example.com",
    )

    reported = await client.post(
        "/api/v1/content/publications",
        headers=token,
        json=_report(
            draft.id,
            _ok("facebook", "fb-9001"),
            _bad("instagram", "IG braucht ein Bild"),
        ),
    )
    assert reported.status_code == 200, reported.text

    assert await _publication_rows(fixture_session, draft.id) == [
        ("facebook", "published", "fb-9001", None),
        ("instagram", "failed", None, "IG braucht ein Bild"),
    ]
    status, occurred_at = await _item_row(fixture_session, draft.id)
    assert status == "partial"
    # It went out today, not on the day the draft was written.
    assert occurred_at > datetime(2026, 8, 20, 12, 0)

    listed = await client.get("/api/v1/content/due", headers=token)
    assert [item["id"] for item in listed.json()["items"]] == [], (
        "a failed channel must not be handed out again — SO-0 measured that a "
        "retry which cannot tell 'it failed' from 'it failed after posting' "
        "posts twice"
    )


# ── T-E9 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_same_channel_can_be_planned_again_after_it_went_out(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-E9: what `uq_content_publication_planned` does at the transition.

    Its WHERE clause is `status = 'planned'`, so a row that becomes `published`
    leaves the index's scope entirely. That is the reason the index is partial
    rather than plain: an unconditional `(item_id, channel)` would forbid a
    planned row and a later published row on the same channel — the exact
    transition this model exists for.

    So planning the SAME channel again afterwards is legal and creates a SECOND
    row, and the published one survives untouched. `_replace_planned_channels`
    only ever deletes `planned` rows, which is what keeps the history.
    """
    draft = await _seed_draft(
        fixture_session, tenant_id, body="Round one",
        scheduled_at=just_due(), channels=("x",),
    )
    token = await _bot_token(
        client, admin_user, tenant_id, "content_so2c_e9@example.com",
    )
    assert (await client.post(
        "/api/v1/content/publications",
        headers=token,
        json=_report(draft.id, _ok("x", "tweet-round-one")),
    )).status_code == 200

    # The item is `published` now, so the drafting routes see it as history and
    # a NEW draft is what a person would write. Schedule that one for X too.
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2c_e9_web@example.com",
    )
    again = await client.post(
        "/api/v1/content/items",
        headers=headers,
        json={"body": "Round two", "channels": ["x"], "scheduled_at": "2099-01-05T07:00:00"},
    )
    assert again.status_code == 201, again.text
    assert await _planned_rows(fixture_session, again.json()["id"]) == [
        ("x", "planned", None, None)
    ]

    # And the same ITEM may be re-scheduled onto the channel it already reached:
    # a second, planned row appears NEXT TO the published one rather than
    # replacing it.
    rescheduled = await client.post(
        f"/api/v1/content/items/{draft.id}/schedule",
        headers=headers,
        json={"scheduled_at": "2099-01-06T07:00:00", "channels": ["x"]},
    )
    assert rescheduled.status_code == 409, (
        "a published entry is history and the drafting routes refuse it — "
        f"got {rescheduled.status_code}"
    )
    assert await _publication_rows(fixture_session, draft.id) == [
        ("x", "published", "tweet-round-one", None)
    ]


# ── T-E10 ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_what_a_report_may_not_say_and_what_it_must_carry(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-E10: the narrow body, one refusal at a time.

    ⚠️ **`planned` and `deleted` being unsayable is the load-bearing part.** A
    caller that could write `deleted` could make a post that went out look like
    one that was taken down, and `deleted` is the state SO-0 built the whole
    `checked_at` machinery around. `draft` belongs to the importer reading
    WordPress back.
    """
    draft = await _seed_draft(
        fixture_session, tenant_id, body="Narrow body",
        scheduled_at=just_due(), channels=("x",),
    )
    token = await _bot_token(
        client, admin_user, tenant_id, "content_so2c_e10@example.com",
    )

    async def post(payload):
        return await client.post(
            "/api/v1/content/publications", headers=token, json=payload
        )

    # A status the caller may not assert.
    for forbidden in ("planned", "deleted", "draft"):
        answer = await post(_report(draft.id, {
            "channel": "x", "status": forbidden, "external_id": "tweet-x",
        }))
        assert answer.status_code == 422, f"{forbidden} -> {answer.status_code}"

    # published without an id, and failed without a reason.
    assert (await post(_report(draft.id, {
        "channel": "x", "status": "published",
    }))).status_code == 422
    assert (await post(_report(draft.id, {
        "channel": "x", "status": "failed",
    }))).status_code == 422

    # An unknown channel, an unknown field, an empty report, two verdicts for
    # one channel in one body.
    assert (await post(_report(draft.id, _ok("mastodon", "m-1")))).status_code == 422
    assert (await post(_report(draft.id, dict(_ok("x", "t-1"), reach=900)))).status_code == 422
    assert (await post(_report(draft.id))).status_code == 422
    assert (await post(_report(
        draft.id, _ok("x", "t-1"), _bad("x", "and also failed")
    ))).status_code == 422

    # A channel that was never planned: 409, because the entry exists and the
    # instruction being answered does not.
    never = await post(_report(draft.id, _ok("facebook", "fb-1")))
    assert never.status_code == 409, never.text
    assert "never planned" in never.json()["detail"]

    # An imported entry belongs to the collection run.
    imported = ContentItem(
        tenant_id=tenant_id, kind="social", status="published", source="import",
        source_key="round-7", body="From the channel", occurred_at=datetime(2026, 7, 1, 9, 0),
    )
    fixture_session.add(imported)
    await fixture_session.commit()
    await fixture_session.refresh(imported)
    owned = await post(_report(imported.id, _ok("x", "t-2")))
    assert owned.status_code == 409, owned.text

    # Nothing above wrote anything.
    assert await _publication_rows(fixture_session, draft.id) == [
        ("x", "planned", None, None)
    ]


# ── T-E11 ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_every_channel_failed_is_failed_and_a_retry_by_hand_lifts_it(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-E11: `partial` would be a lie when nothing at all went out.

    And the other direction: a `failed` row is NOT terminal. Nobody retries it
    on a timer — but a person who fixed the picture and posted by hand can
    record that, and the item follows.
    """
    draft = await _seed_draft(
        fixture_session, tenant_id, body="Nothing went out",
        scheduled_at=just_due(), channels=("facebook", "instagram"),
    )
    token = await _bot_token(
        client, admin_user, tenant_id, "content_so2c_e11@example.com",
    )

    assert (await client.post(
        "/api/v1/content/publications",
        headers=token,
        json=_report(
            draft.id,
            _bad("facebook", "ReadTimeout"),
            _bad("instagram", "IG braucht ein Bild"),
        ),
    )).status_code == 200
    status, _ = await _item_row(fixture_session, draft.id)
    assert status == "failed", "nothing reached a channel, so `partial` would overstate it"

    lifted = await client.post(
        "/api/v1/content/publications",
        headers=token,
        json=_report(draft.id, _ok("facebook", "fb-retry")),
    )
    assert lifted.status_code == 200, lifted.text
    assert await _publication_rows(fixture_session, draft.id) == [
        ("facebook", "published", "fb-retry", None),
        ("instagram", "failed", None, "IG braucht ein Bild"),
    ], "the old reason must be cleared on the channel that now succeeded"
    status, _ = await _item_row(fixture_session, draft.id)
    assert status == "partial"


# ── T-E12 ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_past_the_grace_a_draft_is_counted_and_never_handed_out(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
    monkeypatch,
):
    """T-E12: 24 hours, and the two sides of it written out.

    A draft 23 hours late still goes — that covers a night, a restart and the
    10-hour window this box is switched off for. A draft 25 hours late does not,
    and it is not failed either: it stays a draft, is counted in `too_old`, and
    the screen says so. "Ein Beitrag, der drei Wochen zu spät erscheint, ist
    schlimmer als keiner" (scope sync, 2026-08-22).
    """
    from app.api.v1 import content as content_api

    now = datetime(2027, 4, 10, 12, 0)
    late = await _seed_draft(
        fixture_session, tenant_id, body="23 hours late",
        scheduled_at=now - timedelta(hours=23), channels=("x",),
    )
    await _seed_draft(
        fixture_session, tenant_id, body="25 hours late",
        scheduled_at=now - timedelta(hours=25), channels=("x",),
    )
    token = await _bot_token(
        client, admin_user, tenant_id, "content_so2c_e12@example.com",
    )

    monkeypatch.setattr(content_api, "naive_utc_now", lambda: now)
    listed = await client.get("/api/v1/content/due", headers=token)
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()["items"]] == [late.id]
    assert listed.json()["too_old"] == 1


# ── T-E13 ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_an_entry_that_went_out_is_no_longer_a_draft(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-E13: **a hole this session opened, found by its own gate.**

    Until Teil C a hand-written entry never left `status='draft'`, because
    nothing could publish it — so `_assert_writable` (the importer guard) was
    the whole rule for the composer routes and it held. The moment the bot
    reports back, a `manual` entry can be `published`, and `PATCH`, `/schedule`
    and `/unschedule` carried no status check at all.

    What that meant concretely: after the round was on Facebook, a PATCH would
    rewrite its body, and the catalogue would show a different text than the one
    people actually read. **`delete_draft` was the only one of the four that
    checked**, which is why the gap was invisible — the obvious test ("only
    drafts can be deleted") was already green.

    T-E9 caught it while asserting something else entirely: the assertion was
    written expecting a refusal, and the route answered 200.
    """
    draft = await _seed_draft(
        fixture_session, tenant_id, body="Went out",
        scheduled_at=just_due(), channels=("x",),
    )
    token = await _bot_token(
        client, admin_user, tenant_id, "content_so2c_e13@example.com",
    )
    assert (await client.post(
        "/api/v1/content/publications",
        headers=token,
        json=_report(draft.id, _ok("x", "tweet-e13", text="Went out")),
    )).status_code == 200

    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2c_e13_web@example.com",
    )
    for method, path, payload in (
        ("patch", f"/api/v1/content/items/{draft.id}", {"body": "rewritten"}),
        ("post", f"/api/v1/content/items/{draft.id}/schedule",
         {"scheduled_at": "2099-01-05T07:00:00", "channels": ["facebook"]}),
        ("post", f"/api/v1/content/items/{draft.id}/unschedule", None),
        ("delete", f"/api/v1/content/items/{draft.id}", None),
    ):
        answer = await getattr(client, method)(
            path, headers=headers, **({"json": payload} if payload else {})
        )
        assert answer.status_code == 409, f"{method.upper()} {path} -> {answer.status_code}"

    assert await _publication_rows(fixture_session, draft.id) == [
        ("x", "published", "tweet-e13", None)
    ]
    status, _ = await _item_row(fixture_session, draft.id)
    assert status == "published"


@pytest.mark.asyncio
async def test_a_channel_that_was_attempted_gets_no_second_planned_row(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-E13 ②: the same hole one level down, and the partial index cannot see it.

    The reachable state: three channels planned, ONE of them reported `failed`,
    the other two still waiting — so the item is still a draft and the composer
    still accepts edits. Editing the channel list then used to INSERT a second
    row for the failed channel, because `_replace_planned_channels` only knew
    about `planned` rows.

    ⚠️ **`uq_content_publication_planned` cannot catch that**: its WHERE clause
    is `status = 'planned'`, and one of the two rows is `failed`. The
    consequence is not a duplicate row in the abstract — it is that
    `report_publications` builds `{channel: row}` from a list holding two rows
    for one channel, so which verdict survives is decided by dictionary order.
    """
    draft = await _seed_draft(
        fixture_session, tenant_id, body="Three channels",
        scheduled_at=just_due(), channels=("facebook", "instagram", "x"),
    )
    token = await _bot_token(
        client, admin_user, tenant_id, "content_so2c_e13b@example.com",
    )
    assert (await client.post(
        "/api/v1/content/publications",
        headers=token,
        json=_report(draft.id, _bad("facebook", "ReadTimeout")),
    )).status_code == 200
    # Two channels are still waiting, so this is still a draft and editable.
    status, _ = await _item_row(fixture_session, draft.id)
    assert status == "draft"

    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2c_e13b_web@example.com",
    )
    edited = await client.patch(
        f"/api/v1/content/items/{draft.id}",
        headers=headers,
        json={"channels": ["facebook", "x"]},
    )
    assert edited.status_code == 200, edited.text

    assert await _publication_rows(fixture_session, draft.id) == [
        ("facebook", "failed", None, "ReadTimeout"),
        ("x", "planned", None, None),
    ], "asking for Facebook again must not add a row next to the failed attempt"
    # And the composer is told the truth about what is still planned.
    assert edited.json()["planned_channels"] == ["x"]

    # The bot is offered only the channel that has not been tried.
    listed = await client.get("/api/v1/content/due", headers=token)
    assert [item["channels"] for item in listed.json()["items"]] == [["x"]]


# ═════════════════════════════════════════════════════════════════════════════
# SO-2 Teil D — der Composer wird benutzbar (T-F1 … T-F10)
#
# Vier Befunde von the operator nach dem ersten echten Beitrag (2026-08-22), und der
# teuerste davon war der leiseste: die Grenzen der Kanäle standen nirgends auf
# dem Bildschirm. Die Tore hier decken die Hälften ab, die im Backend liegen —
# was der Entwurfsbildschirm zeigen DARF (T-F1…T-F3), das Wiederverwenden
# (T-F4…T-F6) und die Tag-Tabelle (T-F7…T-F10). Die Grenzen selbst leben im
# Frontend, wo sie gebraucht werden, mit ihren eigenen Toren in
# `lib/channelLimits.test.ts`.
#
#   T-F1   ein vollständig veröffentlichter Eintrag steht in KEINER
#          Drafts-Sektion; `partial` und `failed` stehen dort, mit dem Grund
#   T-F2   zehn gelungene und ein ÄLTERER Fehlschlag: der Fehlschlag ist dabei
#   T-F3   ein unbekannter Statuswert wird abgelehnt statt still ignoriert
#   T-F4   ein `import`-Eintrag lässt sich klonen; das Original bleibt Zeile
#          für Zeile unberührt
#   T-F5   die Bilder hängen in derselben Reihenfolge am Klon — dieselben
#          `content_assets`, neue Verknüpfungszeilen, keine Dateikopie
#   T-F6   der Klon trägt keine Kanäle und keine Planzeit
#   T-F7   Mandanten-Isolation auf `content_tags`
#   T-F8   die Tag-Routen hängen am Modul-Gate
#   T-F9   ein Tag ist EIN Wort; ein bestehender Tag ist kein Konflikt
#   T-F10  die gemessene Liste liest Text UND Publikationstext, zählt Einträge
#          statt Vorkommen und erkennt, was auf keiner Liste steht
# ═════════════════════════════════════════════════════════════════════════════


async def _seed_finished(
    session: AsyncSession,
    tenant_id: int,
    *,
    body: str,
    status: str,
    channels: tuple,
    occurred_at=None,
) -> ContentItem:
    """One hand-written entry that has already been out, with per-channel verdicts.

    `channels` is `(channel, status, error)`. Written straight into the database
    rather than through the bridge route: what these gates measure is what the
    READER does with a row that exists, and going through the writer would make
    them depend on two things at once (the note above `_drafting_headers`).
    """
    item = ContentItem(
        tenant_id=tenant_id,
        kind="social",
        status=status,
        source="manual",
        source_key=None,
        body=body,
        occurred_at=occurred_at or datetime(2026, 8, 20, 12, 0),
    )
    session.add(item)
    await session.commit()
    await session.refresh(item)
    for channel, channel_status, error in channels:
        session.add(
            ContentPublication(
                item_id=item.id,
                channel=channel,
                status=channel_status,
                external_id=(
                    f"{channel}-{item.id}" if channel_status == "published" else None
                ),
                error=error,
                text="",
            )
        )
    await session.commit()
    return item


async def _count_rows(session: AsyncSession, model, tenant_id: int) -> int:
    """How many rows this company has in `model`.

    A COLUMN count rather than `len(select(Model))`, for the reason
    `_planned_rows` spells out: this session holds stale entities from earlier
    reads, and an aggregate has no identity map to consult.
    """
    from sqlalchemy import func as sa_func

    return (
        await session.exec(
            select(sa_func.count())
            .select_from(model)
            .where(model.tenant_id == tenant_id)
        )
    ).one()


# ── T-F1 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_finished_round_leaves_the_drafts_screen_and_a_broken_one_does_not(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-F1: what the drafts screen may still show after the bot reported back.

    ⚠️ **the operator’s finding, and it was a design decision rather than a bug:**
    "der gepostete artikel liegt immer noch bei drafts". The drafts query
    (`source='manual' AND status='draft'`) correctly returned nothing — the
    entry sat in the third section, which asked for the last ten manual entries
    whatever became of them. So a post that went out perfectly kept sitting on
    the screen where unfinished work lives.

    The section's own reason for existing is narrower than what it showed: a
    FAILED channel must not vanish from the screen the person was watching. A
    success is not that case. It belongs in the timeline, and the timeline is
    where "did that go out?" is answered.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2d_f1@example.com", level="view",
    )
    done = await _seed_finished(
        fixture_session, tenant_id, body="All the way out", status="published",
        channels=(("facebook", "published", None), ("x", "published", None)),
    )
    half = await _seed_finished(
        fixture_session, tenant_id, body="Half out", status="partial",
        channels=(
            ("facebook", "published", None),
            ("instagram", "failed", "IG braucht ein Bild"),
        ),
    )
    none = await _seed_finished(
        fixture_session, tenant_id, body="Not out at all", status="failed",
        channels=(("x", "failed", "X-Caption 312 chars > 280 Limit"),),
    )
    still_writing = await _seed_draft(fixture_session, tenant_id, body="Still writing")

    # Section one and two: the drafts themselves. Unchanged by this session.
    drafts = await client.get("/api/v1/content/items?drafts=true", headers=headers)
    assert drafts.status_code == 200, drafts.text
    assert [i["id"] for i in drafts.json()["items"]] == [still_writing.id]

    # Section three: what needs attention. The query the screen makes.
    attention = await client.get(
        "/api/v1/content/items?source=manual&status=partial&status=failed&limit=10",
        headers=headers,
    )
    assert attention.status_code == 200, attention.text
    assert sorted(i["id"] for i in attention.json()["items"]) == sorted([half.id, none.id])

    # ⚠️ The point of the whole gate, said as its own assertion so a failure
    # names it: the finished round is in NONE of the three.
    everywhere = {i["id"] for i in drafts.json()["items"]} | {
        i["id"] for i in attention.json()["items"]
    }
    assert done.id not in everywhere

    # And the reason travels with the broken one, because a failure nobody can
    # read is the silence this section exists to end.
    shown = {i["id"]: i for i in attention.json()["items"]}
    reasons = [
        p["error"] for p in shown[half.id]["publications"] if p["status"] == "failed"
    ]
    assert reasons == ["IG braucht ein Bild"]


# ── T-F2 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_an_older_failure_is_not_hidden_behind_ten_successes(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-F2: the filter runs in the database, not on the ten rows that came back.

    ⚠️ **This is the gate that decides the SHAPE of the change** and it is the
    reason `status` had to learn to take several values. The cheap version —
    fetch the last ten manual entries and keep the failed ones in the browser —
    passes every test written with two or three entries and fails silently on
    the eleventh: a `LIMIT 10` applied BEFORE the condition hands back ten
    successes, the browser filters them all away, and the one round that
    actually needs somebody vanishes from the only screen that would have shown
    it.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2d_f2@example.com", level="view",
    )
    # The failure is the OLDEST, so any limit applied before the filter buries it.
    broken = await _seed_finished(
        fixture_session, tenant_id, body="The one that broke", status="failed",
        channels=(("x", "failed", "ReadTimeout"),),
        occurred_at=datetime(2026, 8, 1, 9, 0),
    )
    for day in range(10):
        await _seed_finished(
            fixture_session, tenant_id, body=f"Fine {day}", status="published",
            channels=(("facebook", "published", None),),
            occurred_at=datetime(2026, 8, 10 + day, 9, 0),
        )

    attention = await client.get(
        "/api/v1/content/items?source=manual&status=partial&status=failed&limit=10",
        headers=headers,
    )
    assert attention.status_code == 200, attention.text
    assert [i["id"] for i in attention.json()["items"]] == [broken.id]
    assert attention.json()["total"] == 1


# ── T-F3 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_an_unknown_status_is_refused_rather_than_ignored(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-F3: widening the parameter must not widen what it accepts.

    ⚠️ The old single-value form had `pattern="^(draft|published|partial|failed)$"`
    doing the checking. On a repeated parameter that pattern applies to the
    whole list rather than to each value, so the guard had to move into the
    handler — and a guard that moves is a guard that can be dropped. A filter
    that silently ignores a value it does not understand answers a question
    nobody asked, which is the shape `_check_channels` was written against one
    screen over.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2d_f3@example.com", level="view",
    )
    await _seed_finished(
        fixture_session, tenant_id, body="Out", status="published",
        channels=(("x", "published", None),),
    )

    refused = await client.get(
        "/api/v1/content/items?status=partial&status=nonsense", headers=headers,
    )
    assert refused.status_code == 422, refused.text
    assert "nonsense" in refused.text

    # A single value still behaves exactly as it did before the widening.
    single = await client.get("/api/v1/content/items?status=published", headers=headers)
    assert single.status_code == 200, single.text
    assert single.json()["total"] == 1


# ── T-F4, T-F5, T-F6 ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_using_an_entry_again_copies_it_and_leaves_the_original_alone(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-F4/F5/F6: "Use again" writes a new draft and touches nothing else.

    the operator: "library ist noch nicht wirklich nutzbar (bspw. re-use this item,
    oder edit / clone and use)". The catalogue has held the material since SO-1
    with no way to reach for it.

    ⚠️ **The entry cloned here is an `import` one, and that is the main case
    rather than an edge one.** Everything worth reusing already went out, and
    all of it carries `source='import'` — the very rows `_assert_writable`
    refuses to change. Cloning is not a change, so that guard does not apply;
    what proves it is the row count on both sides, before and after.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2d_f4@example.com",
    )
    ids = []
    for name, blob in (("one.png", RED), ("two.png", BLUE), ("three.png", RED_LARGE)):
        uploaded = await client.post(
            "/api/v1/content/assets", headers=headers,
            files={"file": (name, blob, "image/png")},
        )
        assert uploaded.status_code == 201, uploaded.text
        ids.append(uploaded.json()["id"])

    original = ContentItem(
        tenant_id=tenant_id,
        kind="social",
        status="published",
        source="import",
        source_key="round-2026-08-13",
        title="A title",
        body="Morning light over the terrace at Fern42 #LookoutPoint",
        occurred_at=datetime(2026, 8, 13, 9, 0),
        # ⚠️ **The original carries a plan time on purpose, and without it this
        # test cannot fail.** The first version seeded `scheduled_at=None`, so
        # asserting the clone has none was trivially true — a mutation that made
        # the clone inherit the original's plan time stayed GREEN. An entry that
        # went out keeps its `scheduled_at` (nothing clears it on publishing),
        # so this is the ordinary shape rather than a contrived one.
        scheduled_at=datetime(2026, 8, 13, 7, 0),
        scheduled_by_user_id=1,
    )
    fixture_session.add(original)
    await fixture_session.commit()
    await fixture_session.refresh(original)
    fixture_session.add(
        ContentPublication(
            item_id=original.id, channel="x", status="published",
            external_id="1000000000000000002", text="",
        )
    )
    # Deliberately NOT in id order: the gate is that the ORDER survives, and a
    # clone that happened to insert by id would pass a test seeded in id order.
    for position, asset_id in enumerate([ids[2], ids[0], ids[1]]):
        fixture_session.add(
            ContentItemAsset(item_id=original.id, asset_id=asset_id, position=position)
        )
    await fixture_session.commit()

    assets_before = await _count_rows(fixture_session, ContentAsset, tenant_id)
    items_before = await _count_rows(fixture_session, ContentItem, tenant_id)

    cloned = await client.post(
        f"/api/v1/content/items/{original.id}/clone", headers=headers,
    )
    assert cloned.status_code == 201, cloned.text
    copy = cloned.json()

    # T-F4 — a new, editable draft.
    assert copy["id"] != original.id
    assert copy["source"] == "manual"
    assert copy["status"] == "draft"
    assert copy["body"] == original.body
    assert copy["title"] == "A title"
    assert await _count_rows(fixture_session, ContentItem, tenant_id) == items_before + 1

    # T-F5 — the same files, in the same order, and NO new asset rows.
    assert [a["id"] for a in copy["assets"]] == [ids[2], ids[0], ids[1]]
    assert (
        await _count_rows(fixture_session, ContentAsset, tenant_id) == assets_before
    ), "cloning must not duplicate the files"
    joins = (
        await fixture_session.exec(
            select(ContentItemAsset.asset_id, ContentItemAsset.position)
            .where(ContentItemAsset.item_id == copy["id"])
            .order_by(ContentItemAsset.position)
        )
    ).all()
    assert [tuple(j) for j in joins] == [(ids[2], 0), (ids[0], 1), (ids[1], 2)]

    # T-F6 — channels and time are decisions about one sending, not material.
    assert copy["planned_channels"] == []
    assert copy["publications"] == []
    assert copy["scheduled_at"] is None
    assert copy["scheduled_by_user_id"] is None

    # T-F4, the load-bearing half: the original is untouched, line for line.
    still = (
        await fixture_session.exec(
            select(
                ContentItem.status,
                ContentItem.source,
                ContentItem.source_key,
                ContentItem.body,
                ContentItem.occurred_at,
                ContentItem.scheduled_at,
            ).where(ContentItem.id == original.id)
        )
    ).one()
    assert tuple(still) == (
        "published", "import", "round-2026-08-13",
        "Morning light over the terrace at Fern42 #LookoutPoint",
        datetime(2026, 8, 13, 9, 0),
        datetime(2026, 8, 13, 7, 0),
    )
    assert await _publication_rows(fixture_session, original.id) == [
        ("x", "published", "1000000000000000002", None)
    ]
    # And the clone carries no source key, or the next collection run would find
    # two rows claiming to be the same post.
    key = (
        await fixture_session.exec(
            select(ContentItem.source_key).where(ContentItem.id == copy["id"])
        )
    ).one()
    assert key is None


@pytest.mark.asyncio
async def test_a_clone_of_another_companys_entry_is_a_404(
    client: AsyncClient, admin_user, fixture_session: AsyncSession,
    tenant_id: int, other_tenant_id: int,
):
    """The clone route is a read plus a write, so it needs the read's isolation."""
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2d_f4b@example.com",
    )
    foreign = await _seed_draft(fixture_session, other_tenant_id, body="Theirs")
    refused = await client.post(
        f"/api/v1/content/items/{foreign.id}/clone", headers=headers,
    )
    assert refused.status_code == 404, refused.text
    assert (
        await _count_rows(fixture_session, ContentItem, tenant_id) == 0
    ), "a refused clone must not leave a row behind"


# ── T-F7, T-F8 ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_tag_list_is_tenant_isolated(
    client: AsyncClient, admin_user, fixture_session: AsyncSession,
    tenant_id: int, other_tenant_id: int,
):
    """T-F7: one company's approved words are not another's.

    The list IS editorial — `#fern42`, `#ecoresort`, `#luxuryecostay` — so a
    leak here is not a privacy incident, it is a screen offering the wrong
    company's vocabulary. The filter runs anyway, unconditionally, for the
    reason `tenant_scope` states: a "same company today" shortcut is one
    forgotten branch away from the version that matters.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2d_f7@example.com",
    )
    fixture_session.add(
        ContentTag(
            tenant_id=tenant_id, tag="fynbos", tag_key="fynbos", group_label="Setting",
        )
    )
    theirs = ContentTag(
        tenant_id=other_tenant_id, tag="theirtag", tag_key="theirtag",
        group_label="Brand",
    )
    fixture_session.add(theirs)
    await fixture_session.commit()
    await fixture_session.refresh(theirs)

    listed = await client.get("/api/v1/content/tags", headers=headers)
    assert listed.status_code == 200, listed.text
    assert [t["tag"] for t in listed.json()["tags"]] == ["fynbos"]

    # And deleting across the boundary is a 404, not a silent success.
    refused = await client.delete(f"/api/v1/content/tags/{theirs.id}", headers=headers)
    assert refused.status_code == 404, refused.text
    assert await _count_rows(fixture_session, ContentTag, other_tenant_id) == 1


@pytest.mark.asyncio
async def test_the_tag_routes_are_behind_the_module_gate(
    client: AsyncClient, admin_user, tenant_id: int,
):
    """T-F8: no `marketing`, no tags — and reading needs less than writing.

    Same shape as T-C11 and T-D9. A new route reaching a new table is exactly
    where a module gate gets forgotten, and the sidebar hiding the screen is
    not a permission (CLAUDE.md section 4).
    """
    await create_user_via_api(
        client, auth_headers(admin_user), tenant_id,
        email="content_so2d_f8_out@example.com", full_access=False,
    )
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "content_so2d_f8_out@example.com", "password": "TestPass123"},
    )
    blind = {"Authorization": f"Bearer {login.json()['access_token']}"}

    assert (await client.get("/api/v1/content/tags", headers=blind)).status_code == 403
    assert (
        await client.post("/api/v1/content/tags", headers=blind, json={"tag": "x"})
    ).status_code == 403
    assert (
        await client.delete("/api/v1/content/tags/1", headers=blind)
    ).status_code == 403

    # A viewer may read the list and may not change it — the list is offered to
    # anyone who can open the composer, but curating it is a write.
    viewer = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2d_f8_view@example.com", level="view",
    )
    assert (await client.get("/api/v1/content/tags", headers=viewer)).status_code == 200
    denied = await client.post(
        "/api/v1/content/tags", headers=viewer, json={"tag": "fynbos"},
    )
    assert denied.status_code == 403, denied.text


# ── T-F9 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_tag_is_one_word_and_adding_an_existing_one_is_not_a_conflict(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-F9: what may go on the list, and what happens when it is already there.

    ⚠️ **"river route" is refused rather than silently joined up.** It does not
    post as one tag on any channel — it posts as `#garden` followed by a stray
    word — so accepting it would put a chip on the composer that produces
    something else when clicked.

    The leading hash is stripped rather than refused, because it is what a
    person types. A duplicate returns the existing row: the caller wanted the
    tag on the list, and it is. Answering 409 would show an error for an outcome
    nobody would call a failure.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2d_f9@example.com",
    )

    with_hash = await client.post(
        "/api/v1/content/tags", headers=headers,
        json={"tag": "#fynbos", "group_label": "Setting"},
    )
    assert with_hash.status_code == 201, with_hash.text
    assert with_hash.json()["tag"] == "fynbos"

    for bad in ("river route", "  ", "#", "tag-with-dash"):
        refused = await client.post(
            "/api/v1/content/tags", headers=headers, json={"tag": bad},
        )
        assert refused.status_code == 422, f"{bad!r}: {refused.text}"

    # Same word, different casing, is the SAME tag — every channel reads it that
    # way, and two chips differing only in case would be a visible duplicate in
    # any post that used both.
    again = await client.post(
        "/api/v1/content/tags", headers=headers, json={"tag": "Fynbos"},
    )
    assert again.status_code == 201, again.text
    assert again.json()["id"] == with_hash.json()["id"]
    assert await _count_rows(fixture_session, ContentTag, tenant_id) == 1

    # And it can be taken off again.
    removed = await client.delete(
        f"/api/v1/content/tags/{with_hash.json()['id']}", headers=headers,
    )
    assert removed.status_code == 204, removed.text
    listed = await client.get("/api/v1/content/tags", headers=headers)
    assert listed.json()["tags"] == []


# ── T-F10 ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_measured_tags_read_both_columns_and_count_entries(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-F10: what has actually been used, beside what should be.

    ⚠️ **Reading only `content_publications.text` would have produced an empty
    list for exactly the post that motivated this feature.** That column carries
    what a channel showed, and the importer fills it — but for an entry posted
    FROM the ERP, `parse_adapter_result` stores the permalink and leaves the
    text empty. The tags of the 2026-08-22 post live in `content_items.body`
    and nowhere else.

    ⚠️ **And it counts ENTRIES, not occurrences.** A round whose body and whose
    three channel texts all say `#fern42` used one tag once. Counting four would
    make "the tag we use most" mean "the tag that went to the most channels".
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_so2d_f10@example.com",
    )
    fixture_session.add(
        ContentTag(
            tenant_id=tenant_id, tag="riverbend", tag_key="riverbend",
            group_label="Setting",
        )
    )
    await fixture_session.commit()

    # The real post, verbatim: body carries the tags, the publication row does
    # not — which is precisely the shape the ERP path produces.
    await _seed_finished(
        fixture_session, tenant_id, status="published",
        body="Morning light over the terrace at Fern42 #Riverbend #LookoutPoint",
        channels=(("x", "published", None),),
        occurred_at=datetime(2026, 8, 22, 13, 51),
    )
    # An imported round, the other shape: the text lives on the channel rows,
    # and the same tag on three channels is still one entry.
    imported = ContentItem(
        tenant_id=tenant_id, kind="social", status="published", source="import",
        source_key="round-x", body="", occurred_at=datetime(2026, 8, 13, 9, 0),
    )
    fixture_session.add(imported)
    await fixture_session.commit()
    await fixture_session.refresh(imported)
    for channel in ("facebook", "instagram", "x"):
        fixture_session.add(
            ContentPublication(
                item_id=imported.id, channel=channel, status="published",
                external_id=f"{channel}-1", text="Golden hour #Riverbend #fern42",
            )
        )
    await fixture_session.commit()

    listed = await client.get("/api/v1/content/tags", headers=headers)
    assert listed.status_code == 200, listed.text
    used = {u["tag"]: u for u in listed.json()["used"]}

    # Both columns were read.
    assert set(used) == {"Riverbend", "LookoutPoint", "fern42"}
    # Entries, not occurrences: #fern42 is on three channel rows of ONE entry.
    assert used["fern42"]["count"] == 1
    # And #Riverbend is in both entries.
    assert used["Riverbend"]["count"] == 2
    # ⚠️ The half that carries the point: what is used but on no list.
    assert used["Riverbend"]["curated"] is True
    assert used["LookoutPoint"]["curated"] is False
    assert used["fern42"]["curated"] is False
    # Busiest first, so the screen does not have to sort.
    assert [u["tag"] for u in listed.json()["used"]][0] == "Riverbend"


# ═════════════════════════════════════════════════════════════════════════════
# BLOG-1 — die Idea-Inbox: Hygiene, bevor der Composer läuft (T-G1 … T-G15)
#
# Neun `kind='idea'`-Zeilen lagen seit Juni in dieser Tabelle und liessen sich
# nicht anfassen — jeder Schreibweg war ihnen verschlossen, mit einer Begründung
# (`_assert_writable`), die für sie nachweislich nicht gilt: der Importer ist
# für Material INSERT-ONLY.
#
# Der teuerste Fund dieser Session steckt aber in T-G1: die Timeline war als
# NEGATION definiert (`NOT (manual AND draft)`), und eine Negation lässt jeden
# Wert durch, an den niemand gedacht hat. Material stand darum immer schon im
# Katalog der veröffentlichten Sachen, und `used`/`discarded` wären am Tag der
# Migration still dazugekommen — genau wie `planned` in Teil A.
#
#   T-G1   drei Ansichten, disjunkt: Material steht in der Inbox und in KEINER
#          der beiden anderen; `used`/`discarded` sickern nirgends durch
#   T-G2   die Inbox sortiert ältestes zuerst, und ein korrigiertes Datum
#          verschiebt die Zeile wirklich
#   T-G3   `occurred_at` per PATCH nur auf Material — auf allem anderen 422
#   T-G4   gesammeltes Material ist editierbar, ein importierter BEITRAG nicht
#   T-G5   merge: Bilder ans Ziel, Texte in Datumsreihenfolge, Verlierer `used`
#          mit Zeiger — und die Bilder bleiben AUCH am Verlierer
#   T-G6   dasselbe Bild an beiden Dubletten wird EINE Verknüpfung am Ziel
#   T-G7   „zum Artikel": neuer Blog-Entwurf, Firma vom MATERIAL statt vom
#          Anmelder, alle Quellen `used`
#   T-G8   verworfenes Material bleibt weg — der nächste Sammellauf legt es
#          nicht neu an
#   T-G9   gesammeltes Material lässt sich nicht hart löschen (es käme wieder)
#   T-G10  restore holt es zurück, mit seinen Bildern
#   T-G11  Material lässt sich nicht planen und steht nie in `/due`
#   T-G12  Mandanten-Isolation über alle vier neuen Wege
#   T-G13  die neuen Routen hängen am Modul-Gate und brauchen `manage`
#   T-G14  widersprüchliche Argumente werden benannt statt still verworfen
#   T-G15  erledigtes Material lässt sich nicht noch einmal kombinieren
# ═════════════════════════════════════════════════════════════════════════════


async def _seed_material(
    session: AsyncSession,
    tenant_id: int,
    *,
    body: str,
    occurred_at: datetime,
    source: str = "bot",
    source_key: Optional[str] = None,
    status: str = "draft",
    assets: tuple[int, ...] = (),
) -> ContentItem:
    """One piece of collected material, straight into the database.

    `assets` are seeds for `png()`, attached in the order given — position 0 is
    the preview, which is what the merge has to preserve.
    """
    item = ContentItem(
        tenant_id=tenant_id,
        kind="idea",
        status=status,
        source=source,
        source_key=source_key,
        body=body,
        occurred_at=occurred_at,
    )
    session.add(item)
    await session.commit()
    await session.refresh(item)
    for position, seed in enumerate(assets):
        stored = content_assets.store_bytes(png(seed), "image/png", files=content_assets.FileTransaction())
        asset = ContentAsset(
            tenant_id=tenant_id,
            kind="image",
            ref=stored["ref"],
            sha256=stored["sha256"],
            phash=stored["phash"],
            mime="image/png",
            byte_size=stored["byte_size"],
            origin="idea",
        )
        session.add(asset)
        await session.commit()
        await session.refresh(asset)
        session.add(
            ContentItemAsset(item_id=item.id, asset_id=asset.id, position=position)
        )
    await session.commit()
    return item


async def _item_columns(session: AsyncSession, item_id: int) -> tuple:
    """`(status, kind, source, body, tenant_id, merged_into_item_id)`.

    A COLUMN select for the reason `_planned_rows` spells out: these tests write
    through the API on another session, and `select(Model)` would hand back the
    stale instance this one already holds.
    """
    row = (
        await session.exec(
            select(
                ContentItem.status,
                ContentItem.kind,
                ContentItem.source,
                ContentItem.body,
                ContentItem.tenant_id,
                ContentItem.merged_into_item_id,
            ).where(ContentItem.id == item_id)
        )
    ).first()
    return tuple(row) if row is not None else ()


async def _asset_ids_of(session: AsyncSession, item_id: int) -> list[int]:
    """The asset ids attached to one item, IN POSITION ORDER."""
    rows = (
        await session.exec(
            select(ContentItemAsset.asset_id)
            .where(ContentItemAsset.item_id == item_id)
            .order_by(ContentItemAsset.position)
        )
    ).all()
    return list(rows)


# ── T-G1 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_material_lives_in_the_inbox_and_in_neither_other_view(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int
):
    """T-G1: the three views are disjoint, and material is not "what went out".

    ⚠️ **The half that carries the session is the second block of assertions.**
    Before BLOG-1 the timeline was the NEGATION of the drafts view, so a
    `kind='idea'` row — `source='bot'`, so not "written here" — satisfied it and
    sat in the catalogue of published work behind a "Never published" badge. Two
    more values would have joined it the day the migration ran.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog1-views@example.com"
    )
    pending = await _seed_material(
        fixture_session, tenant_id, body="Sunset over the dunes",
        occurred_at=datetime(2026, 8, 10, 17, 0), source_key="2026-08-10_dunes",
    )
    used = await _seed_material(
        fixture_session, tenant_id, body="Already written up",
        occurred_at=datetime(2026, 8, 11, 9, 0), source_key="2026-08-11_written",
        status="used",
    )
    dropped = await _seed_material(
        fixture_session, tenant_id, body="Blurred, not worth it",
        occurred_at=datetime(2026, 8, 12, 9, 0), source_key="2026-08-12_blurred",
        status="discarded",
    )
    draft = await _seed_draft(fixture_session, tenant_id, body="A social round")
    gone = await _seed_finished(
        fixture_session, tenant_id, body="This one went out", status="published",
        channels=(("x", "published", None),),
    )

    async def ids(query: str) -> set:
        response = await client.get(f"/api/v1/content/items?{query}", headers=headers)
        assert response.status_code == 200, response.text
        return {item["id"] for item in response.json()["items"]}

    # The inbox holds all three states of material and nothing else.
    assert await ids("inbox=true") == {pending.id, used.id, dropped.id}
    # Pending only, which is what the screen asks for by default.
    assert await ids("inbox=true&status=draft") == {pending.id}
    assert await ids("inbox=true&status=used&status=discarded") == {used.id, dropped.id}

    # ⚠️ The regression this session exists to prevent: no piece of material, in
    # any state, appears in the record of what went out.
    assert await ids("") == {gone.id}
    assert await ids("drafts=true") == {draft.id}

    # Two views at once is a caller bug, not a union.
    both = await client.get(
        "/api/v1/content/items?inbox=true&drafts=true", headers=headers
    )
    assert both.status_code == 422, both.text


# ── T-G2, T-G3, T-G4 ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_inbox_is_ordered_by_a_date_that_can_be_corrected(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int
):
    """T-G2/T-G3/T-G4: the ordering IS the date, and the date can be fixed.

    the operator’s choice in the BLOG-1 scope sync, over a separate rank column: the
    inbox is a timeline, so a correction corrects the timeline instead of adding
    a second sort key that is only sometimes filled.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog1-order@example.com"
    )
    first = await _seed_material(
        fixture_session, tenant_id, body="Arrived first",
        occurred_at=datetime(2026, 8, 1, 8, 0), source_key="a",
    )
    second = await _seed_material(
        fixture_session, tenant_id, body="Arrived second",
        occurred_at=datetime(2026, 8, 5, 8, 0), source_key="b",
    )

    listed = await client.get(
        "/api/v1/content/items?inbox=true&status=draft", headers=headers
    )
    # Oldest first — the order it happened in is the order it gets told in.
    assert [item["id"] for item in listed.json()["items"]] == [first.id, second.id]

    # T-G4: collected material IS editable, even though `source='bot'`. The
    # importer is insert-only for it, so nothing overwrites this.
    edited = await client.patch(
        f"/api/v1/content/items/{second.id}",
        headers=headers,
        json={"body": "Arrived second, and Rupert was there too"},
    )
    assert edited.status_code == 200, edited.text
    assert "Rupert was there" in edited.json()["body"]

    # T-G2: the correction moves the row, and it survives the round trip as
    # naive UTC — an offset is stripped, not stored.
    moved = await client.patch(
        f"/api/v1/content/items/{second.id}",
        headers=headers,
        json={"occurred_at": "2026-07-20T10:00:00+02:00"},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["occurred_at"].startswith("2026-07-20T08:00")

    listed = await client.get(
        "/api/v1/content/items?inbox=true&status=draft", headers=headers
    )
    assert [item["id"] for item in listed.json()["items"]] == [second.id, first.id]

    # T-G3: the date is the INBOX's ordering and nothing else's. On a draft the
    # column is the creation time, and on a published entry it is when it went
    # out — letting a caller set it there would rewrite the record.
    draft = await _seed_draft(fixture_session, tenant_id, body="A social round")
    refused = await client.patch(
        f"/api/v1/content/items/{draft.id}",
        headers=headers,
        json={"occurred_at": "2026-07-20T10:00:00Z"},
    )
    assert refused.status_code == 422, refused.text

    # T-G3, the other half: the column is NOT NULL, so `null` gets a sentence
    # rather than a 500 — `scheduled_at` is cleared that way, so somebody will
    # reach for the same shape here.
    nulled = await client.patch(
        f"/api/v1/content/items/{first.id}", headers=headers,
        json={"occurred_at": None},
    )
    assert nulled.status_code == 422, nulled.text

    # T-G4, the load-bearing half: the guard still stands where it means
    # something. An entry the importer really does own stays refused.
    imported = ContentItem(
        tenant_id=tenant_id, kind="social", status="published", source="import",
        source_key=None, body="Reconstructed from Facebook",
        occurred_at=datetime(2026, 8, 2, 9, 0),
    )
    fixture_session.add(imported)
    await fixture_session.commit()
    await fixture_session.refresh(imported)
    locked = await client.patch(
        f"/api/v1/content/items/{imported.id}", headers=headers, json={"body": "no"},
    )
    assert locked.status_code == 409, locked.text


# ── T-G5, T-G6 ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_merging_duplicates_moves_the_pictures_and_keeps_the_loser_whole(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int
):
    """T-G5/T-G6: the same afternoon, collected twice, becomes one tile.

    ⚠️ **The pictures are COPIED, not moved**, and one assertion here is the
    whole reason: `/restore` has to give the material back AS IT WAS, or
    "discarded is reversible" is a half-truth — the tile would return stripped
    of exactly the pictures that made it worth keeping.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog1-merge@example.com"
    )
    keeper = await _seed_material(
        fixture_session, tenant_id, body="Rupert's birthday on the lawn",
        occurred_at=datetime(2026, 8, 15, 18, 0), source_key="keep", assets=(1, 2),
    )
    # ⚠️ **TWO duplicates, and the dates run against the request order on
    # purpose.** With a single loser this test cannot see an ordering bug at
    # all: reversing a one-element list changes nothing, and the keeper's text
    # leads by construction. A mutation probe that flipped the sort stayed green
    # against the first version of this gate, which is how the second duplicate
    # got here.
    older = await _seed_material(
        fixture_session, tenant_id, body="Cake, and the neighbours came",
        occurred_at=datetime(2026, 8, 15, 9, 0), source_key="dup", assets=(3,),
    )
    midday = await _seed_material(
        fixture_session, tenant_id, body="Then everyone moved to the shade",
        occurred_at=datetime(2026, 8, 15, 13, 0), source_key="dup2", assets=(6,),
    )
    keeper_assets = await _asset_ids_of(fixture_session, keeper.id)
    older_assets = await _asset_ids_of(fixture_session, older.id)
    midday_assets = await _asset_ids_of(fixture_session, midday.id)
    assets_before = await _count_rows(fixture_session, ContentAsset, tenant_id)

    merged = await client.post(
        "/api/v1/content/items/combine",
        headers=headers,
        json={
            # Newest first in the request; the answer must not follow it.
            "item_ids": [keeper.id, midday.id, older.id],
            "mode": "merge",
            "keep_id": keeper.id,
        },
    )
    assert merged.status_code == 200, merged.text
    assert merged.json()["id"] == keeper.id

    # The kept tile's own text leads even though both duplicates are older —
    # somebody chose this one, and demoting its text would contradict that.
    # Behind it the duplicates run oldest first, whatever order they arrived in.
    status, _, _, body, _, pointer = await _item_columns(fixture_session, keeper.id)
    assert body == (
        "Rupert's birthday on the lawn\n\n"
        "Cake, and the neighbours came\n\n"
        "Then everyone moved to the shade"
    )
    assert (status, pointer) == ("draft", None), "the survivor stays in the inbox"

    # The duplicates' pictures are appended AFTER the keeper's, in the same
    # order as their text.
    assert await _asset_ids_of(fixture_session, keeper.id) == (
        keeper_assets + older_assets + midday_assets
    )
    # No file was copied — the join table grew, the bucket did not.
    assert await _count_rows(fixture_session, ContentAsset, tenant_id) == assets_before

    # Both losers left the inbox and say where their content went.
    for loser, own_assets in ((older, older_assets), (midday, midday_assets)):
        status, _, _, _, _, pointer = await _item_columns(fixture_session, loser.id)
        assert (status, pointer) == ("used", keeper.id)
        # ⚠️ …and each still has its own picture, so restoring gives it back
        # whole. This is the assertion that decides copy-versus-move.
        assert await _asset_ids_of(fixture_session, loser.id) == own_assets

    # T-G6: the same photo on both duplicates is ONE link on the result.
    twin_a = await _seed_material(
        fixture_session, tenant_id, body="A", occurred_at=datetime(2026, 8, 3, 9, 0),
        source_key="twin-a", assets=(7,),
    )
    twin_b = await _seed_material(
        fixture_session, tenant_id, body="B", occurred_at=datetime(2026, 8, 3, 10, 0),
        source_key="twin-b",
    )
    shared = (await _asset_ids_of(fixture_session, twin_a.id))[0]
    fixture_session.add(
        ContentItemAsset(item_id=twin_b.id, asset_id=shared, position=0)
    )
    await fixture_session.commit()

    twinned = await client.post(
        "/api/v1/content/items/combine",
        headers=headers,
        json={"mode": "merge", "item_ids": [twin_a.id, twin_b.id], "keep_id": twin_a.id},
    )
    assert twinned.status_code == 200, twinned.text
    assert await _asset_ids_of(fixture_session, twin_a.id) == [shared]


# ── T-G7 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_pulling_material_into_an_article_takes_the_companys_side(
    client: AsyncClient, fixture_session: AsyncSession, admin_user,
    tenant_id: int, other_tenant_id: int,
):
    """T-G7: several pieces of material become one blog draft, in date order.

    ⚠️ **The article inherits the company of its MATERIAL, not the active one**,
    and that is the fix for a finding recorded on 2026-08-23: `create_draft`
    takes `user.default_tenant_id`, so both hand-written entries on production
    landed under Umber Works while the whole catalogue sits under Fern42 —
    because that happened to be the company selected at the moment of saving.
    """
    # A user whose ACTIVE company is the OTHER one, but who may hold both.
    user = await create_user_via_api(
        client, auth_headers(admin_user), other_tenant_id,
        email="blog1-article@example.com", full_access=False,
    )
    granted = await client.put(
        f"/api/v1/users/{user['id']}/permissions",
        headers=auth_headers(admin_user),
        json={
            "modules": {"marketing": "manage"},
            "tenant_ids": [tenant_id, other_tenant_id],
        },
    )
    assert granted.status_code == 200, granted.text
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "blog1-article@example.com", "password": "TestPass123"},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    late = await _seed_material(
        fixture_session, tenant_id, body="Then the storm came in",
        occurred_at=datetime(2026, 8, 9, 16, 0), source_key="storm", assets=(4,),
    )
    early = await _seed_material(
        fixture_session, tenant_id, body="We set out at six",
        occurred_at=datetime(2026, 8, 9, 6, 0), source_key="dawn", assets=(5,),
    )
    early_assets = await _asset_ids_of(fixture_session, early.id)
    late_assets = await _asset_ids_of(fixture_session, late.id)

    article = await client.post(
        "/api/v1/content/items/combine",
        headers=headers,
        json={
            "mode": "article",
            "item_ids": [late.id, early.id],
            "title": "A day on the ridge",
        },
    )
    assert article.status_code == 200, article.text
    article_id = article.json()["id"]
    assert article_id not in (late.id, early.id), "an article is a NEW entry"

    status, kind, source, body, article_tenant, pointer = await _item_columns(
        fixture_session, article_id
    )
    assert (status, kind, source) == ("draft", "blog", "manual")
    # The order is the material's, not the request's.
    #
    # ⚠️ **The markers arrived in BLOG-3 and this line moved with them.** Both
    # pieces of material carry a picture, so each gets a gallery marker after
    # its own text — that is what lets the article keep "these photographs
    # belong to that afternoon" through the AI draft that replaces this body
    # wholesale. The ORDER assertion, which is what this gate is actually
    # about, is unchanged: the early piece leads although the request listed
    # the late one first.
    assert body == (
        "We set out at six\n[gallery:" + str(early.id) + "]"
        "\n\n"
        "Then the storm came in\n[gallery:" + str(late.id) + "]"
    ), body
    # ⚠️ The company of the material, not the one the writer had selected.
    assert article_tenant == tenant_id != other_tenant_id
    assert pointer is None
    assert article.json()["title"] == "A day on the ridge"
    # Pictures in the same order as the text.
    assert await _asset_ids_of(fixture_session, article_id) == early_assets + late_assets

    for source_item in (late, early):
        status, _, _, _, _, pointer = await _item_columns(
            fixture_session, source_item.id
        )
        assert (status, pointer) == ("used", article_id)

    # And the new draft is where drafts are — not in the inbox, not in the record.
    drafts = await client.get("/api/v1/content/items?drafts=true", headers=headers)
    assert article_id in {item["id"] for item in drafts.json()["items"]}
    inbox = await client.get(
        "/api/v1/content/items?inbox=true&status=draft", headers=headers
    )
    assert inbox.json()["items"] == []


# ── T-G8, T-G9, T-G10 ────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_discarded_material_stays_gone_and_can_come_back(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    tmp_path,
):
    """T-G8/T-G9/T-G10: why discard is a state and delete is refused.

    ⚠️ **The measurement this whole design stands on runs here.** The collection
    job re-reads the `/idea` folder every time and recognises material by
    `(tenant_id, kind, source_key)`. Discard keeps the row, so a second run
    creates nothing. A hard delete would remove the key, and the very next run
    would put the material straight back in front of somebody — a delete that
    undoes itself within the hour.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog1-discard@example.com"
    )
    folder = tmp_path / "2026-08-14_blurred-lawn"
    folder.mkdir()
    (folder / "meta.md").write_text(
        "---\ndate: 2026-08-14\n---\n\n# Caption\n\nBlurred, not worth it\n",
        encoding="utf-8",
    )
    (folder / "a.png").write_bytes(RED)

    records = content_import.read_idea_items(str(tmp_path))
    created = await content_import.apply_records(fixture_session, tenant_id, records)
    assert created["items_created"] == 1
    item_id = (
        await fixture_session.exec(
            select(ContentItem.id).where(
                ContentItem.tenant_id == tenant_id, ContentItem.kind == "idea"
            )
        )
    ).first()

    # T-G9: the honest refusal, with the alternative named in the message.
    deleted = await client.delete(f"/api/v1/content/items/{item_id}", headers=headers)
    assert deleted.status_code == 409, deleted.text
    assert "collection run" in deleted.json()["detail"]

    discarded = await client.post(
        f"/api/v1/content/items/{item_id}/discard", headers=headers
    )
    assert discarded.status_code == 200, discarded.text
    assert discarded.json()["status"] == "discarded"
    assert discarded.json()["merged_into_item_id"] is None

    # T-G8: the run that would have brought it back finds it and moves on.
    again = await content_import.apply_records(fixture_session, tenant_id, records)
    assert again["items_created"] == 0, "the row is still there, so nothing is recreated"
    status, *_ = await _item_columns(fixture_session, item_id)
    assert status == "discarded", "and the import did not reset its state either"

    # It is out of the pending list but findable under what has been handled.
    pending = await client.get(
        "/api/v1/content/items?inbox=true&status=draft", headers=headers
    )
    assert pending.json()["items"] == []

    # Editing it is refused with a sentence about MATERIAL, not about posting.
    frozen = await client.patch(
        f"/api/v1/content/items/{item_id}", headers=headers, json={"body": "no"},
    )
    assert frozen.status_code == 409, frozen.text
    assert "left the inbox" in frozen.json()["detail"]

    # T-G10: and it comes back whole.
    assets_before = await _asset_ids_of(fixture_session, item_id)
    assert assets_before, "the fixture must actually carry a picture"
    restored = await client.post(
        f"/api/v1/content/items/{item_id}/restore", headers=headers
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["status"] == "draft"
    assert await _asset_ids_of(fixture_session, item_id) == assets_before
    # Restoring something already in the inbox is a caller bug, not a no-op.
    twice = await client.post(
        f"/api/v1/content/items/{item_id}/restore", headers=headers
    )
    assert twice.status_code == 409, twice.text


# ── T-G11 ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_material_cannot_be_scheduled_and_never_becomes_due(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int
):
    """T-G11: opening the write lock must not open a path to the posting queue.

    ⚠️ **A real hazard rather than a tidy one.** A HAND-WRITTEN item of kind
    `idea` carries `source='manual', status='draft'` — exactly the pair
    `list_due_drafts` fetches. Without this refusal the bot would have taken raw
    material and posted it as a composed round.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog1-schedule@example.com"
    )
    created = await client.post(
        "/api/v1/content/items",
        headers=headers,
        json={"kind": "idea", "body": "Raw material typed by hand"},
    )
    assert created.status_code == 201, created.text
    item_id = created.json()["id"]

    when = (datetime.utcnow() + timedelta(hours=1)).isoformat() + "Z"
    scheduled = await client.post(
        f"/api/v1/content/items/{item_id}/schedule",
        headers=headers,
        json={"scheduled_at": when, "channels": ["facebook"]},
    )
    assert scheduled.status_code == 409, scheduled.text
    assert "not a post" in scheduled.json()["detail"]

    # Nothing was written on the way to the refusal.
    assert await _planned_rows(fixture_session, item_id) == []

    # ⚠️ **The second door, and it is the one that took finding.** `/schedule`
    # is not the only way to set a plan time: PATCH writes `scheduled_at` and
    # the channel set as well, so closing only the obvious route would have left
    # material queueable by the path nobody looks at.
    patched = await client.patch(
        f"/api/v1/content/items/{item_id}",
        headers=headers,
        json={"scheduled_at": when, "channels": ["facebook"]},
    )
    assert patched.status_code == 409, patched.text
    assert await _planned_rows(fixture_session, item_id) == []

    # Clearing is not queueing, so it stays allowed — otherwise material that
    # somehow acquired a time could never lose it again.
    cleared = await client.patch(
        f"/api/v1/content/items/{item_id}",
        headers=headers,
        json={"scheduled_at": None, "channels": []},
    )
    assert cleared.status_code == 200, cleared.text

    # And turning it into a social round in the SAME call is legitimate: by then
    # it is not material any more.
    converted = await client.patch(
        f"/api/v1/content/items/{item_id}",
        headers=headers,
        json={"kind": "social", "scheduled_at": when, "channels": ["facebook"]},
    )
    assert converted.status_code == 200, converted.text
    assert converted.json()["planned_channels"] == ["facebook"]

    # ⚠️ Back to material for the last assertion, so `/due` is measured against
    # an item that IS an idea. (It also proves the conversion is reversible.)
    back = await client.patch(
        f"/api/v1/content/items/{item_id}",
        headers=headers,
        json={"kind": "idea", "scheduled_at": None, "channels": []},
    )
    assert back.status_code == 200, back.text

    due = await client.get("/api/v1/content/due", headers=headers)
    assert due.status_code == 200, due.text
    assert [item["id"] for item in due.json()["items"]] == []


# ── T-G12, T-G13 ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_inbox_is_tenant_isolated_and_behind_the_module_gate(
    client: AsyncClient, fixture_session: AsyncSession, admin_user,
    tenant_id: int, other_tenant_id: int,
):
    """T-G12/T-G13: four new ways in, and every one of them filters and gates."""
    theirs = await _drafting_headers(
        client, admin_user, other_tenant_id, "blog1-theirs@example.com"
    )
    ours = await _seed_material(
        fixture_session, tenant_id, body="Ours", source_key="ours",
        occurred_at=datetime(2026, 8, 6, 9, 0),
    )
    yours = await _seed_material(
        fixture_session, other_tenant_id, body="Theirs", source_key="theirs",
        occurred_at=datetime(2026, 8, 6, 10, 0),
    )

    # Each side sees only its own material.
    listed = await client.get("/api/v1/content/items?inbox=true", headers=theirs)
    assert [item["id"] for item in listed.json()["items"]] == [yours.id]

    # 404, not 403 — "exists but is not yours" is itself information.
    for path in (f"{ours.id}/discard", f"{ours.id}/restore"):
        blocked = await client.post(f"/api/v1/content/items/{path}", headers=theirs)
        assert blocked.status_code == 404, (path, blocked.text)
    patched = await client.patch(
        f"/api/v1/content/items/{ours.id}", headers=theirs, json={"body": "no"},
    )
    assert patched.status_code == 404, patched.text

    reaching = await client.post(
        "/api/v1/content/items/combine",
        headers=theirs,
        json={"mode": "article", "item_ids": [yours.id, ours.id]},
    )
    assert reaching.status_code == 404, reaching.text
    assert str(ours.id) in reaching.json()["detail"], "the message names which id"
    # And the refusal wrote nothing — no article, no changed state.
    status, *_ = await _item_columns(fixture_session, yours.id)
    assert status == "draft"

    # T-G13: no `marketing`, no inbox.
    await create_user_via_api(
        client, auth_headers(admin_user), tenant_id,
        email="blog1-outsider@example.com", full_access=False,
    )
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "blog1-outsider@example.com", "password": "TestPass123"},
    )
    no_module = {"Authorization": f"Bearer {login.json()['access_token']}"}
    for method, path, payload in (
        ("get", "/api/v1/content/items?inbox=true", None),
        ("post", f"/api/v1/content/items/{ours.id}/discard", None),
        ("post", f"/api/v1/content/items/{ours.id}/restore", None),
        ("post", "/api/v1/content/items/combine",
         {"mode": "article", "item_ids": [ours.id]}),
    ):
        call = getattr(client, method)
        response = await (
            call(path, headers=no_module, json=payload) if payload is not None
            else call(path, headers=no_module)
        )
        assert response.status_code == 403, (path, response.status_code)

    # …and reading needs less than writing: `view` may look, not touch.
    viewer = await _drafting_headers(
        client, admin_user, tenant_id, "blog1-viewer@example.com", level="view",
    )
    reading = await client.get("/api/v1/content/items?inbox=true", headers=viewer)
    assert reading.status_code == 200, reading.text
    denied = await client.post(
        f"/api/v1/content/items/{ours.id}/discard", headers=viewer
    )
    assert denied.status_code == 403, denied.text
    denied = await client.post(
        "/api/v1/content/items/combine",
        headers=viewer,
        json={"mode": "article", "item_ids": [ours.id]},
    )
    assert denied.status_code == 403, denied.text


@pytest.mark.asyncio
async def test_material_of_two_companies_cannot_be_combined(
    client: AsyncClient, fixture_session: AsyncSession, admin_user,
    tenant_id: int, other_tenant_id: int,
):
    """T-G12, the half that needs somebody who holds BOTH companies.

    ⚠️ This is the only shape in which the check can fire, and it is the shape
    the operator is in — anyone holding one company is stopped by `tenant_scope` a
    step earlier, with a 404. Without it a Fern42 photo could end up linked from
    an Umber Works article, and `content_assets` carries its own `tenant_id`
    that would then disagree with the item pointing at it.
    """
    user = await create_user_via_api(
        client, auth_headers(admin_user), tenant_id,
        email="blog1-bothcos@example.com", full_access=False,
    )
    granted = await client.put(
        f"/api/v1/users/{user['id']}/permissions",
        headers=auth_headers(admin_user),
        json={
            "modules": {"marketing": "manage"},
            "tenant_ids": [tenant_id, other_tenant_id],
        },
    )
    assert granted.status_code == 200, granted.text
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "blog1-bothcos@example.com", "password": "TestPass123"},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    ours = await _seed_material(
        fixture_session, tenant_id, body="Ours", source_key="both-ours",
        occurred_at=datetime(2026, 8, 6, 9, 0),
    )
    theirs = await _seed_material(
        fixture_session, other_tenant_id, body="Theirs", source_key="both-theirs",
        occurred_at=datetime(2026, 8, 6, 10, 0),
    )

    # Both are visible to this reader, which is precisely why the check exists.
    listed = await client.get("/api/v1/content/items?inbox=true", headers=headers)
    assert {item["id"] for item in listed.json()["items"]} == {ours.id, theirs.id}

    mixed = await client.post(
        "/api/v1/content/items/combine",
        headers=headers,
        json={"mode": "article", "item_ids": [ours.id, theirs.id]},
    )
    assert mixed.status_code == 422, mixed.text
    assert "different companies" in mixed.json()["detail"]
    # And nothing was written on the way to the refusal.
    for item in (ours, theirs):
        status, *_ = await _item_columns(fixture_session, item.id)
        assert status == "draft"


# ── T-G14, T-G15 ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_contradictory_combine_is_named_rather_than_half_obeyed(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int
):
    """T-G14/T-G15: what the route refuses, and why silence would be worse.

    ⚠️ One case here would have gone unnoticed: `article` WITH a `keep_id` is
    almost certainly a merge somebody mis-typed, and quietly ignoring the field
    would answer with a brand-new article and no hint that half the request was
    dropped.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog1-combine@example.com"
    )
    one = await _seed_material(
        fixture_session, tenant_id, body="One", source_key="c-one",
        occurred_at=datetime(2026, 8, 7, 9, 0),
    )
    two = await _seed_material(
        fixture_session, tenant_id, body="Two", source_key="c-two",
        occurred_at=datetime(2026, 8, 7, 10, 0),
    )

    for payload, why in (
        ({"mode": "sideways", "item_ids": [one.id]}, "unknown mode"),
        ({"mode": "merge", "item_ids": [one.id, two.id]}, "merge without a winner"),
        ({"mode": "merge", "item_ids": [one.id], "keep_id": one.id}, "merge of one"),
        ({"mode": "merge", "item_ids": [one.id, two.id], "keep_id": 999999},
         "winner not among the selection"),
        ({"mode": "article", "item_ids": [one.id], "keep_id": one.id},
         "keep_id where it means nothing"),
        ({"mode": "merge", "item_ids": [one.id, two.id], "keep_id": one.id,
          "title": "no"}, "title where it means nothing"),
        ({"mode": "article", "item_ids": []}, "nothing selected"),
        ({"mode": "article", "item_ids": list(range(1, 60))}, "over the cap"),
    ):
        response = await client.post(
            "/api/v1/content/items/combine", headers=headers, json=payload
        )
        assert response.status_code == 422, (why, response.status_code, response.text)

    # A published entry is not material and cannot be folded into an article.
    gone = await _seed_finished(
        fixture_session, tenant_id, body="Already out", status="published",
        channels=(("x", "published", None),),
    )
    wrong_kind = await client.post(
        "/api/v1/content/items/combine",
        headers=headers,
        json={"mode": "article", "item_ids": [one.id, gone.id]},
    )
    assert wrong_kind.status_code == 409, wrong_kind.text

    # ⚠️ **A social DRAFT is the case that isolates `_assert_material`**, and
    # the published entry above cannot: with the kind check disabled it is
    # still refused, by the status check one line further down. A probe that
    # removed `_assert_material` entirely stayed green against this gate until
    # these three calls were added — the test was asserting a number rather
    # than a rule.
    social_draft = await _seed_draft(
        fixture_session, tenant_id, body="A social round somebody is writing"
    )
    for payload in (
        {"mode": "article", "item_ids": [social_draft.id]},
        {"mode": "merge", "item_ids": [one.id, social_draft.id], "keep_id": one.id},
    ):
        not_material = await client.post(
            "/api/v1/content/items/combine", headers=headers, json=payload
        )
        assert not_material.status_code == 409, not_material.text
        assert "not raw material" in not_material.json()["detail"]
    # And the same rule guards the other two ways in — without it a social
    # draft, whose status IS `draft`, would be quietly discarded.
    discarded = await client.post(
        f"/api/v1/content/items/{social_draft.id}/discard", headers=headers
    )
    assert discarded.status_code == 409, discarded.text
    status, *_ = await _item_columns(fixture_session, social_draft.id)
    assert status == "draft", "the refusal wrote nothing"

    # T-G15: material that has already been handled cannot be used twice — the
    # second article would carry text that is already in the first one.
    used = await client.post(
        "/api/v1/content/items/combine",
        headers=headers,
        json={"mode": "article", "item_ids": [one.id, two.id]},
    )
    assert used.status_code == 200, used.text
    again = await client.post(
        "/api/v1/content/items/combine",
        headers=headers,
        json={"mode": "article", "item_ids": [one.id]},
    )
    assert again.status_code == 409, again.text
    assert "already left the inbox" in again.json()["detail"]


# ═════════════════════════════════════════════════════════════════════════════
# BLOG-2 — der Composer schlaegt Artikel vor (T-H1 … T-H11)
#
# Die Session loest die Schuld ein, die SO-2 Teil A benannt hat: die
# Stimm-Spezifikation existierte zweimal, im Bot und im ERP. Ab hier ist sie
# eine ZEILE, und der Code haelt bewusst keinen Vorgabetext — deshalb ist T-H2
# das teuerste Tor der Reihe.
#
#   T-H1   EIN Druck ist EIN Aufruf, und die Form-Anweisung steckt darin
#   T-H2   ohne Stimm-Spezifikation wird NICHT generiert und NICHTS bezahlt
#   T-H3   Stil-Anker: nur veroeffentlichte Blog-Eintraege derselben Firma,
#          laengste zuerst, gedeckelt
#   T-H3b  ein Entwurf kann nie sein eigener Anker sein — beide Haelften gemessen
#   T-H4   die Bild-Beschreibungen stehen im Prompt, in Reihenfolge
#   T-H6   nur Blog-Entwuerfe, und zwar ohne einen einzigen Anbieter-Aufruf
#   T-H7   append-only: v2 entsteht, eine identische Speicherung nicht
#   T-H8   Mandanten-Isolation ueber Spezifikation UND Anker
#   T-H10  ein Lauf hinterlaesst eine Zeile im Kosten-Protokoll, unter DIESEM Task
#   T-H11  ein zu grosser Korpus wird GEKUERZT und das Fehlende BENANNT
#
# ⚠️ **T-H5 und T-H9 sind bewusst WEG, und beide aus einem eigenen Grund.**
#
# T-H5 pruefte, dass ein gescheiterter Winkel die anderen zwei nicht mitreisst.
# Seit der Durchspielrunde (2026-08-28) gibt es einen Aufruf statt drei, und ein
# einzelner Aufruf kann nicht teilweise gelingen — das Tor hatte keinen
# Gegenstand mehr.
#
# T-H9 pruefte, dass die neuen Routen am Modul-Gate haengen. Das war schon
# bewiesen, zweimal, in dieser Datei: `test_every_route_is_behind_the_module_gate`
# und `test_reading_needs_view_but_the_pull_needs_manage`, dessen Docstring die
# Begruendung selbst nennt — *"the level falls out of the method"*.
# `require_module` ist EINE Dependency, EINMAL in `router.py` verdrahtet; ist sie
# fuer einen Router bewiesen, erbt jede weitere Route auf demselben Router das
# per Konstruktion. Das Tor konnte nur rot werden, wenn die Verdrahtung bricht —
# und dann gehen die beiden bestehenden zuerst rot. Aufgefallen ist es durch
# the operator’s Frage vom 2026-08-28, ob hier Tokens in unnoetige Tests fliessen.
#
# ⚠️ Das ist KEINE Aufweichung der Pflichtregel aus `CLAUDE.md`: eine neue
# TABELLE bekommt ihren Mandanten-Test (T-H8 tut genau das fuer
# `content_voice_specs` und die Anker-Abfrage). Der Unterschied ist **neue
# Abfrage** gegen **neue Route hinter demselben Gate**.
# ═════════════════════════════════════════════════════════════════════════════


def _ai_config(task: str, max_input_tokens: int = 12_000) -> AiProviderConfig:
    return AiProviderConfig(
        task=task,
        base_url="https://provider.test/v1",
        model="test-writer",
        api_key="k",
        timeout_seconds=30,
        max_input_tokens=max_input_tokens,
        sources={},
    )


def _resolver(make_config):
    """A stand-in for `ai_provider.resolve` that ECHOES the key it was asked for.

    ⚠️ **The echo is the whole reason this is a function and not a constant,
    and the first version got it wrong.** It returned a config with
    `task="content_draft"` hardcoded, so the usage row carried that name no
    matter which task the route had actually requested — and a probe that
    swapped `TASK_CONTENT_DRAFT` for `TASK_MAIL_DRAFT` left T-H10 green. The
    gate was measuring the stub's opinion of itself.

    `config.task` is what `ai_client` writes into `ai_usage_log`, so echoing
    the key is what makes "articles are billed as articles" a fact about the
    route rather than about this file.
    """
    async def resolve(session, task_key):
        return make_config(task_key)

    return resolve


class _Provider:
    def __init__(self, calls: list, failing: set):
        self.calls = calls
        self.failing = failing

    def prompts(self) -> list:
        """Every assembled request as one string, system and user together."""
        return [
            "\n\n".join(m["content"] for m in call["messages"]) for call in self.calls
        ]


@pytest.fixture
def provider(monkeypatch):
    """Capture what would have gone to the provider, and answer plausibly.

    ⚠️ **`_post` is the seam, not `call_chat`.** Patching the client itself
    would skip the two things that make `ai_client` worth going through at all:
    the input budget and the usage row. Everything above the socket therefore
    runs for real, which is what makes T-H10 and T-H11 mean anything.
    """
    calls: list = []
    failing: set = set()

    async def fake_post(url, payload, headers, timeout):
        calls.append(payload)
        text = "\n\n".join(m["content"] for m in payload["messages"])
        for marker in failing:
            if marker in text:
                raise httpx.ConnectError("provider refused")
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ARTICLE from " + payload["model"]}}],
                "usage": {
                    "prompt_tokens": 900,
                    "completion_tokens": 400,
                    "total_tokens": 1300,
                },
            },
        )

    monkeypatch.setattr(ai_client, "_post", fake_post)
    monkeypatch.setattr(
        content_api.ai_provider, "resolve", _resolver(lambda key: _ai_config(key))
    )
    return _Provider(calls=calls, failing=failing)


async def _seed_article(
    session: AsyncSession,
    tenant_id: int,
    *,
    body: str,
    status: str = "draft",
    title: Optional[str] = None,
    assets: tuple = (),
) -> ContentItem:
    """One blog entry. `assets` are `(png seed, alt text)` in attach order."""
    item = ContentItem(
        tenant_id=tenant_id,
        kind="blog",
        status=status,
        source="manual",
        source_key=None,
        title=title,
        body=body,
        occurred_at=datetime(2026, 8, 20, 12, 0),
    )
    session.add(item)
    await session.commit()
    await session.refresh(item)
    for position, (seed, alt) in enumerate(assets):
        stored = content_assets.store_bytes(png(seed), "image/png", files=content_assets.FileTransaction())
        asset = ContentAsset(
            tenant_id=tenant_id,
            kind="image",
            ref=stored["ref"],
            sha256=stored["sha256"],
            phash=stored["phash"],
            mime="image/png",
            byte_size=stored["byte_size"],
            alt_text=alt or None,
            origin="upload",
        )
        session.add(asset)
        await session.commit()
        await session.refresh(asset)
        session.add(
            ContentItemAsset(item_id=item.id, asset_id=asset.id, position=position)
        )
    await session.commit()
    return item


async def _seed_voice(
    session: AsyncSession, tenant_id: int, body: str, version: int = 1
) -> ContentVoiceSpec:
    row = ContentVoiceSpec(
        tenant_id=tenant_id, version=version, body=body, note="seeded"
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def _usage_count(session_factory, task: str) -> int:
    from sqlalchemy import func as sa_func

    from app.models.ai_config import AiUsageLog

    async with session_factory() as session:
        return (
            await session.exec(
                select(sa_func.count(AiUsageLog.id)).where(AiUsageLog.task == task)
            )
        ).one()


# ── T-H1 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_one_press_is_one_call_carrying_the_article_shape(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
    provider,
):
    """T-H1: exactly one provider call, and the shape instruction is in it.

    ⚠️ **The count is the assertion that would have caught the old behaviour.**
    Until the Durchspielrunde on 2026-08-28 this route made THREE calls, one per
    angle, at roughly 11 US cents a press. the operator’s answer after using it was
    that he does the final pass himself, so the second and third opinion were
    paid for and unwanted. A regression back to three would be invisible in the
    output and visible only on the bill — so it is counted here.

    The second half stops the opposite mistake: dropping the angles could have
    taken the shape instruction with them, leaving a prompt that says nothing
    about how the article is built. `ARTICLE_SHAPE` is the wording the operator picked
    out of three on real material, so it has to reach the model verbatim.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog2-angles@example.com"
    )
    await _seed_voice(fixture_session, tenant_id, "Write like the farm.")
    item = await _seed_article(
        fixture_session, tenant_id, body="Solar went up on the roof today."
    )

    response = await client.post(
        f"/api/v1/content/items/{item.id}/suggest", headers=headers
    )
    assert response.status_code == 200, response.text
    payload = response.json()

    assert len(provider.calls) == 1, "one press, one paid call"
    assert payload["model"] == "test-writer"
    assert payload["text"], "the draft comes back as one text, not a list"

    prompt = provider.prompts()[0]
    assert content_ai.ARTICLE_SHAPE in prompt
    assert "Solar went up on the roof today." in prompt


# ── T-H2 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_without_a_voice_nothing_is_written_and_nothing_is_spent(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
    provider,
):
    """T-H2: no specification means no article, and no provider call either.

    ⚠️ **This is the gate that keeps the second copy from coming back.** The
    whole point of BLOG-2 is that the calibrated voice lives in a row instead of
    in code; a fallback constant would restore the duplicate in one commit, and
    it would be the copy nobody ever edits because the screen would keep
    working. The way to test "there is no default" is to remove the row and
    require a refusal.

    The `provider.calls` assertion is the second half and it is about money: a
    refusal that happens AFTER three requests have gone out has already been
    paid for.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog2-novoice@example.com"
    )
    item = await _seed_article(fixture_session, tenant_id, body="Material.")

    response = await client.post(
        f"/api/v1/content/items/{item.id}/suggest", headers=headers
    )
    assert response.status_code == 409, response.text
    assert "no voice specification" in response.json()["detail"]
    assert provider.calls == [], "the refusal must come before the money"

    # And the sentence is reachable: writing one makes the same call work.
    saved = await client.put(
        "/api/v1/content/voice-spec",
        headers=headers,
        json={"body": "Write like the farm.", "note": "first"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["version"] == 1
    ok = await client.post(
        f"/api/v1/content/items/{item.id}/suggest", headers=headers
    )
    assert ok.status_code == 200, ok.text
    assert "Write like the farm." in provider.prompts()[0]


# ── T-H3 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_style_anchors_are_published_articles_longest_first(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
    provider,
):
    """T-H3: which articles are offered as tone, and which are not.

    Four rules in one gate, because they are one query:

      * only `kind='blog'` — a social round of 280 characters is not evidence of
        how long-form sounds;
      * only `status='published'` — an unfinished draft is not a voice sample;
      * **the entry itself is excluded**, which matters on a second run against
        an article that has since gone out: showing the model the very text it
        is meant to rework invites it to hand the original back;
      * capped at `STYLE_ANCHOR_LIMIT` and longest first, which is the bot's own
        rule (`_blog_collect_style_refs` sorts by file size) and the shape the
        voice was calibrated against.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog2-anchors@example.com"
    )
    await _seed_voice(fixture_session, tenant_id, "Voice.")

    # Seven published articles of descending length, so the cap has to bite and
    # the SHORTEST is the one that must fall out.
    for index in range(7):
        await _seed_article(
            fixture_session, tenant_id, status="published",
            title="Published " + str(index),
            body="ANCHOR" + str(index) + " " + ("word " * (200 - index * 10)),
        )
    # Not evidence: a draft, and a social round that has been out.
    await _seed_article(
        fixture_session, tenant_id, status="draft", title="Unfinished",
        body="DRAFTANCHOR " + ("word " * 300),
    )
    await _seed_finished(
        fixture_session, tenant_id, body="SOCIALANCHOR " + ("word " * 300),
        status="published", channels=(("x", "published", None),),
    )
    subject = await _seed_article(
        fixture_session, tenant_id, status="draft", body="SUBJECTTEXT the material"
    )

    response = await client.post(
        f"/api/v1/content/items/{subject.id}/suggest", headers=headers
    )
    assert response.status_code == 200, response.text
    assert response.json()["style_anchors_used"] == content_ai.STYLE_ANCHOR_LIMIT

    prompt = provider.prompts()[0]
    for index in range(content_ai.STYLE_ANCHOR_LIMIT):
        assert "ANCHOR" + str(index) in prompt, "the longest six are the anchors"
    assert "ANCHOR6" not in prompt, "the shortest falls out at the cap"
    assert "DRAFTANCHOR" not in prompt, "a draft is not a voice sample"
    assert "SOCIALANCHOR" not in prompt, "a social round is not a voice sample"
    assert "SUBJECTTEXT" in prompt, "the material itself is the subject, not an anchor"


# ── T-H3b ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_draft_can_never_be_among_its_own_style_anchors(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
    provider,
):
    """T-H3b: the two sets are disjoint by construction, measured in both halves.

    ⚠️ **This test exists because a mutation probe deleted the guard it was
    written for and stayed green.** `_style_anchors` first carried an explicit
    `ContentItem.id != exclude_item_id`, which read as obviously right: showing
    the model the very text it is meant to rework invites it to hand the
    original back. It could never fire. A drafting target must be
    `status='draft'` and an anchor must be `status='published'`, so no id can
    be in both sets, and the clause was unreachable code whose docstring
    claimed a protection the code did not provide.

    What is worth testing is therefore the INVARIANT rather than the clause,
    and it takes two measurements — either one alone passes for the wrong
    reason:

      * a published article of somebody else's IS offered as an anchor, so
        "never an anchor" cannot be satisfied by an empty corpus;
      * that same article cannot be drafted at all, so it can never be the
        subject while it is an anchor.

    If `_assert_still_a_draft` is ever loosened, the second half goes red here
    — which is the point at which the exclusion has to come back, with a test.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog2-selfanchor@example.com"
    )
    await _seed_voice(fixture_session, tenant_id, "Voice.")

    published = await _seed_article(
        fixture_session, tenant_id, status="published", title="Ours, already out",
        body="SELFANCHOR " + ("word " * 500),
    )
    subject = await _seed_article(fixture_session, tenant_id, body="New material.")

    # Half one: it really is in the corpus, so the assertion below is not
    # passing on an empty list.
    ok = await client.post(
        f"/api/v1/content/items/{subject.id}/suggest", headers=headers
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["style_anchors_used"] == 1
    prompt = provider.prompts()[0]
    assert "SELFANCHOR" in prompt, "a published article of ours IS an anchor"
    assert "New material." in prompt, "and the subject is the material"

    # Half two: the very entry that is an anchor cannot be a subject.
    provider.calls.clear()
    itself = await client.post(
        f"/api/v1/content/items/{published.id}/suggest", headers=headers
    )
    assert itself.status_code == 409, itself.text
    assert provider.calls == [], "and it costs nothing to find that out"


# ── T-H4 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_pictures_are_described_to_the_model_in_order(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
    provider,
):
    """T-H4: the alt texts reach the prompt, in position order, and only real ones.

    ⚠️ **This is the measured reason the prompt has a PICTURES section at all.**
    On production the nine `idea` rows carry a body of 37 characters on average
    while their seventeen pictures carry an alt text of ~110 — so the pictures
    hold roughly three times the concrete detail the captions do. The bot's own
    prompt throws that away: it prints an image indicator and nothing more.

    The empty-alt case is the other half. A line reading "3." tells the model
    nothing and invites it to invent what picture three shows, which is the
    failure mode `docs/ai-routing.md` section 4b is about.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog2-pictures@example.com"
    )
    await _seed_voice(fixture_session, tenant_id, "Voice.")
    item = await _seed_article(
        fixture_session, tenant_id, body="Solar day.",
        assets=(
            (1, "Crew arriving with two work vans"),
            (2, ""),
            (3, "Panels bolted to the tiled roof"),
        ),
    )

    response = await client.post(
        f"/api/v1/content/items/{item.id}/suggest", headers=headers
    )
    assert response.status_code == 200, response.text
    prompt = provider.prompts()[0]

    first = prompt.index("Crew arriving with two work vans")
    second = prompt.index("Panels bolted to the tiled roof")
    assert first < second, "described in the order they will appear"
    # The described ones are numbered 1 and 2 — the undescribed one contributes
    # no line at all rather than an empty one.
    assert "1. Crew arriving with two work vans" in prompt
    assert "2. Panels bolted to the tiled roof" in prompt
    pictures = prompt.split("# Pictures that go with it")[1]
    assert "3." not in pictures, "a picture without a description gets no line"


# ── T-H6 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_only_blog_drafts_can_be_written_and_the_refusal_is_free(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
    provider,
):
    """T-H6: material, social rounds and finished entries are all refused.

    Three refusals with different reasons, and the shared assertion is that
    **not one of them costs a provider call**. A guard that runs after the
    request has gone out is not a guard, it is a receipt.

    ⚠️ The `used` material case is the one a test written from the happy path
    would miss: BLOG-1 leaves merged duplicates as `kind='idea', status='used'`,
    and "Open what it went into" is a real path onto exactly such a row.

    ⚠️ **The refusals are the same THREE after BLOG-4, and that is the point of
    re-reading this test rather than only its wording.** `newsletter` joined
    `blog` as a kind that CAN be drafted, so the risk here was a fourth kind
    silently becoming draftable; the loop still names every kind that is not,
    and `content_ai.FORMS` is what decides. Only the sentence changed, because
    "pull it into an article" is no longer the only way forward.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog2-kinds@example.com"
    )
    await _seed_voice(fixture_session, tenant_id, "Voice.")

    material = await _seed_material(
        fixture_session, tenant_id, body="A caption",
        occurred_at=datetime(2026, 8, 7, 9, 0), source_key="h6-one",
    )
    used_material = await _seed_material(
        fixture_session, tenant_id, body="Already merged",
        occurred_at=datetime(2026, 8, 7, 10, 0), source_key="h6-two", status="used",
    )
    social_draft = await _seed_draft(fixture_session, tenant_id, body="A round")
    published_article = await _seed_article(
        fixture_session, tenant_id, body="Out already", status="published"
    )

    for item, expected in (
        (material, "Pull material into one from the Inbox"),
        (used_material, "Pull material into one from the Inbox"),
        (social_draft, "Pull material into one from the Inbox"),
        (published_article, None),
    ):
        response = await client.post(
            f"/api/v1/content/items/{item.id}/suggest", headers=headers
        )
        assert response.status_code == 409, (item.id, response.text)
        if expected:
            assert expected in response.json()["detail"], item.id
    assert provider.calls == [], "every refusal happens before the money"


# ── T-H7 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_voice_is_append_only_and_an_identical_save_writes_nothing(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """T-H7: saving adds a version, never overwrites, and does not churn.

    ⚠️ **The no-op case earns its place.** Without it, opening the editor and
    pressing Save manufactures a version, and a history where most entries are
    identical is a history nobody reads — which costs exactly the thing
    versioning was bought for. It is also the ordinary accident: the editor is
    opened to LOOK at the specification far more often than to change it.

    Restoring is not a special path and is checked here as one: putting old text
    back produces a NEW highest version, and the version it came from is still
    in the list afterwards.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog2-voice@example.com"
    )

    empty = await client.get("/api/v1/content/voice-spec", headers=headers)
    assert empty.status_code == 200, empty.text
    # `target` since INTERVIEW-1: the blog voice, versioned apart from the magazine's.
    assert empty.json() == {
        "body": None, "version": None, "note": "", "created_at": None, "history": [],
        "target": "blog",
    }

    first = await client.put(
        "/api/v1/content/voice-spec", headers=headers,
        json={"body": "Version one.", "note": "start"},
    )
    assert first.status_code == 200 and first.json()["version"] == 1, first.text

    second = await client.put(
        "/api/v1/content/voice-spec", headers=headers,
        json={"body": "Version two.", "note": "shorter"},
    )
    assert second.json()["version"] == 2, second.text
    assert second.json()["body"] == "Version two."

    # The no-op. Same text, and whitespace around it does not make it different.
    same = await client.put(
        "/api/v1/content/voice-spec", headers=headers,
        json={"body": "  Version two.  ", "note": "again"},
    )
    assert same.json()["version"] == 2, "an identical save must not add a version"
    assert len(same.json()["history"]) == 2

    # Restoring is an append, and version 2 survives it.
    restored = await client.put(
        "/api/v1/content/voice-spec", headers=headers,
        json={"body": "Version one.", "note": "back to one"},
    )
    assert restored.json()["version"] == 3
    assert restored.json()["body"] == "Version one."
    assert [v["version"] for v in restored.json()["history"]] == [3, 2, 1]

    # Nothing was ever updated in place: the stored texts are still distinct.
    bodies = (
        await fixture_session.exec(
            select(ContentVoiceSpec.version, ContentVoiceSpec.body)
            .where(ContentVoiceSpec.tenant_id == tenant_id)
            .order_by(ContentVoiceSpec.version)
        )
    ).all()
    assert [b for _v, b in bodies] == ["Version one.", "Version two.", "Version one."]

    # An empty specification is refused rather than stored as a blank voice.
    for bad in ("", "   "):
        blank = await client.put(
            "/api/v1/content/voice-spec", headers=headers, json={"body": bad}
        )
        assert blank.status_code == 422, blank.text


# ── T-H8 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_voice_and_the_anchors_never_cross_companies(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
    other_tenant_id: int, provider,
):
    """T-H8: one company's voice and articles stay out of the other's prompt.

    ⚠️ **The anchor half is the leak that would be hardest to see.** A voice
    specification showing up in the wrong company is visible on the screen; a
    foreign article quietly used as a style anchor is invisible in the output
    and shows up only as prose that sounds like somebody else — which reads as
    a bad model rather than as a data leak.

    ⚠️ **The other company's version number is HIGHER on purpose, and the first
    draft of this test did not do that.** Both were version 1, so a probe that
    deleted the tenant filter from `_current_voice_spec` left the gate green:
    the query orders by `version DESC LIMIT 1`, the tie was broken arbitrarily,
    and Postgres happened to return ours. A fixture that cannot tell the two
    apart proves nothing about the filter that is supposed to. With `THEIRVOICE`
    at version 5, an unfiltered query returns theirs every time.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog2-iso-a@example.com"
    )
    await _seed_voice(fixture_session, tenant_id, "OURVOICE for this company.")
    await _seed_voice(
        fixture_session, other_tenant_id, "THEIRVOICE, a different firm.", version=5
    )
    await _seed_article(
        fixture_session, other_tenant_id, status="published", title="Theirs",
        body="THEIRANCHOR " + ("word " * 400),
    )
    ours = await _seed_article(fixture_session, tenant_id, body="Our material.")

    seen = await client.get("/api/v1/content/voice-spec", headers=headers)
    assert "OURVOICE" in seen.json()["body"]
    assert len(seen.json()["history"]) == 1, "the other company's version is not listed"

    response = await client.post(
        f"/api/v1/content/items/{ours.id}/suggest", headers=headers
    )
    assert response.status_code == 200, response.text
    assert response.json()["style_anchors_used"] == 0, "no anchors of our own yet"
    prompt = provider.prompts()[0]
    assert "OURVOICE" in prompt
    assert "THEIRVOICE" not in prompt
    assert "THEIRANCHOR" not in prompt

    # And the other company's entry is not even addressable from here.
    theirs = await _seed_article(fixture_session, other_tenant_id, body="Theirs.")
    foreign = await client.post(
        f"/api/v1/content/items/{theirs.id}/suggest", headers=headers
    )
    assert foreign.status_code == 404, foreign.text


# ── T-H10 ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_draft_leaves_a_row_in_the_usage_log(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
    provider, session_factory,
):
    """T-H10: one call, one cost row, under this task's own name.

    ⚠️ **The task name is the assertion that matters.** `content_draft` exists
    as its own registry entry so an article can be pointed at a different model
    from a mail reply — and so the cost panel can say which of the two the money
    went on. Routing this through `mail_draft` would have worked and been
    invisible: the drafts would appear, and every article would be filed as a
    mail for the rest of the system's life.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog2-usage@example.com"
    )
    await _seed_voice(fixture_session, tenant_id, "Voice.")
    item = await _seed_article(fixture_session, tenant_id, body="Material.")

    before = await _usage_count(session_factory, "content_draft")
    response = await client.post(
        f"/api/v1/content/items/{item.id}/suggest", headers=headers
    )
    assert response.status_code == 200, response.text
    after = await _usage_count(session_factory, "content_draft")
    assert after - before == 1, "one usage row per press"


# ── T-H11 ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_corpus_over_the_budget_is_trimmed_and_the_gap_is_named(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
    monkeypatch,
):
    """T-H11: the budget drops anchors rather than refusing, and says which.

    Two halves, and the second is what keeps this honest. Dropping context
    silently turns "the article ignored my best post" into a complaint nobody
    can answer, which is why `mail_ai` reports the same thing and why the
    composer renders it.

    ⚠️ The MATERIAL is never what gets dropped. Only the anchors are droppable
    context; the thing the article is about is fixed, exactly as the user's own
    question is never trimmed in a mail draft.
    """
    calls: list = []

    async def fake_post(url, payload, headers, timeout):
        calls.append(payload)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ARTICLE"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    monkeypatch.setattr(ai_client, "_post", fake_post)
    # A budget that fits the material and roughly one anchor, not six.
    monkeypatch.setattr(
        content_api.ai_provider,
        "resolve",
        _resolver(lambda key: _ai_config(key, 2_000)),
    )

    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog2-budget@example.com"
    )
    await _seed_voice(fixture_session, tenant_id, "Voice.")
    for index in range(6):
        await _seed_article(
            fixture_session, tenant_id, status="published",
            title="Anchor " + str(index),
            body="ANCHOR" + str(index) + " " + ("word " * 500),
        )
    item = await _seed_article(fixture_session, tenant_id, body="MATERIALTEXT here.")

    response = await client.post(
        f"/api/v1/content/items/{item.id}/suggest", headers=headers
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    dropped = payload["dropped_anchors"]
    assert dropped, "an oversized corpus must be trimmed, not sent"
    assert all(name.startswith("Anchor ") for name in dropped), dropped
    # Named, and the material survived the trim.
    assert "MATERIALTEXT" in "\n\n".join(m["content"] for m in calls[0]["messages"])


# ═════════════════════════════════════════════════════════════════════════════
# BLOG-3 — der Artikel geht nach WordPress, mit den Bildern am richtigen Ort
# (T-J1 … T-J12)
#
# Die Session loest den Punkt ein, den the operator in der Durchspielrunde vom
# 2026-08-28 als den EIGENTLICHEN Zweck des Moduls benannt hat: *"Ich muss sehen,
# dass das funktioniert und dass je Thema die entsprechenden Bilder auch
# auftauchen, sonst gibts auf WordPress dann ein Gebastel."*
#
#   T-J1   `combine` schreibt je Quelle MIT Bildern genau einen Marker, in
#          Datumsreihenfolge — und im Merge-Modus keinen
#   T-J2   der Schluessel ist die Item-ID, nicht das Datum: zwei Quellen am
#          selben Tag bleiben unterscheidbar (auf Produktion gemessen)
#   T-J3   das Marker-Modul: Zerlegen, Zaehlen, Entfernen, samt Randfaellen
#   T-J4   Markdown → HTML escaped, was es nicht meint; Divi bekommt die IDs
#   T-J5   eine Galerie ist die SCHNITTMENGE mit den Bildern des Artikels
#   T-J6   fuenf Absagen, und keine davon fasst WordPress an
#   T-J7   der Push: eine Section je Marker, je mit IHREN Media-IDs, Titelbild
#          aus Position 0
#   T-J8   der zweite Push nutzt die IDs wieder und aktualisiert DENSELBEN
#          Beitrag; eine fremde Beitrags-ID wird abgewiesen
#   T-J9   nach dem Push ist der Eintrag WEITER ein Entwurf und editierbar
#   T-J10  Mandanten-Isolation auf der Galerie-Abfrage UND auf dem Push
#   T-J11  verliert das Modell einen Marker, wird das GEMESSEN und gemeldet
#   T-J12  der Excerpt traegt keine Marker
#
# ⚠️ **Kein Tor prueft, dass die neuen Routen am Modul-Gate haengen**, und das
# ist dieselbe Entscheidung wie bei T-H9: `require_module` ist EINE Dependency,
# EINMAL in `router.py` verdrahtet, und `test_every_route_is_behind_the_module_gate`
# haelt sie fuer diesen Router bereits. Eine neue ABFRAGE bekommt dagegen ihren
# Mandanten-Test — T-J10 tut das fuer `_galleries_for`.
# ═════════════════════════════════════════════════════════════════════════════


@pytest.fixture
def catalogue_is_the_site(monkeypatch):
    """Point `content_tenant_key` at the test company.

    The push refuses an article whose company does not own the configured site,
    and the company that owns it is the one the WordPress IMPORTER files into —
    not a second setting invented for the push.
    """
    monkeypatch.setattr(settings, "content_tenant_key", TENANT_NAME)


async def _pull_into_article(
    client: AsyncClient, headers: dict, item_ids: list[int], title: str
) -> dict:
    response = await client.post(
        "/api/v1/content/items/combine",
        headers=headers,
        json={"mode": "article", "item_ids": item_ids, "title": title},
    )
    assert response.status_code == 200, response.text
    return response.json()


# ── T-J1, T-J2 ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_pulling_material_marks_each_source_that_brought_pictures(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int
):
    """T-J1/T-J2: one marker per source WITH pictures, keyed by id, in date order.

    ⚠️ **The source without pictures is the half that matters.** A marker that
    resolves to nothing is noise the model would faithfully carry into the
    article, and the push would then build a section with an empty gallery.

    ⚠️ **And the two sources sharing a date are not a contrived case.** The
    BLOG-3 stub proposed `[gallery: <date>]`; measured on production, items 93
    and 94 both carry 2026-07-09, so a date key is ambiguous in the first real
    article. This fixture reproduces that collision on purpose.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog3-j1@example.com"
    )
    solar = await _seed_material(
        fixture_session, tenant_id, body="Solar arrived.",
        occurred_at=datetime(2026, 7, 9, 10, 0), assets=(11, 12),
    )
    # SAME DAY as `solar`, and with a picture of its own.
    sabrina = await _seed_material(
        fixture_session, tenant_id, body="Sabrina arrived.",
        occurred_at=datetime(2026, 7, 9, 17, 0), assets=(13,),
    )
    # No pictures at all — must NOT get a marker.
    note = await _seed_material(
        fixture_session, tenant_id, body="A thought about the newsletter.",
        occurred_at=datetime(2026, 7, 5, 9, 0),
    )

    article = await _pull_into_article(
        client, headers, [solar.id, sabrina.id, note.id], "Team complete"
    )
    body = article["body"]

    assert content_sections.markers_in(body) == [solar.id, sabrina.id], body
    assert "[gallery:" + str(note.id) + "]" not in body, "a source with no pictures got a marker"
    # The marker sits directly after ITS OWN text, which is what makes the
    # placement meaningful rather than decorative.
    assert "Solar arrived.\n[gallery:" + str(solar.id) + "]" in body, body
    assert "Sabrina arrived.\n[gallery:" + str(sabrina.id) + "]" in body, body
    # Date order: the note (07-05) leads, then the two from 07-09 by time.
    assert body.index("A thought") < body.index("Solar arrived."), body
    assert body.index("Solar arrived.") < body.index("Sabrina arrived."), body

    # And the merge half: the target is a tile in the inbox, which has no use
    # for machinery in its text.
    left = await _seed_material(
        fixture_session, tenant_id, body="Braai.",
        occurred_at=datetime(2026, 8, 8, 12, 0), assets=(21,),
    )
    right = await _seed_material(
        fixture_session, tenant_id, body="Braai, again.",
        occurred_at=datetime(2026, 8, 8, 13, 0), assets=(22,),
    )
    merged = await client.post(
        "/api/v1/content/items/combine",
        headers=headers,
        json={"mode": "merge", "item_ids": [left.id, right.id], "keep_id": left.id},
    )
    assert merged.status_code == 200, merged.text
    assert content_sections.markers_in(merged.json()["body"]) == [], merged.json()["body"]


# ── T-J3 ─────────────────────────────────────────────────────────────────────

def test_the_marker_module_cuts_where_it_says_it_cuts():
    """T-J3: a marker CLOSES the section before it, and the edges are covered.

    Pure functions, so no fixtures and no database — and worth their own gate
    because every other gate in this block rests on them.
    """
    body = "First part.\n[gallery:7]\n\nSecond part.\n[gallery:8]\n\nAn outro."
    assert content_sections.markers_in(body) == [7, 8]
    cut = content_sections.split_sections(body)
    assert [(s.text, s.gallery_item_id) for s in cut] == [
        ("First part.", 7),
        ("Second part.", 8),
        ("An outro.", None),
    ]

    # Pictures first, words after: an empty text with a gallery is a real
    # section and must not be dropped — dropping it would delete pictures.
    lead = content_sections.split_sections("[gallery:3]\nAfterwards.")
    assert [(s.text, s.gallery_item_id) for s in lead] == [("", 3), ("Afterwards.", None)]

    # Repeats are KEPT, because the caller has to be able to report them.
    assert content_sections.markers_in("[gallery:4] x [gallery:4]") == [4, 4]
    # A model writing `[gallery: 4]` is a cosmetic difference, not a lost gallery.
    assert content_sections.markers_in("[gallery: 4]") == [4]
    # Nothing else is a marker. A date key would attach the WRONG pictures.
    assert content_sections.markers_in("[gallery:2026-07-09]") == []

    # An empty body is ONE empty section, so no caller has to special-case zero.
    assert len(content_sections.split_sections("")) == 1
    # Stripping collapses the gap a removed marker leaves behind.
    assert content_sections.strip_markers(body) == (
        "First part.\n\nSecond part.\n\nAn outro."
    )


# ── T-J5 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_gallery_is_the_intersection_with_the_articles_own_pictures(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int
):
    """T-J5: remove a picture from the article and it leaves its gallery too.

    ⚠️ **This is the assertion that makes the screen honest.** The obvious
    implementation reads the SOURCE's pictures and reports those — and then the
    composer promises a gallery of two while the push sends the one that is
    still attached, or worse, sends the one somebody deliberately took out. The
    intersection is what makes "what you see is what goes" true.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog3-j5@example.com"
    )
    solar = await _seed_material(
        fixture_session, tenant_id, body="Solar arrived.",
        occurred_at=datetime(2026, 7, 9, 10, 0), assets=(31, 32),
    )
    article = await _pull_into_article(client, headers, [solar.id], "Solar")

    first = await client.get(
        "/api/v1/content/items/" + str(article["id"]) + "/galleries", headers=headers
    )
    assert first.status_code == 200, first.text
    galleries = first.json()["galleries"]
    assert len(galleries) == 1
    assert galleries[0]["item_id"] == solar.id
    assert galleries[0]["marker"] == "[gallery:" + str(solar.id) + "]"
    assert galleries[0]["label"] == "Solar arrived."
    assert len(galleries[0]["assets"]) == 2

    # Take one picture off the ARTICLE. The source keeps it — `combine` copies
    # links rather than moving them — so a naive read would still report two.
    keep = [article["assets"][0]["id"]]
    patched = await client.patch(
        "/api/v1/content/items/" + str(article["id"]),
        headers=headers,
        json={"asset_ids": keep},
    )
    assert patched.status_code == 200, patched.text

    after = await client.get(
        "/api/v1/content/items/" + str(article["id"]) + "/galleries", headers=headers
    )
    assert after.status_code == 200, after.text
    kept = after.json()["galleries"][0]["assets"]
    assert [a["id"] for a in kept] == keep, "the removed picture is still in its gallery"

    # And a source that contributed no pictures gets no gallery entry at all —
    # an empty row on the screen whose only possible action is to be ignored.
    note = await _seed_material(
        fixture_session, tenant_id, body="Just a thought.",
        occurred_at=datetime(2026, 7, 5, 9, 0),
    )
    plain = await _pull_into_article(client, headers, [note.id], "Thought")
    empty = await client.get(
        "/api/v1/content/items/" + str(plain["id"]) + "/galleries", headers=headers
    )
    assert empty.status_code == 200, empty.text
    assert empty.json()["galleries"] == []


# ── T-J11 ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_dropped_gallery_marker_is_measured_and_named(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    monkeypatch,
):
    """T-J11: the instruction is a request, so the result is MEASURED.

    ⚠️ `docs/ai-routing.md` §4b in its smallest form. Asking the model to carry
    the markers through cannot make it do so, and a session that only asked
    would ship a feature that works until the day it silently does not. Both
    halves are asserted: the instruction is in the prompt, AND what came back
    without it is reported.
    """
    calls: list = []

    async def fake_post(url, payload, headers, timeout):
        calls.append(payload)
        # A model that carries the FIRST marker through and loses the rest.
        #
        # ⚠️ **Read off the MATERIAL section, not off the whole prompt**, and
        # both earlier versions of this stub got it wrong in a way worth
        # keeping written down. Searching everything found the rule's own
        # example `[gallery:12]` first, so the stub "carried through" the
        # instruction instead of a real marker and the gate reported BOTH
        # galleries missing. Searching only the last message then crashed on
        # the second half of this test, where an article with no material has
        # no marker at all. A stand-in that cannot tell the instruction from
        # the material measures nothing; one that assumes material exists
        # measures only half the test.
        sent = "\n\n".join(m["content"] for m in payload["messages"])
        material = sent.split("# The material", 1)[-1]
        found = re.findall(r"\[gallery:(\d+)\]", material)
        body = "## Sun\n\nWords."
        if found:
            body += "\n[gallery:" + found[0] + "]\n\n## Braai\n\nMore words."
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": body}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    monkeypatch.setattr(ai_client, "_post", fake_post)
    monkeypatch.setattr(
        content_api.ai_provider, "resolve", _resolver(lambda key: _ai_config(key))
    )
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog3-j11@example.com"
    )
    await _seed_voice(fixture_session, tenant_id, "Voice.")
    solar = await _seed_material(
        fixture_session, tenant_id, body="Solar arrived.",
        occurred_at=datetime(2026, 7, 9, 10, 0), assets=(81,),
    )
    braai = await _seed_material(
        fixture_session, tenant_id, body="Braai.",
        occurred_at=datetime(2026, 8, 15, 10, 0), assets=(82,),
    )
    article = await _pull_into_article(
        client, headers, [solar.id, braai.id], "Both"
    )

    response = await client.post(
        "/api/v1/content/items/" + str(article["id"]) + "/suggest", headers=headers
    )
    assert response.status_code == 200, response.text
    payload = response.json()

    # The rule reached the model...
    prompt = "\n\n".join(m["content"] for m in calls[0]["messages"])
    assert content_ai.GALLERY_RULE in prompt, "the marker rule is missing"
    # ...and the one it dropped is named.
    assert payload["missing_galleries"] == [braai.id], payload

    # And an article with no material carries NO marker rule — a rule about
    # markers there would invite a model to invent one.
    plain = await _seed_article(fixture_session, tenant_id, body="Just text.")
    calls.clear()
    solo = await client.post(
        "/api/v1/content/items/" + str(plain.id) + "/suggest", headers=headers
    )
    assert solo.status_code == 200, solo.text
    assert solo.json()["missing_galleries"] == []
    assert content_ai.GALLERY_RULE not in "\n\n".join(
        m["content"] for m in calls[0]["messages"]
    )


# ── T-J12 ────────────────────────────────────────────────────────────────────

def test_the_excerpt_is_prose_and_never_machinery():
    """T-J12: what shows in the post list and in search carries no markers.

    A heading is a title for a part, not a summary of it, so the excerpt starts
    at the first real paragraph — and it cuts at a word boundary, because a
    summary ending mid-word reads as a bug on a public page.
    """
    assert content_api._excerpt_from("") == ""
    assert content_api._excerpt_from("## Heading\n\nThe real first line.") == (
        "The real first line."
    )
    assert content_api._excerpt_from("Text.\n[gallery:9]\n\nMore.") == "Text."
    long = "word " * 100
    cut = content_api._excerpt_from(long)
    assert len(cut) <= content_api.EXCERPT_CHARS + 1, cut
    assert cut.endswith("…") and "wor…" not in cut, cut


# ═════════════════════════════════════════════════════════════════════════════
# BLOG-3 Durchspielrunde — woraus der Composer den Schreibstil lernt (T-K1…T-K6)
#
# the operator nach dem ersten echten Artikel: *„Es wurde einfach generisch
# geschrieben, ich habe nicht das Gefuehl, dass mein Schreibstil verwendet
# wurde, wie der Bot trainiert wurde."* Er hatte recht, und die Ursache war
# nicht die Stimm-Spezifikation, sondern der Korpus — die drei Messungen stehen
# in `services/content_style_corpus.py`.
#
#   T-K1  die Quote: 4 Stimme + 2 Site, laengste zuerst je Gruppe — und die
#         Site-Haelfte wird NICHT von laengeren Stimm-Dateien verdraengt
#   T-K2  bot-geschriebene Artikel fliegen raus, und nur im Site-Ordner
#   T-K3  Front Matter und Divi-Shortcodes raus, Absaetze bleiben
#   T-K4  leerer Mount faellt auf den Katalog zurueck UND sagt es
#   T-K5  eine fremde Firma bekommt diesen Korpus nie
#   T-K6  der Artikel-Aufruf verlangt mehr Ausgabe als der Modul-Standard
#
# ⚠️ **T-K1 ist das Tor gegen den Fehler, den der BOT hat.** Er sortiert beide
# Ordner gemeinsam nach Groesse; auf der Box gemessen sind die Top 6 damit
# ausnahmslos das alte Blog und die erste Fern42-Datei steht auf Rang 12. Genau das
# darf hier nicht passieren, und die Fixtur stellt es nach: die Stimm-Dateien
# sind laenger als die Site-Dateien.
# ═════════════════════════════════════════════════════════════════════════════


def _write_corpus(root, *, voice: dict, site: dict) -> tuple[str, str]:
    """Zwei Ordner mit Markdown-Dateien, wie sie auf der Box liegen."""
    voice_dir = root / "_stil-refs"
    site_dir = root / "site" / "en"
    voice_dir.mkdir(parents=True)
    site_dir.mkdir(parents=True)
    for name, text in voice.items():
        (voice_dir / f"{name}.md").write_text(text, encoding="utf-8")
    for name, text in site.items():
        (site_dir / f"{name}.md").write_text(text, encoding="utf-8")
    return str(voice_dir), str(site_dir.parent)


def _article(body: str, *, bot: bool = False) -> str:
    """Eine ingestierte Datei samt Front Matter, so wie der Ingest sie schreibt."""
    excerpt = "Auto-Draft von Juniper · 8 Inbox-Items aggregiert" if bot else "Ein Satz."
    return (
        "---\n"
        'title: "Ein Titel"\n'
        "date: 2026-01-12\n"
        f'excerpt: "{excerpt}"\n'
        "---\n\n"
        f"{body}\n"
    )


# ── T-K1 ─────────────────────────────────────────────────────────────────────

def test_the_quota_keeps_the_site_half_that_a_size_sort_would_drop(tmp_path, monkeypatch):
    """T-K1: four voice plus two site, and the sort never crosses the groups.

    ⚠️ **The fixture is built so a single size sort would fail this.** Every
    voice file is longer than every site file — which is the real ratio on the
    box, where the shortest travel essay (7 KB) still beats the longest farm
    update (10.8 KB only just, and the top six are all travel). Sorting the two
    folders together is exactly what the bot does, and it is why the bot has
    never once read an article from fern42.example.
    """
    voice = {f"reise-{i}": _article("Voice " + str(i) + ". " + "wort " * 400)
             for i in range(6)}
    site = {f"farm-{i}": _article("Site " + str(i) + ". " + "word " * 50)
            for i in range(4)}
    voice_dir, site_dir = _write_corpus(tmp_path, voice=voice, site=site)
    monkeypatch.setattr(settings, "content_style_voice_path", voice_dir)
    monkeypatch.setattr(settings, "content_style_site_path", site_dir)

    corpus = content_style_corpus.read(tenant_is_the_catalogue=True)
    titles = [a.title for a in corpus.anchors]

    assert corpus.from_files is True
    assert len(titles) == 6, titles
    assert sum(t.startswith("reise-") for t in titles) == content_style_corpus.VOICE_LIMIT
    assert sum(t.startswith("farm-") for t in titles) == content_style_corpus.SITE_LIMIT
    # The voice half leads, because it is the base and the site half is the
    # addition — the order the prompt shows them in follows this list.
    assert all(t.startswith("reise-") for t in titles[:4]), titles
    # And the source names both halves, which is what the composer prints.
    assert "4 personal" in corpus.source and "2 from the site" in corpus.source


# ── T-K2 ─────────────────────────────────────────────────────────────────────

def test_articles_the_bot_wrote_are_not_used_to_learn_the_voice(tmp_path, monkeypatch):
    """T-K2: the feedback loop is cut, and only on the side where it exists.

    One of the eight articles on the site is already a bot draft ("Wind of
    Change"), and BLOG-3 adds one every time somebody pushes. A corpus that
    teaches the model its own output has no floor — this is the only rule in
    the module that gets MORE important with time.

    ⚠️ The skip applies to the SITE folder only. The voice folder is the operator’s
    recovered blog from 2019; nothing there can be bot-written, and scanning it
    for the marker would mean a file that merely quotes the phrase disappears.
    """
    voice = {"reise-1": _article("Voice. " + "wort " * 200)}
    site = {
        "echt-lang": _article("Written by Tobias. " + "word " * 300),
        "bot-laenger": _article("Written by the bot. " + "word " * 900, bot=True),
        "echt-kurz": _article("Also Tobias. " + "word " * 100),
    }
    voice_dir, site_dir = _write_corpus(tmp_path, voice=voice, site=site)
    monkeypatch.setattr(settings, "content_style_voice_path", voice_dir)
    monkeypatch.setattr(settings, "content_style_site_path", site_dir)

    titles = [a.title for a in content_style_corpus.read(tenant_is_the_catalogue=True).anchors]
    # The bot file is the LONGEST of the three, so a reader that only sorted
    # would have taken it first.
    assert "bot-laenger" not in titles, titles
    assert titles == ["reise-1", "echt-lang", "echt-kurz"], titles


# ── T-K3 ─────────────────────────────────────────────────────────────────────

def test_the_anchors_are_prose_not_front_matter_and_not_shortcodes(tmp_path, monkeypatch):
    """T-K3: what reaches the model is writing, and it keeps its paragraphs.

    ⚠️ **Both halves matter and for opposite reasons.** Front matter and Divi
    shortcodes have to go, because an anchor is an example of how somebody
    WRITES and a model shown `[et_pb_section …]` learns to emit it. The blank
    lines have to STAY, because the ERP's previous corpus was flattened to a
    single line per article by `_strip_markup` — measured, all eight carried
    `newlines = 0` — and rhythm is most of what a voice is.
    """
    body = (
        "[et\\_pb\\_section fb\\_built=”1″ admin\\_label=”Section 1″]\n"
        "[et_pb_text]\n"
        "First paragraph, with a real sentence in it.\n\n"
        "Second paragraph, after a real break.\n"
        "[/et_pb_text]\n"
        "[/et_pb_section]\n"
    )
    voice_dir, site_dir = _write_corpus(
        tmp_path, voice={"reise": _article(body)}, site={},
    )
    monkeypatch.setattr(settings, "content_style_voice_path", voice_dir)
    monkeypatch.setattr(settings, "content_style_site_path", site_dir)

    text = content_style_corpus.read(tenant_is_the_catalogue=True).anchors[0].text
    assert "title:" not in text and "excerpt:" not in text, text[:160]
    assert "et_pb" not in text and "et\\_pb" not in text, text[:160]
    assert "First paragraph, with a real sentence in it." in text
    # The paragraph break survived — this is the assertion the old corpus failed.
    assert "\n\n" in text, repr(text)


# ── T-K4 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_an_empty_mount_falls_back_to_the_catalogue_and_says_so(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    provider, monkeypatch, tmp_path,
):
    """T-K4: the fallback works AND is visible.

    ⚠️ **The second half is the point.** A corpus that quietly disappears
    produces a draft that still arrives and simply sounds like nobody — the
    exact failure shape of Session 15-B's mirror timer, which looked healthy for
    eleven days. So the route reports which corpus it used, and the composer
    prints it.
    """
    monkeypatch.setattr(settings, "content_tenant_key", TENANT_NAME)
    monkeypatch.setattr(settings, "content_style_voice_path", str(tmp_path / "weg"))
    monkeypatch.setattr(settings, "content_style_site_path", str(tmp_path / "auch-weg"))

    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog3-k4@example.com"
    )
    await _seed_voice(fixture_session, tenant_id, "Voice.")
    await _seed_article(
        fixture_session, tenant_id, status="published", title="Anchor",
        body="ANCHORTEXT " * 60,
    )
    item = await _seed_article(fixture_session, tenant_id, body="MATERIALTEXT here.")

    response = await client.post(
        f"/api/v1/content/items/{item.id}/suggest", headers=headers
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["style_anchors_used"] == 1
    assert payload["style_corpus"] == "1 published from the catalogue", payload
    # And it really used it: the catalogue text is in the prompt.
    assert "ANCHORTEXT" in provider.prompts()[0]

    # Now give it the files, and the same route reports the other source.
    voice_dir, site_dir = _write_corpus(
        tmp_path / "da", voice={"reise": _article("VOICETEXT " * 80)}, site={},
    )
    monkeypatch.setattr(settings, "content_style_voice_path", voice_dir)
    monkeypatch.setattr(settings, "content_style_site_path", site_dir)
    provider.calls.clear()

    again = await client.post(
        f"/api/v1/content/items/{item.id}/suggest", headers=headers
    )
    assert again.status_code == 200, again.text
    assert again.json()["style_corpus"] == "1 personal, 0 from the site (knowledge mount)"
    prompt = provider.prompts()[0]
    assert "VOICETEXT" in prompt
    assert "ANCHORTEXT" not in prompt, "the catalogue was used although the mount had files"


# ── T-K5 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_another_company_never_gets_this_voice(
    client: AsyncClient, fixture_session: AsyncSession, admin_user,
    tenant_id: int, other_tenant_id: int, provider, monkeypatch, tmp_path,
):
    """T-K5: the operator’s personal writing is not a company asset to hand around.

    `content_style_*_path` are global settings like `content_wp_url`, and the
    folders hold ONE person's blog and ONE company's site. Umber Works's voice
    is deliberately formal and institutional; drafting its articles against a
    2019 travel diary would be the same category of mistake as pushing an Umber
    article to fern42.example.
    """
    voice_dir, site_dir = _write_corpus(
        tmp_path, voice={"reise": _article("VOICETEXT " * 80)}, site={},
    )
    monkeypatch.setattr(settings, "content_style_voice_path", voice_dir)
    monkeypatch.setattr(settings, "content_style_site_path", site_dir)
    # The catalogue is the FIRST company; the draft is written for the second.
    monkeypatch.setattr(settings, "content_tenant_key", TENANT_NAME)

    headers = await _drafting_headers(
        client, admin_user, other_tenant_id, "blog3-k5@example.com"
    )
    await _seed_voice(fixture_session, other_tenant_id, "A formal voice.")
    item = await _seed_article(fixture_session, other_tenant_id, body="MATERIALTEXT here.")

    response = await client.post(
        f"/api/v1/content/items/{item.id}/suggest", headers=headers
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    # The other company has no published articles either, so it drafts against
    # its voice specification alone — which is the correct outcome and the
    # state Umber Works is really in.
    assert payload["style_anchors_used"] == 0, payload
    assert payload["style_corpus"] == "nothing available", payload
    assert "VOICETEXT" not in provider.prompts()[0], "another company got the personal corpus"

    # And the module refuses at its own door, not only through the route.
    assert content_style_corpus.read(tenant_is_the_catalogue=False).anchors == []


# ── T-K6 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_an_article_may_be_longer_than_the_module_default(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    provider,
):
    """T-K6: the request asks for room the shared ceiling does not give.

    ⚠️ Measured rather than chosen: against the richer corpus one generation
    came back at **exactly** `ai_client.MAX_OUTPUT_TOKENS` and stopped mid-word,
    losing its last gallery marker. A truncated article does not read as a
    budget running out — it reads as a model losing the thread.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog3-k6@example.com"
    )
    await _seed_voice(fixture_session, tenant_id, "Voice.")
    item = await _seed_article(fixture_session, tenant_id, body="MATERIALTEXT here.")

    response = await client.post(
        f"/api/v1/content/items/{item.id}/suggest", headers=headers
    )
    assert response.status_code == 200, response.text

    asked = provider.calls[0]["max_tokens"]
    assert asked == content_ai.ARTICLE_MAX_OUTPUT_TOKENS
    assert asked > ai_client.MAX_OUTPUT_TOKENS, (
        "the article ceiling has to be ABOVE the shared one, or this gate is "
        "measuring nothing"
    )


# ══════════════════════════════════════════════════════════════════════════════
# BLOG-5 — the closing line, and BLOG-4 — the newsletter
#
# The two sessions share a block because they share a seam: both changed
# `content_ai.generate_draft`, one by appending to its output and one by giving
# it a second form. A gate for either that did not know about the other would
# pass while the two disagreed.
# ══════════════════════════════════════════════════════════════════════════════


async def _seed_newsletter_item(
    session: AsyncSession,
    tenant_id: int,
    *,
    body: str,
    title: Optional[str] = None,
) -> ContentItem:
    """One `kind='newsletter'` entry, the shape `combine` produces (BLOG-4)."""
    item = ContentItem(
        tenant_id=tenant_id,
        kind="newsletter",
        status="draft",
        source="manual",
        source_key=None,
        title=title,
        body=body,
        occurred_at=datetime(2026, 8, 20, 12, 0),
    )
    session.add(item)
    await session.commit()
    await session.refresh(item)
    return item


@pytest_asyncio.fixture
async def campaign_ready(session_factory, tenant_id: int):
    """A company that MAY have a campaign: one subscriber, one sending mailbox.

    ⚠️ Both halves are needed and the second is the one a test written from the
    happy path forgets. `_assert_company_can_campaign` refuses a company without
    a list AND a company without a mailbox, deliberately — the second refusal
    exists because such a campaign cannot leave the building, and finding that
    out at the end costs a written newsletter.

    The catalogue's tenant is its own (`TENANT_NAME`), not Fern42, so conftest's
    `sending_account` is no help here: it builds Fern42's mailbox.

    Cleaned up afterwards because `get_mail_accounts` is read by every mail test
    in the session and a stray company mailbox shifts `generate_key`'s answers.
    """
    from app.core.secrets import encrypt_secret
    from app.models.mail_account import MailAccountConfig
    from app.models.marketing import (
        NewsletterSubscriber,
        NewsletterSubscription,
    )
    from app.services import mail_accounts as registry
    from app.services.marketing import ensure_default_channel

    async with session_factory() as s:
        channel = await ensure_default_channel(s, tenant_id)
        subscriber = NewsletterSubscriber(
            tenant_id=tenant_id,
            email="reader@example.com",
            first_name="Reader",
            language="both",
            status="active",
        )
        s.add(subscriber)
        await s.commit()
        await s.refresh(subscriber)
        s.add(
            NewsletterSubscription(
                subscriber_id=subscriber.id,
                channel_id=channel.id,
                status="subscribed",
            )
        )
        config = MailAccountConfig(
            key=await registry.generate_key(
                s, scope="company", tenant=await s.get(Tenant, tenant_id),
                owner_user_id=None,
            ),
            scope="company",
            tenant_id=tenant_id,
            address="news@catalogue.test",
            display_name="Catalogue News",
            smtp_host="smtp.catalogue.test",
            smtp_port=465,
            smtp_user="news@catalogue.test",
            smtp_password_enc=encrypt_secret("s3cret"),
            active=True,
        )
        s.add(config)
        await s.commit()
        await s.refresh(config)
        ids = (subscriber.id, config.id)

    try:
        yield
    finally:
        async with session_factory() as s:
            await s.exec(
                delete(NewsletterSubscription).where(
                    NewsletterSubscription.subscriber_id == ids[0]
                )
            )
            sub = await s.get(NewsletterSubscriber, ids[0])
            if sub is not None:
                await s.delete(sub)
            row = await s.get(MailAccountConfig, ids[1])
            if row is not None:
                await s.delete(row)
            await s.commit()


# ── T-L1 ─────────────────────────────────────────────────────────────────────

def test_the_closing_lines_keep_the_three_promises_their_comment_makes():
    """T-L1: a constants gate, and the cheapest of the lot.

    The pool was copied from the bot with three deliberate departures, and each
    one is the kind of thing that comes back the next time somebody adds a
    sixth sentence by eye:

      * **no company name** — the bot says "on Fern42" twice per pool, and a
        company name in a code constant would have an Umber Works article
        thanking the reader on behalf of the other company;
      * **no em-dash** — a standing rule for user-facing text, and these
        sentences are published on a public site;
      * **English only** — BLOG-2 abolished the translation step, so a German
        pool would be five strings with no caller.

    ⚠️ This checks the CONSTANT and not a draft, which is the point: the rule
    has to hold for the sentence nobody has written yet.
    """
    assert len(content_ai.CLOSING_LINES) == 5, content_ai.CLOSING_LINES
    for line in content_ai.CLOSING_LINES:
        assert line.strip() == line and line, repr(line)
        assert "—" not in line and "–" not in line, f"dash in: {line}"
        for name in ("Fern42", "Umber", "fern42", "umber"):
            assert name not in line, f"company name in: {line}"
        assert line[-1] in ".?!", f"unfinished sentence: {line}"

    # And the markdown wrapper, because that carries the italic look the bot's
    # Divi module produced — corrected once already (2026-07-09) and the part
    # that cannot be re-derived.
    picked = content_ai.closing_line()
    assert picked.startswith("*") and picked.endswith("*"), picked
    assert picked.strip("*") in content_ai.CLOSING_LINES, picked


# ── T-L2 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_closing_line_lands_after_the_last_gallery_and_makes_a_tail_section(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    provider,
):
    """T-L2: the operator’s *"was mir nun noch fehlt, ist der Abschluss-Teil des Blogs"*.

    Two assertions, and the second is the one worth having. The first is that
    the line is there at all. The second is WHERE: after every gallery marker,
    so `split_sections` reads it as an ordinary tail section with no gallery —
    exactly the case `content_sections.Section` already names in its docstring
    ("an outro, or the whole body of an article nobody pulled material into").

    ⚠️ **If it landed before a marker the push would still succeed**, which is
    what makes this worth pinning: the article would carry a goodbye in the
    middle, on a public site, and every test about galleries would stay green.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog5-l2@example.com"
    )
    await _seed_voice(fixture_session, tenant_id, "Voice.")
    item = await _seed_article(
        fixture_session, tenant_id, body="Morning notes.\n[gallery:77]\nAfternoon."
    )

    response = await client.post(
        f"/api/v1/content/items/{item.id}/suggest", headers=headers
    )
    assert response.status_code == 200, response.text
    text = response.json()["text"]

    tail = text.rsplit("\n\n", 1)[-1]
    assert tail.strip("*") in content_ai.CLOSING_LINES, text
    assert text.count(tail) == 1, "the closing line must appear once"

    sections = content_sections.split_sections(text)
    assert sections[-1].gallery_item_id is None, sections
    assert sections[-1].text.endswith("*"), sections[-1]


# ── T-L3 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_newsletter_is_asked_for_differently_and_gets_no_closing_line(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    provider,
):
    """T-L3: the two genres differ in the prompt AND in what is appended.

    ⚠️ **The closing line is withheld from a newsletter on purpose**, and the
    reason is in the pool itself: two of the five sentences invite the reader to
    subscribe to the newsletter. Inside a newsletter that is absurd, and it is
    the kind of absurdity nobody catches in review because the code looks
    symmetrical.

    The prompt half is checked from the CAPTURED REQUEST rather than from the
    constants, so it also proves the form reaches `call_chat` — a `DraftForm`
    that were built and then ignored would sail through a constants test.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog5-l3@example.com"
    )
    await _seed_voice(fixture_session, tenant_id, "Voice.")
    letter = await _seed_newsletter_item(
        fixture_session, tenant_id, body="MATERIALTEXT here.", title="Autumn news"
    )

    response = await client.post(
        f"/api/v1/content/items/{letter.id}/suggest", headers=headers
    )
    assert response.status_code == 200, response.text
    text = response.json()["text"]

    for line in content_ai.CLOSING_LINES:
        assert line not in text, f"a newsletter must not sell the newsletter: {line}"

    prompt = provider.prompts()[0]
    assert content_ai.NEWSLETTER_SHAPE in prompt
    assert content_ai.ARTICLE_SHAPE not in prompt
    assert "Write the newsletter now." in prompt
    assert provider.calls[0]["max_tokens"] == content_ai.NEWSLETTER_MAX_OUTPUT_TOKENS
    assert (
        content_ai.NEWSLETTER_MAX_OUTPUT_TOKENS < content_ai.ARTICLE_MAX_OUTPUT_TOKENS
    ), "a newsletter that may run as long as an article is not a newsletter"


# ── T-L4 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_material_becomes_a_newsletter_with_its_pictures_and_no_markers(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
):
    """T-L4: `combine` gains a third mode, and it is NOT the article relabelled.

    Two things must be true at once and they pull in opposite directions:

      * the pictures still come across, because `/restore` has to give the
        material back as it was;
      * **no gallery marker is written**, because there is nowhere for one to
        resolve — `newsletter_campaigns` holds a subject and two HTML bodies,
        and a marker there would reach a reader as literal `[gallery:93]`.

    ⚠️ The article case is asserted in the SAME test rather than trusted from
    the BLOG-3 gates: the marker rule is now a branch, and an inverted branch
    would break exactly one of these two and leave the other green.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog4-l4@example.com"
    )
    first = await _seed_material(
        fixture_session, tenant_id, body="Morning at the dam",
        occurred_at=datetime(2026, 8, 10, 8, 0), source_key="l4-a", assets=(11, 12),
    )
    second = await _seed_material(
        fixture_session, tenant_id, body="Evening light",
        occurred_at=datetime(2026, 8, 11, 8, 0), source_key="l4-b", assets=(13,),
    )

    made = await client.post(
        "/api/v1/content/items/combine", headers=headers,
        json={
            "mode": "newsletter",
            "item_ids": [first.id, second.id],
            "title": "Two mornings",
        },
    )
    assert made.status_code == 200, made.text
    letter = made.json()

    assert letter["kind"] == "newsletter", letter
    assert letter["status"] == "draft"
    # `ItemOut` carries no company (nothing on the screen needs one), so the
    # rule "the new entry inherits the company of its MATERIAL, not the active
    # one" is read off the row. It is the same line for all three modes, but
    # this is the mode that decides which mailing list gets written to.
    row = await fixture_session.get(ContentItem, letter["id"])
    await fixture_session.refresh(row)
    assert row.tenant_id == tenant_id, "the company comes from the material"
    assert "[gallery:" not in letter["body"], letter["body"]
    assert "Morning at the dam" in letter["body"]
    assert "Evening light" in letter["body"]
    assert len(letter["assets"]) == 3, letter["assets"]

    # The same material shape through `article` DOES get markers, so the branch
    # is proved in both directions rather than only in the new one.
    third = await _seed_material(
        fixture_session, tenant_id, body="A third morning",
        occurred_at=datetime(2026, 8, 12, 8, 0), source_key="l4-c", assets=(14,),
    )
    as_article = await client.post(
        "/api/v1/content/items/combine", headers=headers,
        json={"mode": "article", "item_ids": [third.id], "title": "One morning"},
    )
    assert as_article.status_code == 200, as_article.text
    assert content_sections.marker_for(third.id) in as_article.json()["body"]


# ── T-L5 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_newsletter_becomes_one_campaign_and_the_body_reaches_it_escaped(
    client: AsyncClient, fixture_session: AsyncSession, session_factory, admin_user,
    tenant_id: int, campaign_ready,
):
    """T-L5: the campaign is created once, and the model's text is not markup.

    **This is the security gate of BLOG-4** and the reason the conversion runs
    server-side through `markdown_html`. `newsletter_email.html.jinja:88-102`
    inserts the body with `| safe` and says why that is defensible — a body from
    a rich-text composer driven by a `marketing: manage` user — and then names
    its own limit: *"A body from a foreign source would need sanitising that
    does not exist here today."*

    A generated body IS that foreign source. So this writes a tag into the
    material and requires it to arrive escaped, next to the ordinary Markdown
    that must still become tags.

    The second half is the double-press: without a memory of what a piece of
    material already became, the second click writes a second identical draft
    and nothing on the campaign list says which one is meant.
    """
    from app.models.marketing import NewsletterCampaign

    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog4-l5@example.com"
    )
    letter = await _seed_newsletter_item(
        fixture_session, tenant_id, title="Autumn on the ridge",
        body=(
            "## What happened\n\n"
            "We opened the new path. <script>alert(1)</script> stayed behind.\n\n"
            "A *quiet* week. [gallery:404]\n"
        ),
    )

    made = await client.post(
        f"/api/v1/content/items/{letter.id}/campaign", headers=headers
    )
    assert made.status_code == 201, made.text
    payload = made.json()
    assert payload["subject"] == "Autumn on the ridge"
    assert payload["tenant_id"] == tenant_id

    async with session_factory() as s:
        campaign = await s.get(NewsletterCampaign, payload["campaign_id"])
        assert campaign is not None
        assert campaign.content_item_id == letter.id, "provenance is the guard"
        assert campaign.tenant_id == tenant_id
        assert campaign.status == "draft", "creating a campaign never sends one"
        assert campaign.body_de == "", "German is Tobias' half by decision"
        body = campaign.body_en

    # Escaped, not rendered. The `<` is the whole assertion.
    assert "<script>" not in body, body
    assert "&lt;script&gt;" in body, body
    # The known constructs still arrive as tags, or the converter would be a
    # plain escaper and the mail would be a wall of text.
    assert "<h2>What happened</h2>" in body, body
    assert "<em>quiet</em>" in body, body
    # Machinery never reaches a reader.
    assert "[gallery:" not in body, body

    again = await client.post(
        f"/api/v1/content/items/{letter.id}/campaign", headers=headers
    )
    assert again.status_code == 409, again.text
    assert str(payload["campaign_id"]) in again.json()["detail"], again.text

    async with session_factory() as s:
        await s.exec(
            delete(NewsletterCampaign).where(
                NewsletterCampaign.id == payload["campaign_id"]
            )
        )
        await s.commit()


# ── T-L6 ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_campaign_route_refuses_what_it_cannot_honestly_send(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    campaign_ready,
):
    """T-L6: three refusals, and none of them leaves a campaign behind.

    The title case is the interesting one. `NEWSLETTER_SHAPE` tells the model not
    to write a subject line, and this route does not invent one either — so the
    subject is the operator’s title field, and an empty one has to stop here rather
    than produce a mailing called "(no subject)" in every inbox on the list.

    A blog article is refused for the same reason material is refused from
    `suggest`: the entry says what it is, and this is not it.
    """
    from app.models.marketing import NewsletterCampaign

    untitled = await _seed_newsletter_item(
        fixture_session, tenant_id, title=None, body="Plenty of text."
    )
    empty = await _seed_newsletter_item(
        fixture_session, tenant_id, title="Has a title", body="   \n[gallery:9]\n  "
    )
    article = await _seed_article(
        fixture_session, tenant_id, body="An article.", title="Not a newsletter"
    )
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "blog4-l6@example.com"
    )

    for item, status, fragment in (
        (untitled, 422, "becomes the subject line"),
        (empty, 422, "no text to send"),
        (article, 409, "Only newsletter entries"),
    ):
        response = await client.post(
            f"/api/v1/content/items/{item.id}/campaign", headers=headers
        )
        assert response.status_code == status, (item.id, response.text)
        assert fragment in response.json()["detail"], (item.id, response.text)

    left = (
        await fixture_session.exec(
            select(NewsletterCampaign).where(
                NewsletterCampaign.content_item_id.in_(
                    [untitled.id, empty.id, article.id]
                )
            )
        )
    ).all()
    assert left == [], "a refusal must leave no campaign behind"


# ── MK-6: the German reading copy ────────────────────────────────────────────

def test_the_translation_envelope_survives_a_model_that_ignores_it():
    """⚠️ Falls back to the whole answer as the BODY, never raises.

    A model that dropped the markers still produced a usable German article,
    and throwing it away because the envelope was wrong would be the wrong
    trade for a convenience mail. The English title staying put is the visible
    signal that it happened.
    """
    assert content_ai.split_translation(
        "<<<TITLE>>>\nSonnenaufgang\n<<<TITLE>>>\n<p>Text</p>", fallback_title="Sunrise"
    ) == ("Sonnenaufgang", "<p>Text</p>")
    assert content_ai.split_translation(
        "<p>Nur der Text</p>", fallback_title="Sunrise"
    ) == ("Sunrise", "<p>Nur der Text</p>")


# ── Reopen a failed round (2026-10-19) ───────────────────────────────────────

async def _seed_failed(
    session: AsyncSession, tenant_id: int, *, body: str, statuses: dict[str, str],
) -> ContentItem:
    """A hand-written round the bot already reported on, one row per channel."""
    item = await _seed_draft(
        session, tenant_id, body=body, scheduled_at=just_due(),
    )
    for channel, status in statuses.items():
        session.add(
            ContentPublication(
                item_id=item.id, channel=channel, status=status, text="sent text",
                error="Failed to resolve 'graph.facebook.com'" if status == "failed" else None,
                external_id=f"{channel}-1" if status == "published" else None,
            )
        )
    published = any(status == "published" for status in statuses.values())
    item.status = "partial" if published else "failed"
    session.add(item)
    await session.commit()
    await session.refresh(item)
    return item


@pytest.mark.asyncio
async def test_a_round_that_reached_no_channel_can_be_planned_again(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """the operator, after an outage: two rounds failed everywhere and nothing could be
    pressed. Reopening makes the SAME entry a draft again — channels kept as
    planned, the stale time and the error gone — so the composer can schedule it.
    """
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_reopen@example.com",
    )
    item = await _seed_failed(
        fixture_session, tenant_id, body="Gas braai",
        statuses={"facebook": "failed", "instagram": "failed"},
    )

    reopened = await client.post(
        f"/api/v1/content/items/{item.id}/reopen", headers=headers,
    )
    assert reopened.status_code == 200, reopened.text
    out = reopened.json()
    assert out["status"] == "draft"
    assert out["scheduled_at"] is None, "the old time is past; it must not come back"
    assert sorted(out["planned_channels"]) == ["facebook", "instagram"]
    assert await _publication_rows(fixture_session, item.id) == [
        ("facebook", "planned", None, None),
        ("instagram", "planned", None, None),
    ], "same rows, no second insert, and the old reason cleared"

    # Back in the drafts list, out of "Needs attention".
    drafts = await client.get("/api/v1/content/items?drafts=true", headers=headers)
    assert [row["id"] for row in drafts.json()["items"]] == [item.id]
    attention = await client.get(
        "/api/v1/content/items?source=manual&status=partial&status=failed",
        headers=headers,
    )
    assert attention.json()["items"] == []

    # And the composer's ordinary path now works on it.
    scheduled = await client.post(
        f"/api/v1/content/items/{item.id}/schedule", headers=headers,
        json={
            "scheduled_at": (datetime.utcnow() + timedelta(hours=2)).isoformat() + "Z",
            "channels": ["facebook", "instagram"],
        },
    )
    assert scheduled.status_code == 200, scheduled.text
    assert len(await _publication_rows(fixture_session, item.id)) == 2


@pytest.mark.asyncio
async def test_a_partial_or_draft_round_is_not_reopened(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """`partial` reached a channel, so it is the record; a draft is already open."""
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_reopen_partial@example.com",
    )
    partial = await _seed_failed(
        fixture_session, tenant_id, body="Wake-up view",
        statuses={"facebook": "published", "instagram": "failed"},
    )
    draft = await _seed_draft(fixture_session, tenant_id, body="Still writing")

    for item in (partial, draft):
        refused = await client.post(
            f"/api/v1/content/items/{item.id}/reopen", headers=headers,
        )
        assert refused.status_code == 409, refused.text
    assert await _publication_rows(fixture_session, partial.id) == [
        ("facebook", "published", "facebook-1", None),
        ("instagram", "failed", None, "Failed to resolve 'graph.facebook.com'"),
    ]


@pytest.mark.asyncio
async def test_reopening_another_companys_round_is_a_404(
    client: AsyncClient, admin_user, fixture_session: AsyncSession,
    tenant_id: int, other_tenant_id: int,
):
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_reopen_foreign@example.com",
    )
    foreign = await _seed_failed(
        fixture_session, other_tenant_id, body="Theirs",
        statuses={"facebook": "failed"},
    )
    refused = await client.post(
        f"/api/v1/content/items/{foreign.id}/reopen", headers=headers,
    )
    assert refused.status_code == 404, refused.text
    status, _ = await _item_row(fixture_session, foreign.id)
    assert status == "failed"


def _camera_jpeg(width: int, height: int, orientation: int | None = None) -> bytes:
    from PIL import Image

    im = Image.new("RGB", (width, height), (30, 120, 60))
    for x in range(0, width, 97):  # some structure, so the JPEG is not trivially tiny
        im.paste((220, 180, 40), (x, 0, min(width, x + 9), height))
    buffer = io.BytesIO()
    if orientation is None:
        im.save(buffer, format="JPEG", quality=95)
    else:
        exif = Image.Exif()
        exif[0x0112] = orientation
        im.save(buffer, format="JPEG", quality=95, exif=exif)
    return buffer.getvalue()


def test_a_camera_photo_is_shrunk_and_turned_upright():
    """SOCIAL-VIDEO-1: post 130 failed on all three channels over one
    5712×4284 camera JPEG of 8.9 MB. Stored pictures keep 2048 px at most."""
    from PIL import Image

    big = _camera_jpeg(3000, 2000)
    small = content_assets.shrink_image(big, "image/jpeg")
    with Image.open(io.BytesIO(small)) as im:
        assert im.format == "JPEG" and im.size == (2048, 1365)
    assert len(small) < len(big)

    # EXIF orientation 6 = "rotate 90° to view": a portrait photo stored
    # landscape. The flag does not survive the re-encode, so it is applied.
    turned = content_assets.shrink_image(_camera_jpeg(3000, 2000, orientation=6), "image/jpeg")
    with Image.open(io.BytesIO(turned)) as im:
        assert im.size == (1365, 2048)

    fits = _camera_jpeg(1080, 1080)
    assert content_assets.shrink_image(fits, "image/jpeg") is fits
    assert content_assets.shrink_image(b"GIF89a....", "image/gif") == b"GIF89a...."
    assert content_assets.shrink_image(b"\xff\xd8\xffnot a jpeg", "image/jpeg") == b"\xff\xd8\xffnot a jpeg"


async def test_a_big_upload_is_stored_shrunk_and_found_again(
    client: AsyncClient, admin_user, fixture_session: AsyncSession, tenant_id: int,
):
    """The order matters: shrink BEFORE the hash. Shrinking inside
    `store_bytes` would make the second upload of the same photo miss the
    duplicate lookup and break `uq_content_asset_sha`."""
    headers = await _drafting_headers(
        client, admin_user, tenant_id, "content_shrink_up@example.com",
    )
    photo = _camera_jpeg(3200, 2400)
    first = await client.post(
        "/api/v1/content/assets", headers=headers,
        files={"file": ("IMG_0001.jpg", photo, "image/jpeg")},
    )
    assert first.status_code == 201, first.text
    assert (first.json()["width"], first.json()["height"]) == (2048, 1536)
    assert first.json()["byte_size"] < len(photo)
    again = await client.post(
        "/api/v1/content/assets", headers=headers,
        files={"file": ("IMG_0001 copy.jpg", photo, "image/jpeg")},
    )
    assert again.status_code == 201, again.text
    assert again.json()["id"] == first.json()["id"]


def test_origin_url_drops_the_signed_query():
    """SOCIAL-VIDEO-1: an Instagram CDN address for an .mp4 ran past the
    1000-character column and stopped every hourly pull (production,
    2026-10-25). The signature after "?" is what was long, and it expires."""
    from app.services.content_import import ORIGIN_URL_MAX, origin_url_of

    path = "https://scontent-abc1-1.cdninstagram.com/o1/v/t16/f2/m86/AQN.mp4"
    signed = path + "?efg=" + "x" * 1500 + "&oh=00_AYB&oe=671F"
    assert origin_url_of(signed) == path
    assert origin_url_of(path) == path
    assert origin_url_of(None) is None and origin_url_of("") == ""
    assert len(origin_url_of("https://a.example/" + "p" * 2000)) == ORIGIN_URL_MAX
