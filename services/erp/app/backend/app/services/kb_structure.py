"""
Structure layer over the knowledge base (Session 19).

The corpus belongs to the bot, not to the ERP: `the bot-wiki-compile.py` writes
`wiki/`, `the bot-wiki-link.py` regenerates `wiki/00_Topic_Index.md` and sets the
`[[backlinks]]`. Everything in this module READS that structure. The one thing
the ERP writes goes to `raw/company/erp/` and nowhere else (see kb_export.py).

Three derivations, all pure functions over a relative path or file content:

  topic   the generated topic index first, the folder path second (D102) —
          the index step is switched OFF since 2026-08-13, see
          parse_topic_index() below and TOPIC-INDEX.md §9
  tenant  the folder the file sits in (D103) — the operator’s OneDrive-per-company split
  links   [[Obsidian-style]] wikilinks, resolved to paths, plus backlinks (D106)

Whitelist note: `wiki/00_Topic_Index.md` itself is NOT inside PUBLIC_PREFIXES —
it indexes the whole wiki including private areas. It is read here to LEARN topic
names, but a topic only ever becomes visible through a file that passes the
whitelist (see KnowledgeService._rebuild_structure). A topic whose files are all
private therefore never appears anywhere in the ERP.
"""
import re
from dataclasses import dataclass
from typing import Optional

# The generated index, relative to the KB root.
TOPIC_INDEX_PATH = "wiki/00_Topic_Index.md"

# Shown for files that neither the index nor the folder structure places.
UNCATEGORISED = "Uncategorised"

# Folder written by the ERP itself (kb_export.py). Its folder name is a
# three-letter slug, which would read badly as a topic label.
ERP_EXPORT_FOLDER = "erp"
ERP_EXPORT_TOPIC = "ERP Records"

# Company folders as they exist in OneDrive and therefore in the KB, matched
# against the first path segment. the operator’s idea from the session prompt: the
# source folder IS the company signal.
#
# ID-2: the folder names come from the companies themselves (slug, display
# name, legal name), no longer from a list of instance A's two slugs. A
# company whose folder is spelled some other way lists the spelling under
# `tenants.settings["kb_folder_aliases"]`. This decides which files a user may
# READ (`knowledge._visible`), so the map is built by `tenant_folders` from
# the rows and passed in, never guessed.
KB_FOLDER_ALIASES_SETTINGS_KEY = "kb_folder_aliases"

#: slug -> the compact folder keys that mean this company.
TenantFolders = dict[str, frozenset[str]]


def _compact(text: str) -> str:
    """A folder name reduced to letters and digits: "tenant B (Pty) Ltd",
    "tenant B pty ltd" and "tenant B-pty-ltd" are one key."""
    return re.sub(r"[\W_]+", "", fold_key(text))


def tenant_folders(
    tenants: list[tuple[str, str | None, str | None, list[str] | None]],
) -> TenantFolders:
    """`(slug, display_name, legal_name, extra aliases)` per company -> the map.

    A key two companies would share is dropped for both: a folder that could
    belong to either is treated like a subject folder (visible to both), not
    handed to whichever company came first.
    """
    keys: dict[str, set[str]] = {}
    for slug, display, legal, extra in tenants:
        names = [slug, display or "", legal or "", *(extra or [])]
        keys[slug] = {k for k in (_compact(n) for n in names) if k}
    owners: dict[str, set[str]] = {}
    for slug, ks in keys.items():
        for k in ks:
            owners.setdefault(k, set()).add(slug)
    return {
        slug: frozenset(k for k in ks if len(owners[k]) == 1)
        for slug, ks in keys.items()
    }

_UMLAUTS = str.maketrans({
    "ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss",
    "Ä": "Ae", "Ö": "Oe", "Ü": "Ue",
})

# [[target]] or [[target|label]]
_WIKILINK_RE = re.compile(r"\[\[([^\]\[|]+?)(?:\|([^\]\[]*))?\]\]")

# A topic index entry: "- [[target|label]] — description"
_INDEX_ENTRY_RE = re.compile(r"^\s*[-*]\s*\[\[([^\]\[|]+?)(?:\|([^\]\[]*))?\]\]\s*(.*)$")


def fold_key(text: str) -> str:
    """Normalise a wikilink target or filename stem into a lookup key.

    Separators are interchangeable in this corpus: the same document is written
    `tenant A_PreApp_Meeting_Minutes` in the index and `tenant A PreApp Meeting
    Minutes.md` on disk. Umlauts fold the same way as everywhere else in the
    knowledge service, so "Müller" and "Mueller" stay one key.
    """
    folded = text.translate(_UMLAUTS).lower()
    folded = re.sub(r"[-_\s]+", " ", folded)
    return folded.strip()


def link_stem(target: str) -> str:
    """Last path segment of a wikilink target, without a trailing .md.

    Targets carry an optional area prefix per the corpus conventions in
    `meta/index.md` (`[[meta/reconciliation-notes]]`, `[[raw/the bot-factsheet]]`).
    """
    stem = target.replace("\\", "/").rstrip("/").split("/")[-1].strip()
    if stem.lower().endswith(".md"):
        stem = stem[:-3]
    return stem


def topic_slug(topic: str) -> str:
    """URL-safe key for a topic label; stable across restarts, used in query params."""
    slug = re.sub(r"[^a-z0-9]+", "-", topic.translate(_UMLAUTS).lower())
    return slug.strip("-") or "uncategorised"


def strip_prefix(rel_path: str, prefixes: list[str]) -> str:
    """Drop the whitelist prefix (`wiki/company/`, `raw/company/`) from a path."""
    clean = rel_path.lstrip("/").replace("\\", "/")
    for prefix in prefixes:
        if clean.startswith(prefix):
            return clean[len(prefix):]
    return clean


def derive_tenant(
    rel_path: str, prefixes: list[str], folders: TenantFolders,
) -> Optional[str]:
    """Company slug from the folder, or None when the file sits outside all.

    None is a real answer, not a failure: most of the corpus is filed by subject
    (`Rentals/`, `Vehicles/`, `Property the property/`) and genuinely concerns both
    companies. Callers rank those neutrally rather than hiding them (D103).
    """
    rest = strip_prefix(rel_path, prefixes)
    segments = [s for s in rest.split("/") if s]
    if len(segments) < 2:  # a loose file, not inside any folder
        return None
    head = _compact(segments[0])
    for slug, keys in folders.items():
        if head in keys:
            return slug
    return None


def derive_folder_topic(
    rel_path: str, prefixes: list[str], folders: TenantFolders,
) -> str:
    """Fallback topic: the first folder below the whitelist and the company.

    `tenant A/Town Planning/minutes.md` -> "Town Planning"
    `tenant A/Accounting/Creditors/x.md` -> "Accounting"
    `Rentals/Dumbo/lease.md`               -> "Rentals"
    `loose-file.md`                        -> "Uncategorised"
    """
    rest = strip_prefix(rel_path, prefixes)
    segments = [s for s in rest.split("/") if s]
    if len(segments) < 2:
        return UNCATEGORISED
    if derive_tenant(rel_path, prefixes, folders) is not None:
        segments = segments[1:]
    if len(segments) < 2:
        return UNCATEGORISED
    folder = segments[0]
    if fold_key(folder) == ERP_EXPORT_FOLDER:
        return ERP_EXPORT_TOPIC
    return folder


def extract_wikilinks(content: str) -> list[str]:
    """Raw `[[targets]]` in document order, de-duplicated, self-links included.

    Only the target half is kept — the `|label` is presentation and the ERP
    renders its own label from the file it resolves to.
    """
    seen: set[str] = set()
    targets: list[str] = []
    for match in _WIKILINK_RE.finditer(content):
        target = match.group(1).strip()
        if not target or target in seen:
            continue
        seen.add(target)
        targets.append(target)
    return targets


#: An H1 longer than this is prose, not a title.
_MAX_TITLE_CHARS = 80


def extract_title(content: str) -> Optional[str]:
    """The `# H1` of an article, per the corpus convention in `meta/index.md`.

    Only the first few lines are considered: a `#` deeper in the document is a
    section, not the title, and some generated files open with an HTML comment.

    Returns None for an H1 that is not a title. Found by looking at the real
    corpus rather than by guessing: the bulk of `raw/company/` are converted
    PDFs and spreadsheets whose first line is the SOURCE PATH
    ("# Project OpenBackoffice / tenant A/Accounting/Creditors/x.xlsx"). Taking
    that literally filled the file list with near-identical 90-character paths
    where the old filename-derived title read fine. A slash or an essay is the
    tell; hand-written wiki articles have neither.
    """
    for line in content.split("\n", 6)[:6]:
        stripped = line.strip()
        if not stripped.startswith("# "):
            continue
        title = stripped[2:].strip()
        if not title or len(title) > _MAX_TITLE_CHARS:
            return None
        if "/" in title or "\\" in title:
            return None
        return title
    return None


@dataclass(frozen=True)
class TopicRef:
    """One curated entry from the generated topic index."""
    topic: str
    subtopic: Optional[str]
    description: Optional[str]


def parse_topic_index(content: str) -> dict[str, TopicRef]:
    """Parse `00_Topic_Index.md` into {folded target -> TopicRef}.

    ⚠️ TWO THINGS TO KNOW BEFORE CHANGING ANYTHING HERE.

    (1) THE ERP HAS NOT CONSUMED THIS SINCE 2026-08-13. `KB_TOPIC_INDEX_ENABLED`
    defaults to False, so `knowledge._read_topic_index()` returns {} without
    ever calling this function. The decision, the measurements behind it and
    what it does and does not change are in `contrib/the bot/TOPIC-INDEX.md` §9.
    The parser is kept whole on purpose — a switched-off consumer has to stay a
    switchable one — but a change here has no effect on the running ERP today.

    (2) THE FORMAT IS A CONTRACT WITH A PROGRAM THIS REPO DOES NOT OWN.
    `the bot-wiki-link.py` on the the production box has an LLM regenerate the file
    every night, so the shape below is what the ERP asks of a generator it
    cannot test. It is written out rule by rule in TOPIC-INDEX.md §6, including
    what each violation costs — and it HAS been violated in the wild: on
    2026-07-13 the model emitted every topic as `###` instead of `##`, and this
    parser returned zero entries for a file that read perfectly to a human
    (§5). Read §6 before touching `_INDEX_ENTRY_RE` or the heading rules.
    A format change also has to reach `knowledge-test-subset/wiki/00_Topic_Index.md`,
    the dev copy of this file (known-context.md:785).

    Shape written by `the bot-wiki-link.py`:

        ## 🏠 Property & Real Estate
        - [[the property a place|the property a place]] — Zentrales Grundstück ...
        ### Town Planning & Rezoning
        - [[tenant A_PreApp_Meeting_Minutes|Pre-App Minutes]] — Protokoll ...

    H2 is the topic, H3 a subtopic under it. Entries before the first H2 (the
    intro paragraph) are ignored. The leading emoji is dropped: it is decoration
    in a Markdown file but noise in a filter chip.
    """
    topics: dict[str, TopicRef] = {}
    topic: Optional[str] = None
    subtopic: Optional[str] = None
    for line in content.split("\n"):
        stripped = line.strip()
        if stripped.startswith("### "):
            subtopic = _clean_heading(stripped[4:])
            continue
        if stripped.startswith("## "):
            topic = _clean_heading(stripped[3:])
            subtopic = None
            continue
        if stripped.startswith("# "):  # document title
            topic = None
            subtopic = None
            continue
        if topic is None:
            continue
        match = _INDEX_ENTRY_RE.match(line)
        if not match:
            continue
        target = match.group(1).strip()
        description = _clean_description(match.group(3))
        key = fold_key(link_stem(target))
        if not key or key in topics:  # first mention wins; the index repeats files
            continue
        topics[key] = TopicRef(topic=topic, subtopic=subtopic, description=description)
    return topics


def _clean_heading(raw: str) -> str:
    """Drop leading emoji/punctuation and trailing '#' from a Markdown heading."""
    text = raw.strip().rstrip("#").strip()
    return re.sub(r"^[^\w(\[]+", "", text).strip()


def _clean_description(raw: str) -> Optional[str]:
    """The prose after an index entry, with its leading dash separator removed."""
    text = raw.strip()
    text = re.sub(r"^[—–-]\s*", "", text).strip()
    return text or None
