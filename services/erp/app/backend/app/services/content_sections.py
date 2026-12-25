"""Gallery markers: which pictures belong to which part of an article (BLOG-3).

THE PROBLEM THIS SOLVES, AND WHERE IT ACTUALLY BREAKS
------------------------------------------------------
the operator’s words in the run-through of 2026-08-28 are the reason this module
exists: *"Ich muss sehen, dass das funktioniert und dass je Thema die
entsprechenden Bilder auch auftauchen, sonst gibts auf WordPress dann ein
Gebastel — genau das will ich mit dem Modul umgehen."* If the picture-to-section
mapping is only made in the WordPress editor, the ERP has moved the duplicate
work rather than removed it.

⚠️ **The break is NOT in `combine`, and the BLOG-3 stub named the wrong
culprit.** Measured on production against article 106, which was folded out of
five pieces of material:

    sources by occurred_at   89 (0 pictures) · 93 (9) · 94 (0) · 96 (1) · 101 (4)
    article positions        0–8 = 93's block · 9 = 96's · 10–13 = 101's

Contiguous blocks in source order — so the ORDER does still map the groups. And
the stronger fact underneath it: `combine` COPIES the asset links rather than
moving them, so items 93, 96 and 101 still carry their own
`content_item_assets` rows. The grouping is a direct read
(`WHERE merged_into_item_id = 106`), not a reconstruction from `position`.

**What destroys the mapping is the DRAFT.** `content_ai.generate_draft` returns
one fresh article with its own headings, and "Use this one" replaces the whole
body. After that no rule can say which paragraph came from item 93. That is why
the markers are put into the material by `combine` and the model is told to
carry them through — the alternative is a mapping that exists in the database
and is wrong on the screen.

WHY A MARKER IN THE TEXT AND NOT A SECOND STRUCTURE
----------------------------------------------------
A `content_sections` table would be tidier and would not survive a rewrite: the
composer is one text field, the operator reformulates in it, and a structure keyed to
character offsets is stale the moment he does. A marker is text. It moves when
he moves the paragraph, it survives a rewrite he does by hand, and he can see
it.

The price is honest and worth writing down: **a prompt rule is not a control**
(`docs/ai-routing.md` §4b). A model can drop a marker, and nothing here can stop
it. That is precisely why `resolve` reports what is MISSING rather than
silently producing an article with pictures nowhere — the composer shows the
gap before the push, which is the whole point of the feature.

⚠️ **The key is the item id, not the date.** The BLOG-3 stub proposed
`[gallery: 2026-08-10]`, and that collides on the data we already have: items 93
and 94 both carry `occurred_at = 2026-07-09`. A key that is ambiguous in the
first real article is not a key.
"""
import re
from dataclasses import dataclass

#: What goes into the text. Deliberately square-bracketed and lowercase: it has
#: to be recognisable as machinery at a glance, survive Markdown untouched (no
#: Markdown construct starts `[gallery:`), and be typeable by hand when somebody
#: wants to move a gallery the model put in the wrong place.
GALLERY_MARKER_TEMPLATE = "[gallery:{item_id}]"

#: Whitespace inside the brackets is tolerated because a model will eventually
#: produce `[gallery: 93]`, and refusing that would turn a cosmetic difference
#: into a missing gallery. Nothing else is tolerated — a marker with a slug or a
#: date in it is not a marker, and reading it as one would attach the wrong
#: pictures to a section, which is worse than attaching none.
GALLERY_MARKER_RE = re.compile(r"\[gallery:\s*(\d+)\s*\]")

#: INTERVIEW-1 adds two more block markers, in the same shape and for the same
#: reasons: a single picture by its `content_assets` id, and a YouTube video by
#: its ID. ⚠️ **The video marker carries ONLY the 11-character ID**, never a URL
#: and never HTML (Baustein G: "kein freies HTML, kein beliebiger <iframe>").
#: The embed is built by the code per target from this ID, so the strictness of
#: this pattern IS the protection — a marker it does not match is not a video.
IMAGE_MARKER_TEMPLATE = "[image:{asset_id}]"
YOUTUBE_MARKER_TEMPLATE = "[youtube:{video_id}]"
YOUTUBE_ID = r"[A-Za-z0-9_-]{11}"
#: BLOG-STREAMLINE (2026-11-19): a gallery out of the article's OWN pictures,
#: `[images:416,425,426]`. `[gallery:ID]` needs a piece of material from the
#: inbox; pictures uploaded straight into the article had no way into a grid
#: (the operator, scope sync: "Neuer Marker + Auto-Rest"). Group 4, so the three
#: older groups keep their numbers and every caller reading them stays right.
IMAGES_MARKER_TEMPLATE = "[images:{ids}]"
BLOCK_MARKER_RE = re.compile(
    r"\[gallery:\s*(\d+)\s*\]|\[image:\s*(\d+)\s*\]|\[youtube:(" + YOUTUBE_ID + r")\]"
    r"|\[images:\s*(\d+(?:\s*,\s*\d+)*)\s*\]"
)
#: Anything that LOOKS like a video marker, valid or not. The save path compares
#: the two and refuses the difference, so a malformed marker is a sentence at
#: save time rather than a video that silently is not there.
_YOUTUBE_LIKE = re.compile(r"\[youtube:[^\]\n]*\]")
_YOUTUBE_VALID = re.compile(r"\[youtube:" + YOUTUBE_ID + r"\]")


def image_marker_for(asset_id: int) -> str:
    return IMAGE_MARKER_TEMPLATE.format(asset_id=asset_id)


def youtube_marker_for(video_id: str) -> str:
    return YOUTUBE_MARKER_TEMPLATE.format(video_id=video_id)


def image_markers_in(body: str) -> list[int]:
    """Every picture marker, in order, including repeats."""
    return [int(m.group(2)) for m in BLOCK_MARKER_RE.finditer(body or "") if m.group(2)]


def images_marker_for(asset_ids: list[int]) -> str:
    return IMAGES_MARKER_TEMPLATE.format(ids=",".join(str(i) for i in asset_ids))


def _ids(group: str) -> tuple[int, ...]:
    return tuple(int(part) for part in group.split(",") if part.strip())


def images_groups_in(body: str) -> list[tuple[int, ...]]:
    """Every `[images:…]` marker, in order, as its tuple of asset ids."""
    return [_ids(m.group(4)) for m in BLOCK_MARKER_RE.finditer(body or "") if m.group(4)]


def placed_picture_ids(body: str) -> list[int]:
    """Every article picture the text places itself, single or in a grid, in
    order and with repeats (the caller reports a repeat, it never hides one)."""
    out: list[int] = []
    for m in BLOCK_MARKER_RE.finditer(body or ""):
        if m.group(2):
            out.append(int(m.group(2)))
        elif m.group(4):
            out.extend(_ids(m.group(4)))
    return out


def youtube_ids_in(body: str) -> list[str]:
    return [m.group(3) for m in BLOCK_MARKER_RE.finditer(body or "") if m.group(3)]


def invalid_youtube_markers(body: str) -> list[str]:
    """Video markers that are not exactly `[youtube:<11-character id>]`."""
    return [
        m.group(0)
        for m in _YOUTUBE_LIKE.finditer(body or "")
        if not _YOUTUBE_VALID.fullmatch(m.group(0))
    ]


def marker_for(item_id: int) -> str:
    """The marker for one piece of material."""
    return GALLERY_MARKER_TEMPLATE.format(item_id=item_id)


@dataclass(frozen=True)
class Section:
    """One run of text, and the gallery that follows it.

    `gallery_item_id` is None for the tail of an article that has no marker
    after it — an outro, or the whole body of an article nobody pulled material
    into. That is an ordinary section, not a defect.
    """

    text: str
    gallery_item_id: int | None
    #: INTERVIEW-1: a single picture (`[image:12]`, a `content_assets` id) or a
    #: YouTube video (`[youtube:<id>]`) closing the section instead of a
    #: gallery. At most one of the three is set.
    image_asset_id: int | None = None
    youtube_id: str | None = None
    #: `[images:1,2,3]`: a grid of the article's own pictures.
    image_ids: tuple[int, ...] | None = None


def markers_in(body: str) -> list[int]:
    """Every marker in the body, in order, INCLUDING repeats.

    Repeats are kept rather than deduplicated because the caller has to be able
    to report them: the same gallery twice in one article is almost certainly a
    copy-paste during the final pass, and answering with a tidy set would hide
    it.
    """
    return [int(m.group(1)) for m in GALLERY_MARKER_RE.finditer(body or "")]


def split_sections(body: str) -> list[Section]:
    """Cut the body at its markers. A marker CLOSES the section before it.

    That reading is the one that matches how the text is written: the paragraph
    describes the afternoon, then the pictures of that afternoon follow. A
    marker at the very start yields a section with empty text and a gallery,
    which is the honest rendering of "pictures first, words after".

    Text is stripped, but a section is never dropped for being empty when it
    carries a gallery — dropping it would silently delete pictures.
    """
    body = body or ""
    sections: list[Section] = []
    cursor = 0
    for match in BLOCK_MARKER_RE.finditer(body):
        gallery, image, video, grid = match.group(1), match.group(2), match.group(3), match.group(4)
        sections.append(
            Section(
                text=body[cursor:match.start()].strip(),
                gallery_item_id=int(gallery) if gallery else None,
                image_asset_id=int(image) if image else None,
                youtube_id=video,
                image_ids=_ids(grid) if grid else None,
            )
        )
        cursor = match.end()
    tail = body[cursor:].strip()
    if tail:
        sections.append(Section(text=tail, gallery_item_id=None))
    # An empty body with no markers is one empty section rather than none, so
    # every caller can assume at least one and none of them has to special-case
    # a zero-length list.
    return sections or [Section(text="", gallery_item_id=None)]


def strip_markers(body: str) -> str:
    """The body as a reader would see it, with the machinery taken out.

    Used where a marker would be noise rather than information — the excerpt
    that goes to WordPress, and any future place that shows a preview of the
    prose. Collapses the blank lines a removed marker leaves behind, so a
    stripped body does not grow a gap at every gallery.
    """
    without = BLOCK_MARKER_RE.sub("", body or "")
    return re.sub(r"\n{3,}", "\n\n", without).strip()
