"""
FERN42-WEB-1 (2026-11-09) — the company website: a pull request instead of a
WordPress draft, /blog/feed.json instead of the WordPress REST read.

GitHub is a stand-in behind `company_website._http`, the one door (conftest
shuts it for every other test). The article fixtures come from
test_content_catalogue, where the WordPress push tests lived.
"""
import base64
import json
import re
from datetime import datetime

import httpx
import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlmodel import delete, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.app_setting import AppSetting
from app.models.content import ContentPublication
from app.services import company_website, content_ai, content_github, content_import, content_site_html
from tests.conftest import auth_headers
from tests.test_content_catalogue import (  # noqa: F401  (fixtures by name)
    _drafting_headers,
    _pull_into_article,
    _seed_material,
    catalogue_is_the_site,
    other_tenant_id,
    tenant_id,
    wipe,
)


class FakeGitHub:
    """Just enough of the GitHub REST API for one repository."""

    def __init__(self, posts_on_main: list):
        self.calls: list[tuple[str, str, object]] = []
        self.blobs: dict[str, bytes] = {}
        self.trees: dict[str, dict] = {}
        self.commits: dict[str, dict] = {"main0": {"tree": "tree0", "files": {
            content_github.POSTS_JSON: json.dumps(posts_on_main).encode()}}}
        self.refs: dict[str, str] = {"main": "main0"}
        self.pulls: list[dict] = []
        self.n = 0
        #: BLOG-STREAMLINE: YouTube stills by URL (missing = 404), and the
        #: check runs every head commit reports.
        self.thumbs: dict[str, bytes] = {}
        self.check_runs: list[dict] = []
        #: None = the token cannot read Actions (403), the classic-token case.
        self.workflow_runs: list[dict] | None = None

    def _id(self, prefix: str) -> str:
        self.n += 1
        return f"{prefix}{self.n}"

    async def __call__(self, method, url, *, headers=None, json=None, params=None):  # noqa: A002
        body = json
        path = url.split("/repos/o/site", 1)[1].lstrip("/") if "/repos/o/site" in url else url
        self.calls.append((method, path, body))

        def r(code, payload):
            return httpx.Response(code, json=payload)

        if url.startswith("https://i.ytimg.com/"):
            data = self.thumbs.get(url)
            return httpx.Response(200, content=data) if data else httpx.Response(404, content=b"")
        if method == "GET" and re.fullmatch(r"pulls/\d+", path):
            return r(200, self.pulls[int(path.split("/")[1]) - 1])
        if method == "GET" and path == "actions/runs":
            if self.workflow_runs is None:
                return r(403, {"message": "Resource not accessible by personal access token"})
            return r(200, {"total_count": len(self.workflow_runs), "workflow_runs": self.workflow_runs})
        if method == "GET" and re.fullmatch(r"commits/[^/]+/check-runs", path):
            return r(200, {"total_count": len(self.check_runs), "check_runs": self.check_runs})
        if method == "GET" and path == "":
            return r(200, {"full_name": "o/site", "permissions": {"push": True}})
        if method == "GET" and path == "pulls":
            return r(200, [p for p in self.pulls if p["state"] == "open"])
        if method == "GET" and path == "git/ref/heads/main":
            return r(200, {"object": {"sha": self.refs["main"]}})
        if method == "GET" and path.startswith("git/commits/"):
            return r(200, {"tree": {"sha": self.commits[path.rsplit("/", 1)[1]]["tree"]}})
        if method == "GET" and path.startswith("contents/"):
            data = self.commits[params["ref"]]["files"][path.split("/", 1)[1]]
            return r(200, {"content": base64.b64encode(data).decode()})
        if method == "POST" and path == "git/blobs":
            sha = self._id("blob")
            self.blobs[sha] = base64.b64decode(body["content"])
            return r(201, {"sha": sha})
        if method == "POST" and path == "git/trees":
            sha = self._id("tree")
            self.trees[sha] = {"base": body["base_tree"], "items": body["tree"]}
            return r(201, {"sha": sha})
        if method == "POST" and path == "git/commits":
            sha = self._id("c")
            files = dict(self.commits[body["parents"][0]]["files"])
            for item in self.trees[body["tree"]]["items"]:
                files[item["path"]] = self.blobs[item["sha"]]
            self.commits[sha] = {"tree": body["tree"], "files": files}
            return r(201, {"sha": sha})
        if method == "POST" and path == "git/refs":
            self.refs[body["ref"].removeprefix("refs/heads/")] = body["sha"]
            return r(201, {})
        if method == "PATCH" and path.startswith("git/refs/heads/"):
            branch = path.removeprefix("git/refs/heads/")
            self.refs[branch] = body["sha"]
            for pr in self.pulls:
                if pr["head"]["ref"] == branch:
                    pr["head"]["sha"] = body["sha"]
            return r(200, {})
        if method == "POST" and path == "pulls":
            number = len(self.pulls) + 1
            pr = {"number": number, "state": "open",
                  "html_url": f"https://github.com/o/site/pull/{number}",
                  "title": body["title"], "body": body["body"],
                  "head": {"ref": body["head"], "sha": self.refs[body["head"]],
                           "repo": {"owner": {"login": "o"}}}}
            self.pulls.append(pr)
            return r(201, pr)
        if method == "PATCH" and path.startswith("pulls/"):
            pr = self.pulls[int(path.split("/")[1]) - 1]
            pr.update({k: v for k, v in body.items() if k in ("title", "body")})
            return r(200, pr)
        raise AssertionError(f"unexpected GitHub call {method} {path}")

    def head_files(self, branch: str) -> dict[str, bytes]:
        return self.commits[self.refs[branch]]["files"]


async def _clear_settings(session: AsyncSession) -> None:
    await session.exec(delete(AppSetting).where(AppSetting.key.in_(company_website.ALL_KEYS)))  # type: ignore[attr-defined]
    await session.commit()


@pytest_asyncio.fixture
async def website_repo(fixture_session: AsyncSession, admin_user, monkeypatch):
    github = FakeGitHub([{"slug": "old-post", "date": "2025-01-01", "built": True}])
    monkeypatch.setattr(company_website, "_http", github)
    await company_website.save(fixture_session, {
        company_website.KEY_REPO: "o/site",
        company_website.KEY_GITHUB_CREDENTIAL: "github_pat_TEST",
        company_website.KEY_BASE_URL: "https://site.example.org",
    }, admin_user.id)
    yield github
    await _clear_settings(fixture_session)


async def _article(client, fixture_session, admin_user, tenant_id, email):
    headers = await _drafting_headers(client, admin_user, tenant_id, email)
    solar = await _seed_material(fixture_session, tenant_id, body="Solar arrived.",
                                 occurred_at=datetime(2026, 7, 9, 10, 0), assets=(61, 62))
    braai = await _seed_material(fixture_session, tenant_id, body="The braai.",
                                 occurred_at=datetime(2026, 8, 15, 10, 0), assets=(63,))
    article = await _pull_into_article(client, headers, [solar.id, braai.id], "Fynbos is back")
    body_en = (f"## Sunlight\n\nWe harvest the sun.\n[gallery:{solar.id}]\n\n"
               f"## The braai\n\nLucky weather.\n[gallery:{braai.id}]\n\nThat is all.")
    body_de = (f"## Sonnenlicht\n\nWir ernten die Sonne.\n[gallery:{solar.id}]\n\n"
               f"## Das Braai\n\nGlück mit dem Wetter.\n[gallery:{braai.id}]\n\nDas ist alles.")
    saved = await client.patch(f"/api/v1/content/items/{article['id']}", headers=headers,
                               json={"body": body_en})
    assert saved.status_code == 200, saved.text
    return headers, article["id"], body_de, braai.id


async def _fill(client, headers, item_id, body_de, **extra):
    payload = {"title_de": "Der Fynbos ist zurück", "body_de": body_de,
               "excerpt_en": "The slope is green again.", "excerpt_de": "Der Hang ist wieder grün.",
               "cover_alt": "Young fynbos on the cleared slope", **extra}
    r = await client.put(f"/api/v1/content/items/{item_id}/website", headers=headers, json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def test_slug_rules_and_the_body_shape():
    assert content_github.slugify("Fynbos is back! Über Grün") == "fynbos-is-back-ueber-gruen"
    assert content_github.check_slug("about") is not None
    assert content_github.check_slug("Bad Slug") is not None
    assert content_github.check_slug("fynbos-is-back") is None
    html = content_site_html.render(
        "# Head\n\nText with **bold**.\n[gallery:1]\n\nMid.\n[image:7]\n\n[youtube:dQw4w9WgXcQ]\n\nEnd.",
        galleries={1: [content_site_html.Picture("k-01", 'a "q"'), content_site_html.Picture("k-02", "b")]},
        images={7: content_site_html.Picture("k-03", "c")},
        group_prefix="k",
    )
    assert "<h1" not in html and "style=" not in html and "<iframe" not in html
    assert "<h2>Head</h2>" in html and "<strong>bold</strong>" in html
    assert ('<x-gallery group="k-1"><x-img key="k-01" alt="a &quot;q&quot;"></x-img>'
            '<x-img key="k-02" alt="b"></x-img></x-gallery>') in html
    assert '<x-img key="k-03" alt="c"></x-img>' in html
    assert '<x-video yt="dQw4w9WgXcQ" title="Video"></x-video>' in html
    merged = content_github.merge_entry([{"slug": "a", "v": 1}, {"slug": "b"}], {"slug": "a", "v": 2})
    assert merged == [{"slug": "a", "v": 2}, {"slug": "b"}]


def test_excerpt_answer_is_split_and_spelled_swiss():
    assert content_ai.split_excerpts("EN: Green again.\nDE: Wieder grün, Füße.") == (
        "Green again.", "Wieder grün, Füsse.")
    with pytest.raises(ValueError):
        content_ai.split_excerpts("Only one line")


@pytest.mark.asyncio
async def test_publish_opens_one_pull_request_with_every_file_under_src_content(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    catalogue_is_the_site, website_repo,
):
    headers, item_id, body_de, _ = await _article(
        client, fixture_session, admin_user, tenant_id, "web1-pr@example.com")
    state = await _fill(client, headers, item_id, body_de)
    assert state["blockers"] == [], state["blockers"]
    assert state["slug"] == "fynbos-is-back"

    r = await client.post(f"/api/v1/content/items/{item_id}/website/publish", headers=headers)
    assert r.status_code == 200, r.text
    pub = r.json()["publication"]
    assert pub["status"] == "draft" and pub["pr_number"] == 1 and pub["pr_url"].endswith("/pull/1")

    github = website_repo
    pr = github.pulls[0]
    assert pr["title"] == "Post: Fynbos is back"
    assert re.match(r"^erp/post-fynbos-is-back-\d{12}$", pr["head"]["ref"])
    assert "The slope is green again." in pr["body"] and f"compose?id={item_id}" in pr["body"]
    assert github.refs["main"] == "main0", "the ERP never moves main"
    written = [it["path"] for t in github.trees.values() for it in t["items"]]
    assert written and all(p.startswith("src/content/") for p in written), written

    files = github.head_files(pr["head"]["ref"])
    posts = json.loads(files["src/content/posts.json"])
    assert [p["slug"] for p in posts] == ["old-post", "fynbos-is-back"]
    entry = posts[1]
    assert entry["title"] == {"en": "Fynbos is back", "de": "Der Fynbos ist zurück"}
    assert entry["excerpt"] == {"en": "The slope is green again.", "de": "Der Hang ist wieder grün."}
    assert entry["image"] == "fynbos-is-back-cover" and entry["built"] is True
    assert entry["image_alt"] == "Young fynbos on the cleared slope"
    en = files["src/content/posts/fynbos-is-back.en.html"].decode()
    de = files["src/content/posts/fynbos-is-back.de.html"].decode()
    assert "<h2>Sunlight</h2>" in en and "<h2>Sonnenlicht</h2>" in de
    assert en.count("<x-gallery") == 1 and en.count("<x-img") == 3, en
    for key in ("fynbos-is-back-cover", "fynbos-is-back-01", "fynbos-is-back-02"):
        assert f'key="{key}"' in en and f'key="{key}"' in de
    assert "[gallery:" not in en and "[gallery:" not in de
    media = sorted(p for p in files if p.startswith("src/content/media/"))
    assert media == ["src/content/media/fynbos-is-back-01.png",
                     "src/content/media/fynbos-is-back-02.png",
                     "src/content/media/fynbos-is-back-cover.png"]


@pytest.mark.asyncio
async def test_a_second_publish_updates_the_open_pull_request(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    catalogue_is_the_site, website_repo,
):
    headers, item_id, body_de, _ = await _article(
        client, fixture_session, admin_user, tenant_id, "web1-again@example.com")
    await _fill(client, headers, item_id, body_de)
    first = await client.post(f"/api/v1/content/items/{item_id}/website/publish", headers=headers)
    assert first.status_code == 200, first.text
    await _fill(client, headers, item_id, body_de, excerpt_en="A better teaser.")
    second = await client.post(f"/api/v1/content/items/{item_id}/website/publish", headers=headers)
    assert second.status_code == 200, second.text
    github = website_repo
    assert len(github.pulls) == 1, "one pull request per slug, updated"
    posts = json.loads(github.head_files(github.pulls[0]["head"]["ref"])["src/content/posts.json"])
    assert [p["slug"] for p in posts] == ["old-post", "fynbos-is-back"], "replaced, not appended"
    assert posts[1]["excerpt"]["en"] == "A better teaser."
    assert "A better teaser." in github.pulls[0]["body"]


@pytest.mark.asyncio
async def test_publish_refuses_before_any_call(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    catalogue_is_the_site, website_repo,
):
    headers, item_id, body_de, braai = await _article(
        client, fixture_session, admin_user, tenant_id, "web1-refuse@example.com")
    nothing = await client.post(f"/api/v1/content/items/{item_id}/website/publish", headers=headers)
    assert nothing.status_code == 409 and "German title is empty" in nothing.json()["detail"]
    await _fill(client, headers, item_id, body_de.replace(f"[gallery:{braai}]", ""))
    lost = await client.post(f"/api/v1/content/items/{item_id}/website/publish", headers=headers)
    assert lost.status_code == 409 and "markers" in lost.json()["detail"]
    state = (await client.get(f"/api/v1/content/items/{item_id}/website", headers=headers)).json()
    assert state["marker_mismatch"] == [f"missing in German: [gallery:{braai}]"]
    await _fill(client, headers, item_id, body_de, excerpt_en="Auto-Draft from Juniper")
    marker = await client.post(f"/api/v1/content/items/{item_id}/website/publish", headers=headers)
    assert marker.status_code == 409 and "bot marker" in marker.json()["detail"]
    assert website_repo.calls == [], "nothing reached GitHub"


@pytest.mark.asyncio
async def test_the_feed_marks_the_post_live_and_matches_by_slug(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    catalogue_is_the_site, website_repo,
):
    headers, item_id, body_de, _ = await _article(
        client, fixture_session, admin_user, tenant_id, "web1-live@example.com")
    await _fill(client, headers, item_id, body_de)
    assert (await client.post(f"/api/v1/content/items/{item_id}/website/publish",
                              headers=headers)).status_code == 200
    feed = {"version": 1, "site": "https://site.example.org", "posts": [{
        "slug": "fynbos-is-back", "date": "2026-11-20", "author": "T",
        "title": {"en": "Fynbos is back", "de": "x"}, "excerpt": {"en": "e", "de": "d"},
        "url": {"en": "https://site.example.org/fynbos-is-back/",
                "de": "https://site.example.org/de/fynbos-is-back/"},
        "body_html": {"en": '<p>We harvest the sun.</p><x-img key="a" alt="b"></x-img>', "de": "<p>x</p>"},
    }]}
    records = content_import.website_records(feed)
    assert records[0]["external_id"] == "fynbos-is-back" and records[0]["channel"] == "website"
    assert records[0]["text"] == "We harvest the sun."
    assert records[0]["published_at"] == datetime(2026, 11, 20)
    await content_import.apply_records(fixture_session, tenant_id, records)
    rows = (await fixture_session.exec(
        select(ContentPublication.status, ContentPublication.permalink, ContentPublication.item_id)
        .where(ContentPublication.channel == "website",
               ContentPublication.external_id == "fynbos-is-back")
    )).all()
    assert rows == [("published", "https://site.example.org/fynbos-is-back/", item_id)], "matched, not doubled"
    state = (await client.get(f"/api/v1/content/items/{item_id}/website", headers=headers)).json()
    assert state["publication"]["live_url"] == "https://site.example.org/fynbos-is-back/"
    assert state["slug_locked"] is True


@pytest.mark.asyncio
async def test_translate_fills_only_what_is_empty(
    client: AsyncClient, fixture_session: AsyncSession, admin_user, tenant_id: int,
    catalogue_is_the_site, website_repo, monkeypatch,
):
    from app.services import ai_provider

    headers, item_id, _, _ = await _article(
        client, fixture_session, admin_user, tenant_id, "web1-translate@example.com")

    async def fake_resolve(session, task):
        return object()  # the fakes below never look at it

    async def fake_translate(title, md, config, user_id=None, proper_nouns=None, source="en"):
        assert source == "en", "an English original is translated into German"
        return "Der Fynbos", "Übersetzt " + md

    async def fake_excerpts(title, prose, config, user_id=None):
        return "Teaser EN", "Teaser DE"

    monkeypatch.setattr(ai_provider, "resolve", fake_resolve)
    monkeypatch.setattr(content_ai, "translate_for_site", fake_translate)
    monkeypatch.setattr(content_ai, "write_excerpts", fake_excerpts)
    await client.put(f"/api/v1/content/items/{item_id}/website", headers=headers,
                     json={"excerpt_en": "Mine, by hand."})
    r = await client.post(f"/api/v1/content/items/{item_id}/website/translate", headers=headers, json={})
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["title_de"] == "Der Fynbos" and s["body_de"].startswith("Übersetzt ## Sunlight")
    assert s["excerpt_en"] == "Mine, by hand.", "a hand-written excerpt survives"
    assert s["excerpt_de"] == "Teaser DE"
    again = await client.post(f"/api/v1/content/items/{item_id}/website/translate", headers=headers,
                              json={"overwrite": True})
    assert again.json()["excerpt_en"] == "Teaser EN"


@pytest.mark.asyncio
async def test_settings_keep_the_token_secret(client: AsyncClient, fixture_session: AsyncSession, admin_user):
    try:
        put = await client.put("/api/v1/settings/website", headers=auth_headers(admin_user), json={
            "repo": "o/site", "github_token": "github_pat_SECRET123", "base_url": "https://site.example.org/",
        })
        assert put.status_code == 200, put.text
        body = put.json()
        assert body["github_token_set"] is True and "SECRET" not in put.text
        assert body["base_url"] == "https://site.example.org"
        listed = await client.get("/api/v1/settings", headers=auth_headers(admin_user))
        assert "SECRET" not in listed.text and company_website.KEY_GITHUB_CREDENTIAL not in listed.text
        stored = await fixture_session.get(AppSetting, company_website.KEY_GITHUB_CREDENTIAL)
        await fixture_session.refresh(stored)
        assert stored.value and "SECRET" not in stored.value, "encrypted at rest"
        refused = await client.put(f"/api/v1/settings/{company_website.KEY_GITHUB_CREDENTIAL}",
                                   headers=auth_headers(admin_user), json={"value": "x"})
        assert refused.status_code == 400
        bad = await client.put("/api/v1/settings/website", headers=auth_headers(admin_user),
                               json={"github_token": "has space"})
        assert bad.status_code == 422
    finally:
        await _clear_settings(fixture_session)


@pytest.mark.asyncio
async def test_media_upload_goes_through_the_ftp_door(fixture_session: AsyncSession, admin_user, monkeypatch):
    stored: list = []

    class FakeFTP:
        def storbinary(self, cmd, fp):
            stored.append((cmd, fp.read()))

    monkeypatch.setattr(company_website, "_ftp", lambda config, action: action(FakeFTP()))
    config = company_website.WebsiteConfig(ftp_host="ftp.example.org", ftp_user="u", ftp_password="p",
                                           media_base_url="https://site.example.org/erp-media")
    url = await company_website.publish_media(config, "social-ig-1.jpg", b"JPEG")
    assert url == "https://site.example.org/erp-media/social-ig-1.jpg"
    assert stored == [("STOR social-ig-1.jpg", b"JPEG")]
    with pytest.raises(ValueError):
        await company_website.publish_media(config, "../evil.php", b"x")
