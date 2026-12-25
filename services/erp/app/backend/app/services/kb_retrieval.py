"""Vectors: how a question finds the passage that answers it (Session 22-C).

The `embedding` task slot has existed since D140 and had no caller. This is it.

**No pgvector, no numpy, and that is a decision rather than an omission.**
Adding pgvector means a different Postgres image on the the production box, which means
a rebuild of the staging database container to gain a feature this volume does
not need; adding numpy means a dependency for one dot product. Vectors are
stored as normalised little-endian float32 and compared in Python. Measured on
the dev container: 2 000 vectors of 1 024 dimensions in ~135 ms, against a local
`gemma3:12b` answer that takes seconds. If the corpus ever outgrows that, the
replacement is a documented Phase-2 step and nothing above this module changes.

**Normalised at write time**, so cosine similarity IS the dot product and the
query side does one normalisation instead of one per stored vector.

Two retrieval modes, one ranking:

* **Stored** — chunks indexed from a pinned KB branch, scoped to a channel.
  The scope is a column, not a join condition, because it is a security
  boundary (see `channel_kb_index`).
* **Ad-hoc** — texts embedded for this one request and thrown away. Mail
  drafting uses it so an oversized attachment loses its irrelevant parts
  instead of losing the whole file.
"""
import asyncio
import logging
import math
import struct
from dataclasses import dataclass
from operator import mul
from typing import Optional, Sequence

from app.services import ai_client
from app.services.ai_provider import AiProviderConfig

logger = logging.getLogger(__name__)

#: Texts per embedding request. Large enough that indexing a folder is not one
#: round-trip per chunk, small enough that a failure costs little work.
EMBED_BATCH = 16

#: Seconds before retrying a failed batch, multiplied by the attempt number.
RETRY_PAUSE_SECONDS = 3


@dataclass(frozen=True)
class Scored:
    index: int
    score: float


def normalise(vector: Sequence[float]) -> list[float]:
    """Unit-length copy. A zero vector stays zero rather than dividing by it."""
    length = math.sqrt(sum(v * v for v in vector))
    if length == 0.0:
        return list(vector)
    return [v / length for v in vector]


def encode_vector(vector: Sequence[float]) -> bytes:
    """Pack for storage: explicit little-endian float32.

    Explicit rather than `array.array`, whose byte order follows the machine.
    Both hosts are x86-64 today; a stored index that silently depends on that is
    a bug waiting for a different machine.
    """
    return struct.pack(f"<{len(vector)}f", *vector)


def decode_vector(blob: bytes) -> list[float]:
    return list(struct.unpack(f"<{len(blob) // 4}f", blob))


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b):
        return 0.0
    return sum(map(mul, a, b))


async def embed_texts(
    texts: list[str],
    config: AiProviderConfig,
    *,
    user_id: Optional[int] = None,
    retries: int = 0,
) -> list[list[float]]:
    """Embed in batches, normalised. Raises the shared client's exceptions.

    `retries` defaults to 0 so the LIVE paths (a question, a mail draft) fail
    fast — a person is waiting, and three backoffs would turn a hiccup into a
    twenty-second stare. Background indexing passes a few, because there nobody
    is waiting and the alternative is a half-indexed folder.

    Earned on the real box (Session 22-C walkthrough): Ollama's ROCm runner
    segfaults under concurrent embedding requests (`signal arrived during cgo
    execution`, exit status 2) and comes back within seconds. Without a retry,
    that transient crash permanently killed a 24-file branch at file 10.
    """
    out: list[list[float]] = []
    for start in range(0, len(texts), EMBED_BATCH):
        batch = texts[start:start + EMBED_BATCH]
        vectors = await _embed_batch(batch, config, user_id=user_id, retries=retries)
        out.extend(normalise(v) for v in vectors)
    return out


async def _embed_batch(
    batch: list[str],
    config: AiProviderConfig,
    *,
    user_id: Optional[int],
    retries: int,
) -> list[list[float]]:
    attempt = 0
    while True:
        try:
            vectors = await ai_client.call_embedding(batch, config, user_id=user_id)
            if len(vectors) != len(batch):
                raise ai_client.AiProviderError(
                    f"Embedding provider returned {len(vectors)} vectors for "
                    f"{len(batch)} inputs"
                )
            return vectors
        except ai_client.AiProviderError:
            if attempt >= retries:
                raise
            # Linear rather than exponential: what is being waited out is a
            # runner restarting, which takes seconds, not a rate limit.
            await asyncio.sleep(RETRY_PAUSE_SECONDS * (attempt + 1))
            attempt += 1
            logger.info(
                "Embedding batch failed, retry %s of %s", attempt, retries
            )


async def embed_query(
    text: str,
    config: AiProviderConfig,
    *,
    user_id: Optional[int] = None,
    retries: int = 0,
) -> list[float]:
    vectors = await embed_texts([text], config, user_id=user_id, retries=retries)
    return vectors[0]


#: Marker left where windows were dropped, so the model can see that it is
#: reading an extract rather than a whole document and does not report an
#: absence it cannot know about.
OMISSION_MARKER = "\n\n[... unrelated sections omitted ...]\n\n"


async def condense_to_budget(
    text: str,
    query: str,
    budget_chars: int,
    config: AiProviderConfig,
    *,
    title: str = "",
    user_id: Optional[int] = None,
) -> tuple[str, int]:
    """Keep the parts of `text` that answer `query`, within `budget_chars`.

    The ad-hoc half of retrieval, and the reason mail drafting shares this
    module (the operator, 2026-08-01: "was wir hier für streams bauen, kann auch in
    der mail-ai-draft-assistentin angewendet werden"). Until now an attachment
    that did not fit was **dropped whole** — the user attached a rate card and
    the draft was written without it. Now the rate card loses its unrelated
    sections instead.

    Kept windows are restored to DOCUMENT order before joining: relevance
    decides what survives, not what the reader sees first. A table read
    out of order is a table nobody can trust.

    Returns (text, dropped_window_count). Falls back to a plain truncation when
    the document has only one window or the provider is unavailable — a
    truncated context beats a failed draft, which is the trade this file has
    made since Session 8.
    """
    from app.services import kb_chunking  # local: kb_chunking must stay leaf-level

    if len(text) <= budget_chars:
        return text, 0
    chunks = kb_chunking.chunk_markdown(text)
    if len(chunks) <= 1:
        return text[:budget_chars], 0
    try:
        vectors = await embed_texts(
            [c.embedding_input(title) for c in chunks], config, user_id=user_id
        )
        query_vector = await embed_query(query, config, user_id=user_id)
    except (ai_client.AiNotConfigured, ai_client.AiProviderError) as exc:
        logger.info("Condensing fell back to truncation: %s", exc)
        return text[:budget_chars], 0

    keep: list[int] = []
    used = 0
    for hit in rank(query_vector, vectors):
        size = len(chunks[hit.index].text) + len(OMISSION_MARKER)
        if keep and used + size > budget_chars:
            continue
        keep.append(hit.index)
        used += size
    keep.sort()
    joined = OMISSION_MARKER.join(chunks[i].text for i in keep)
    # The best window alone can be bigger than the budget — it is kept anyway,
    # because returning nothing would be worse, but the budget still has to
    # hold. A cap that the first item may exceed is not a cap.
    return joined[:budget_chars], len(chunks) - len(keep)


def rank(query_vector: Sequence[float], vectors: Sequence[Sequence[float]]) -> list[Scored]:
    """Every candidate scored, best first.

    Vectors of a different dimension score 0 rather than raising: a stored index
    can outlive a change of embedding model, and one stale row must not take the
    whole answer down. `channel_kb_index` re-indexes those rows; this just
    refuses to compare apples with pears in the meantime.
    """
    scored = [Scored(index=i, score=dot(query_vector, v)) for i, v in enumerate(vectors)]
    scored.sort(key=lambda s: s.score, reverse=True)
    return scored
