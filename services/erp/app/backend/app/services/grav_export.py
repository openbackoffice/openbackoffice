"""The magazine export: one Grav page folder, both languages, as a zip (INTERVIEW-1, F).

the operator, 2026-10-17: *"Magazin: ein md-Export genügt."* No write to cPanel, no
new host mechanism, no new credential. The ERP builds the folder; the operator
uploads it into `user/pages/03.magazine/` and extracts it there.

THE FORMAT IS MEASURED, NOT ASSUMED
-----------------------------------
From the 21 live magazine pages (step 0, `docs/grav-magazin-muster/`,
BEFUND.md):

  * a folder `NN.slug/` (two-digit order prefix) holding `article.en.md` and
    `article.de.md` — template `article`, English default, German at `/de/…`;
  * front matter in YAML; the fields written here are the ones the `article`
    and `magazine` templates read and an interview has: `title, template,
    seo_title, meta, dek, category_label, cat_slug, keyword, hero, hero_alt,
    hero_credit, read_min, updated`. The guide-only fields (`quick`, `facts`,
    `faq`, `related`, `sources`, `ridge`, `stay_line`) are left out: every one
    of them sits behind an `{% if %}` in `article.html.twig`;
  * pictures in the page folder, referenced relatively as
    `![Alt](file.jpg?format=webp&quality=78)` with an italic credit line
    directly below — the template turns exactly that pair into a
    `<figure><figcaption>`;
  * `updated` as text ("October 2026" / "Oktober 2026").

⚠️ RAW HTML IN THE BODY IS ESCAPED
-----------------------------------
The site renders raw HTML (`markdown.escape_markup: false`) — that is what lets
the YouTube embed work at all. It also means anything with an angle bracket in
the article text would be live markup on a public page, and the text was
written by a model reading a stranger's words. So every `<` and `>` in the text
is escaped FIRST, and only then are the code-built embeds put in. Same order as
`markdown_html`: a converter that escaped afterwards would escape its own tags.
"""
from __future__ import annotations

import io
import json
import math
import re
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Optional

from app.services import content_embeds, content_sections

#: ⚠️ The magazine's CATEGORIES are the site's, not the code's (NI-1: the code
#: carries no installation's identity). The article holds its category label in
#: both languages and the slug is derived from the English one: measured on the
#: live magazine (`docs/voice-magazine-proposal.md`), all six slugs are exactly
#: `slugify(English label)`. A slug that is not one of the site's categories
#: drops the article from the category filter; the composer says so.

#: The image query every live page uses. Grav converts on the fly and caches.
IMAGE_QUERY = "?format=webp&quality=78"

#: Reading speed for `read_min`. The live pages give 4 minutes for a guide of
#: ~1,000 words, which is ~230 words a minute.
WORDS_PER_MINUTE = 230

MONTHS_EN = ("January", "February", "March", "April", "May", "June", "July", "August",
             "September", "October", "November", "December")
MONTHS_DE = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
             "September", "Oktober", "November", "Dezember")

_SLUG_CLEAN = re.compile(r"[^a-z0-9]+")


def slugify(text: str) -> str:
    flat = (text or "").lower()
    for src, dst in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        flat = flat.replace(src, dst)
    slug = _SLUG_CLEAN.sub("-", flat).strip("-")
    return slug[:80].strip("-") or "interview"


def valid_slug(slug: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug or "")) and len(slug) <= 80


@dataclass(frozen=True)
class Picture:
    asset_id: int
    file_name: str
    data: bytes
    alt: str


@dataclass(frozen=True)
class LanguageVersion:
    title: str
    dek: str
    meta: str
    body: str


def _yaml(value: str) -> str:
    # JSON strings are valid YAML double-quoted scalars (`meeting_minutes`
    # writes its front matter the same way) and escape everything that matters.
    return json.dumps(value, ensure_ascii=False)


def read_minutes(body: str) -> int:
    count = len(content_sections.strip_markers(body).split())
    return max(1, math.ceil(count / WORDS_PER_MINUTE))


def escape_html(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def render_body(body: str, pictures: dict[int, Picture], *, credit: str, video_title: str) -> str:
    """The article body as Grav Markdown: text escaped, then the machinery."""
    escaped = escape_html(body)

    def replace(match: re.Match[str]) -> str:
        gallery, image, video = match.group(1), match.group(2), match.group(3)
        if image:
            picture = pictures.get(int(image))
            if picture is None:
                return ""
            # The alt text and the credit come from the database, not from the
            # escaped body, so they are escaped here on their own.
            alt = escape_html(picture.alt.replace("]", ")").replace("[", "(").strip() or video_title)
            lines = [f"![{alt}]({picture.file_name}{IMAGE_QUERY})"]
            parts = [picture.alt.strip().rstrip("."), credit.strip()]
            caption = ". ".join(p for p in parts if p)
            if caption:
                lines.append(f"*{escape_html(caption.replace('*', ''))}*")
            return "\n".join(lines)
        if video:
            return content_embeds.grav_iframe(video, title=video_title)
        # A gallery marker belongs to the blog's material; the magazine has no
        # galleries, and an interview article never carries one.
        return ""

    out = content_sections.BLOCK_MARKER_RE.sub(replace, escaped)
    return re.sub(r"\n{3,}", "\n\n", out).strip() + "\n"


def front_matter(fields: list[tuple[str, object]]) -> str:
    lines = ["---"]
    for key, value in fields:
        if isinstance(value, int):
            lines.append(f"{key}: {value}")
        else:
            lines.append(f"{key}: {_yaml(str(value))}")
    lines.append("---")
    return "\n".join(lines)


def page_markdown(
    version: LanguageVersion,
    *,
    language: str,
    category_en: str,
    category_de: str,
    keyword: str,
    hero: Optional[Picture],
    hero_credit: str,
    pictures: dict[int, Picture],
    updated: date,
) -> str:
    months = MONTHS_DE if language == "de" else MONTHS_EN
    fields: list[tuple[str, object]] = [
        ("title", version.title),
        ("template", "article"),
        ("seo_title", version.title),
        ("meta", version.meta),
        ("dek", version.dek),
        ("category_label", (category_de or category_en) if language == "de" else category_en),
        ("cat_slug", slugify(category_en)),
        ("keyword", keyword),
    ]
    if hero is not None:
        fields += [
            ("hero", hero.file_name),
            ("hero_alt", hero.alt or version.title),
            ("hero_credit", hero_credit),
        ]
    fields += [
        ("read_min", read_minutes(version.body)),
        ("updated", f"{months[updated.month - 1]} {updated.year}"),
    ]
    body = render_body(
        version.body, pictures,
        credit=hero_credit, video_title=version.title,
    )
    return f"{front_matter(fields)}\n\n{body}"


UPLOAD_NOTE = """\
One magazine article.

Upload the folder {folder}/ into user/pages/03.magazine/ on the server and
extract it there. It holds the English page (article.en.md), the German page
(article.de.md) and the pictures. Open /magazine/{slug} and /de/magazine/{slug}
to check it. Then mark the article as published in the ERP with its address.

The folder number {number:02d} sets the order on the magazine page. If a folder
with that number exists already, rename this one before extracting it.
"""


def build_zip(
    *,
    slug: str,
    folder_number: int,
    category_en: str,
    category_de: str,
    keyword: str,
    english: LanguageVersion,
    german: LanguageVersion,
    hero: Optional[Picture],
    pictures: list[Picture],
    hero_credit: str,
    updated: date,
) -> tuple[str, bytes]:
    """(file name, zip bytes) for one magazine page."""
    if not category_en.strip():
        raise ValueError("The magazine category is missing.")
    if not valid_slug(slug):
        raise ValueError(f"Not a usable page address: {slug!r}")
    folder = f"{folder_number:02d}.{slug}"
    by_id = {p.asset_id: p for p in pictures}
    if hero is not None:
        by_id.setdefault(hero.asset_id, hero)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for language, version in (("en", english), ("de", german)):
            archive.writestr(
                f"{folder}/article.{language}.md",
                page_markdown(
                    version, language=language, category_en=category_en, category_de=category_de, keyword=keyword,
                    hero=hero, hero_credit=hero_credit, pictures=by_id, updated=updated,
                ),
            )
        written: set[str] = set()
        for picture in by_id.values():
            if picture.file_name in written:
                continue
            written.add(picture.file_name)
            archive.writestr(f"{folder}/{picture.file_name}", picture.data)
        archive.writestr(
            "UPLOAD.txt",
            UPLOAD_NOTE.format(folder=folder, slug=slug, number=folder_number),
        )
    return f"magazine-{folder}.zip", buffer.getvalue()


def picture_file_name(asset_id: int, ref: str) -> str:
    """A stable, safe file name in the page folder: the stored name, prefixed."""
    name = Path(ref).name
    return f"img-{asset_id}-{name}" if not name.startswith(f"img-{asset_id}-") else name
