"""YouTube videos in an article: only the ID is ever stored (INTERVIEW-1, G).

the operator, 2026-10-17: videos go to YouTube by hand and are embedded in the
article; the 60 MB cap on `content_assets` stays as it is.

THE RULE THIS MODULE IS
-----------------------
**Nothing from an input field becomes HTML.** A person pastes a YouTube URL;
`video_id_from_url` reads the ID out of it under a strict rule, the composer
puts `[youtube:<id>]` into the text, and the embed for each target is built
HERE from that ID:

  * Company site (tenant B-WEB-1) — `<x-video yt="<id>">`, which the site's
    build expands (content_site_html). Until then: the Divi video module.
  * Grav (magazine) — an `<iframe>` in a responsive wrapper. The site has no
    YouTube plugin and `markdown.escape_markup: false`, so raw HTML in the page
    is rendered (BEFUND.md); the wrapper is inline because the theme has none.

A free-text "embed code" field would have been less work and would put
whatever somebody pastes onto a public page — including a script.

WHICH URLS
----------
`youtube.com/watch?v=<id>`, `youtu.be/<id>` and `youtube.com/shorts/<id>`, over
http or https, on `youtube.com`, `www.youtube.com`, `m.youtube.com` or
`youtu.be`. The ID is exactly 11 characters of `[A-Za-z0-9_-]`. Everything else
— another host that merely contains "youtube", an `/embed/` URL, a playlist, a
channel — is refused with a sentence rather than guessed at: a guess is how a
video from the wrong account ends up in an article.
"""
from __future__ import annotations

import html
import re
from typing import Optional
from urllib.parse import parse_qs, urlsplit


VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

_YOUTUBE_HOSTS = frozenset({"youtube.com", "www.youtube.com", "m.youtube.com"})
_SHORT_HOST = "youtu.be"


class NotAYouTubeUrl(ValueError):
    """The text is not one of the three accepted YouTube URL forms."""


def video_id_from_url(url: str) -> str:
    """The 11-character video ID, or `NotAYouTubeUrl` with the reason."""
    text = (url or "").strip()
    if not text:
        raise NotAYouTubeUrl("Paste the address of a YouTube video.")
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https"):
        raise NotAYouTubeUrl("That is not a web address. Paste the video's address from YouTube.")
    host = (parts.hostname or "").lower()
    candidate: Optional[str] = None
    if host == _SHORT_HOST:
        segments = [s for s in parts.path.split("/") if s]
        candidate = segments[0] if len(segments) == 1 else None
    elif host in _YOUTUBE_HOSTS:
        segments = [s for s in parts.path.split("/") if s]
        if segments == ["watch"]:
            values = parse_qs(parts.query).get("v", [])
            candidate = values[0] if len(values) == 1 else None
        elif len(segments) == 2 and segments[0] == "shorts":
            candidate = segments[1]
    else:
        raise NotAYouTubeUrl(
            "Only YouTube addresses work here (youtube.com/watch?v=…, youtu.be/…, youtube.com/shorts/…)."
        )
    if candidate is None or not VIDEO_ID_RE.fullmatch(candidate):
        raise NotAYouTubeUrl(
            "That YouTube address does not point at one video. Use the video's own address "
            "(youtube.com/watch?v=…, youtu.be/… or youtube.com/shorts/…)."
        )
    return candidate


def _checked(video_id: str) -> str:
    # Every builder re-checks: the ID reaches them from a marker in the text,
    # and the text is a field a person and a model both write.
    if not VIDEO_ID_RE.fullmatch(video_id or ""):
        raise ValueError(f"Not a YouTube video ID: {video_id!r}")
    return video_id


def watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={_checked(video_id)}"


def grav_iframe(video_id: str, title: str = "Video") -> str:
    """A responsive 16:9 embed for the magazine.

    `youtube-nocookie.com` rather than `youtube.com`: the magazine has no cookie
    banner, and the privacy-enhanced domain sets no cookie until the reader
    presses play. ⚠️ A Short is 9:16 and shows pillar-boxed in this frame; the
    stored ID does not say which kind it is, and guessing from the URL the
    person pasted would make the format depend on how they copied it.
    """
    vid = _checked(video_id)
    label = html.escape(title or "Video", quote=True)
    return (
        '<div style="position:relative;padding-bottom:56.25%;height:0;overflow:hidden;'
        'margin:1.5em 0">'
        f'<iframe src="https://www.youtube-nocookie.com/embed/{vid}" title="{label}" '
        'style="position:absolute;top:0;left:0;width:100%;height:100%;border:0" '
        'loading="lazy" allow="accelerometer; encrypted-media; gyroscope; picture-in-picture" '
        'allowfullscreen></iframe></div>'
    )
