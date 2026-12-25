"""Splitting knowledge-base Markdown into retrievable pieces (Session 22-C).

A pure function over text — no database, no disk, no provider. That is what
makes it the one place both callers share: the channel assistant indexes pinned
branches with it, and mail drafting uses it ad-hoc to keep the relevant part of
an oversized attachment instead of dropping the file whole.

Three properties earned from the real corpus rather than chosen from a blog
post:

* **Headings travel as metadata, not as text.** A chunk carries the heading it
  sits under, so a citation can say where an answer came from and the embedding
  input can be enriched with it, without the heading being duplicated into every
  overlapping window.
* **A table is never split from its header.** Most of what the operator will pin is
  converted spreadsheets: rates, price lists, creditor tables. A window that
  contains `| December | 2 500 |` and not `| Month | Price |` is a row of
  numbers with no meaning, and it is exactly the shape the acceptance case asks
  about. Where a table has to be broken up, the header rows are repeated.
* **Windows overlap only where the split was arbitrary.** Size-forced splits
  carry the tail of the previous window so a sentence cut in half survives in
  one of the two; a new section does not inherit the previous section's tail,
  because the boundary there is real.
"""
import re
from dataclasses import dataclass
from typing import Iterator, Optional

#: ~700 tokens at the house estimate of 4 characters per token, which leaves
#: room for several chunks plus a conversation inside `collaboration_chat`'s
#: 8k budget. Deliberately in CHARACTERS: the estimate is the same crude one
#: `ai_client` uses to guard the budget, and two different notions of "size"
#: between the splitter and the guard would drift.
TARGET_CHARS = 2_800
OVERLAP_CHARS = 400

#: Below this a chunk is a stray heading or a page number; embedding it costs a
#: call and returns noise that competes with real answers.
MIN_CHUNK_CHARS = 40

#: A runaway guard, not a policy. Nothing in the corpus comes close; a file that
#: does is a conversion artefact, and truncating it loudly beats indexing it.
MAX_CHUNKS_PER_FILE = 400

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")


@dataclass(frozen=True)
class Chunk:
    """One retrievable window of a file."""

    index: int
    heading: Optional[str]
    text: str

    def embedding_input(self, title: str) -> str:
        """What actually gets embedded.

        The title and heading are prepended because the window itself often does
        not repeat them: a price table says "December", not "tenant B platform
        rates, December". Without this, a question naming the document matches
        nothing in it.
        """
        parts = [title]
        if self.heading and self.heading != title:
            parts.append(self.heading)
        parts.append(self.text)
        return "\n".join(parts)


def _is_table_line(line: str) -> bool:
    return line.lstrip().startswith("|")


def _blocks(content: str) -> Iterator[tuple[Optional[str], str, bool]]:
    """(heading, text, is_table) blocks, in document order.

    A block is a paragraph, a list run or a whole table. Blank lines separate;
    headings switch the carried heading and are not emitted as text.
    """
    heading: Optional[str] = None
    buf: list[str] = []
    buf_is_table = False

    def flush() -> Iterator[tuple[Optional[str], str, bool]]:
        nonlocal buf, buf_is_table
        if buf:
            yield heading, "\n".join(buf), buf_is_table
            buf = []
            buf_is_table = False

    for raw in content.splitlines():
        line = raw.rstrip()
        match = _HEADING_RE.match(line)
        if match:
            yield from flush()
            title = match.group(2).strip().rstrip("#").strip()
            if title:
                heading = title
            continue
        if not line.strip():
            yield from flush()
            continue
        table_line = _is_table_line(line)
        if buf and table_line != buf_is_table:
            # A table starting or ending mid-paragraph is its own block.
            yield from flush()
        buf_is_table = table_line
        buf.append(line)
    yield from flush()


def _table_header(text: str) -> str:
    """The header and separator rows of a Markdown table, if it has them."""
    lines = text.split("\n")
    if len(lines) >= 2 and set(lines[1].strip()) <= set("|-: "):
        return "\n".join(lines[:2])
    return lines[0] if lines else ""


def _split_oversized(text: str, is_table: bool, target: int, overlap: int) -> list[str]:
    """Break a single block that is bigger than one window all by itself."""
    if is_table:
        header = _table_header(text)
        rows = text.split("\n")[len(header.split("\n")):]
        pieces: list[str] = []
        current: list[str] = []
        size = len(header)
        for row in rows:
            if current and size + len(row) + 1 > target:
                pieces.append("\n".join([header] + current))
                current = []
                size = len(header)
            current.append(row)
            size += len(row) + 1
        if current:
            pieces.append("\n".join([header] + current))
        return pieces or [text]

    pieces = []
    start = 0
    step = max(target - overlap, target // 2)
    while start < len(text):
        pieces.append(text[start:start + target])
        start += step
    return pieces


def chunk_markdown(
    content: str,
    *,
    target_chars: int = TARGET_CHARS,
    overlap_chars: int = OVERLAP_CHARS,
) -> list[Chunk]:
    """Split a Markdown document into overlapping windows.

    Returns [] for an empty or whitespace-only document — a legitimate answer,
    not a failure: converted spreadsheets are sometimes empty.
    """
    chunks: list[Chunk] = []
    buf: list[str] = []
    buf_heading: Optional[str] = None
    buf_len = 0

    def flush(carry_tail: bool) -> None:
        nonlocal buf, buf_heading, buf_len
        if not buf:
            return
        text = "\n\n".join(buf).strip()
        if len(text) >= MIN_CHUNK_CHARS and len(chunks) < MAX_CHUNKS_PER_FILE:
            chunks.append(Chunk(index=len(chunks), heading=buf_heading, text=text))
        tail = text[-overlap_chars:] if (carry_tail and overlap_chars) else ""
        buf = [tail] if tail else []
        buf_len = len(tail)

    for heading, text, is_table in _blocks(content):
        if len(text) > target_chars:
            flush(carry_tail=False)
            for piece in _split_oversized(text, is_table, target_chars, overlap_chars):
                if len(piece.strip()) >= MIN_CHUNK_CHARS and len(chunks) < MAX_CHUNKS_PER_FILE:
                    chunks.append(
                        Chunk(index=len(chunks), heading=heading, text=piece.strip())
                    )
            buf_heading = heading
            continue

        section_changed = bool(buf) and heading != buf_heading
        too_big = buf_len + len(text) + 2 > target_chars
        # A new section only forces a break once the current window has enough
        # in it to stand alone; otherwise a document of many short sections
        # becomes a document of many one-line chunks.
        if buf and (too_big or (section_changed and buf_len >= target_chars // 2)):
            flush(carry_tail=too_big and not section_changed)
        if not buf:
            buf_heading = heading
        buf.append(text)
        buf_len += len(text) + 2

    flush(carry_tail=False)
    return chunks
