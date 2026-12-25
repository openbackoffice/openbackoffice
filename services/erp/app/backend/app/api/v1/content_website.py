"""The company site panel of an article: German version, excerpts, pull request
(tenant B-WEB-1). Replaces `POST /content/items/{id}/wordpress`.

    GET  /content/items/{id}/website             what the panel shows
    PUT  /content/items/{id}/website             save slug, German text, excerpts, cover alt
    POST /content/items/{id}/website/translate   model fills the German side and the excerpts
    POST /content/items/{id}/website/publish     one pull request in the site's repository

Publishing never publishes: it opens (or updates) a pull request, and the operator’s
merge is the approval (scope sync 2026-11-09). The article stays a draft in the
ERP until the post appears in the site's `/blog/feed.json`; the hourly content
pull then marks it live (`content_import.fetch_website`).
"""
from __future__ import annotations

import io
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.content import (
    _assert_still_a_draft,
    _assert_writable,
    _galleries_for,
    _load_item,
    naive_utc_now,
)
from app.api.v1.deps import Permissions, current_user, user_permissions
from app.core.config import settings
from app.core.database import get_session

from app.models.content import ContentAsset, ContentItem, ContentItemAsset, ContentPublication
from app.models.meeting_recording import MeetingRecording
from app.models.tenant import Tenant
from app.models.user import User
from app.services import (
    ai_provider,
    company_website,
    content_ai,
    content_assets,
    content_github,
    content_import,
    content_sections,
    content_site_html,
    instance_arming,
    instance_values,
    interview_article,
    interview_state,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/content", tags=["content"])

CHANNEL = "website"
#: The contract allows originals up to 4000 px and 8 MB (content-contract.md
#: §1), but the site's largest rendition is 1600 px (tools/post_media.py,
#: WebP q76, metadata stripped). An original much larger than that only makes
#: the repository heavier, so the ERP sends at most 2400 px and re-encodes
#: anything above ~2 MB (BLOG-STREAMLINE, 2026-11-19).
MAX_SIDE = 2400
MAX_BYTES = 2 * 1024 * 1024
_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
_PR_NUMBER = re.compile(r"/pull/(\d+)")
BOT_MARKER = re.compile(r"auto-draft", re.I)
#: The site's media key alphabet (tenant B-site tools/post_media.py KEY).
_SITE_KEY = re.compile(r"^[a-z0-9][a-z0-9-]{2,80}$")
YT_THUMB_URLS = (
    "https://i.ytimg.com/vi/{id}/maxresdefault.jpg",
    "https://i.ytimg.com/vi/{id}/hqdefault.jpg",
)
LANG_LABEL = {"en": "English", "de": "German"}


# ── Schemas ──────────────────────────────────────────────────────────────────


class WebsitePublicationOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: 'draft' = pull request open, 'published' = in the site's feed
    status: str
    slug: Optional[str]
    pr_url: Optional[str]
    pr_number: Optional[int]
    live_url: Optional[str]
    checked_at: Optional[datetime]


class WebsiteStateOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    github_configured: bool
    site_url: Optional[str]
    slug: str
    slug_locked: bool
    title_en: str
    title_de: str
    body_de: str
    excerpt_en: str
    excerpt_de: str
    cover_asset_id: Optional[int]
    cover_alt: str
    #: Markers the English text has and the German one does not, or the other
    #: way round. Non-empty = publishing is refused until they match.
    marker_mismatch: list[str]
    #: Everything that stops "Open pull request" right now, as sentences.
    blockers: list[str]
    publication: Optional[WebsitePublicationOut]
    #: BLOG-STREAMLINE. Which side is the original ('en' | 'de').
    source_lang: str = "en"
    #: Attached pictures no marker places: they close the article as one
    #: gallery. Said before the publish, never discovered after it.
    tail_picture_ids: list[int] = []
    #: Pictures that land on the page without a description.
    undescribed_ids: list[int] = []
    #: Things worth knowing that do not stop the publish.
    warnings: list[str] = []
    company_name: str = ""
    website_company_name: Optional[str] = None
    #: True when the article sits in the wrong company and the caller may move it.
    can_move_company: bool = False


class BuildOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: 'pending' | 'success' | 'failure' | 'unknown' | 'merged' | 'closed' | 'none'
    state: str
    url: Optional[str] = None
    detail: str = ""


class WebsiteFieldsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: Optional[str] = Field(default=None, max_length=80)
    title_de: Optional[str] = Field(default=None, max_length=500)
    body_de: Optional[str] = Field(default=None, max_length=200_000)
    excerpt_en: Optional[str] = Field(default=None, max_length=600)
    excerpt_de: Optional[str] = Field(default=None, max_length=600)
    cover_alt: Optional[str] = Field(default=None, max_length=500)


class TranslateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: False (default) = fill only the empty German fields and excerpts; True =
    #: replace them, the button "Translate again".
    overwrite: bool = False


# ── Helpers ──────────────────────────────────────────────────────────────────


async def _publication(session: AsyncSession, item_id: int) -> Optional[ContentPublication]:
    return (
        await session.exec(
            select(ContentPublication).where(
                ContentPublication.item_id == item_id,
                ContentPublication.channel == CHANNEL,
            )
        )
    ).first()


def _publication_out(pub: Optional[ContentPublication]) -> Optional[WebsitePublicationOut]:
    if pub is None:
        return None
    link = pub.permalink or ""
    pr = _PR_NUMBER.search(link)
    is_pr = pub.status == "draft" and pr is not None
    return WebsitePublicationOut(
        status=pub.status,
        slug=pub.external_id,
        pr_url=link if is_pr else None,
        pr_number=int(pr.group(1)) if is_pr else None,
        live_url=link if pub.status == "published" else None,
        checked_at=pub.checked_at,
    )


async def _article_assets(session: AsyncSession, item: ContentItem) -> list[ContentAsset]:
    rows = (
        await session.exec(
            select(ContentAsset)
            .join(ContentItemAsset, ContentItemAsset.asset_id == ContentAsset.id)
            .where(ContentItemAsset.item_id == item.id)
            .order_by(ContentItemAsset.position)
        )
    ).all()
    return list(rows)


def _sides(item: ContentItem) -> tuple[str, str]:
    """(original language, translation language) of a blog article."""
    src = item.source_lang if item.source_lang in ("en", "de") else "en"
    return src, ("de" if src == "en" else "en")


def _text(item: ContentItem, lang: str) -> str:
    return (item.body_de if lang == "de" else item.body) or ""


def _title(item: ContentItem, lang: str) -> str:
    return (item.title_de if lang == "de" else item.title) or ""


def _marker_mismatch(en: str, de: str, translation: str = "German") -> list[str]:
    """Markers the original has and the translation does not, or the other
    way round. `en` is the ORIGINAL here and `de` the translation; the names
    are historical (tenant B-WEB-1 knew only English first)."""
    def markers(text: str) -> list[str]:
        return [m.group(0) for m in content_sections.BLOCK_MARKER_RE.finditer(text or "")]

    a, b = markers(en), markers(de)
    if a == b:
        return []
    missing = [m for m in a if m not in b]
    extra = [m for m in b if m not in a]
    if not missing and not extra:
        return ["the markers are in a different order"]
    return ([f"missing in {translation}: {m}" for m in missing]
            + [f"only in {translation}: {m}" for m in extra])


def _item_mismatch(item: ContentItem) -> list[str]:
    src, dst = _sides(item)
    return _marker_mismatch(_text(item, src), _text(item, dst), LANG_LABEL[dst])


def _cover(assets: list[ContentAsset]) -> Optional[ContentAsset]:
    return next((a for a in assets if a.kind == "image"), None)


def _youtube_ids(item: ContentItem) -> list[str]:
    both = content_sections.youtube_ids_in(item.body) + content_sections.youtube_ids_in(item.body_de)
    return list(dict.fromkeys(both))


def _video_problems(item: ContentItem) -> list[str]:
    """Video IDs the site cannot key a thumbnail for.

    The site keys the click-to-load picture as `yt-<id lowercased>`, and its
    key alphabet is a-z, 0-9 and dashes (tools/post_media.py). A YouTube ID
    may contain `_`; such a video would fail the build as "unknown image key",
    which is exactly how PR #21 went red. Refused here, with the ID named.
    """
    bad = [v for v in _youtube_ids(item) if not _SITE_KEY.match(f"yt-{v.lower()}")]
    if not bad:
        return []
    return [
        "The site cannot show a video whose ID contains an underscore: "
        + ", ".join(f"[youtube:{v}]" for v in bad)
        + ". Link it in the text instead."
    ]


def _tail_ids(
    item: ContentItem, assets: list[ContentAsset], gallery_asset_ids: set[int],
) -> list[int]:
    """Attached pictures that no marker places, in attachment order, cover
    excluded (it is the post's own picture at the top)."""
    cover = _cover(assets)
    placed = set(content_sections.placed_picture_ids(item.body)) | set(
        content_sections.placed_picture_ids(item.body_de)
    )
    return [
        a.id for a in assets
        if a.kind == "image"
        and (cover is None or a.id != cover.id)
        and a.id not in placed
        and a.id not in gallery_asset_ids
    ]


async def _gallery_asset_ids(session: AsyncSession, item: ContentItem) -> set[int]:
    """Pictures a `[gallery:ID]` marker in the text will show."""
    placed = set(content_sections.markers_in(item.body)) | set(content_sections.markers_in(item.body_de))
    out: set[int] = set()
    for g in await _galleries_for(session, item):
        if g.item_id in placed:
            out.update(a.id for a in g.assets if a.kind == "image")
    return out


async def _tenant_names(session: AsyncSession, item: ContentItem) -> tuple[str, Optional[int], Optional[str]]:
    """(the article's company, the website's company id, its name)."""
    own = await session.get(Tenant, item.tenant_id)
    site_id = await content_import.resolve_tenant_id(session)
    site = await session.get(Tenant, site_id) if site_id is not None else None
    return (
        own.display_name if own else "",
        site_id,
        site.display_name if site else None,
    )


async def _blockers(
    session: AsyncSession, item: ContentItem, assets: list[ContentAsset], config,
) -> list[str]:
    out: list[str] = []
    if not config.github_configured:
        out.append("No GitHub repository or token is set (Settings → Instance → Company website).")
    src, dst = _sides(item)
    for lang in (src, dst):
        label = LANG_LABEL[lang]
        side = "original" if lang == src else "translation, press Translate"
        if not _title(item, lang).strip():
            out.append(f"The {label} title is empty ({side}).")
        if not content_sections.strip_markers(_text(item, lang)).strip():
            out.append(f"The {label} text is empty ({side}).")
    for label, value in (("English", item.excerpt_en), ("German", item.excerpt_de)):
        if not (value or "").strip():
            out.append(f"The {label} excerpt is empty.")
        elif BOT_MARKER.search(value or ""):
            out.append(f"The {label} excerpt carries a bot marker ('Auto-Draft'); the site refuses it.")
    slug = item.site_slug or content_github.slugify(item.title or item.title_de or "")
    problem = content_github.check_slug(slug)
    if problem:
        out.append(problem)
    cover = _cover(assets)
    if cover is None:
        out.append("The site needs a cover picture: attach at least one picture to the article.")
    if _item_mismatch(item):
        out.append(
            f"The {LANG_LABEL[dst]} text does not carry the same picture and video markers "
            f"as the {LANG_LABEL[src]} one."
        )
    out.extend(_video_problems(item))
    placed_galleries = content_sections.markers_in(_text(item, src))
    twice = sorted({i for i in placed_galleries if placed_galleries.count(i) > 1})
    if twice:
        out.append(
            "The same pictures are placed twice: "
            + ", ".join(f"[gallery:{i}]" for i in twice)
            + ". Delete one of the two lines."
        )
    undescribed = _undescribed(item, assets, await _gallery_asset_ids(session, item))
    if undescribed:
        out.append(
            f"{len(undescribed)} {'picture needs' if len(undescribed) == 1 else 'pictures need'} "
            "a description: write it under the picture in Pictures and video."
        )
    own_name, site_id, site_name = await _tenant_names(session, item)
    if site_id is None:
        out.append("No company is set as the owner of the website (Settings → Instance).")
    elif item.tenant_id != site_id:
        out.append(
            f"This article belongs to {own_name or 'another company'}, the website to "
            f"{site_name}. Move it with “Move to {site_name}”."
        )
    return out


def _undescribed(item: ContentItem, assets: list[ContentAsset], gallery_asset_ids: set[int]) -> list[int]:
    """Pictures the ARTICLE itself puts on the page without a description:
    the cover, every `[image:]` / `[images:]` and the automatic end gallery.
    Pictures from inbox material (`[gallery:]`) are a warning, not a blocker:
    there can be a dozen, and they came with whatever the bot recorded."""
    cover = _cover(assets)
    by_id = {a.id: a for a in assets}
    ids = ([cover.id] if cover else []) + content_sections.placed_picture_ids(item.body) + _tail_ids(
        item, assets, gallery_asset_ids
    )
    out: list[int] = []
    for i in dict.fromkeys(ids):
        a = by_id.get(i)
        if a is not None and a.kind == "image" and not (a.alt_text or "").strip():
            out.append(i)
    return out


async def _state(
    session: AsyncSession, item: ContentItem, perms: Optional[Permissions] = None,
) -> WebsiteStateOut:
    config = await company_website.resolve(session)
    assets = await _article_assets(session, item)
    cover = _cover(assets)
    pub = await _publication(session, item.id)
    slug_locked = pub is not None and pub.status == "published"
    gallery_ids = await _gallery_asset_ids(session, item)
    tail = _tail_ids(item, assets, gallery_ids)
    by_id = {a.id: a for a in assets}
    warnings: list[str] = []
    if tail:
        warnings.append(
            f"{len(tail)} attached {'picture has' if len(tail) == 1 else 'pictures have'} no place "
            "in the text, so they close the article as a gallery."
        )
    material_bare = [i for i in gallery_ids if not (by_id[i].alt_text or "").strip()] if gallery_ids else []
    with_pictures = {g.item_id for g in await _galleries_for(session, item)}
    dead = sorted(
        {i for i in content_sections.markers_in(item.body) + content_sections.markers_in(item.body_de)
         if i not in with_pictures}
    )
    if dead:
        warnings.append(
            f"{', '.join(f'[gallery:{i}]' for i in dead)} "
            f"{'has' if len(dead) == 1 else 'have'} no pictures in this article and "
            f"{'is' if len(dead) == 1 else 'are'} left out. Delete the line, or attach the pictures again."
        )
    if material_bare:
        warnings.append(
            f"{len(material_bare)} {'picture' if len(material_bare) == 1 else 'pictures'} from the "
            "inbox material have no description. Readers with a screen reader hear nothing for them."
        )
    own_name, site_id, site_name = await _tenant_names(session, item)
    can_move = (
        site_id is not None and item.tenant_id != site_id
        and perms is not None and site_id in perms.tenant_ids
    )
    return WebsiteStateOut(
        github_configured=config.github_configured,
        site_url=config.base_url or None,
        slug=(pub.external_id if slug_locked and pub.external_id else None)
        or item.site_slug or content_github.slugify(item.title or item.title_de or ""),
        slug_locked=slug_locked,
        title_en=item.title or "",
        title_de=item.title_de or "",
        body_de=item.body_de or "",
        excerpt_en=item.excerpt_en or "",
        excerpt_de=item.excerpt_de or "",
        cover_asset_id=cover.id if cover else None,
        cover_alt=(cover.alt_text or "") if cover else "",
        marker_mismatch=_item_mismatch(item),
        blockers=await _blockers(session, item, assets, config),
        publication=_publication_out(pub),
        source_lang=_sides(item)[0],
        tail_picture_ids=tail,
        undescribed_ids=_undescribed(item, assets, gallery_ids),
        warnings=warnings,
        company_name=own_name,
        website_company_name=site_name,
        can_move_company=can_move,
    )


async def _load_article(session: AsyncSession, item_id: int, perms: Permissions) -> ContentItem:
    item = await _load_item(session, item_id, perms)
    if item.kind not in ("blog", "interview"):
        raise HTTPException(409, "Only blog articles go to the company website.")
    return item


async def _translate_config(session: AsyncSession, item: ContentItem):
    task = ai_provider.TASK_CONTENT_TRANSLATE
    if item.kind == "interview":
        # A sensitive interview's article is translated on the private lane
        # too (`interview_article.translate_lane`), never the ordinary one.
        interview = await interview_state.load_interview(session, item)
        recording = (
            await session.get(MeetingRecording, interview.recording_id)
            if interview is not None else None
        )
        task = interview_article.translate_lane(
            bool(recording is not None and recording.private_minutes)
        )
    return await ai_provider.resolve(session, task)


def _fit_picture(data: bytes, mime: str) -> tuple[bytes, str]:
    """(bytes, extension) within the contract's limits. Re-encoded only when it
    has to be: too large, or a format the site does not take (HEIC, GIF)."""
    from PIL import Image, ImageOps

    ext = _EXT.get(mime)
    image = Image.open(io.BytesIO(data))
    too_big = max(image.size) > MAX_SIDE or len(data) > MAX_BYTES
    if ext and not too_big:
        return data, ext
    image = ImageOps.exif_transpose(image)
    if max(image.size) > MAX_SIDE:
        image.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = io.BytesIO()
    if ext == "png" and image.mode in ("RGBA", "LA", "P"):
        image.save(buf, "PNG", optimize=True)
        out_ext = "png"
    else:
        image.convert("RGB").save(buf, "JPEG", quality=86, optimize=True)
        out_ext = "jpg"
    return buf.getvalue(), out_ext


# ── Routes ───────────────────────────────────────────────────────────────────


@router.get("/items/{item_id}/website", response_model=WebsiteStateOut)
async def website_state(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    item = await _load_article(session, item_id, perms)
    return await _state(session, item, perms)


@router.put("/items/{item_id}/website", response_model=WebsiteStateOut)
async def save_website_fields(
    item_id: int,
    body: WebsiteFieldsIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    item = await _load_article(session, item_id, perms)
    _assert_writable(item)
    _assert_still_a_draft(item)
    if body.slug is not None:
        slug = body.slug.strip().lower()
        if slug:
            problem = content_github.check_slug(slug)
            if problem:
                raise HTTPException(422, problem)
        pub = await _publication(session, item.id)
        if pub is not None and pub.status == "published" and slug != pub.external_id:
            raise HTTPException(409, "The post is live; its address can no longer change.")
        item.site_slug = slug or None
    for field in ("title_de", "body_de", "excerpt_en", "excerpt_de"):
        value = getattr(body, field)
        if value is not None:
            setattr(item, field, value.strip() if field != "body_de" else value)
    if body.cover_alt is not None:
        cover = _cover(await _article_assets(session, item))
        if cover is None:
            raise HTTPException(409, "The article has no picture to describe.")
        cover.alt_text = body.cover_alt.strip() or None
        session.add(cover)
    item.updated_at = naive_utc_now()
    session.add(item)
    await session.commit()
    await session.refresh(item)
    return await _state(session, item, perms)


@router.post("/items/{item_id}/website/translate", response_model=WebsiteStateOut)
async def translate_for_website(
    item_id: int,
    body: TranslateIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Fill the translation side and suggest both excerpts. A suggestion lands
    in the fields; nothing leaves the ERP until "Open pull request".

    BLOG-STREAMLINE: the direction follows the article's original language
    (`source_lang`), German into English as well as English into German."""
    item = await _load_article(session, item_id, perms)
    _assert_writable(item)
    _assert_still_a_draft(item)
    src, dst = _sides(item)
    src_title, src_body = _title(item, src), _text(item, src)
    if not src_body.strip():
        raise HTTPException(409, "The article has no text to translate yet.")
    config = await _translate_config(session, item)
    title_field = "title_de" if dst == "de" else "title"
    body_field = "body_de" if dst == "de" else "body"
    try:
        if body.overwrite or not _text(item, dst).strip() or not _title(item, dst).strip():
            title_out, body_out = await content_ai.translate_for_site(
                src_title, src_body, config, user_id=user.id,
                proper_nouns=await instance_values.proper_nouns(session),
                source=src,
            )
            if body.overwrite or not _title(item, dst).strip():
                setattr(item, title_field, title_out[:500])
            if body.overwrite or not _text(item, dst).strip():
                setattr(item, body_field, body_out)
        if body.overwrite or not (item.excerpt_en or "").strip() or not (item.excerpt_de or "").strip():
            en, de = await content_ai.write_excerpts(
                src_title, content_sections.strip_markers(src_body), config, user_id=user.id,
            )
            if body.overwrite or not (item.excerpt_en or "").strip():
                item.excerpt_en = en
            if body.overwrite or not (item.excerpt_de or "").strip():
                item.excerpt_de = de
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("website translate failed for item %s: %s", item.id, exc)
        raise HTTPException(502, f"The translation did not come back: {exc}")
    item.updated_at = naive_utc_now()
    session.add(item)
    await session.commit()
    await session.refresh(item)
    return await _state(session, item, perms)


@router.post(
    "/items/{item_id}/website/publish", response_model=WebsiteStateOut,
    dependencies=[Depends(instance_arming.require_request(company_website.CHANNEL))],
)
async def publish_to_website(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Open (or update) the pull request for this article.

    ⚠️ **It refuses when a gallery has nowhere to go**, exactly like the
    WordPress push did and for the same reason: pictures that silently miss
    the page are found only by a reader. The server never guesses a position.
    """
    item = await _load_article(session, item_id, perms)
    _assert_writable(item)
    _assert_still_a_draft(item)
    if item.kind == "interview":
        interview = await interview_state.load_interview(session, item)
        if interview is None:
            raise HTTPException(409, "This interview article has lost its interview record.")
        if interview.target != "blog":
            raise HTTPException(
                409, "This interview article is meant for the magazine. Switch its target to "
                "the blog first, or use the magazine export.",
            )
        reasons = interview_state.blockers(
            await interview_state.load_state(session, item, interview), purpose="publish"
        )
        if reasons:
            raise HTTPException(409, " ".join(reasons))

    # A video the site cannot key is a 422 with its ID named, before anything
    # else, so it is never folded into the long blocker sentence below.
    video_problems = _video_problems(item)
    if video_problems:
        raise HTTPException(422, " ".join(video_problems))

    config = await company_website.resolve(session)
    assets = await _article_assets(session, item)
    blockers = await _blockers(session, item, assets, config)
    if blockers:
        raise HTTPException(409, " ".join(blockers))

    slug = item.site_slug or content_github.slugify(item.title or "")
    other = (
        await session.exec(
            select(ContentPublication).where(
                ContentPublication.channel == CHANNEL,
                ContentPublication.external_id == slug,
                ContentPublication.item_id != item.id,
            )
        )
    ).first()
    if other is not None:
        raise HTTPException(409, f"Another article already uses the address '{slug}'. Choose another one.")

    # ── the layout: same rules the WordPress push enforced ──────────────────
    galleries = await _galleries_for(session, item)
    by_item = {g.item_id: g for g in galleries}
    sections = content_sections.split_sections(item.body)
    placed = [s.gallery_item_id for s in sections if s.gallery_item_id is not None]
    bad_videos = content_sections.invalid_youtube_markers(item.body)
    if bad_videos:
        raise HTTPException(422, f"Not a video marker: {', '.join(bad_videos[:3])}.")
    attached = {a.id for a in assets}
    # Single pictures and `[images:]` grids alike: both point at the article's
    # OWN pictures by id.
    singles = content_sections.placed_picture_ids(item.body)
    stray = sorted({i for i in singles if i not in attached})
    if stray:
        raise HTTPException(
            422, "The text points at pictures this article does not hold: "
            f"{', '.join(content_sections.image_marker_for(i) for i in stray)}.",
        )
    # ⚠️ **Two refusals became rules (BLOG-STREAMLINE run-through).** A
    # `[gallery:ID]` with no pictures in this article (the idea's pictures
    # were removed, or the idea belongs elsewhere) renders nothing and is
    # left out; the panel says so. Material whose marker is missing closes
    # the article like every other unplaced picture, as the operator decided in the
    # scope sync ("Auto-Rest"). Before, the first refused with 422 and the
    # panel only greyed the button: item "Test Article" on staging carried a
    # dead `[gallery:99]` and nothing on screen said why it could not go.
    repeated = sorted({i for i in placed if placed.count(i) > 1})
    if repeated:
        raise HTTPException(
            422, f"The same gallery appears more than once: {', '.join(f'[gallery:{i}]' for i in repeated)}.",
        )

    # ── the pictures: one key per asset, cover first ─────────────────────────
    by_id = {a.id: a for a in assets}
    cover = _cover(assets)
    key_base = slug[:70].strip("-")
    keys: dict[int, str] = {cover.id: f"{key_base}-cover"}
    order: list[int] = []
    for s in sections:
        if s.gallery_item_id is not None:
            if s.gallery_item_id in by_item:
                order.extend(a.id for a in by_item[s.gallery_item_id].assets if a.kind == "image")
        elif s.image_asset_id is not None:
            order.append(s.image_asset_id)
        elif s.image_ids:
            order.extend(s.image_ids)
    # Only the galleries the text PLACES keep their pictures out of the end
    # gallery; an unplaced one's pictures fall through to it.
    gallery_ids = {
        a.id for g in galleries if g.item_id in set(placed) for a in g.assets if a.kind == "image"
    }
    tail = _tail_ids(item, assets, gallery_ids)
    order.extend(tail)
    n = 0
    for asset_id in order:
        if asset_id not in keys:
            n += 1
            keys[asset_id] = f"{key_base}-{n:02d}"

    media: dict[str, bytes] = {}
    names: dict[int, str] = {}
    for asset_id, key in keys.items():
        asset = by_id.get(asset_id)
        if asset is None or asset.kind != "image":
            continue
        path = content_assets.path_for(asset.ref)
        if not Path(path).is_file():
            raise HTTPException(502, f"The stored file for picture {asset.id} is missing.")
        try:
            data, ext = _fit_picture(Path(path).read_bytes(), asset.mime)
        except Exception as exc:  # PIL raises a zoo of types for a broken file
            raise HTTPException(422, f"Picture {asset.id} cannot be read: {exc}")
        media[f"{key}.{ext}"] = data
        names[asset_id] = key

    def pic(asset_id: int) -> content_site_html.Picture:
        a = by_id[asset_id]
        return content_site_html.Picture(key=names[asset_id], alt=(a.alt_text or "").strip())

    gallery_pics = {
        g.item_id: [pic(a.id) for a in g.assets if a.id in names] for g in galleries
    }
    single_pics = {i: pic(i) for i in singles if i in names}
    tail_pics = [pic(i) for i in tail if i in names]
    body_en = content_site_html.render(item.body, galleries=gallery_pics, images=single_pics,
                                       group_prefix=key_base, tail=tail_pics)
    body_de = content_site_html.render(item.body_de, galleries=gallery_pics, images=single_pics,
                                       group_prefix=key_base, tail=tail_pics)

    # ── the video thumbnails (BLOG-STREAMLINE) ───────────────────────────────
    # The site builds a click-to-load placeholder for every <x-video yt="ID">
    # from `src/content/media/yt-<id lowercased>.jpg`. The ERP never sent it,
    # so PR #21 failed its build with "unknown image key 'yt-…'".
    for video_id in _youtube_ids(item):
        media[f"yt-{video_id.lower()}.jpg"] = await _youtube_thumbnail(video_id)

    entry = {
        "slug": slug,
        "date": datetime.utcnow().strftime("%Y-%m-%d"),
        "author": user.name,
        "title": {"en": item.title.strip(), "de": item.title_de.strip()},
        "excerpt": {"en": item.excerpt_en.strip(), "de": item.excerpt_de.strip()},
        "image": names[cover.id],
        "image_alt": (cover.alt_text or "").strip(),
        "built": True,
    }
    item_url = f"{settings.frontend_base_url.rstrip('/')}/marketing/content/compose?id={item.id}"
    try:
        result = await content_github.open_or_update_pr(
            config,
            content_github.PostFiles(slug=slug, entry=entry, body_en=body_en, body_de=body_de, media=media),
            title_en=item.title.strip(),
            body=content_github.pr_body(item.excerpt_en, item.id, user.name, item_url),
        )
    except company_website.WebsiteNotConfigured as exc:
        raise HTTPException(400, str(exc))
    except company_website.WebsiteError as exc:
        raise HTTPException(502, str(exc))

    now = naive_utc_now()
    pub = await _publication(session, item.id)
    if pub is None:
        pub = ContentPublication(item_id=item.id, channel=CHANNEL, created_at=now)
    pub.status = "draft"
    pub.external_id = slug
    pub.permalink = result.url
    pub.text = content_sections.strip_markers(item.body)
    pub.checked_at = now
    pub.error = None
    session.add(pub)
    item.site_slug = slug
    item.updated_at = now
    session.add(item)
    await session.commit()
    await session.refresh(item)
    logger.info(
        "website publish: item %s -> PR #%s (%s, %s pictures)",
        item.id, result.number, "updated" if result.updated else "new", len(media),
    )
    return await _state(session, item, perms)


async def _youtube_thumbnail(video_id: str) -> bytes:
    """The video's still, largest first. Through `company_website._http`, the
    one door the test suite closes; a 404 for maxres is normal (older or
    low-resolution uploads), so the next size is tried before giving up."""
    for template in YT_THUMB_URLS:
        url = template.format(id=video_id)
        try:
            response = await company_website._http("GET", url, headers={"Accept": "image/jpeg"})
        except Exception as exc:  # network trouble: try the next size, then say so
            logger.info("youtube thumbnail %s: %s", url, exc)
            continue
        if response.status_code == 200 and response.content:
            return response.content
    raise HTTPException(
        502,
        f"No preview picture could be fetched for the video {video_id}. "
        "Check that the video is public, or try again later.",
    )


@router.post("/items/{item_id}/website/move-company", response_model=WebsiteStateOut)
async def move_to_website_company(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Move a blog article to the company the website belongs to.

    The way out that did not exist: draft 292 and its four pictures sat under
    tenant A, the website is tenant B's, and only SQL could change that. The
    pictures come along when nothing else uses them; a picture another entry
    of the old company still shows stays where it is and stays linked (the
    publish reads the article's links, not the picture's company). A twin of
    the same file already in the target company is linked instead of moved,
    because one company holds one copy of a file (`uq_content_asset_sha`).
    """
    item = await _load_article(session, item_id, perms)
    _assert_writable(item)
    _assert_still_a_draft(item)
    site_id = await content_import.resolve_tenant_id(session)
    if site_id is None:
        raise HTTPException(409, "No company is set as the owner of the website.")
    if site_id not in perms.tenant_ids:
        raise HTTPException(403, "You do not have access to the company the website belongs to.")
    if item.tenant_id == site_id:
        return await _state(session, item, perms)

    links = (
        await session.exec(select(ContentItemAsset).where(ContentItemAsset.item_id == item.id))
    ).all()
    for link in links:
        asset = await session.get(ContentAsset, link.asset_id)
        if asset is None or asset.tenant_id == site_id:
            continue
        twin = (
            await session.exec(
                select(ContentAsset).where(
                    ContentAsset.tenant_id == site_id, ContentAsset.sha256 == asset.sha256
                )
            )
        ).first()
        if twin is not None:
            if not (twin.alt_text or "").strip() and (asset.alt_text or "").strip():
                twin.alt_text = asset.alt_text
                session.add(twin)
            link.asset_id = twin.id
            session.add(link)
            continue
        others = (
            await session.exec(
                select(ContentItemAsset.item_id).where(
                    ContentItemAsset.asset_id == asset.id, ContentItemAsset.item_id != item.id
                )
            )
        ).all()
        if not others:
            asset.tenant_id = site_id
            session.add(asset)
    item.tenant_id = site_id
    item.updated_at = naive_utc_now()
    session.add(item)
    await session.commit()
    await session.refresh(item)
    logger.info("website: item %s moved to the website's company %s", item.id, site_id)
    return await _state(session, item, perms)


@router.get(
    "/items/{item_id}/website/build", response_model=BuildOut,
    dependencies=[Depends(instance_arming.require_request(company_website.CHANNEL))],
)
async def website_build(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """The site build of this article's open pull request (BLOG-STREAMLINE).

    The composer asks this every few seconds after a publish until the build
    has a verdict, so a red build is said on the screen it was caused from.
    """
    item = await _load_article(session, item_id, perms)
    out = _publication_out(await _publication(session, item.id))
    if out is None or out.pr_number is None:
        return BuildOut(state="none")
    config = await company_website.resolve(session)
    try:
        status = await content_github.pr_build(config, out.pr_number)
    except (company_website.WebsiteNotConfigured, company_website.WebsiteError) as exc:
        return BuildOut(state="unknown", url=out.pr_url, detail=str(exc)[:200])
    return BuildOut(state=status.state, url=status.url or out.pr_url, detail=status.detail)
