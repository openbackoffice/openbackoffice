"""An article body as the company site's contract wants it (tenant B-WEB-1).

The composer holds Markdown with block markers (`[gallery:12]`, `[image:5]`,
`[youtube:<id>]`, content_sections). The site wants plain semantic HTML with
its own three custom tags (tenant B-site `docs/content-contract.md` §1):

    <x-img key="…" alt="…"></x-img>
    <x-gallery group="…"><x-img …></x-img>…</x-gallery>
    <x-video yt="VIDEO_ID" title="…"></x-video>

No `<h1>` (the template sets the title), no `style=`, no iframe, no foreign
image hosts. `content_wordpress.build_divi_section` is deliberately NOT reused:
that is Divi markup. The text goes through `markdown_html.markdown_to_html`,
which escapes first, so nothing a model wrote can become a tag here either.
"""
from __future__ import annotations

import html
from dataclasses import dataclass

from app.services import content_sections, markdown_html

#: The site's template renders the post title as <h1>; a `#` in the body lands
#: on <h2> and steps down from there (allowed: h2 h3 h4).
HEADING_BASE_SITE = 2


@dataclass(frozen=True)
class Picture:
    key: str
    alt: str


def _attr(value: str) -> str:
    return html.escape(value or "", quote=True)


def x_img(p: Picture) -> str:
    return f'<x-img key="{_attr(p.key)}" alt="{_attr(p.alt)}"></x-img>'


def _grid(pictures: list[Picture], group: str) -> str:
    """One picture alone, several as a grid with a lightbox (`<x-gallery>`)."""
    if len(pictures) == 1:
        return x_img(pictures[0])
    inner = "".join(x_img(p) for p in pictures)
    return f'<x-gallery group="{_attr(group)}">{inner}</x-gallery>'


def render(
    body: str,
    *,
    galleries: dict[int, list[Picture]],
    images: dict[int, Picture],
    group_prefix: str,
    video_title: str = "Video",
    tail: list[Picture] | None = None,
) -> str:
    """The whole body. A marker whose pictures are missing renders nothing:
    the caller has already refused that case with a sentence, this is only
    the last line of defence against an empty tag.

    `tail` (BLOG-STREAMLINE): the article's pictures that no marker places.
    They used to be dropped without a word, which is how the Fiona pictures
    of item 292 never reached the site; now they close the article as one
    gallery, and the website panel says so before anything is published.
    """
    out: list[str] = []
    sections = content_sections.split_sections(body)
    for index, section in enumerate(sections, 1):
        if section.text:
            out.append(markdown_html.markdown_to_html(section.text, heading_base=HEADING_BASE_SITE))
        if section.gallery_item_id is not None:
            pictures = galleries.get(section.gallery_item_id) or []
            if pictures:
                out.append(_grid(pictures, f"{group_prefix}-{index}"))
        elif section.image_asset_id is not None and section.image_asset_id in images:
            out.append(x_img(images[section.image_asset_id]))
        elif section.image_ids:
            pictures = [images[i] for i in section.image_ids if i in images]
            if pictures:
                out.append(_grid(pictures, f"{group_prefix}-{index}"))
        elif section.youtube_id:
            out.append(f'<x-video yt="{_attr(section.youtube_id)}" title="{_attr(video_title)}"></x-video>')
    if tail:
        out.append(_grid(tail, f"{group_prefix}-{len(sections) + 1}"))
    return "\n".join(out) + "\n"
