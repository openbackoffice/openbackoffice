"""Where the composer learns the operator’s writing voice (BLOG-3 Durchspielrunde).

WHY THIS EXISTS, MEASURED RATHER THAN ASSUMED
----------------------------------------------
the operator’s verdict on the first article the ERP generated: *"Es wurde einfach
generisch geschrieben, ich habe nicht das Gefühl, dass mein Schreibstil
verwendet wurde, wie der Bot trainiert wurde."* He was right, and the reason
was not the voice specification — it was the corpus.

**Three measurements settled it, on production, 2026-08-29:**

  1. The bot's `_blog_collect_style_refs` gathers `.md` files from TWO folders
     and sorts them **by file size**, longest first, taking six. Run against the
     real box, the top six are `21348, 19978, 19290, 16996, 16916, 15231` bytes
     and **every one of them is a the operator’s blog article**. The first tenant B file
     appears at rank 12. So the corpus the operator recognises as his voice is his
     2019 personal travel blog — not, as everyone including him assumed, a mix.

  2. The ERP anchored on the eight tenant B articles out of `content_items` —
     precisely the ones the bot never reaches. They are also **flattened**:
     `content_import._strip_markup` collapses every run of whitespace, so all
     eight carry `newlines = 0`. Voice is largely rhythm, and the rhythm was
     gone before the model ever saw it.

  3. One of those eight ("Wind of Change") is itself a bot draft — its front
     matter says `Auto-Draft von the bot`. With BLOG-3 pushing articles to the
     site, that share only grows, and a corpus that increasingly contains the
     model's own output converges on generic by construction.

Generating the same article three ways cost $0.15 and made the difference plain
enough that the operator chose the mix below over both the status quo and a pure
the operator’s blog corpus.

THE MIX, AND WHY IT IS A QUOTA RATHER THAN A SORT
--------------------------------------------------
the operator’s decision: **the operator’s blog as the base, plus what he wrote on the site
himself.** A quota is what makes "plus" true — under the bot's size sort the
site articles lose every time, because a travel essay is simply longer than a
farm update. `VOICE_LIMIT` and `SITE_LIMIT` are the whole mechanism.

⚠️ **Bot-written articles are excluded**, by the marker their own front matter
carries. That is finding (3) above, and it is the one part of this module that
gets more important with time rather than less.

⚠️ **The anchors are GERMAN and the output is English**, deliberately (the operator,
same round): register, sentence rhythm and the first person travel across
languages, and his German long-form is his unfiltered voice while the English
site articles are partly translations. The bot has always worked this way.

WHY FILES AND NOT A TABLE
--------------------------
The corpus already lives on the read-only knowledge mount the ERP has held
since SO-1 — `content_import.read_idea_items` reads from the same place, and
production has both folders visible inside the container. Importing 190 KB of
2019 travel writing into Postgres to read it back would be a migration, a
seeding path and a second copy that can drift, in exchange for nothing: nobody
edits these files, and the site half is refreshed weekly by a host timer
(`the bot-website-ingest.timer`, Sundays 17:00) that this module simply reads
the output of.
"""
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.core.config import settings
from app.services.content_ai import StyleAnchor

logger = logging.getLogger(__name__)

#: How many of each kind. Four and two rather than six of either: the personal
#: long-form carries the voice, the site articles carry the subject matter and
#: the place — the draft written against this mix was the only one of three
#: that named Eskom.
VOICE_LIMIT = 4
SITE_LIMIT = 2

#: Per anchor. The bot's number, kept rather than re-chosen for the reason
#: `content_ai.STYLE_ANCHOR_LIMIT` gives: a corpus of a different size is a
#: different corpus, and this one is what months of calibration ran against.
ANCHOR_CHARS = 2_500

#: What the bot stamps into the front matter of an article it generated.
#: Matching on the excerpt is not elegant, and it is what the data actually
#: carries — there is no "written by" column anywhere in this chain.
#: ID-2: matched without the bot's name, like `content_website.BOT_MARKER`:
#: the name was instance A's, and another installation's bot signs differently.
BOT_MARKER = re.compile(r"auto-draft", re.IGNORECASE)

#: YAML front matter, which every ingested article carries and which is
#: metadata rather than prose. Left in, the model would learn to emit `title:`
#: and `slug:` lines; measured on the box, it is 150-250 bytes of every file.
_FRONT_MATTER = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n", re.DOTALL)

#: Divi shortcodes. ⚠️ The SITE files are not clean prose — they are the
#: WordPress content as ingested, escaped shortcodes and all
#: (`[et\_pb\_section fb\_built=”1″ …]`). Handing those to a model as an example
#: of how somebody writes teaches it to write shortcodes. The the operator’s blog files
#: have none, so this is a no-op there.
_SHORTCODE = re.compile(r"\[/?[a-z_\\]+[^\]]*\]", re.IGNORECASE)


@dataclass(frozen=True)
class Corpus:
    """The anchors, plus an honest account of where they came from.

    ⚠️ **`source` is not decoration.** This module falls back to the database
    when the mount is empty, and a silent fallback is exactly the failure the
    receipt intake taught this project about in Session 15-B: the feature looked
    fine for eleven days while doing nothing. The composer prints this sentence,
    so "the mount is gone" reads as a different state from "it worked".
    """

    anchors: list[StyleAnchor]
    source: str
    #: True when the files were read. False means the caller should fall back.
    from_files: bool = True


def _clean(raw: str) -> str:
    """Front matter and shortcodes out, prose in."""
    text = _FRONT_MATTER.sub("", raw)
    text = _SHORTCODE.sub(" ", text)
    # A shortcode block leaves a run of blank lines behind; collapsing them
    # keeps the paragraph rhythm that is the whole point of using files.
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _pick(folder: Optional[str], limit: int, *, skip_bot: bool) -> list[StyleAnchor]:
    """The `limit` longest readable articles in `folder`, cleaned and clipped.

    Longest first is the bot's rule and the reason is sound: a substantial post
    carries more evidence of a voice than a two-paragraph note. A missing folder
    is "nothing here", not an error — in dev the knowledge mount points at
    `knowledge-test-subset`, where neither of these paths exists.
    """
    if not folder:
        return []
    root = Path(folder)
    if not root.is_dir():
        logger.info("style corpus: no folder at %s", root)
        return []

    picked: list[StyleAnchor] = []
    for path in sorted(root.rglob("*.md"), key=lambda p: p.stat().st_size, reverse=True):
        if len(picked) >= limit:
            break
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:  # noqa: PERF203 - one unreadable file is not fatal
            logger.info("style corpus: cannot read %s (%s)", path, exc)
            continue
        if skip_bot and BOT_MARKER.search(raw[:1_000]):
            # ⚠️ The finding that grows with use: every article BLOG-3 pushes
            # lands here on the next weekly ingest, and a corpus that teaches
            # the model its own output has no floor.
            logger.info("style corpus: skipping bot-written %s", path.name)
            continue
        text = _clean(raw)
        if not text:
            continue
        picked.append(StyleAnchor(title=path.stem, text=text[:ANCHOR_CHARS]))
    return picked


def read(tenant_is_the_catalogue: bool, site_path: Optional[str] = None) -> Corpus:
    """The style corpus for one drafting run.

    ⚠️ **Only for the company the corpus belongs to.** `content_style_*_path`
    are global settings, exactly like `content_wp_url`, and the folders hold
    one person's own writing and one company's published site. Handing those
    to a second company with a different voice would be the same category of
    mistake as pushing its article to the first company's website. The caller
    decides using `content_tenant_key`, the same rule the WordPress push uses.

    `site_path` is the installation's value (services/instance_values.py,
    NI-1); None falls back to `settings`, which is what the tests set.
    """
    if not tenant_is_the_catalogue:
        return Corpus(anchors=[], source="", from_files=False)

    voice = _pick(settings.content_style_voice_path, VOICE_LIMIT, skip_bot=False)
    site = _pick(
        settings.content_style_site_path if site_path is None else site_path,
        SITE_LIMIT,
        skip_bot=True,
    )
    anchors = voice + site
    if not anchors:
        return Corpus(anchors=[], source="", from_files=False)

    parts = []
    if voice:
        parts.append(f"{len(voice)} personal")
        parts.append(f"{len(site)} from the site" if site else "0 from the site")
    else:
        parts.append(f"{len(site)} from the site")
    logger.info(
        "style corpus: %d personal + %d site articles from the knowledge mount",
        len(voice), len(site),
    )
    return Corpus(anchors=anchors, source=", ".join(parts) + " (knowledge mount)")
