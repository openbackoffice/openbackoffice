"""
Knowledge-Base service — read-only access to ~/knowledge on the production box.

CRITICAL: Only files under PUBLIC_PREFIXES are accessible.
Any path outside this whitelist is rejected, including topics/ (private the bot KB).
New the bot topics are automatically blocked without code changes.

Performance (Optimierungsrunde Knowledge, 2026-07-14): the KB lives on a
read-only mount (a Windows Docker bind-mount in dev, local SSD on the the production box
in prod). Reading every .md file on every search/auto-match froze the whole app,
because the reads are blocking and used to run on the async event loop. Two fixes
here: (1) an in-memory content index keyed by (mtime, size) so a file is only
re-read when it actually changes, and (2) the API layer runs these calls in a
threadpool (see api/v1/kb.py) so disk I/O never blocks other requests. The index
is warmed once at startup.

Structure (Session 19): every indexed file also carries a topic, a company and
its outgoing wikilinks. The derivations live in kb_structure.py; this file owns
the cache they hang off and the resolution that needs all files at once
(wikilink target -> path, and the backlink map). Manual topic assignments come
from the database and are pushed in via apply_overrides() — the service itself
stays free of DB access so it can keep running in a threadpool.
"""
import logging
import re
import threading
import time
from pathlib import Path
from typing import Optional

from pydantic import BaseModel

from app.core.freemail import is_freemail_domain
from app.core.config import settings
from app.services import kb_passages
from app.services import kb_structure as structure

# This module used to import `logging` not at all (Session TI-A). Three
# different states — index missing, index empty, index in an unreadable format —
# all produced the same silence, and after the decision in TOPIC-INDEX.md §9 a
# fourth one ("switched off on purpose") joined them. Two lines fix that: what
# the index build did, and every file it had to skip. Nothing else logs here;
# the hot paths run in a threadpool on every search.
logger = logging.getLogger(__name__)

# Hard whitelist — only company-facing knowledge is exposed to the ERP
PUBLIC_PREFIXES = [
    "raw/company/",
    "wiki/company/",
]

# Folder-name segments that hint at the counterparty relationship — mirrors
# the real OneDrive/Accounting layout (Creditors = we owe them = supplier,
# Debtors = they owe us = customer).
_RELATION_HINT_SEGMENTS = {
    "creditor": "supplier",
    "creditors": "supplier",
    "debtor": "customer",
    "debtors": "customer",
}

# Expand German umlauts to their ASCII digraph form so "Müller" and "Mueller"
# match each other regardless of which spelling appears in the CRM vs. the KB.
_UMLAUT_TRANSLATION = str.maketrans({
    "ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss",
    "Ä": "Ae", "Ö": "Oe", "Ü": "Ue",
})


def _fold(text: str) -> str:
    """Lowercase + umlaut-expand for fuzzy, accent-insensitive matching."""
    return text.translate(_UMLAUT_TRANSLATION).lower()


# Domains that identify a MAILBOX PROVIDER rather than an organisation
# (Session 24-PRE-2). `auto_match` treats an email domain as a second name for
# the counterparty — right for `tenant-b.example`, wrong for `gmail.com`, where it
# would hand every contact with a Gmail address the same pile of documents:
# every file that happens to contain any Gmail address at all, most of them
# belonging to somebody else entirely.
#
# The failure is quiet in both directions, which is why it survived: the
# auto-match panel simply looks busy, and nobody reads a long list of
# suggestions closely enough to notice that half of them are strangers'.
#
# The name match is untouched. This only stops the DOMAIN half from firing on a
# domain that names no one.
# The list itself lives in core/freemail.py (NI-4: one list for the app).


def _relation_hint(rel_path: str) -> Optional[str]:
    """Guess supplier/customer from Creditors/Debtors path segments, if present."""
    segments = rel_path.lower().replace("\\", "/").split("/")
    for segment in segments:
        if segment in _RELATION_HINT_SEGMENTS:
            return _RELATION_HINT_SEGMENTS[segment]
    return None


class LinkRef(BaseModel):
    """A resolved [[wikilink]] — or an unresolved one, which is also a fact."""
    target: str
    path: Optional[str] = None
    title: Optional[str] = None


class SearchHit(BaseModel):
    path: str
    title: str
    snippet: str
    score: float = 1.0
    relation_hint: Optional[str] = None  # 'supplier' | 'customer' | None
    topic: str = structure.UNCATEGORISED
    topic_slug: str = "uncategorised"
    subtopic: Optional[str] = None
    tenant: Optional[str] = None  # tenants.name, or None when not company-filed


class FileRef(BaseModel):
    path: str
    title: str
    size_bytes: int
    relation_hint: Optional[str] = None  # 'supplier' | 'customer' | None
    topic: str = structure.UNCATEGORISED
    topic_slug: str = "uncategorised"
    subtopic: Optional[str] = None
    tenant: Optional[str] = None


class TopicRef(BaseModel):
    topic: str
    slug: str
    file_count: int
    tenants: list[str] = []
    curated: bool = False  # came from the generated topic index, not from a folder


class BranchRef(BaseModel):
    """A pinnable subtree of the knowledge base (Session 22-C, D146).

    Two kinds behind one shape so the picker renders one list per tab and the
    resource endpoint validates one selector:

      kind='folder'  value is the whitelisted path prefix
      kind='topic'   value is the topic slug
    """

    kind: str
    #: What goes into `channel_resources.ref` after the `"<kind>:"` prefix.
    value: str
    #: Leaf name for a folder, topic label for a topic.
    label: str
    #: Human-readable location: the path without the whitelist prefix.
    path: str
    file_count: int
    tenants: list[str] = []
    curated: bool = False
    #: Nesting level below the company folder; 0 for a top-level one. Purely for
    #: rendering — a flat list of 52 folders is a list, a tree is a tree.
    depth: int = 0


class FolderRef(BaseModel):
    """One node of the folder tree the READER navigates (Session KB-N).

    Deliberately NOT a BranchRef, and the difference is the whole reason this
    model exists: `BranchRef.value` is what goes into `channel_resources.ref`
    and therefore carries the whitelist prefix, while `path` here is the
    STRIPPED path, so `raw/company/X` and `wiki/company/X` merge into one node.

    A BranchRef carrying a stripped path would be a pin value that fails
    `_is_allowed()` inside `branch_files()` and returns `[]` without raising —
    a break that leaves every row in the table intact and every screen quiet.
    """

    #: Stripped of the whitelist prefix, e.g. "tenant A/Accounting/Creditors".
    #: The empty string is the "Not in a folder" node.
    path: str
    #: Last segment — or ERP_EXPORT_TOPIC for the export folder at depth 0.
    label: str
    #: Segments minus one; 0 for a top-level folder.
    depth: int
    #: Recursive: every file below this node, sub-folders included.
    file_count: int
    #: There are files deeper than the tree goes. They are counted above and
    #: stay reachable through the filter, but no node represents them.
    has_more: bool = False


def _kb_root() -> Path:
    return Path(settings.knowledge_base_path)


def _is_allowed(path: str) -> bool:
    """Return True only if path is within the public whitelist."""
    clean = path.lstrip("/").replace("\\", "/")
    return any(clean.startswith(prefix) for prefix in PUBLIC_PREFIXES)


def _path_title(path: str) -> str:
    """Extract a human-readable title from a file path."""
    stem = Path(path).stem
    return stem.replace("-", " ").replace("_", " ").title()


class _CacheEntry:
    """One indexed KB file with everything the matchers need precomputed."""
    __slots__ = (
        "path", "title", "size_bytes", "mtime", "content",
        "content_lower", "content_folded", "path_lower", "stem_folded",
        "relation_hint", "stem_key", "tenant", "folder_topic", "link_targets",
        "topic", "subtopic", "curated",
    )

    def __init__(self, path: str, size_bytes: int, mtime: float, content: str):
        self.path = path
        self.size_bytes = size_bytes
        self.mtime = mtime
        self.content = content
        self.content_lower = content.lower()
        self.content_folded = _fold(content)
        self.path_lower = path.lower()
        self.stem_folded = _fold(Path(path).stem)
        self.relation_hint = _relation_hint(path)
        # The article's own H1 beats a prettified filename (corpus convention).
        self.title = structure.extract_title(content) or _path_title(path)
        self.stem_key = structure.fold_key(Path(path).stem)
        self.tenant = structure.derive_tenant(path, PUBLIC_PREFIXES, _tenant_folders)
        self.folder_topic = structure.derive_folder_topic(path, PUBLIC_PREFIXES, _tenant_folders)
        self.link_targets = structure.extract_wikilinks(content)
        # Filled by _rebuild_structure — they need every file, not just this one.
        self.topic = self.folder_topic
        self.subtopic: Optional[str] = None
        self.curated = False

    def to_fileref(self) -> FileRef:
        return FileRef(
            path=self.path,
            title=self.title,
            size_bytes=self.size_bytes,
            relation_hint=self.relation_hint,
            topic=self.topic,
            topic_slug=structure.topic_slug(self.topic),
            subtopic=self.subtopic,
            tenant=self.tenant,
        )


# Module-level content index, guarded by a lock because FastAPI runs the
# service in a threadpool (multiple requests can refresh concurrently).
_index: dict[str, _CacheEntry] = {}
_index_lock = threading.Lock()
_index_root: str = ""       # KB root the current index was built against
_index_built_at: float = 0.0  # time.monotonic() of the last full scan

# Structure derived from the whole index at once (Session 19).
_by_stem: dict[str, str] = {}          # folded filename stem -> path
_backlinks: dict[str, list[str]] = {}  # path -> paths that link TO it
_overrides: dict[str, str] = {}        # path -> manually assigned topic (from DB)
#: ID-2: slug -> folder keys, built from the tenant rows by kb_structure.tenant_folders
#: and pushed in by `apply_tenant_folders` before every tenant-filtered read.
#: Empty until the first push. That is safe because every tenant-FILTERED read
#: gets its `allowed_tenants` from `kb.tenant_context`, which pushes first.
_tenant_folders: structure.TenantFolders = {}

# How long the index is trusted before a re-scan. The directory walk + stat of
# every file is the real cost on the (Windows) dev bind-mount (~5s for 600
# files), so we do it at most once per window and serve everything else from
# memory. KB syncs from the bot are daily, so this staleness is invisible in
# practice; in dev the test subset is static. Keyed by root path so a config
# change (or a test's temp KB) always forces a fresh scan.
_INDEX_TTL_SECONDS = 60.0

# Paths whose content could not be decoded, keyed to the (mtime, size) that
# failed. Purely so the warning below fires on the EVENT and not once per TTL
# window forever after — a warning repeated 1'440 times a day is a second kind
# of silence. An entry disappears when the file is fixed, deleted, or the
# process restarts, so a recurrence is reported again.
_undecodable: dict[str, tuple[float, int]] = {}

# Root the "index built" line was last emitted for. One line per KB root per
# process: enough to answer "what is this module doing" from `docker logs`,
# little enough that the 60-second rescan does not write anything.
_logged_root: str = ""


def _read_topic_index(root: Path) -> dict[str, structure.TopicRef]:
    """Parse the generated topic index, or return {} when it is not consumed.

    SWITCHED OFF since 2026-08-13 (Session TI-A), `KB_TOPIC_INDEX_ENABLED`
    defaults to False. Reasoning, measurements and the full cascade are in
    `contrib/the bot/TOPIC-INDEX.md` §9 — in short: the folder fallback below
    this step in the chain already covers 100 % of the corpus and is stable,
    while the index re-rolled ~40 % of its assignments every night for the
    6.5 % it did cover. Please read §9 before investigating this again.

    Nothing is torn down. the bot keeps generating the file, the format
    contract in §6 still holds, `parse_topic_index()` is untouched, and setting
    the flag brings the step back with no migration.

    When consumed, it is read directly rather than through read_file(): the
    index lives at `wiki/00_Topic_Index.md`, one level ABOVE the whitelist,
    because it also indexes private areas. Reading it here is safe — a topic
    only becomes visible through a whitelisted file that carries it (see
    _rebuild_structure), so private topic names never reach a response.
    """
    if not settings.kb_topic_index_enabled:
        return {}
    index_file = root / structure.TOPIC_INDEX_PATH
    try:
        return structure.parse_topic_index(index_file.read_text(encoding="utf-8"))
    except OSError:
        return {}
    except ValueError as exc:
        # UnicodeDecodeError is a ValueError, NOT an OSError. Before Session
        # TI-A it propagated through _rebuild_structure and _refresh_index and
        # took the ENTIRE KB listing down — not just the topics. Same fix as in
        # _refresh_index below; see the comment there for the likelier case.
        logger.warning(
            "KB: topic index %s is not decodable, ignoring it (%s)",
            structure.TOPIC_INDEX_PATH, exc,
        )
        return {}


def _rebuild_structure(root: Path) -> None:
    """Recompute stem resolution, topics and backlinks. Caller holds the lock."""
    global _by_stem, _backlinks
    topic_index = _read_topic_index(root)

    # Stem -> path. Sorted so a duplicate stem resolves deterministically
    # (this corpus has several, e.g. three "Shareholder Agreement_V*" files).
    by_stem: dict[str, str] = {}
    for path in sorted(_index):
        by_stem.setdefault(_index[path].stem_key, path)

    for entry in _index.values():
        curated = topic_index.get(entry.stem_key)
        override = _overrides.get(entry.path)
        if override:
            entry.topic = override
            entry.subtopic = None
            entry.curated = False
        elif curated:
            entry.topic = curated.topic
            entry.subtopic = curated.subtopic
            entry.curated = True
        else:
            entry.topic = entry.folder_topic
            entry.subtopic = None
            entry.curated = False

    backlinks: dict[str, list[str]] = {}
    for entry in _index.values():
        for target in entry.link_targets:
            resolved = by_stem.get(structure.fold_key(structure.link_stem(target)))
            if resolved and resolved != entry.path:
                backlinks.setdefault(resolved, []).append(entry.path)
    for paths in backlinks.values():
        paths.sort()

    _by_stem = by_stem
    _backlinks = backlinks


def _refresh_index(force: bool = False) -> list[_CacheEntry]:
    """
    Bring the in-memory index in sync with the KB mount and return all entries.

    Within the TTL window the cached index is returned untouched (no disk I/O).
    On a (re)scan, enumerates + stats every whitelisted .md but only re-reads a
    file's content when its mtime/size changed. Deleted files are dropped.
    Returns [] when the mount is absent.
    """
    global _index_root, _index_built_at, _logged_root
    root = _kb_root()
    root_str = str(root)
    with _index_lock:
        now = time.monotonic()
        fresh = _index and _index_root == root_str and (now - _index_built_at) < _INDEX_TTL_SECONDS
        if not force and fresh:
            return list(_index.values())
        _index_root = root_str
        _index_built_at = now
        if not root.exists():
            _index.clear()
            _rebuild_structure(root)
            return []
        seen: set[str] = set()
        for prefix in PUBLIC_PREFIXES:
            prefix_path = root / prefix
            if not prefix_path.exists():
                continue
            for fpath in prefix_path.rglob("*.md"):
                rel = str(fpath.relative_to(root)).replace("\\", "/")
                try:
                    st = fpath.stat()
                except OSError:
                    continue
                seen.add(rel)
                cached = _index.get(rel)
                if cached and cached.mtime == st.st_mtime and cached.size_bytes == st.st_size:
                    continue
                try:
                    content = fpath.read_text(encoding="utf-8")
                except OSError:
                    continue
                except ValueError as exc:
                    # UnicodeDecodeError subclasses ValueError, not OSError, so
                    # the clause above never caught it: ONE file anywhere under
                    # raw/company/ that is not valid UTF-8 used to abort the
                    # whole scan and empty the KB for every caller. The likely
                    # source is not exotic — it is the PDF/spreadsheet
                    # conversions the compile run writes into the corpus.
                    # Skipping the file keeps the other 2'135 visible; the
                    # warning is what keeps the skip from being invisible.
                    fingerprint = (st.st_mtime, st.st_size)
                    if _undecodable.get(rel) != fingerprint:
                        _undecodable[rel] = fingerprint
                        logger.warning(
                            "KB: skipping %s — content is not valid UTF-8 (%s)", rel, exc
                        )
                    continue
                _undecodable.pop(rel, None)
                _index[rel] = _CacheEntry(rel, st.st_size, st.st_mtime, content)
        for gone in set(_index) - seen:
            del _index[gone]
        for gone in set(_undecodable) - seen:
            del _undecodable[gone]
        # Cheap relative to the scan above, and it has to run on every pass
        # anyway: one new file can change the topic and backlinks of others.
        _rebuild_structure(root)
        if _logged_root != root_str:
            _logged_root = root_str
            logger.info(
                "KB index built: %d files, %d skipped as undecodable, "
                "topic index %s, root=%s",
                len(_index),
                len(_undecodable),
                "CONSUMED" if settings.kb_topic_index_enabled else "NOT consumed",
                root_str,
            )
        return list(_index.values())


def _visible(entry: _CacheEntry, allowed_tenants: Optional[frozenset[str]]) -> bool:
    """Rights axis, NOT the active-company axis (see CLAUDE.md section 4).

    A file filed under a company the user may not hold is dropped. A file with
    no company (most of the corpus) is shared knowledge and stays visible —
    hiding it would empty the KB for everyone. The active company only affects
    ORDER, never visibility: that is D103, and it is a different question from
    this one.
    """
    if allowed_tenants is None or entry.tenant is None:
        return True
    return entry.tenant in allowed_tenants


def _rank(entry: _CacheEntry, active_tenant: Optional[str]) -> int:
    """0 = the company you are working in, 1 = shared, 2 = the other company."""
    if active_tenant and entry.tenant == active_tenant:
        return 0
    return 1 if entry.tenant is None else 2


def _folder_prefix(folder: Optional[str]) -> str:
    """A `folder=` query value turned into the path prefix to match on.

    Returns "" for "no filter" — and that is the important case, because an
    empty value is an ordinary thing for a URL to carry (`?folder=` is how the
    UI clears it). Without this, the empty string would match nothing and the
    screen would show a silent empty list where it should show everything.

    A whitelist prefix is accepted and removed: `folder:raw/company/Rentals` is
    the exact spelling that sits in `channel_resources.ref`, so that value WILL
    get copied into a URL sooner or later and has to keep working.

    The trailing slash is not cosmetic — it is what stops `Rentals` from
    swallowing a sibling called `Rentals Archive`.
    """
    cleaned = (folder or "").strip().strip("/")
    if not cleaned:
        return ""
    stripped = structure.strip_prefix(cleaned + "/", PUBLIC_PREFIXES).strip("/")
    return stripped + "/" if stripped else ""


def _under_folder(entry: _CacheEntry, prefix: str) -> bool:
    """Is this file inside `prefix` or in any folder below it?

    Recursive on purpose: the number on a tree node counts the whole subtree, so
    the filter has to SELECT the whole subtree or the two disagree — and the two
    agreeing is the entire claim this feature makes.
    """
    return structure.strip_prefix(entry.path, PUBLIC_PREFIXES).startswith(prefix)


class KnowledgeService:
    def is_connected(self) -> bool:
        """Whether the KB mount is present at all — distinct from 'no results found'."""
        return _kb_root().exists()

    def warm(self) -> int:
        """Populate the content index ahead of the first request. Returns file count."""
        return len(_refresh_index(force=True))

    def apply_overrides(self, mapping: dict[str, str]) -> None:
        """Push the manual topic assignments (D102) in from the database.

        Called by the API before serving a listing. A no-op when nothing changed,
        so the common request pays one dict comparison and no re-derivation.
        """
        global _overrides
        with _index_lock:
            if mapping == _overrides:
                return
            _overrides = dict(mapping)
            _rebuild_structure(_kb_root())

    def apply_tenant_folders(self, folders: structure.TenantFolders) -> None:
        """Push which folder means which company (ID-2), from the tenant rows.

        Called by `kb.tenant_context` before it hands out `allowed_tenants`, so
        no filtered read sees an entry derived from an older map. A no-op when
        nothing changed; otherwise every entry is re-derived under the lock.
        """
        global _tenant_folders
        with _index_lock:
            if folders == _tenant_folders:
                return
            _tenant_folders = dict(folders)
            for entry in _index.values():
                entry.tenant = structure.derive_tenant(
                    entry.path, PUBLIC_PREFIXES, _tenant_folders,
                )
                # The fallback topic skips the company folder, so it moves too.
                entry.folder_topic = structure.derive_folder_topic(
                    entry.path, PUBLIC_PREFIXES, _tenant_folders,
                )
            if _index:
                _rebuild_structure(_kb_root())

    def topics(
        self,
        *,
        allowed_tenants: Optional[frozenset[str]] = None,
    ) -> list[TopicRef]:
        """Every topic that has at least one visible file, with its counts."""
        entries = [e for e in _refresh_index() if _visible(e, allowed_tenants)]
        buckets: dict[str, list[_CacheEntry]] = {}
        for entry in entries:
            buckets.setdefault(entry.topic, []).append(entry)
        topics = [
            TopicRef(
                topic=topic,
                slug=structure.topic_slug(topic),
                file_count=len(group),
                tenants=sorted({e.tenant for e in group if e.tenant}),
                curated=any(e.curated for e in group),
            )
            for topic, group in buckets.items()
        ]
        # Alphabetical, with the catch-all pinned last so it never heads the list.
        topics.sort(key=lambda t: (t.topic == structure.UNCATEGORISED, t.topic.lower()))
        return topics

    def list_files(
        self,
        tenant: Optional[str] = None,
        query: Optional[str] = None,
        *,
        topic: Optional[str] = None,
        folder: Optional[str] = None,
        allowed_tenants: Optional[frozenset[str]] = None,
        active_tenant: Optional[str] = None,
    ) -> list[FileRef]:
        """List whitelisted KB files, optionally filtered by name, topic, folder,
        company.

        `folder` is keyword-only because `kb.py` passes tenant and query
        positionally; a new positional here would silently become the query.
        """
        prefix = _folder_prefix(folder)
        entries = _refresh_index()
        results = [
            e for e in entries
            if _visible(e, allowed_tenants)
            and (not query or query.lower() in e.path_lower or query.lower() in e.title.lower())
            and (not topic or structure.topic_slug(e.topic) == topic)
            and (not prefix or _under_folder(e, prefix))
            and (not tenant or e.tenant == tenant)
        ]
        results.sort(key=lambda e: (_rank(e, active_tenant), e.path))
        return [e.to_fileref() for e in results]

    def folder_tree(
        self,
        *,
        tenant: Optional[str] = None,
        allowed_tenants: Optional[frozenset[str]] = None,
        max_depth: int = 4,
    ) -> list[FolderRef]:
        """The folder structure as a reader navigates it (Session KB-N).

        Sits next to `folder_branches()` above rather than replacing it, and the
        three differences are the point, not an accident of two authors:

          path       keyed on the STRIPPED path, so `raw/company/X` and
                     `wiki/company/X` are ONE node. The picker cannot do that:
                     its value has to be a pinnable, whitelisted path.
          max_depth  counts levels BELOW the whitelist prefix, so `depth` runs
                     0…max_depth. `folder_branches` counts the same parameter
                     over the full path (`max_depth + 2`, see there) and reaches
                     one level LESS deep at the same number. Do not "unify"
                     them — they measure different things.
          tenant     a tree standing next to a company filter has to answer the
                     same question as the list on its other side.

        ⚠️ With `tenant` set, every file carrying no company folder drops out
        (`derive_tenant` returns None for most of the corpus — `Rentals/`,
        `Vehicles/`, `Property the property/`), so the tree shrinks to a single
        company root. That is exactly what `list_files` does one condition
        apart, and a tree disagreeing with the list beside it would be worse
        than a small tree.

        The count is recursive, like the picker's — it has to be, or the number
        on the node would mean something different from the number the `folder=`
        filter produces.
        """
        entries = [
            e for e in _refresh_index()
            if _visible(e, allowed_tenants) and (not tenant or e.tenant == tenant)
        ]
        counts: dict[str, int] = {}
        deeper: set[str] = set()
        loose = 0
        for entry in entries:
            rel = structure.strip_prefix(entry.path, PUBLIC_PREFIXES)
            segments = [s for s in rel.split("/") if s][:-1]  # drop the filename
            if not segments:
                loose += 1
                continue
            for depth in range(1, min(len(segments), max_depth + 1) + 1):
                folder = "/".join(segments[:depth])
                counts[folder] = counts.get(folder, 0) + 1
            # Measured on the UNCUT segment list: the nodes below the limit are
            # never built, so nothing else could tell the last one it is not a
            # leaf. Without the flag it looks like one, and looking like a leaf
            # is a claim that there is nothing further down.
            if len(segments) > max_depth + 1:
                deeper.add("/".join(segments[: max_depth + 1]))

        nodes = [
            FolderRef(
                path=path,
                # The ERP's own export folder is a three-letter slug that reads
                # badly as a label (kb_structure.ERP_EXPORT_FOLDER). Renamed
                # only at depth 0, mirroring `derive_folder_topic`, which
                # applies the same special case to the first level only —
                # otherwise a `tenant A/Accounting/erp` would be renamed too.
                # `path` stays raw: it is what the filter matches on.
                label=(
                    structure.ERP_EXPORT_TOPIC
                    if "/" not in path
                    and structure.fold_key(path) == structure.ERP_EXPORT_FOLDER
                    else path.split("/")[-1]
                ),
                depth=path.count("/"),
                file_count=count,
                has_more=path in deeper,
            )
            for path, count in counts.items()
        ]
        # 🔴 Sort by the SEGMENT LIST, never by the path string. "/" is 0x2F,
        # while " " (0x20), "+" (0x2B) and "-" (0x2D) all sort below it — so a
        # plain string sort drops a sibling `Accounting - alt` BETWEEN
        # `Accounting` and `Accounting/Creditors`, and a renderer that indents
        # by `depth` then hangs the children under the wrong neighbour. Silent,
        # and only for certain names.
        nodes.sort(key=lambda n: n.path.split("/"))
        if loose:
            # Appended AFTER the sort: `"".split("/") == [""]` would otherwise
            # sort ahead of everything. Without this node the top-level counts
            # add up to less than the "All files" line right above them — on the
            # first card the reader sees.
            nodes.append(FolderRef(
                path="", label="Not in a folder", depth=0, file_count=loose,
            ))
        # Deliberately NOT ranked by the active company the way every listing is
        # (_rank, D103): a tree whose order changes with the account is not a
        # folder tree.
        return nodes

    def folder_branches(
        self,
        *,
        allowed_tenants: Optional[frozenset[str]] = None,
        max_depth: int = 4,
    ) -> list[BranchRef]:
        """Every folder that could be pinned, with the file count BELOW it.

        Session 22-C (D146). the operator’s sentence is the requirement: "was im
        onedrive als ordner ist, ist als zweig im knowledge base" — the sync
        preserves the folder, so pinning `…/Accounting` has to mean the whole
        subtree, sub-folders included. The count is therefore recursive, which
        is also what makes it an honest number in the picker: it is exactly what
        will be indexed.

        Depth-limited because the corpus goes deep in places (`Accounting/
        Creditors/Invoices/2026/…`) and a picker listing every leaf is a file
        list wearing a folder's clothes.
        """
        entries = [e for e in _refresh_index() if _visible(e, allowed_tenants)]
        counts: dict[str, int] = {}
        tenants: dict[str, set[str]] = {}
        roots = {p.rstrip("/") for p in PUBLIC_PREFIXES}
        for entry in entries:
            segments = entry.path.split("/")[:-1]  # drop the filename
            for depth in range(1, min(len(segments), max_depth + 2) + 1):
                folder = "/".join(segments[:depth])
                if not _is_allowed(folder + "/"):
                    continue
                # The whitelist roots themselves are not pinnable choices: their
                # leaf name is "company", which says nothing, and pinning one
                # means "the entire corpus" — a decision nobody makes from a
                # picker row. the operator’s walkthrough found the list hard to read,
                # and these sat at the top of it.
                if folder in roots:
                    continue
                counts[folder] = counts.get(folder, 0) + 1
                if entry.tenant:
                    tenants.setdefault(folder, set()).add(entry.tenant)
        branches = [
            BranchRef(
                kind="folder",
                value=folder,
                label=folder.split("/")[-1],
                path=structure.strip_prefix(folder, PUBLIC_PREFIXES),
                file_count=count,
                tenants=sorted(tenants.get(folder, ())),
                # Depth WITHIN the company, so the picker can indent a real tree
                # instead of showing 52 equal-looking rows.
                depth=max(len(structure.strip_prefix(folder, PUBLIC_PREFIXES).split("/")) - 1, 0),
            )
            for folder, count in counts.items()
        ]
        branches.sort(key=lambda b: b.value)
        return branches

    def topic_branches(
        self,
        *,
        allowed_tenants: Optional[frozenset[str]] = None,
    ) -> list[BranchRef]:
        """The same topics `/knowledge` shows, as pinnable branches."""
        return [
            BranchRef(
                kind="topic",
                value=topic.slug,
                label=topic.topic,
                path=topic.topic,
                file_count=topic.file_count,
                tenants=topic.tenants,
                curated=topic.curated,
            )
            for topic in self.topics(allowed_tenants=allowed_tenants)
        ]

    def branch_files(self, kind: str, value: str) -> list[FileRef]:
        """Every file inside a branch, with no rights filter.

        **Deliberately unfiltered, and this is the one place that needs saying
        out loud.** Indexing runs for the CHANNEL, not for a reader: a pin makes
        the branch part of the channel for everyone in it (D148, the same trade
        the whitelist-checked single-file pin has made since 22-A). Filtering
        here by whoever happened to trigger the pass would make a channel's
        answers depend on which colleague asked the last question, which is a
        worse property than the one it would be trying to fix.

        The rights check that does apply happens where the branch is CHOSEN —
        the picker only offers branches the user can see.
        """
        if kind == "folder":
            prefix = value.rstrip("/") + "/"
            if not _is_allowed(prefix):
                return []
            entries = [e for e in _refresh_index() if e.path.startswith(prefix)]
        elif kind == "topic":
            entries = [
                e for e in _refresh_index() if structure.topic_slug(e.topic) == value
            ]
        else:
            return []
        entries.sort(key=lambda e: e.path)
        return [e.to_fileref() for e in entries]

    def file_stats(self, path: str) -> Optional[tuple[float, int, str]]:
        """(mtime, size, title) of one indexed file, or None if it is gone.

        The freshness signal for the chunk index. Served from the same in-memory
        entry the listing uses, so checking a pinned branch for changes costs no
        disk I/O inside the TTL window.
        """
        for entry in _refresh_index():
            if entry.path == path:
                return entry.mtime, entry.size_bytes, entry.title
        return None

    def is_allowed_path(self, path: str) -> bool:
        """Is this path inside the published whitelist?

        Public since Session 22-A: pinning a KB file to a channel has to be
        checked against the SAME whitelist the knowledge module serves from, or
        the resource endpoint becomes a way to name any path on the host. One
        rule, two callers — not a second copy of the prefix list.
        """
        return _is_allowed(path)

    def passages(
        self,
        q: str,
        about: str = "",
        *,
        path: Optional[str] = None,
        allowed_tenants: Optional[frozenset[str]] = None,
        active_tenant: Optional[str] = None,
    ) -> list[kb_passages.Passage]:
        """The parts of the documents that answer `q`, best first (LEARN-1).

        With `path`, from that one document: a question whose words stand
        nowhere in it gets its beginning, because the caller already knows this
        is the right file. FileNotFoundError when it is not there or belongs to
        a company the reader does not hold, which look the same from outside.
        """
        entries = [e for e in _refresh_index() if _visible(e, allowed_tenants)]
        if path is None:
            return kb_passages.rank_passages(
                entries, q, about, first={e.path: _rank(e, active_tenant) for e in entries})
        one = [e for e in entries if e.path == path]
        if not one:
            raise FileNotFoundError(f"KB file not found: {path}")
        return kb_passages.from_document(one[0], q, about)

    def read_file(self, path: str) -> str:
        """Read a KB file. Raises ValueError if path is not in whitelist."""
        if not _is_allowed(path):
            raise ValueError(f"Access denied: {path!r} is outside the public knowledge whitelist")
        full = _kb_root() / path.lstrip("/")
        if not full.exists():
            raise FileNotFoundError(f"KB file not found: {path}")
        return full.read_text(encoding="utf-8")

    def file_detail(
        self,
        path: str,
        *,
        allowed_tenants: Optional[frozenset[str]] = None,
    ) -> tuple[str, Optional[FileRef], list[LinkRef], list[FileRef]]:
        """Content plus structure: the file's own metadata, its outgoing links
        and the files that link back to it.

        Links pointing at a file the caller may not see are dropped, not shown as
        unresolved: an unresolved link is a fact about the corpus, while a hidden
        one would be a fact about the other company's filing.
        """
        entries = {e.path: e for e in _refresh_index()}
        entry = entries.get(path)
        if entry is not None and not _visible(entry, allowed_tenants):
            # Filed under a company this user may not hold. 404 rather than 403,
            # like every other by-id read on the tenant axis (deps.py).
            raise FileNotFoundError(f"KB file not found: {path}")
        content = self.read_file(path)
        if entry is None:
            # Whitelisted but not in the index yet — a file added inside the TTL
            # window. Serve it plainly; structure appears after the next scan.
            return content, None, [], []

        links: list[LinkRef] = []
        for target in entry.link_targets:
            resolved = _by_stem.get(structure.fold_key(structure.link_stem(target)))
            if resolved and resolved != path:
                other = entries.get(resolved)
                if other is None or not _visible(other, allowed_tenants):
                    continue
                links.append(LinkRef(target=target, path=resolved, title=other.title))
            else:
                links.append(LinkRef(target=target))

        backlinks = [
            entries[p].to_fileref()
            for p in _backlinks.get(path, [])
            if p in entries and _visible(entries[p], allowed_tenants)
        ]
        return content, entry.to_fileref(), links, backlinks

    def search(
        self,
        q: str,
        tenant: Optional[str] = None,
        *,
        topic: Optional[str] = None,
        folder: Optional[str] = None,
        allowed_tenants: Optional[frozenset[str]] = None,
        active_tenant: Optional[str] = None,
    ) -> list[SearchHit]:
        """
        Simple full-text search across whitelisted KB files.

        Separator semantics (decision 2026-07-14, Optimierungsrunde Knowledge):
          - '+' joins words into an AND-group: ALL of them must occur.
          - whitespace or ',' separates OR-terms: ANY term is enough.
        So the query is an OR of AND-groups. Examples:
          "toyota hilux"   -> toyota OR hilux
          "toyota+hilux"   -> toyota AND hilux
          "toyota+hilux, ranger" -> (toyota AND hilux) OR ranger
        Matching is case-insensitive, exact spelling (no fuzzy/umlaut folding).

        Each word matches against the file content OR its path/filename, so a
        file named "Otptoyota" is found by searching "toyota", consistent with
        what auto-match surfaces. For scale: swap in PostgreSQL FTS or an index.

        Results are ordered by company relevance (active first, shared next,
        the other company last) and capped at 50.
        """
        if not q or len(q) < 2:
            return []
        # OR-terms split on whitespace/comma; each may be a '+'-joined AND-group.
        or_groups: list[list[str]] = []
        for term in re.split(r"[,\s]+", q.lower()):
            words = [w for w in term.split("+") if w]
            if words:
                or_groups.append(words)
        if not or_groups:
            return []
        prefix = _folder_prefix(folder)
        entries = _refresh_index()
        matched: list[_CacheEntry] = []
        for e in entries:
            if not _visible(e, allowed_tenants):
                continue
            if topic and structure.topic_slug(e.topic) != topic:
                continue
            if prefix and not _under_folder(e, prefix):
                continue
            if tenant and e.tenant != tenant:
                continue
            if not any(
                all(w in e.content_lower or w in e.path_lower for w in group)
                for group in or_groups
            ):
                continue
            matched.append(e)
        matched.sort(key=lambda e: (_rank(e, active_tenant), e.path))

        hits: list[SearchHit] = []
        for e in matched[:50]:  # cap at 50 results
            # Anchor the snippet on the first matched word that is in the content;
            # fall back to the file head when matches were filename-only.
            anchor = next(
                (w for group in or_groups for w in group if w in e.content_lower),
                None,
            )
            if anchor is None:
                snippet = e.content[:180]
            else:
                idx = e.content_lower.find(anchor)
                snippet = e.content[max(0, idx - 60):idx + 120]
            hits.append(SearchHit(
                path=e.path,
                title=e.title,
                snippet=snippet.replace("\n", " ").strip(),
                relation_hint=e.relation_hint,
                topic=e.topic,
                topic_slug=structure.topic_slug(e.topic),
                subtopic=e.subtopic,
                tenant=e.tenant,
            ))
        return hits

    def auto_match(
        self,
        name: str,
        email_domain: Optional[str] = None,
        *,
        allowed_tenants: Optional[frozenset[str]] = None,
        active_tenant: Optional[str] = None,
    ) -> list[FileRef]:
        """
        Find KB files that mention a person/company name or email domain.
        Matches filenames first (fast), then content.
        Name matching is umlaut-folded so "Müller" and "Mueller" match each other.
        """
        name_folded = _fold(name)  # for content match, spaces preserved
        name_stem_folded = name_folded.replace(" ", "-")  # for filename/stem match
        # A mailbox provider is not a counterparty: matching on "gmail.com"
        # returns every document that mentions any Gmail address, most of them
        # somebody else's. Dropped here rather than at the caller, so every
        # future caller inherits the guard (24-PRE-2).
        domain_folded = (
            _fold(email_domain)
            if email_domain and not is_freemail_domain(email_domain)
            else None
        )
        entries = _refresh_index()
        matches: list[_CacheEntry] = []
        for e in entries:
            if not _visible(e, allowed_tenants):
                continue
            # Match on filename stem
            if name_stem_folded in e.stem_folded:
                matches.append(e)
                continue
            # Match on email domain in filename
            if domain_folded and domain_folded in e.stem_folded:
                matches.append(e)
                continue
            # Match in content
            if name_folded in e.content_folded:
                matches.append(e)
            elif domain_folded and domain_folded in e.content_folded:
                matches.append(e)
        matches.sort(key=lambda e: (_rank(e, active_tenant), e.path))
        return [e.to_fileref() for e in matches]


knowledge_service = KnowledgeService()
