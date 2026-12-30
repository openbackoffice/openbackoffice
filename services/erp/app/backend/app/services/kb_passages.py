"""The parts of the knowledge base that answer a question (LEARN-1).

`knowledge_service.search` finds FILES for a reader who then opens one: it shows
180 characters and sorts by company and path. An assistant cannot open a file,
so those 180 characters were all it ever knew of a contract. This module ranks
by relevance and hands back whole passages.

Pure functions over text: no database, no disk, no model. The same code serves
`GET /kb/passages` and the assistant's eval set, so what the eval measures is
what the route does. No embeddings on purpose: the corpus index for those exists
only for pinned channel branches (Session 22-C), and word weights over a few
thousand files answer in a fraction of a second.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Iterable, Optional, Protocol, Sequence

from app.services.kb_chunking import _is_table_line, _split_oversized
from app.services.question_words import content_words, fold

#: About 400 tokens: five of them fit one slice of the assistant's condenser.
PASSAGE_CHARS = 1_600
MAX_PASSAGES = 5
PER_DOCUMENT = 2
#: Files whose passages are scored; the rest cannot win against these.
CANDIDATE_FILES = 10
#: How alike a word and a title word must be when the word stands nowhere.
SPELLING_MIN = 0.85


class Doc(Protocol):
    path: str
    title: str
    content: str
    content_folded: str


@dataclass(frozen=True)
class Passage:
    path: str
    title: str
    text: str
    score: float


def split_passages(content: str, target: int = PASSAGE_CHARS) -> list[str]:
    """The document in windows of whole paragraphs, headings kept IN the text.

    `chunk_markdown` moves headings to metadata, which suits an embedding; a
    reader model needs "## Excess" next to "2,500 per claim". A window that
    starts inside a section repeats that section's heading."""
    blocks: list[tuple[str, str]] = []  # (heading the block stands under, text)
    heading = ""
    buf: list[str] = []

    def flush_block() -> None:
        if buf:
            blocks.append((heading, "\n".join(buf)))
            buf.clear()

    for raw in content.splitlines():
        line = raw.rstrip()
        if re.match(r"^#{1,6}\s+\S", line):
            flush_block()
            heading = line
            blocks.append(("", line))
        elif not line.strip():
            flush_block()
        else:
            if buf and _is_table_line(line) != _is_table_line(buf[-1]):
                flush_block()
            buf.append(line)
    flush_block()

    out: list[str] = []
    window: list[str] = []
    size = 0

    def flush_window() -> None:
        nonlocal size
        # A window of headings alone says nothing.
        if any(not re.match(r"^#{1,6}\s", b) for b in window):
            out.append("\n\n".join(window))
        window.clear()
        size = 0

    for under, text in blocks:
        pieces = (_split_oversized(text, _is_table_line(text), target, 200)
                  if len(text) > target else [text])
        for piece in pieces:
            if window and size + len(piece) > target:
                # A heading that would end the window moves on with its text.
                carried = window.pop() if re.match(r"^#{1,6}\s", window[-1]) else ""
                flush_window()
                if carried and under == carried:
                    window.append(carried)
                    size = len(carried)
            if not window and under:
                window.append(under)
                size = len(under)
            window.append(piece)
            size += len(piece)
    flush_window()
    return out


def _named(doc: Doc) -> str:
    """Title and path as words: a file is often found by its name alone."""
    return fold(f"{doc.title} {doc.path}")


def _other_spellings(term: str, names: Iterable[str]) -> list[str]:
    """For a word that stands nowhere: title words that sound like it, else its
    beginning ("Mietvertragsdauer" finds "Mietvertrag")."""
    if term.isdigit() or len(term) < 4:
        return []
    vocabulary = {w for n in names for w in re.findall(r"[^\W\d_]{4,}", n)}
    matcher = SequenceMatcher(None, "", term)
    close = []
    for w in vocabulary:
        if abs(len(w) - len(term)) > 3:
            continue
        matcher.set_seq1(w)
        if matcher.quick_ratio() >= SPELLING_MIN and matcher.ratio() >= SPELLING_MIN:
            close.append(w)
    if close:
        return close[:5]
    return [term[: max(5, int(len(term) * 0.6))]] if len(term) >= 8 else []


def rank_passages(docs: Sequence[Doc], q: str, about: str = "", *,
                  limit: int = MAX_PASSAGES, per_doc: int = PER_DOCUMENT,
                  first: Optional[dict[str, int]] = None) -> list[Passage]:
    """The passages that best match the words of `q`, best first.

    `q` picks the documents. `about`, the whole question, only helps to pick
    the passage inside them: "notice period" says which part of the lease is
    meant, not which lease. A rare word weighs more than a common one. `first`
    maps paths to a rank (0 = the active company) and breaks ties only."""
    terms = content_words(q) or [w for w in re.findall(r"[^\W_]+", fold(q)) if len(w) > 1]
    if not terms or not docs:
        return []
    helpers = [w for w in content_words(about) if w not in terms]
    names = {d.path: _named(d) for d in docs}

    def weigh(term: str) -> tuple[list[str], float]:
        """(spellings to look for, weight). Weight 0: stands nowhere."""
        for spellings in ([term], _other_spellings(term, names.values())):
            n = sum(1 for d in docs if any(s in d.content_folded or s in names[d.path] for s in spellings))
            if n:
                return spellings, math.log(1 + len(docs) / n)
        return [], 0.0

    weighted = [(s, w) for s, w in map(weigh, terms) if w]
    helping = [(s, w) for s, w in map(weigh, helpers) if w]
    if not weighted:
        return []

    scored = []
    for d in docs:
        base = 0.0
        for spellings, w in weighted:
            in_name = any(s in names[d.path] for s in spellings)
            in_text = any(s in d.content_folded for s in spellings)
            base += w * (1.5 * in_name + in_text)
        if base:
            base += sum(0.3 * w for spellings, w in helping if any(s in d.content_folded for s in spellings))
            scored.append((base, d))
    scored.sort(key=lambda sd: (-sd[0], (first or {}).get(sd[1].path, 0), sd[1].path))

    found: list[tuple[float, int, Passage]] = []
    for base, d in scored[:CANDIDATE_FILES]:
        for k, text in enumerate(split_passages(d.content)):
            folded = fold(text)
            hits = sum(w * min(3, max(folded.count(s) for s in spellings)) ** 0.5
                       for spellings, w in (*weighted, *helping))
            found.append((base + hits, k, Passage(d.path, d.title, text, round(base + hits, 3))))
    found.sort(key=lambda f: (-f[0], (first or {}).get(f[2].path, 0), f[2].path, f[1]))

    out: list[Passage] = []
    per: dict[str, int] = {}
    seen: set[str] = set()
    for _score, _k, p in found:
        # Every document is filed twice (raw/ and wiki/) under one title: they
        # share the allowance, and the same text is shown once.
        key, body = fold(p.title), " ".join(p.text.split())
        if per.get(key, 0) >= per_doc or body in seen:
            continue
        per[key] = per.get(key, 0) + 1
        seen.add(body)
        out.append(p)
        if len(out) == limit:
            break
    return out


def from_document(doc: Doc, q: str, about: str = "") -> list[Passage]:
    """The passages of one document the caller already knows is the right one.
    When none of the words stand in it (asked in another language than it is
    written in), it is read from the beginning rather than not at all."""
    return rank_passages([doc], q, about, per_doc=MAX_PASSAGES) or [
        Passage(doc.path, doc.title, text, 0.0) for text in split_passages(doc.content)[:MAX_PASSAGES]]


def excerpt(text: str, question: str, size: int = 400) -> str:
    """The lines of `text` that share the most words with the question, in
    their order and never more than `size` characters; else its beginning."""
    lines = [" ".join(p.split()) for p in re.split(r"\n+|(?<=[.!?])\s+", text) if p.strip()]
    words = content_words(question)
    hits = {k: sum(1 for w in words if w in fold(line)) for k, line in enumerate(lines)}
    chosen: list[int] = []
    room = size
    for k in sorted(hits, key=lambda k: (-hits[k], k)):
        if not hits[k] or len(lines[k]) + 1 > room:
            continue
        chosen.append(k)
        room -= len(lines[k]) + 1
    return " ".join(lines[k] for k in sorted(chosen)) or " ".join(text.split())[:size]
