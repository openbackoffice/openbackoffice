"""Reading back what was published, into the catalogue (Session SO-1).

Four sources, chosen by the operator in the SO-1 scope sync: the social channels
themselves (Facebook, Instagram, X), the WordPress site, and the raw material
the bot collects under `/idea`.

EXACTLY ONE HTTP DOOR
---------------------
Every outbound request in this module goes through `_http()`. That is not
tidiness, it is what makes the test guard hold: `conftest.py` explains at length
why `services/brevo.py` has one door — "patching it here is enough BECAUSE of
that shape" — and that there is no `pytest-socket`, no transport patch and no
`respx` in this project. A module that called `httpx` in five places would have
five ways to opt out of the safety net, with real tokens in the dev container.

⚠️ The other half of that guarantee lives in `_safe_import`: it catches
`httpx.HTTPError` and `OSError` **by name**. A blanket `except Exception` there
would swallow the guard's `AssertionError` and let a test go green while dialling
out for real — the exact shape `brevo_pull._safe_process` avoids.

WHY OAUTH 1.0a IS SIGNED HERE BY HAND
-------------------------------------
X still requires OAuth 1.0a for the user context, and this image carries no
`oauthlib` (nor `requests`, which its usual companion depends on). The choice was
a new dependency plus an image rebuild, or forty lines of well-defined string
canonicalisation. The forty lines won because they are *verifiable*: SO-1 checked
this implementation two ways before trusting it — byte-identical output against
`requests_oauthlib` on the box for a fixed nonce and timestamp, and a live 200
from `GET /2/users/:id/tweets`. `test_oauth1_signature_is_stable` freezes the
result so a later edit cannot drift silently.

HOW ROUNDS ARE RECONSTRUCTED
----------------------------
The bot posts one composed round to several channels, but the channels know
nothing of each other — Facebook, Instagram and X each hand back an unrelated
id. Grouping them by timestamp would be a guess (SO-0 measured rounds 20 minutes
apart and channels answering 6 to 75 seconds apart within one round).

**The catalogue groups by image bytes instead.** Two publications that share an
asset — same SHA-256 — are the same round. That is a fact about the content, not
a heuristic about clocks. A text-only post shares nothing and therefore stands
alone, which is correct: it *was* its own thing.

⚠️ The grouping is INCREMENTAL, not a batch pass. Each record either attaches to
the item an already-imported publication built, or starts a new one. That is why
re-running is safe and why a later pull can add Instagram to a round that only
had Facebook when it first ran.

IDENTITY AND IDEMPOTENCY
------------------------
Two different mechanisms, because two different things are being identified:

  * Anything **published** is found again through
    `UNIQUE (channel, external_id)` on `content_publications`. Re-running
    updates `checked_at` and leaves the row alone.
  * **`/idea` material was never published**, so it has no external id. It uses
    `content_items.source_key` (the folder name) under
    `UNIQUE (tenant_id, kind, source_key)`.

WHAT THIS IMPORTER CANNOT KNOW
------------------------------
It reconstructs from what the channels still hold, which is less than what the
bot knew. The brief, the variants that were discarded, the reason a post
happened — none of that is in any API. Imported rows are therefore marked
`source='import'` rather than `'bot'`, so a later reader can tell a
reconstruction from a record.
"""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import time
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.models.content import (
    ContentAsset,
    ContentItem,
    ContentItemAsset,
    ContentPublication,
)
from app.models.tenant import Tenant
from app.services import (
    company_website, connection_settings, content_assets, instance_values, outbound_http,
)

logger = logging.getLogger(__name__)


class ContentImportError(Exception):
    """A source answered in a way that makes its whole batch unusable."""


# ── The one door ─────────────────────────────────────────────────────────────

async def _http(
    method: str,
    url: str,
    *,
    params: Optional[dict] = None,
    headers: Optional[dict] = None,
    auth: Optional[tuple[str, str]] = None,
    channel: str = "social",
) -> httpx.Response:
    """Every outbound request in this module. See the module docstring.

    Returns the response without raising for status: each caller knows which
    non-200 is fatal for it and which is the ordinary "this post is gone".
    """
    async with outbound_http.client(
        channel, context=f"content pull {method} {url.split('?')[0]}",
        timeout=settings.content_timeout_seconds, follow_redirects=True,
    ) as client:
        return await client.request(method, url, params=params, headers=headers, auth=auth)


# ── OAuth 1.0a ───────────────────────────────────────────────────────────────

def _quote(value: str) -> str:
    """RFC 5849 percent-encoding: unreserved is exactly `A-Za-z0-9-._~`.

    `urllib.parse.quote` defaults to leaving `/` alone, which is wrong here and
    is the classic way a hand-rolled signer produces a valid-looking header that
    the server rejects.
    """
    return urllib.parse.quote(str(value), safe="-._~")


def oauth1_header(
    method: str,
    url: str,
    params: dict[str, str],
    *,
    nonce: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> str:
    """Sign a request and return the `Authorization` header value.

    `nonce` and `timestamp` are injectable so the signature can be frozen in a
    test; production never passes them.
    """
    social = connection_settings.social()
    oauth_params = {
        "oauth_consumer_key": social.x_api_key,
        "oauth_nonce": nonce or uuid.uuid4().hex,
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": timestamp or str(int(time.time())),
        "oauth_token": social.x_access_token,
        "oauth_version": "1.0",
    }

    # The signature base string covers the request params AND the oauth params,
    # sorted after encoding — sorting before would order `%20` and `+` wrongly.
    signing_params = {**{k: str(v) for k, v in (params or {}).items()}, **oauth_params}
    # Encode FIRST, then sort: RFC 5849 orders by the percent-encoded key, and
    # sorting the raw values would put `%20` and `+` in the wrong places. The
    # pairs are already encoded here, so the join must not encode again.
    normalised = "&".join(
        f"{k}={v}" for k, v in sorted(
            (_quote(k), _quote(v)) for k, v in signing_params.items()
        )
    )

    base = "&".join([method.upper(), _quote(url), _quote(normalised)])
    key = f"{_quote(social.x_api_secret)}&{_quote(social.x_access_secret)}"
    signature = base64.b64encode(
        hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()
    ).decode()

    oauth_params["oauth_signature"] = signature
    return "OAuth " + ", ".join(
        f'{_quote(k)}="{_quote(v)}"' for k, v in sorted(oauth_params.items())
    )


# ── Normalised record shape ──────────────────────────────────────────────────
#
# Every fetcher returns dicts of this shape, so `apply_records` never learns
# what a channel looks like:
#
#   channel       one of models.content.CHANNELS
#   external_id   the channel's own id, str
#   permalink     public URL or None
#   text          what that channel showed
#   title         blog only
#   published_at  aware datetime, or None for an unpublished draft
#   status        'published' | 'draft'
#   media         [{"url": str, "kind": "image"|"video", "alt": str|None}]
#   kind          'social' | 'blog' | 'idea'
#   source_key    only for 'idea'


def _parse_meta_time(value: str) -> Optional[datetime]:
    """Graph and WordPress both hand back ISO-8601, in three shapes between them."""
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


# ── Facebook ─────────────────────────────────────────────────────────────────

async def _facebook_page_token() -> str:
    """Exchange the system-user token for a page token.

    ⚠️ Graph refuses to read a page's own feed with a system-user token — it
    answers "Invalid OAuth 2.0 Access Token", which reads like a broken
    credential and is not one. SO-0 lost time to exactly this. The bot solves it
    the same way in `_fb_get_page_access_token()`.
    """
    social = connection_settings.social()
    base = f"https://graph.facebook.com/{settings.content_graph_version}"
    response = await _http(
        "GET",
        f"{base}/{social.facebook_page_id}",
        params={"fields": "access_token", "access_token": social.facebook_token},
    )
    if response.status_code != 200:
        raise ContentImportError(f"Facebook page token exchange failed: {response.text[:200]}")
    token = response.json().get("access_token")
    if not token:
        raise ContentImportError("Facebook page token exchange returned no token")
    return token


def _facebook_media(post: dict) -> list[dict]:
    """Pull image URLs out of a post's attachments, carousels included."""
    media: list[dict] = []

    def take(node: dict) -> None:
        image = ((node.get("media") or {}).get("image") or {}).get("src")
        if image:
            media.append({"url": image, "kind": "image", "alt": None})

    for attachment in ((post.get("attachments") or {}).get("data") or []):
        subs = ((attachment.get("subattachments") or {}).get("data") or [])
        if subs:
            for sub in subs:
                take(sub)
        else:
            take(attachment)
    return media


async def fetch_facebook() -> list[dict]:
    social = connection_settings.social()
    if not social.meta_configured:
        return []
    token = await _facebook_page_token()
    base = f"https://graph.facebook.com/{settings.content_graph_version}"
    url = f"{base}/{social.facebook_page_id}/posts"
    params: Optional[dict] = {
        "fields": "created_time,message,permalink_url,"
                  "attachments{media,subattachments{media}}",
        "limit": 100,
        "access_token": token,
    }
    records: list[dict] = []
    for _ in range(10):  # bounded: this page has 15 posts, not 15 000
        response = await _http("GET", url, params=params)
        payload = response.json()
        if "error" in payload:
            raise ContentImportError(f"Facebook: {payload['error'].get('message')}")
        for post in payload.get("data", []):
            records.append({
                "channel": "facebook",
                "kind": "social",
                "external_id": str(post["id"]),
                "permalink": post.get("permalink_url"),
                "text": post.get("message") or "",
                "title": None,
                "published_at": _parse_meta_time(post.get("created_time", "")),
                "status": "published",
                "media": _facebook_media(post),
            })
        url = (payload.get("paging") or {}).get("next")
        params = None
        if not url:
            break
    return records


# ── Instagram ────────────────────────────────────────────────────────────────

def _instagram_media(node: dict) -> list[dict]:
    kind = "video" if node.get("media_type") == "VIDEO" else "image"
    if node.get("media_type") == "CAROUSEL_ALBUM":
        out = []
        for child in ((node.get("children") or {}).get("data") or []):
            child_kind = "video" if child.get("media_type") == "VIDEO" else "image"
            if child.get("media_url"):
                out.append({"url": child["media_url"], "kind": child_kind, "alt": None})
        return out
    if node.get("media_url"):
        return [{"url": node["media_url"], "kind": kind, "alt": None}]
    return []


async def fetch_instagram() -> list[dict]:
    social = connection_settings.social()
    if not (social.meta_configured and social.instagram_account_id):
        return []
    base = f"https://graph.facebook.com/{settings.content_graph_version}"
    url = f"{base}/{social.instagram_account_id}/media"
    params: Optional[dict] = {
        "fields": "timestamp,caption,permalink,media_type,media_url,"
                  "children{media_type,media_url}",
        "limit": 100,
        "access_token": social.facebook_token,
    }
    records: list[dict] = []
    for _ in range(10):
        response = await _http("GET", url, params=params)
        payload = response.json()
        if "error" in payload:
            raise ContentImportError(f"Instagram: {payload['error'].get('message')}")
        for node in payload.get("data", []):
            records.append({
                "channel": "instagram",
                "kind": "social",
                "external_id": str(node["id"]),
                "permalink": node.get("permalink"),
                "text": node.get("caption") or "",
                "title": None,
                "published_at": _parse_meta_time(node.get("timestamp", "")),
                "status": "published",
                "media": _instagram_media(node),
            })
        url = (payload.get("paging") or {}).get("next")
        params = None
        if not url:
            break
    return records


# ── X ────────────────────────────────────────────────────────────────────────

def _x_media(tweet: dict, media_by_key: dict[str, dict]) -> list[dict]:
    out = []
    for key in ((tweet.get("attachments") or {}).get("media_keys") or []):
        node = media_by_key.get(key)
        if not node:
            continue
        if node.get("type") == "photo" and node.get("url"):
            out.append({"url": node["url"], "kind": "image", "alt": node.get("alt_text")})
        elif node.get("type") in ("video", "animated_gif"):
            # `variants` carries several encodings; the highest bitrate mp4 is
            # the one a person actually saw.
            mp4s = [
                v for v in (node.get("variants") or [])
                if v.get("content_type") == "video/mp4" and v.get("url")
            ]
            if mp4s:
                best = max(mp4s, key=lambda v: v.get("bit_rate") or 0)
                out.append({"url": best["url"], "kind": "video", "alt": node.get("alt_text")})
    return out


async def fetch_x() -> list[dict]:
    social = connection_settings.social()
    if not social.x_configured:
        return []
    url = f"https://api.twitter.com/2/users/{social.x_user_id}/tweets"
    records: list[dict] = []
    token: Optional[str] = None
    for _ in range(10):
        params = {
            "max_results": "100",
            # `referenced_tweets` and `public_metrics` since XE-1: the first says
            # whether a tweet of ours is a REPLY (and to what), the second
            # carries the views the four-week measurement reads.
            "tweet.fields": "created_at,text,attachments,referenced_tweets,public_metrics",
            "expansions": "attachments.media_keys",
            "media.fields": "url,type,variants,alt_text",
        }
        if token:
            params["pagination_token"] = token
        header = oauth1_header("GET", url, params)
        response = await _http("GET", url, params=params, headers={"Authorization": header})
        if response.status_code != 200:
            raise ContentImportError(f"X {response.status_code}: {response.text[:200]}")
        payload = response.json()
        media_by_key = {
            m["media_key"]: m
            for m in ((payload.get("includes") or {}).get("media") or [])
            if m.get("media_key")
        }
        for tweet in payload.get("data", []) or []:
            replied_to = next(
                (
                    str(ref.get("id"))
                    for ref in tweet.get("referenced_tweets") or []
                    if ref.get("type") == "replied_to" and ref.get("id")
                ),
                None,
            )
            records.append({
                "channel": "x",
                # A reply is its own kind (XE-1): it answers somebody else's
                # conversation and is not a round of ours.
                "kind": "reply" if replied_to else "social",
                "reply_to_tweet_id": replied_to,
                "impressions": (tweet.get("public_metrics") or {}).get("impression_count"),
                "external_id": str(tweet["id"]),
                "permalink": f"https://twitter.com/i/web/status/{tweet['id']}",
                "text": tweet.get("text") or "",
                "title": None,
                "published_at": _parse_meta_time(tweet.get("created_at", "")),
                "status": "published",
                "media": _x_media(tweet, media_by_key),
            })
        token = (payload.get("meta") or {}).get("next_token")
        if not token:
            break
    return records


# ── WordPress ────────────────────────────────────────────────────────────────

_TAG_RE = re.compile(r"<[^>]+>")
_SHORTCODE_RE = re.compile(r"\[/?[^\]]+\]")


def _strip_markup(html: str) -> str:
    """Divi shortcodes and HTML out, text in.

    ⚠️ Deliberately lossy and deliberately not a parser. The catalogue stores
    this so a person can recognise and search an article, not so it can be
    re-rendered — WordPress remains the place the article actually lives, and
    the permalink goes back to it.
    """
    text = _SHORTCODE_RE.sub(" ", html or "")
    text = _TAG_RE.sub(" ", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&")
    return re.sub(r"\s+", " ", text).strip()


def website_records(feed: dict) -> list[dict]:
    """The company site's `/blog/feed.json` (tenant B-WEB-1, contract §3) as
    catalogue records. Replaces the WordPress REST read (D1, D5).

    Identified by SLUG (`external_id`), which is the post's address and never
    changes once live; migration f21w1a7c3e90 moved the old WordPress rows onto
    their slugs so the ten existing articles are matched, not doubled. English
    is the catalogue's language; the German half lives on the site.
    """
    records: list[dict] = []
    for post in feed.get("posts") or []:
        if not isinstance(post, dict) or not post.get("slug"):
            continue
        title = str((post.get("title") or {}).get("en") or "")
        body = str((post.get("body_html") or {}).get("en") or "")
        try:
            published_at = datetime.strptime(str(post.get("date") or ""), "%Y-%m-%d")
        except ValueError:
            published_at = None
        records.append({
            "channel": "website",
            "kind": "blog",
            "external_id": str(post["slug"]),
            "permalink": (post.get("url") or {}).get("en"),
            "text": _strip_markup(body),
            "title": _strip_markup(title) or None,
            "published_at": published_at,
            "status": "published",
            # The pictures live on the site; the catalogue keeps the words and
            # the link, as it did for WordPress.
            "media": [],
        })
    return records


async def fetch_website(config: company_website.WebsiteConfig) -> list[dict]:
    if not config.feed_configured:
        return []
    return website_records(await company_website.fetch_feed(config))


# ── /idea material from the bot ──────────────────────────────────────────────

def read_idea_items(root: Optional[str] = None) -> list[dict]:
    """Read the bot's `/idea` folders off the read-only knowledge mount.

    Each item is a directory with `meta.md` (YAML front matter plus a caption),
    `images.json` (alt text and OCR excerpt per file) and the images themselves.

    ⚠️ A missing directory is "nothing to import", not an error. In dev the
    knowledge mount points at `knowledge-test-subset`, where this path does not
    exist at all.
    """
    base = Path(root or settings.content_idea_path)
    if not base.is_dir():
        logger.info("content import: no /idea directory at %s, skipping", base)
        return []

    records: list[dict] = []
    for folder in sorted(p for p in base.iterdir() if p.is_dir()):
        if folder.name.startswith("_"):
            continue  # `_stil-refs` holds voice anchors, not material
        meta_file = folder / "meta.md"
        if not meta_file.is_file():
            continue
        raw = meta_file.read_text(encoding="utf-8", errors="replace")

        captured = None
        match = re.search(r"^date:\s*(\S+)", raw, re.MULTILINE)
        if match:
            captured = _parse_meta_time(match.group(1) + "T00:00:00+00:00")
        caption = ""
        cap_match = re.search(r"#\s*Caption\s*\n+(.*?)(?:\n#|\Z)", raw, re.DOTALL)
        if cap_match:
            caption = cap_match.group(1).strip()

        image_meta: dict[str, dict] = {}
        images_json = folder / "images.json"
        if images_json.is_file():
            try:
                image_meta = json.loads(images_json.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as exc:
                logger.info("content import: unreadable images.json in %s (%s)", folder, exc)

        media = []
        for image in sorted(folder.iterdir()):
            if image.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4"):
                continue
            info = image_meta.get(image.name, {})
            media.append({
                "path": str(image),
                "kind": "video" if image.suffix.lower() == ".mp4" else "image",
                "alt": (info.get("alt") or "").strip() or None,
                "ocr": (info.get("ocr_excerpt") or "").strip() or None,
            })

        records.append({
            "channel": None,
            "kind": "idea",
            "external_id": None,
            "permalink": None,
            "text": caption,
            "title": None,
            "published_at": None,
            "status": "draft",
            "source_key": folder.name,
            "occurred_at": captured or datetime.utcnow(),
            "media": media,
        })
    return records


# ── Writing it down ──────────────────────────────────────────────────────────

async def resolve_tenant_id(session: AsyncSession) -> Optional[int]:
    """The company the catalogue belongs to, by NAME.

    Not an id, and the reason is measured rather than stylistic: dev and
    production have carried different ids for the same company, and MK-3 filed
    96 subscribers under the wrong one exactly that way.
    """
    key = await instance_values.get(session, instance_values.CONTENT_TENANT_KEY)
    if not key:
        return None
    tenant = (await session.exec(select(Tenant).where(Tenant.name == key))).first()
    if tenant is None:
        logger.warning("content import: no tenant named %r, nothing imported", key)
        return None
    return tenant.id


#: `content_assets.origin_url` is varchar(1000).
ORIGIN_URL_MAX = 1000


def origin_url_of(url: Optional[str]) -> Optional[str]:
    """Where an imported file came from, without the signed query string.

    Measured on production, 2026-10-25: from ~16:10 SAST every hourly pull
    died on `StringDataRightTruncationError` — an Instagram CDN address for an
    .mp4 ran past 1000 characters, nearly all of it the `?...` signature. That
    part expires at Meta within days and identifies nothing the path does
    not; the bytes themselves are a copy in this table. the operator’s choice in the
    SOCIAL-VIDEO-1 scope sync: cut it rather than widen the column. A path
    still too long (never seen) is cut to the column, because a pull that
    stops for every company over a provenance note is the bigger failure.
    """
    if not url:
        return url
    parts = urllib.parse.urlsplit(url)
    bare = urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    return bare[:ORIGIN_URL_MAX]


async def _asset_for(
    session: AsyncSession,
    tenant_id: int,
    spec: dict,
    origin: str,
    files: content_assets.FileTransaction,
) -> tuple[Optional[ContentAsset], bool]:
    """Get-or-create one asset. Returns `(asset, created)`; asset is None when
    the bytes are unusable.

    The hash is computed BEFORE anything is written, so a file already in the
    catalogue is never fetched to disk twice — which is what makes the same photo
    on Instagram and on Facebook become one row.

    ⚠️ **The `created` flag is not bookkeeping, it is the honesty of a number the
    user reads.** The first version of this returned only the asset, and the
    caller counted every one it got back as `assets_created` — so importing a
    round whose photo was already in the catalogue reported new files that did
    not exist. The screen shows that count in a toast.
    """
    try:
        if spec.get("path"):
            data = Path(spec["path"]).read_bytes()
            suffix = Path(spec["path"]).suffix.lower().lstrip(".")
            mime = {
                "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
                "webp": "image/webp", "gif": "image/gif", "mp4": "video/mp4",
            }.get(suffix, "")
        else:
            data, mime = await content_assets.fetch(
                spec["url"], channel="website" if origin == "website" else "social"
            )
    except (httpx.HTTPError, OSError) as exc:
        logger.info("content import: asset unreachable (%s)", exc)
        return None, False

    # Same order as the upload route: shrink, then hash what is stored.
    data = content_assets.shrink_image(data, mime)
    digest = content_assets.sha256_of(data)
    existing = (
        await session.exec(
            select(ContentAsset).where(
                ContentAsset.tenant_id == tenant_id, ContentAsset.sha256 == digest
            )
        )
    ).first()
    if existing:
        # Alt text can arrive with the second copy — /idea has it, Meta does not.
        if not existing.alt_text and spec.get("alt"):
            existing.alt_text = spec["alt"]
            session.add(existing)
        return existing, False

    try:
        stored = content_assets.store_bytes(data, mime, files=files)
    except content_assets.AssetRejected as exc:
        logger.info("content import: asset rejected (%s)", exc)
        return None, False

    # ── The same photo from a different CDN (SO-1-B) ──────────────────────────
    # Exact hashes miss this entirely: Facebook, Instagram and X each hand back
    # their own re-encode of the picture the bot uploaded once. Measured on the
    # 2026-08-13 round — 720×960, 960×1280 and 900×1200 of the same four photos.
    twin = await _perceptual_twin(session, tenant_id, stored.get("phash"))
    if twin is not None:
        # ⚠️ Keep the BIGGEST copy, not the first one. The catalogue exists so
        # material can be used again, and a 720×960 Facebook derivative is a
        # poor thing to reach for when a 1280×960 one came back an hour later.
        # The row and every link to it survive; only the file and its
        # measurements change.
        new_pixels = (stored.get("width") or 0) * (stored.get("height") or 0)
        old_pixels = (twin.width or 0) * (twin.height or 0)
        if new_pixels > old_pixels:
            old_ref = twin.ref
            for field in ("ref", "sha256", "phash", "mime", "byte_size", "width", "height"):
                setattr(twin, field, stored[field])
            # After the commit, not now: until then a rollback puts `old_ref`
            # back into the row, and it has to find its file.
            files.delete_after_commit(old_ref)
        else:
            _discard_file(stored["ref"])
        if not twin.alt_text and spec.get("alt"):
            twin.alt_text = spec["alt"]
        session.add(twin)
        return twin, False

    asset = ContentAsset(
        tenant_id=tenant_id,
        alt_text=spec.get("alt"),
        ocr_excerpt=spec.get("ocr"),
        origin=origin,
        origin_url=origin_url_of(spec.get("url")),
        **stored,
    )
    session.add(asset)
    await session.flush()
    return asset, True


def _discard_file(ref: str) -> None:
    """Remove a stored file that turned out to be a duplicate.

    Best effort by design: a file left behind is 200 KB nobody sees, while an
    exception here would abort an import over housekeeping.
    """
    try:
        content_assets.path_for(ref).unlink(missing_ok=True)
    except OSError as exc:
        logger.info("content import: could not remove duplicate file %s (%s)", ref, exc)


async def _perceptual_twin(
    session: AsyncSession, tenant_id: int, phash: Optional[str]
) -> Optional[ContentAsset]:
    """An asset already in the catalogue showing the same motif.

    ⚠️ Compared in Python rather than in SQL, and that is a deliberate scale
    decision rather than laziness: Hamming distance over a hex column has no
    index that helps, and this catalogue holds hundreds of images, not millions.
    A candidate set of a few hundred rows compared in memory is simpler to read
    and to test than a `bit_count()` expression that would also pin us to
    Postgres 14. The day this holds 100 000 assets it wants a real
    nearest-neighbour structure, and that day is not close.
    """
    if not phash:
        return None
    rows = (
        await session.exec(
            select(ContentAsset).where(
                ContentAsset.tenant_id == tenant_id,
                ContentAsset.phash.isnot(None),  # type: ignore[union-attr]
            )
        )
    ).all()
    best: Optional[ContentAsset] = None
    best_distance = content_assets.PHASH_MAX_DISTANCE + 1
    for row in rows:
        distance = content_assets.phash_distance(phash, row.phash)
        if distance is not None and distance < best_distance:
            best, best_distance = row, distance
    return best if best_distance <= content_assets.PHASH_MAX_DISTANCE else None


#: How far apart two publications may sit and still be one round. Measured, see
#: `_item_sharing_assets`: a round's channels answered within 3 minutes, and the
#: rounds of 2026-06-23 were 17 to 29 minutes apart.
ROUND_WINDOW_SECONDS = 15 * 60


async def _item_sharing_assets(
    session: AsyncSession,
    tenant_id: int,
    asset_ids: list[int],
    occurred_at: Optional[datetime] = None,
) -> Optional[ContentItem]:
    """The round these assets already belong to, if any. See the module docstring.

    Two conditions, and the second is the one SO-1 did not have:

    1. **A shared asset row.** Since SO-1-B that also covers the same photo
       arriving from a different CDN, because `_asset_for` now folds those onto
       one row perceptually.
    2. **Within `ROUND_WINDOW`.** Without it, reposting a photo next summer
       would fold that post into last year's round — the grouping would get
       stronger over time and quietly wrong.

    ⚠️ **The window is measured, like the hash threshold.** SO-0 timed the
    channels of one round 6 to 75 seconds apart (under 3 minutes end to end) and
    the rounds of 2026-06-23 seventeen to twenty-nine minutes apart. Fifteen
    minutes sits between those two facts with room on both sides.
    """
    if not asset_ids:
        return None
    links = (
        await session.exec(
            select(ContentItemAsset).where(ContentItemAsset.asset_id.in_(asset_ids))
        )
    ).all()
    if not links:
        return None
    items = (
        await session.exec(
            select(ContentItem).where(
                ContentItem.id.in_([link.item_id for link in links]),
                ContentItem.tenant_id == tenant_id,
                ContentItem.kind == "social",
            )
        )
    ).all()
    if occurred_at is None:
        return items[0] if items else None
    for item in items:
        if abs((item.occurred_at - occurred_at).total_seconds()) <= ROUND_WINDOW_SECONDS:
            return item
    return None


async def apply_records(
    session: AsyncSession, tenant_id: int, records: list[dict]
) -> dict[str, int]:
    """Write normalised records into the catalogue. Idempotent.

    Ordering matters: records are applied oldest first, so the publication that
    founds a round is the earliest one and later channels attach to it rather
    than the other way round.

    ⚠️ The files this run writes live and die with its commit
    (`content_assets.FileTransaction`). On 24./25.10.2026 they did not: every
    hourly run wrote the same 18 MB video, failed on the INSERT and rolled
    back, and the file stayed — 27 copies before anyone looked.
    """
    with content_assets.FileTransaction() as files:
        report = await _apply_records(session, tenant_id, records, files)
        await files.commit(session)
    return report


async def _apply_records(
    session: AsyncSession, tenant_id: int, records: list[dict],
    files: content_assets.FileTransaction,
) -> dict[str, int]:
    report = {"items_created": 0, "publications_created": 0,
              "publications_seen": 0, "assets_created": 0, "assets_reused": 0}
    now = datetime.utcnow()

    def sort_key(record: dict) -> datetime:
        return record.get("published_at") or record.get("occurred_at") or datetime.min

    for record in sorted(records, key=sort_key):
        # ── Raw material: identified by folder name, never published ──
        if record["kind"] == "idea":
            existing_item = (
                await session.exec(
                    select(ContentItem).where(
                        ContentItem.tenant_id == tenant_id,
                        ContentItem.kind == "idea",
                        ContentItem.source_key == record["source_key"],
                    )
                )
            ).first()
            if existing_item is not None:
                continue
            item = ContentItem(
                tenant_id=tenant_id,
                kind="idea",
                status="draft",
                source="bot",
                source_key=record["source_key"],
                title=None,
                body=record["text"],
                occurred_at=record["occurred_at"],
            )
            session.add(item)
            await session.flush()
            report["items_created"] += 1
            for position, spec in enumerate(record["media"]):
                asset, created = await _asset_for(session, tenant_id, spec, "idea", files)
                if asset is None:
                    continue
                report["assets_created" if created else "assets_reused"] += 1
                session.add(
                    ContentItemAsset(item_id=item.id, asset_id=asset.id, position=position)
                )
            continue

        # ── Anything published: identified by (channel, external_id) ──
        publication = (
            await session.exec(
                select(ContentPublication).where(
                    ContentPublication.channel == record["channel"],
                    ContentPublication.external_id == record["external_id"],
                )
            )
        ).first()
        if publication is not None:
            publication.checked_at = now
            if publication.status == "deleted":
                # It came back, or it was never gone. Either way the row should
                # stop claiming otherwise.
                publication.status = "published"
            elif publication.status == "draft" and record.get("status") == "published":
                # INTERVIEW-1, Baustein I: an interview article pushed as a draft
                # and then published in WordPress. The publication time is what
                # starts the audio's last 30 days, so it has to reach the ERP.
                #
                # ⚠️ **Interview articles only, deliberately.** A plain blog draft
                # that went live stays `draft` here as it always has: flipping it
                # would lock it in the composer (`_assert_still_a_draft`), and
                # "re-push into the live post" is something the operator may be relying
                # on. That is a decision for the blog, not a side effect of this
                # session — named in the outcomes as a follow-up.
                owner = await session.get(ContentItem, publication.item_id)
                # tenant B-WEB-1: on the company site the "draft" is an open pull
                # request, and the post appearing in the feed means the operator merged
                # it. That IS the publication, for a blog article as much as for
                # an interview, so the flip is no longer interview-only there.
                if owner is not None and (
                    owner.kind == "interview" or publication.channel == "website"
                ):
                    publication.status = "published"
                    publication.published_at = record.get("published_at") or now
                    publication.permalink = record.get("permalink") or publication.permalink
                    owner.status = "published"
                    owner.occurred_at = publication.published_at
                    owner.updated_at = now
                    session.add(owner)
            session.add(publication)
            report["publications_seen"] += 1
            continue

        assets: list[ContentAsset] = []
        for spec in record["media"]:
            asset, created = await _asset_for(session, tenant_id, spec, record["channel"], files)
            if asset is None:
                continue
            assets.append(asset)
            # The same photo reaching a second channel is REUSED, not created.
            # Counting it as created reported files that were never written, and
            # that number is what the screen shows in a toast.
            report["assets_created" if created else "assets_reused"] += 1

        item = None
        if record["kind"] == "social":
            item = await _item_sharing_assets(
                session, tenant_id, [a.id for a in assets], record.get("published_at")
            )
        if item is None:
            item = ContentItem(
                tenant_id=tenant_id,
                kind=record["kind"],
                status="published" if record["status"] == "published" else "draft",
                source="import",
                source_key=None,
                title=record.get("title"),
                body=record["text"],
                occurred_at=record.get("published_at") or now,
            )
            session.add(item)
            await session.flush()
            report["items_created"] += 1
            for position, asset in enumerate(assets):
                session.add(
                    ContentItemAsset(item_id=item.id, asset_id=asset.id, position=position)
                )
        else:
            # Joining an existing round: add any asset it did not have yet.
            known = {
                link.asset_id
                for link in (
                    await session.exec(
                        select(ContentItemAsset).where(ContentItemAsset.item_id == item.id)
                    )
                ).all()
            }
            position = len(known)
            for asset in assets:
                if asset.id in known:
                    continue
                session.add(
                    ContentItemAsset(item_id=item.id, asset_id=asset.id, position=position)
                )
                position += 1

        session.add(
            ContentPublication(
                item_id=item.id,
                channel=record["channel"],
                # ⚠️ `draft`, not `failed`. SO-1 mapped anything that was not
                # published onto `failed`, so the first production import filed
                # the operator’s unpublished WordPress article as a failed publication.
                # An article nobody has published yet is not a failure — and the
                # difference matters exactly where this catalogue is supposed to
                # help: "did that go out?" must not answer "it broke".
                status="published" if record["status"] == "published" else "draft",
                external_id=record["external_id"],
                permalink=record.get("permalink"),
                text=record["text"],
                published_at=record.get("published_at"),
                checked_at=now,
            )
        )
        report["publications_created"] += 1

    # No commit here: `apply_records` commits through the FileTransaction, so
    # the files and the rows are decided together.
    return report


# ── The scheduled pull ───────────────────────────────────────────────────────

#: Process-wide, the `brevo_pull.pull_lock` shape. ⚠️ It does NOT span workers or
#: an overlapping deploy. What holds then is the pair of UNIQUE constraints —
#: `(channel, external_id)` and `(tenant_id, sha256)` — which is why this
#: importer looks a row up and lets the constraint be the real guard rather than
#: relying on a read-then-write pre-check, the classic race.
pull_lock = asyncio.Lock()


def anything_configured(website: "company_website.WebsiteConfig | None" = None) -> bool:
    """Is there a single channel this install can actually read?

    One function rather than the same three-way `or` in two places: the two
    entry points drifted apart exactly once already, and the half that was
    missing it reported "Nothing new" to a person looking at a system that had
    never looked at anything.
    """
    return bool(
        connection_settings.social().configured
        or (website is not None and website.feed_configured)
    )


async def _mark_missing_as_deleted(
    session: AsyncSession, channel: str, seen: set[str]
) -> int:
    """Record that publications this channel no longer returns are gone.

    ⚠️ **Only ever called for a channel whose fetch SUCCEEDED and returned at
    least one record.** Absence is only evidence of deletion when the listing
    itself is trustworthy; a fetch that failed halfway would otherwise bury the
    whole channel's history under `status='deleted'`.

    This exists because SO-0 measured eight published posts that had quietly
    vanished — three rounds from 2026-06-23 and a tweet from 06-30 — and nothing
    anywhere had noticed. A catalogue that only inserts drifts away from reality
    on its own.
    """
    rows = (
        await session.exec(
            select(ContentPublication).where(
                ContentPublication.channel == channel,
                ContentPublication.status == "published",
            )
        )
    ).all()
    gone = 0
    for row in rows:
        if row.external_id and row.external_id not in seen:
            row.status = "deleted"
            row.checked_at = datetime.utcnow()
            session.add(row)
            gone += 1
    return gone


async def _safe_import(session: AsyncSession, *, include_idea: bool = True) -> dict:
    """Run every configured source, turning failure into a report line.

    ⚠️ **The exception list is exact on purpose: never `except Exception`.** A
    blanket catch here would swallow the `AssertionError` that
    `conftest.content_calls_never_leave_the_suite` raises, and the suite would
    go green while dialling out with real tokens. `brevo_pull._safe_process`
    carries the same warning for the same reason.

    One failing channel does not stop the others: a Meta outage should not cost
    the WordPress import, and a report that says which source failed is more
    useful than a traceback that stops at the first.

    ⚠️ **The "nothing configured" check lives HERE, in the shared path, and that
    is a fix rather than a preference.** It used to sit only in
    `run_content_pull_tick`, so the manual trigger went straight past it: every
    fetcher returned an empty list because each checks its own credentials, the
    report came back with all-zero counts, and the screen said "Nothing new."
    the operator caught it in the SO-1 feedback round pressing the button in dev.

    That wording is not a cosmetic miss — it is the exact silence this module's
    own comments warn about. On production, where the credentials are still a
    Handgriff, "Nothing new" reads as "the channels have nothing", which is a
    true-sounding sentence about a system that has never once looked.
    """
    website = await company_website.resolve(session)
    if not anything_configured(website):
        return {"skipped": "not configured"}

    tenant_id = await resolve_tenant_id(session)
    if tenant_id is None:
        return {
            "skipped": "no tenant",
            "tenant_key": await instance_values.get(
                session, instance_values.CONTENT_TENANT_KEY
            ),
        }

    report: dict[str, Any] = {
        "tenant_id": tenant_id, "sources": {}, "errors": {}, "deleted": {},
    }
    records: list[dict] = []

    sources: list[tuple[str, Any]] = [
        ("facebook", fetch_facebook),
        ("instagram", fetch_instagram),
        ("x", fetch_x),
        ("website", lambda: fetch_website(website)),
    ]
    complete: dict[str, set[str]] = {}
    for name, fetcher in sources:
        try:
            fetched = await fetcher()
        except (
            ContentImportError, company_website.WebsiteError, httpx.HTTPError, OSError,
        ) as exc:
            logger.warning("content pull: %s failed (%s)", name, exc)
            report["errors"][name] = str(exc)[:300]
            continue
        report["sources"][name] = len(fetched)
        records.extend(fetched)
        if fetched:
            complete[name] = {r["external_id"] for r in fetched if r.get("external_id")}

    if include_idea:
        try:
            ideas = read_idea_items()
        except OSError as exc:
            logger.warning("content pull: /idea unreadable (%s)", exc)
            report["errors"]["idea"] = str(exc)[:300]
            ideas = []
        report["sources"]["idea"] = len(ideas)
        records.extend(ideas)

    report.update(await apply_records(session, tenant_id, records))

    # Until 2026-12-16 our X replies were matched back to the proposed
    # conversations here (XE-1). The X search is gone, so there is nothing to
    # match them against; importing our own posts stays.

    for channel, seen in complete.items():
        gone = await _mark_missing_as_deleted(session, channel, seen)
        if gone:
            report["deleted"][channel] = gone
    await session.commit()
    return report


async def run_content_pull_tick() -> dict:
    """Scheduler entry point. Opens its own session.

    ⚠️ `AsyncSessionLocal` is imported INSIDE the function, not at module level.
    `tests/conftest.py` rebinds `database.AsyncSessionLocal` as a module
    attribute; a top-level import would capture the original and run this job
    against the DEV database. `brevo_pull.run_brevo_pull_tick` says the same
    thing for the same reason.
    """
    from app.core.database import AsyncSessionLocal

    # The "nothing configured" check lives in `_safe_import` only since
    # tenant B-WEB-1: the company website's address is a database value, so the
    # answer needs a session either way.
    if pull_lock.locked():
        logger.info("content pull already running, skipping this tick")
        return {"skipped": "already running"}
    async with pull_lock:
        async with AsyncSessionLocal() as session:
            return await _safe_import(session)


async def run_with_session(session: AsyncSession, *, include_idea: bool = True) -> dict:
    """Entry point for tests and for a manual trigger, on the caller's session."""
    if pull_lock.locked():
        logger.info("content pull already running, skipping this run")
        return {"skipped": "already running"}
    async with pull_lock:
        return await _safe_import(session, include_idea=include_idea)
