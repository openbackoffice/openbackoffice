"""
BLOG-STREAMLINE (2026-11-19) — the blog process after the operator’s test of item 292.

What went wrong on that day, one test block each:

  * PR #21 went red with "unknown image key 'yt-…'": the video still was never
    sent. Now fetched from i.ytimg.com (maxres, then hq) through the one door.
  * The Bella pictures were attached and never reached the site: pictures no
    marker placed were dropped without a word. Now they close the article as a
    gallery, and `[images:a,b,c]` makes a grid anywhere.
  * Three of four pictures had no description and nothing could set one:
    `PATCH /content/assets/{id}`, and the publish refuses an undescribed one.
  * Draft 292 sat in the wrong company with SQL as the only way out: a new blog
    article goes to the website's company, and a button moves an old one.
  * German was typed into the English field: the save moves it, and Translate
    works in both directions.
  * Ideas are pulled into NOTES, and Write / Rewrite draft from them.

GitHub and YouTube stand behind `company_website._http` (FakeGitHub).
"""
from datetime import datetime

import pytest
from httpx import AsyncClient
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.content import ContentAsset, ContentItem
from app.services import (
    ai_provider,
    content_ai,
    content_lang,
    content_sections,
    content_site_html,
    markdown_html,
)
from tests.conftest import auth_headers, create_user_via_api
from tests.test_content_catalogue import (  # noqa: F401  (fixtures by name)
    _drafting_headers,
    _seed_material,
    catalogue_is_the_site,
    other_tenant_id,
    png,
    tenant_id,
    wipe,
)
from tests.test_fern42_web_1_site import website_repo  # noqa: F401

VIDEO = "dQw4w9WgXcQ"
MAXRES = f"https://i.ytimg.com/vi/{VIDEO}/maxresdefault.jpg"
HQ = f"https://i.ytimg.com/vi/{VIDEO}/hqdefault.jpg"


# ── helpers ──────────────────────────────────────────────────────────────────


async def _upload(client: AsyncClient, headers: dict, seed: int, alt: str | None = None) -> int:
    data = {"alt_text": alt} if alt else None
    r = await client.post(
        "/api/v1/content/assets", headers=headers, data=data,
        files={"file": (f"p{seed}.png", png(seed, (80, 60)), "image/png")},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _blog(client, headers, *, body: str, body_de: str, asset_ids: list[int]) -> dict:
    r = await client.post("/api/v1/content/items", headers=headers, json={
        "kind": "blog", "title": "Bella is back", "body": body,
        "title_de": "Bella ist zurück", "body_de": body_de, "asset_ids": asset_ids,
    })
    assert r.status_code == 201, r.text
    item = r.json()
    r = await client.put(f"/api/v1/content/items/{item['id']}/website", headers=headers, json={
        "excerpt_en": "She came back.", "excerpt_de": "Sie kam zurück.",
    })
    assert r.status_code == 200, r.text
    return item


async def _video_article(client, headers, video: str = VIDEO) -> int:
    cover = await _upload(client, headers, 301, alt="The dam at dawn")
    item = await _blog(
        client, headers,
        body=f"## Watch\n\nA short film.\n[youtube:{video}]\n\nThe end.",
        body_de=f"## Schau\n\nEin kurzer Film.\n[youtube:{video}]\n\nDas Ende.",
        asset_ids=[cover],
    )
    return item["id"]


# ── pure functions ───────────────────────────────────────────────────────────


def test_images_marker_parses_and_renders_as_one_grid_and_a_tail():
    body = "Intro.\n[images:5, 6,7]\n\nMiddle.\n[image:8]\n\nEnd."
    sections = content_sections.split_sections(body)
    assert sections[0].image_ids == (5, 6, 7)
    assert content_sections.placed_picture_ids(body) == [5, 6, 7, 8]
    assert content_sections.images_marker_for([5, 6, 7]) == "[images:5,6,7]"
    pics = {i: content_site_html.Picture(f"k-{i:02d}", f"alt {i}") for i in (5, 6, 7, 8, 9, 10)}
    html = content_site_html.render(
        body, galleries={}, images=pics, group_prefix="k",
        tail=[pics[9], pics[10]],
    )
    assert ('<x-gallery group="k-1"><x-img key="k-05" alt="alt 5"></x-img>'
            '<x-img key="k-06" alt="alt 6"></x-img><x-img key="k-07" alt="alt 7"></x-img></x-gallery>') in html
    assert '<x-img key="k-08" alt="alt 8"></x-img>' in html
    assert html.rstrip().endswith(
        '<x-gallery group="k-4"><x-img key="k-09" alt="alt 9"></x-img>'
        '<x-img key="k-10" alt="alt 10"></x-img></x-gallery>'
    ), html


def test_a_bare_address_becomes_a_link_and_a_markdown_link_is_not_linked_twice():
    html = markdown_html.markdown_to_html(
        "Watch the reels: https://www.instagram.com/reel/abc/?a=1&b=2. "
        "Or [our site](https://fern42.example/) (https://fern42.example/about)."
    )
    assert ('<a href="https://www.instagram.com/reel/abc/?a=1&amp;b=2" target="_blank" '
            'rel="noopener noreferrer">https://www.instagram.com/reel/abc/?a=1&amp;b=2</a>.') in html
    assert html.count('href="https://fern42.example/"') == 1
    assert '(<a href="https://fern42.example/about"' in html and "</a>)." in html


def test_the_language_check_is_cautious():
    assert content_lang.detect(
        "Heute waren wir mit Bella auf der Farm und haben die neuen Bäume gepflanzt."
    ) == "de"
    assert content_lang.detect(
        "Today we were out on the farm with Bella and we planted the new trees."
    ) == "en"
    assert content_lang.detect("Bella!") is None, "too short to judge"
    assert content_lang.detect("[gallery:12]\n\n[images:1,2]") is None


# ── the video still ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_video_still_goes_into_the_pull_request(
    client: AsyncClient, admin_user, tenant_id: int, catalogue_is_the_site, website_repo,
):
    headers = await _drafting_headers(client, admin_user, tenant_id, "bs-yt@example.com")
    item_id = await _video_article(client, headers)
    website_repo.thumbs[MAXRES] = b"\xff\xd8MAXRES"
    r = await client.post(f"/api/v1/content/items/{item_id}/website/publish", headers=headers)
    assert r.status_code == 200, r.text
    files = website_repo.head_files(website_repo.pulls[0]["head"]["ref"])
    assert files[f"src/content/media/yt-{VIDEO.lower()}.jpg"] == b"\xff\xd8MAXRES"
    assert f'<x-video yt="{VIDEO}"' in files["src/content/posts/bella-is-back.en.html"].decode()


@pytest.mark.asyncio
async def test_the_still_falls_back_to_hqdefault_and_502_without_any(
    client: AsyncClient, admin_user, tenant_id: int, catalogue_is_the_site, website_repo,
):
    headers = await _drafting_headers(client, admin_user, tenant_id, "bs-yt-hq@example.com")
    item_id = await _video_article(client, headers)
    none = await client.post(f"/api/v1/content/items/{item_id}/website/publish", headers=headers)
    assert none.status_code == 502 and VIDEO in none.json()["detail"], none.text
    assert website_repo.pulls == [] and not any(m == "POST" for m, _, _ in website_repo.calls), \
        "no pull request without the still"
    website_repo.thumbs[HQ] = b"\xff\xd8HQ"
    r = await client.post(f"/api/v1/content/items/{item_id}/website/publish", headers=headers)
    assert r.status_code == 200, r.text
    files = website_repo.head_files(website_repo.pulls[0]["head"]["ref"])
    assert files[f"src/content/media/yt-{VIDEO.lower()}.jpg"] == b"\xff\xd8HQ"


@pytest.mark.asyncio
async def test_a_video_id_with_an_underscore_is_refused_before_anything_is_called(
    client: AsyncClient, admin_user, tenant_id: int, catalogue_is_the_site, website_repo,
):
    headers = await _drafting_headers(client, admin_user, tenant_id, "bs-yt-underscore@example.com")
    item_id = await _video_article(client, headers, video="abc_def-123")
    state = (await client.get(f"/api/v1/content/items/{item_id}/website", headers=headers)).json()
    assert any("underscore" in b for b in state["blockers"]), state["blockers"]
    r = await client.post(f"/api/v1/content/items/{item_id}/website/publish", headers=headers)
    assert r.status_code == 422 and "[youtube:abc_def-123]" in r.json()["detail"], r.text
    assert website_repo.calls == [], "neither YouTube nor GitHub was asked"


# ── pictures: descriptions, grids, the end gallery ───────────────────────────


@pytest.mark.asyncio
async def test_every_picture_gets_a_description_and_the_unplaced_ones_close_the_article(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    other_tenant_id: int, catalogue_is_the_site, website_repo,
):
    headers = await _drafting_headers(client, admin_user, tenant_id, "bs-pics@example.com")
    cover, a, b, c, d = [await _upload(client, headers, s) for s in (311, 312, 313, 314, 315)]
    item = await _blog(
        client, headers,
        body=f"## Bella\n\nShe is back.\n[images:{a},{b}]\n\nThe rest is below.",
        body_de=f"## Bella\n\nSie ist zurück.\n[images:{a},{b}]\n\nDer Rest folgt.",
        asset_ids=[cover, a, b, c, d],
    )
    state = (await client.get(f"/api/v1/content/items/{item['id']}/website", headers=headers)).json()
    assert state["tail_picture_ids"] == [c, d]
    assert sorted(state["undescribed_ids"]) == sorted([cover, a, b, c, d])
    assert any("5 pictures need a description" in x for x in state["blockers"]), state["blockers"]
    assert any("close the article as a gallery" in w for w in state["warnings"])
    refused = await client.post(f"/api/v1/content/items/{item['id']}/website/publish", headers=headers)
    assert refused.status_code == 409 and "description" in refused.json()["detail"]

    for asset_id, alt in ((cover, "Bella on the porch"), (a, "Bella and Momo"), (b, "Momo asleep"),
                          (c, "The dam"), (d, "Sunset over the dam")):
        r = await client.patch(f"/api/v1/content/assets/{asset_id}", headers=headers, json={"alt_text": alt})
        assert r.status_code == 200 and r.json()["alt_text"] == alt, r.text

    r = await client.post(f"/api/v1/content/items/{item['id']}/website/publish", headers=headers)
    assert r.status_code == 200, r.text
    files = website_repo.head_files(website_repo.pulls[0]["head"]["ref"])
    en = files["src/content/posts/bella-is-back.en.html"].decode()
    assert en.count("<x-gallery") == 2, en
    assert 'alt="Bella and Momo"' in en and 'alt="Sunset over the dam"' in en
    assert en.rstrip().endswith("</x-gallery>"), "the unplaced pictures close the article"
    media = sorted(p for p in files if p.startswith("src/content/media/"))
    assert len(media) == 5, media


@pytest.mark.asyncio
async def test_a_description_is_only_editable_inside_ones_own_companies(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int, other_tenant_id: int,
):
    headers = await _drafting_headers(client, admin_user, tenant_id, "bs-alt-own@example.com")
    stranger = await _drafting_headers(client, admin_user, other_tenant_id, "bs-alt-other@example.com")
    asset_id = await _upload(client, headers, 321)
    r = await client.patch(f"/api/v1/content/assets/{asset_id}", headers=stranger, json={"alt_text": "x"})
    assert r.status_code == 404
    r = await client.patch(f"/api/v1/content/assets/{asset_id}", headers=headers, json={"alt_text": "  "})
    assert r.status_code == 200 and r.json()["alt_text"] is None, "blank clears it"


# ── the company ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_blog_draft_belongs_to_the_website_company_and_an_old_one_can_move(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    other_tenant_id: int, catalogue_is_the_site,
):
    user = await create_user_via_api(
        client, auth_headers(admin_user), other_tenant_id, email="bs-move@example.com",
        full_access=False,
    )
    granted = await client.put(
        f"/api/v1/users/{user['id']}/permissions", headers=auth_headers(admin_user),
        json={"modules": {"marketing": "manage"}, "tenant_ids": [other_tenant_id, tenant_id]},
    )
    assert granted.status_code == 200, granted.text
    login = await client.post("/api/v1/auth/login", data={"username": "bs-move@example.com",
                                                         "password": "TestPass123"})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    blog = await client.post("/api/v1/content/items", headers=headers, json={"kind": "blog", "body": "x"})
    assert blog.json()["tenant_id"] == tenant_id, "the website's company, not the active one"
    social = await client.post("/api/v1/content/items", headers=headers, json={"kind": "social", "body": "x"})
    assert social.json()["tenant_id"] == other_tenant_id

    # A picture uploaded FOR the blog article belongs to the article's company.
    up = await client.post(
        "/api/v1/content/assets", headers=headers, data={"for_item_id": str(blog.json()["id"])},
        files={"file": ("for.png", png(339, (80, 60)), "image/png")},
    )
    assert up.status_code == 201, up.text
    owner = (await fixture_session.exec(
        select(ContentAsset.tenant_id).where(ContentAsset.id == up.json()["id"]))).all()
    assert owner == [tenant_id]

    # An old article: written as a social round in the active company, made a blog later.
    picture = await _upload(client, headers, 331, alt="Bella")
    old = await client.post("/api/v1/content/items", headers=headers, json={
        "kind": "social", "title": "Old", "body": "Old text here.", "asset_ids": [picture],
    })
    old_id = old.json()["id"]
    assert (await client.patch(f"/api/v1/content/items/{old_id}", headers=headers,
                               json={"kind": "blog"})).status_code == 200
    state = (await client.get(f"/api/v1/content/items/{old_id}/website", headers=headers)).json()
    assert state["can_move_company"] is True
    assert any("Content catalogue other" in b and "Content catalogue test" in b for b in state["blockers"])

    moved = await client.post(f"/api/v1/content/items/{old_id}/website/move-company", headers=headers)
    assert moved.status_code == 200, moved.text
    assert moved.json()["can_move_company"] is False
    assert not any("belongs to" in b for b in moved.json()["blockers"])
    rows = (await fixture_session.exec(
        select(ContentItem.tenant_id).where(ContentItem.id == old_id))).all()
    assert rows == [tenant_id]
    assets = (await fixture_session.exec(
        select(ContentAsset.tenant_id).where(ContentAsset.id == picture))).all()
    assert assets == [tenant_id], "the picture nothing else used came along"


# ── languages ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_german_in_the_english_tab_moves_and_translates_into_english(
    client: AsyncClient, admin_user, tenant_id: int, catalogue_is_the_site, website_repo, monkeypatch,
):
    headers = await _drafting_headers(client, admin_user, tenant_id, "bs-lang@example.com")
    r = await client.post("/api/v1/content/items", headers=headers, json={
        "kind": "blog", "title": "Bella ist zurück",
        "body": "Heute ist Bella wieder auf der Farm. Wir haben uns sehr gefreut, und sie auch.",
    })
    item = r.json()
    assert item["body"] == "" and item["body_de"].startswith("Heute ist Bella")
    assert item["title"] is None and item["title_de"] == "Bella ist zurück"
    assert item["source_lang"] == "de" and "German tab" in item["notice"]

    seen: dict = {}

    async def fake_resolve(session, task):
        return object()

    async def fake_translate(title, md, config, user_id=None, proper_nouns=None, source="en"):
        seen["source"] = source
        return "Bella is back", "Today Bella is back on the farm."

    async def fake_excerpts(title, prose, config, user_id=None):
        return "EN teaser", "DE Teaser"

    monkeypatch.setattr(ai_provider, "resolve", fake_resolve)
    monkeypatch.setattr(content_ai, "translate_for_site", fake_translate)
    monkeypatch.setattr(content_ai, "write_excerpts", fake_excerpts)
    s = (await client.post(f"/api/v1/content/items/{item['id']}/website/translate",
                           headers=headers, json={})).json()
    assert seen["source"] == "de"
    assert s["title_en"] == "Bella is back" and s["source_lang"] == "de"
    assert s["body_de"].startswith("Heute ist Bella"), "the original is untouched"
    full = (await client.get(f"/api/v1/content/items/{item['id']}", headers=headers)).json()
    assert full["body"] == "Today Bella is back on the farm."


# ── ideas, notes, write and rewrite ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_ideas_land_in_the_notes_and_rewrite_revises_the_current_text(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    catalogue_is_the_site, monkeypatch,
):
    headers = await _drafting_headers(client, admin_user, tenant_id, "bs-ideas@example.com")
    idea = await _seed_material(fixture_session, tenant_id, body="Bella wrestled Momo.",
                                occurred_at=datetime(2026, 11, 1, 9, 0), assets=(341,))
    plain = await _seed_material(fixture_session, tenant_id, body="Rain at last.",
                                 occurred_at=datetime(2026, 11, 2, 9, 0))
    item = (await client.post("/api/v1/content/items", headers=headers, json={
        "kind": "blog", "title": "Bella", "notes": "She arrived on Tuesday.",
    })).json()
    r = await client.post(f"/api/v1/content/items/{item['id']}/ideas", headers=headers,
                          json={"item_ids": [plain.id, idea.id]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["notes"] == (f"She arrived on Tuesday.\n\nBella wrestled Momo.\n[gallery:{idea.id}]"
                            "\n\nRain at last."), out["notes"]
    assert out["body"] == "", "ideas never go into the article text"
    assert len(out["assets"]) == 1
    used = (await fixture_session.exec(
        select(ContentItem.status, ContentItem.merged_into_item_id)
        .where(ContentItem.id.in_([idea.id, plain.id])))).all()
    assert set(used) == {("used", item["id"])}
    again = await client.post(f"/api/v1/content/items/{item['id']}/ideas", headers=headers,
                              json={"item_ids": [idea.id]})
    assert again.status_code == 409

    calls: list[dict] = []

    async def fake_draft(**kwargs):
        calls.append(kwargs)
        return content_ai.Draft(text="## Bella\n\nWritten.")

    async def fake_resolve(session, task):
        return type("C", (), {"model": "fake", "configured": True})()

    monkeypatch.setattr(ai_provider, "resolve", fake_resolve)
    monkeypatch.setattr(content_ai, "generate_draft", fake_draft)
    monkeypatch.setattr("app.api.v1.content._current_voice_spec",
                        lambda *a, **k: _async(type("S", (), {"body": "Voice."})()))

    refused = await client.post(f"/api/v1/content/items/{item['id']}/suggest", headers=headers,
                                json={"mode": "rewrite"})
    assert refused.status_code == 409, "nothing to rewrite yet"
    write = await client.post(f"/api/v1/content/items/{item['id']}/suggest", headers=headers,
                              json={"mode": "write"})
    assert write.status_code == 200, write.text
    assert calls[-1]["material"].startswith("She arrived") and calls[-1]["current"] is None
    await client.patch(f"/api/v1/content/items/{item['id']}", headers=headers,
                       json={"body": "## Bella\n\nMy edited version."})
    rewrite = await client.post(f"/api/v1/content/items/{item['id']}/suggest", headers=headers,
                                json={"mode": "rewrite"})
    assert rewrite.status_code == 200, rewrite.text
    assert calls[-1]["current"] == "## Bella\n\nMy edited version."
    assert calls[-1]["material"].startswith("She arrived") and calls[-1]["language"] == "en"


async def _async(value):
    return value


# ── the build ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_red_build_is_reported_on_the_article(
    client: AsyncClient, admin_user, tenant_id: int, catalogue_is_the_site, website_repo,
):
    headers = await _drafting_headers(client, admin_user, tenant_id, "bs-build@example.com")
    cover = await _upload(client, headers, 351, alt="The porch")
    item = await _blog(client, headers, body="Short.", body_de="Kurz.", asset_ids=[cover])
    none = await client.get(f"/api/v1/content/items/{item['id']}/website/build", headers=headers)
    assert none.json()["state"] == "none"
    assert (await client.post(f"/api/v1/content/items/{item['id']}/website/publish",
                              headers=headers)).status_code == 200
    website_repo.check_runs = [{"name": "build", "status": "in_progress", "conclusion": None}]
    assert (await client.get(f"/api/v1/content/items/{item['id']}/website/build",
                             headers=headers)).json()["state"] == "pending"
    website_repo.check_runs = [{
        "name": "build", "status": "completed", "conclusion": "failure",
        "html_url": "https://github.com/o/site/runs/9",
        "output": {"title": "build: unknown image key 'yt-x'"},
    }]
    red = (await client.get(f"/api/v1/content/items/{item['id']}/website/build", headers=headers)).json()
    assert red == {"state": "failure", "url": "https://github.com/o/site/runs/9",
                   "detail": "build: unknown image key 'yt-x'"}, "a classic token reads check runs"

    # A fine-grained token cannot hold "Checks", but "Actions: Read-only":
    # the workflow runs answer first, and the check runs are not asked.
    website_repo.workflow_runs = [{"name": "build", "status": "in_progress", "conclusion": None}]
    assert (await client.get(f"/api/v1/content/items/{item['id']}/website/build",
                             headers=headers)).json()["state"] == "pending"
    website_repo.workflow_runs = [{"name": "build", "status": "completed", "conclusion": "failure",
                                   "html_url": "https://github.com/o/site/actions/runs/12"}]
    red = (await client.get(f"/api/v1/content/items/{item['id']}/website/build", headers=headers)).json()
    assert red == {"state": "failure", "url": "https://github.com/o/site/actions/runs/12",
                   "detail": "workflow 'build' failed"}
    website_repo.workflow_runs = [{"name": "build", "status": "completed", "conclusion": "success"}]
    assert (await client.get(f"/api/v1/content/items/{item['id']}/website/build",
                             headers=headers)).json()["state"] == "success"


# ── run-through: a dead gallery marker and an unplaced idea gallery ──────────


@pytest.mark.asyncio
async def test_a_dead_gallery_marker_is_left_out_and_unplaced_idea_pictures_close_the_article(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    catalogue_is_the_site, website_repo,
):
    """Staging, 2026-11-19: "Open pull request" was grey with no reason on the
    screen. The text carried `[gallery:99]`, whose pictures were no longer on
    the article. Now such a marker is left out with a warning, and an idea
    gallery without a marker joins the end gallery instead of blocking."""
    from tests.test_fern42_web_1_site import _article, _fill

    headers, item_id, body_de, braai = await _article(
        client, fixture_session, admin_user, tenant_id, "bs-dead-marker@example.com")
    dead = 987654
    en = (await client.get(f"/api/v1/content/items/{item_id}", headers=headers)).json()
    body_en = en["body"].replace(f"[gallery:{braai}]", f"[gallery:{dead}]")
    body_de = body_de.replace(f"[gallery:{braai}]", f"[gallery:{dead}]")
    assert (await client.patch(f"/api/v1/content/items/{item_id}", headers=headers,
                               json={"body": body_en})).status_code == 200
    state = await _fill(client, headers, item_id, body_de)
    braai_pics = [a["id"] for a in en["assets"]][2:]  # seeds 61, 62 (solar) then 63 (braai)
    for asset_id in braai_pics:
        await client.patch(f"/api/v1/content/assets/{asset_id}", headers=headers, json={"alt_text": "The braai"})
    state = (await client.get(f"/api/v1/content/items/{item_id}/website", headers=headers)).json()
    assert state["blockers"] == [], state["blockers"]
    assert any(f"[gallery:{dead}]" in w and "left out" in w for w in state["warnings"]), state["warnings"]
    assert state["tail_picture_ids"] == braai_pics

    r = await client.post(f"/api/v1/content/items/{item_id}/website/publish", headers=headers)
    assert r.status_code == 200, r.text
    html = website_repo.head_files(website_repo.pulls[0]["head"]["ref"])[
        "src/content/posts/fynbos-is-back.en.html"].decode()
    assert "[gallery:" not in html
    assert html.rstrip().endswith('alt="The braai"></x-img>'), html


@pytest.mark.asyncio
async def test_a_gallery_placed_twice_is_a_blocker_with_its_sentence(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    catalogue_is_the_site, website_repo,
):
    from tests.test_fern42_web_1_site import _article, _fill

    headers, item_id, body_de, braai = await _article(
        client, fixture_session, admin_user, tenant_id, "bs-twice@example.com")
    en = (await client.get(f"/api/v1/content/items/{item_id}", headers=headers)).json()
    await client.patch(f"/api/v1/content/items/{item_id}", headers=headers,
                       json={"body": en["body"] + f"\n[gallery:{braai}]"})
    state = await _fill(client, headers, item_id, body_de + f"\n[gallery:{braai}]")
    assert any("placed twice" in b and f"[gallery:{braai}]" in b for b in state["blockers"]), state["blockers"]


@pytest.mark.asyncio
async def test_deleting_an_article_puts_its_ideas_back_into_the_inbox(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int, catalogue_is_the_site,
):
    headers = await _drafting_headers(client, admin_user, tenant_id, "bs-delete-ideas@example.com")
    idea = await _seed_material(fixture_session, tenant_id, body="Ruperts birthday braai.",
                                occurred_at=datetime(2026, 11, 3, 9, 0), assets=(361,))
    item = (await client.post("/api/v1/content/items", headers=headers, json={"kind": "blog"})).json()
    assert (await client.post(f"/api/v1/content/items/{item['id']}/ideas", headers=headers,
                              json={"item_ids": [idea.id]})).status_code == 200
    assert (await client.delete(f"/api/v1/content/items/{item['id']}", headers=headers)).status_code == 204
    row = (await fixture_session.exec(
        select(ContentItem.status, ContentItem.merged_into_item_id).where(ContentItem.id == idea.id))).all()
    assert row == [("draft", None)], "back in the inbox, not tied to a deleted article"
    assets = (await client.get(f"/api/v1/content/items/{idea.id}", headers=headers)).json()["assets"]
    assert len(assets) == 1, "its picture is still its own"
