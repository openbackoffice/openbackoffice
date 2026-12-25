"""The reading copy the interviewee gets before anything is published (INTERVIEW-1, H).

the operator, 2026-10-17: the consent to the interview is consent to publication,
*"aber vor dem Publish bekommt der Interviewpartner den erarbeiteten Entwurf."*
And from the scope sync: *Export, the operator schickt selbst* — the ERP produces a
file and records two stamps; it sends nothing (no new mail path, no public link).

PDF, not `.docx`. The interviewee is asked to read and approve, not to edit:
corrections come back in a reply, and the operator makes them. A PDF looks the same on
every phone, carries the pictures, and is produced by the WeasyPrint the image
already has (`services/pdf.py`), so this adds no dependency. A Word file invites
edits in a copy the ERP never sees again.

What it shows is what will be PUBLISHED: the title, the standfirst (magazine),
the text with its pictures in place and every video as a plain link (a PDF
cannot play one), and for the magazine the German page as well, because both
languages go out under the person's name.
"""
from __future__ import annotations

import base64
import html
import io
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from PIL import Image

from app.services import content_embeds, content_sections, markdown_html
from app.services.pdf import _render_pdf

#: Pictures are shrunk for the reading copy: a 15 MB photo per page would make a
#: file nobody can mail. 1200 px is sharp on a phone and a printed page.
MAX_PICTURE_EDGE = 1_200


@dataclass(frozen=True)
class ReviewPicture:
    asset_id: int
    data: bytes
    mime: str
    alt: str


def _data_uri(picture: ReviewPicture) -> Optional[str]:
    try:
        with Image.open(io.BytesIO(picture.data)) as img:
            img = img.convert("RGB")
            img.thumbnail((MAX_PICTURE_EDGE, MAX_PICTURE_EDGE))
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=80)
    except Exception:  # an unreadable file is left out, not a failed export
        return None
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")


def _body_html(body: str, pictures: dict[int, ReviewPicture]) -> str:
    """The body with each marker replaced by what a reader will see there."""
    parts: list[str] = []
    for section in content_sections.split_sections(body):
        if section.text:
            parts.append(markdown_html.markdown_to_html(
                section.text, heading_base=markdown_html.HEADING_BASE_NEWSLETTER))
        if section.image_asset_id is not None:
            picture = pictures.get(section.image_asset_id)
            uri = _data_uri(picture) if picture else None
            if uri:
                caption = html.escape(picture.alt or "")
                parts.append(
                    f'<figure><img src="{uri}" alt="{caption}">'
                    + (f"<figcaption>{caption}</figcaption>" if caption else "")
                    + "</figure>"
                )
        if section.youtube_id:
            url = html.escape(content_embeds.watch_url(section.youtube_id))
            parts.append(f'<p class="video">Video: {url}</p>')
    return "\n".join(parts)


_CSS = """
@page { size: A4; margin: 22mm 20mm 20mm 20mm;
        @bottom-center { content: counter(page) " / " counter(pages); font-size: 9pt; color: #777; } }
body { font-family: "DejaVu Serif", Georgia, serif; font-size: 11pt; line-height: 1.5; color: #222; }
.note { font-family: "DejaVu Sans", sans-serif; font-size: 9.5pt; color: #555;
        border: 1px solid #ccc; padding: 8pt 10pt; margin-bottom: 18pt; }
h1 { font-size: 20pt; line-height: 1.2; margin: 0 0 6pt 0; }
h2 { font-size: 14pt; margin: 18pt 0 6pt 0; }
.dek { font-size: 12.5pt; color: #444; margin: 0 0 14pt 0; }
figure { margin: 12pt 0; page-break-inside: avoid; }
figure img { max-width: 100%; }
figcaption { font-size: 9pt; color: #666; }
.video { font-family: "DejaVu Sans", sans-serif; font-size: 9.5pt; color: #555; }
.lang { page-break-before: always; }
"""


def build_pdf(
    *,
    title: str,
    dek: str,
    body: str,
    pictures: list[ReviewPicture],
    interviewee: str,
    target_label: str,
    created: datetime,
    german: Optional[tuple[str, str, str]] = None,
) -> bytes:
    by_id = {p.asset_id: p for p in pictures}
    note = (
        f"Draft for review by {html.escape(interviewee)}. This is the article as it would be "
        f"published in {html.escape(target_label)}. Please read it, and reply with any "
        "correction or with your approval. Nothing is published before you have approved it. "
        f"Prepared {created.strftime('%d %B %Y')}."
    )
    sections = [
        f'<div class="note">{note}</div>',
        f"<h1>{html.escape(title)}</h1>",
    ]
    if dek.strip():
        sections.append(f'<p class="dek">{html.escape(dek)}</p>')
    sections.append(_body_html(body, by_id))
    if german is not None:
        de_title, de_dek, de_body = german
        sections.append('<div class="lang">')
        sections.append('<div class="note">Die deutsche Fassung, wie sie im Magazin erscheint.</div>')
        sections.append(f"<h1>{html.escape(de_title)}</h1>")
        if de_dek.strip():
            sections.append(f'<p class="dek">{html.escape(de_dek)}</p>')
        sections.append(_body_html(de_body, by_id))
        sections.append("</div>")
    document = (
        "<!doctype html><html><head><meta charset=\"utf-8\">"
        f"<style>{_CSS}</style></head><body>" + "\n".join(sections) + "</body></html>"
    )
    return _render_pdf(document)
