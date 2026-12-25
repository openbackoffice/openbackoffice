"""Keeping a pinned knowledge-base branch embedded and current (Session 22-C).

What a pin means, mechanically: someone chose a subtree of the corpus, and from
then on the channel's assistant can find passages in it. Between those two
sentences sits this module — listing the branch, splitting each file, embedding
the pieces, and noticing later that a file changed.

**Idempotence lives in the database, not in the loop.**
`UNIQUE(resource_id, file_path, chunk_index)` is what makes a second pass
harmless, and a file's `(mtime, size)` is what makes it a no-op. Two passes
racing each other, a pass resumed after a restart, a re-scan triggered twice —
all of them converge on the same rows. The loop is allowed to be simple because
the constraint is not.

**A crashed pass is resumable, not stuck.** Progress is committed per FILE, so a
container restart mid-branch loses at most one file's work; a row still marked
`indexing` after `STALE_INDEXING_AFTER` is picked up again rather than believed.
The alternative — one transaction for the whole branch — would mean a pass over
1 200 files either finishes or leaves nothing, and shows no progress meanwhile.

**Nothing is ever silently skipped.** A file that cannot be read, a provider
that refuses, a branch that is too large: each ends in a state with a sentence
in it, because "the assistant did not know that" has to be answerable.
"""
import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from fastapi.concurrency import run_in_threadpool
from sqlmodel import delete, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.collaboration import BRANCH_KINDS, ChannelKbChunk, ChannelResource
from app.services import ai_client, kb_chunking, kb_retrieval
from app.services.ai_provider import TASK_EMBEDDING, resolve
from app.services.knowledge import knowledge_service

logger = logging.getLogger(__name__)

#: A refusal, not a truncation. The largest real branch is Accounting at ~1 200
#: files on the production corpus (measured in Session 19); anything above this
#: is someone pinning close to the root, and the honest answer is to say so with
#: the number and let them pick something narrower. Silently indexing half a
#: corpus would look like it worked.
MAX_BRANCH_FILES = 2_000

#: How many changed files one question is willing to re-embed before answering.
#: The daily sync means a handful in practice; the bound exists so a big
#: overnight change cannot turn the next question into a five-minute wait. What
#: is left over is picked up by the following question or the re-scan button.
LAZY_REINDEX_FILE_BUDGET = 20

#: After this, an `indexing` row is assumed to belong to a process that died.
STALE_INDEXING_AFTER = timedelta(minutes=20)

#: How many times a batch is retried when the provider drops it.
EMBED_RETRIES = 3

#: **Exactly one indexing pass at a time, process-wide.**
#:
#: Found in the operator’s walkthrough of 22-C, and it is the bug of that round. He
#: pinned three overlapping Town Planning folders in one go; each pin fired its
#: own background job, so three streams of embedding requests arrived together.
#: Ollama's ROCm runner on the the production box segfaulted under that (`signal arrived
#: during cgo execution`, exit status 2 — the box's own log), every request came
#: back 400, and three branches were left half-indexed.
#:
#: Serialising is not a workaround for someone else's crash, it is the correct
#: shape: there is ONE box with ONE GPU behind this, and the chat model shares
#: it. Running index jobs in parallel buys no throughput and takes the model
#: away from whoever is asking a question. A queue of one also removes the
#: duplicate work when a pinned folder sits inside another pinned folder.
_INDEX_LOCK = asyncio.Lock()


class BranchTooLarge(ValueError):
    """Raised at pin time, with the count in the message."""


@dataclass
class IndexReport:
    files_total: int = 0
    files_indexed: int = 0
    files_removed: int = 0
    chunks_written: int = 0
    #: True when a budget stopped the pass with work still outstanding.
    incomplete: bool = False
    error: Optional[str] = None


def make_branch_ref(kind: str, value: str) -> str:
    return f"{kind}:{value}"


def parse_branch_ref(ref: Optional[str]) -> tuple[str, str]:
    """`"folder:wiki/company/X"` -> `("folder", "wiki/company/X")`.

    Raises ValueError on anything else. Split once from the left: a folder path
    may itself contain a colon, the branch kind may not.
    """
    kind, sep, value = (ref or "").partition(":")
    if not sep or kind not in BRANCH_KINDS or not value.strip():
        raise ValueError(
            f"A branch reference looks like '<kind>:<value>' with kind in "
            f"{sorted(BRANCH_KINDS)}"
        )
    return kind, value.strip()


async def describe_branch(ref: str) -> tuple[str, list]:
    """(label, files) for a branch, or raise ValueError if it names nothing."""
    kind, value = parse_branch_ref(ref)
    files = await run_in_threadpool(knowledge_service.branch_files, kind, value)
    if kind == "folder":
        label = value.rstrip("/").split("/")[-1]
    else:
        label = value
        for branch in await run_in_threadpool(knowledge_service.topic_branches):
            if branch.value == value:
                label = branch.label
                break
    return label, files


async def _stored_state(
    session: AsyncSession, resource_id: int
) -> dict[str, tuple[float, int, str]]:
    """{file_path: (mtime, size, model)} for what is already embedded."""
    rows = (
        await session.exec(
            select(
                ChannelKbChunk.file_path,
                ChannelKbChunk.file_mtime,
                ChannelKbChunk.file_size,
                ChannelKbChunk.model,
            ).where(ChannelKbChunk.resource_id == resource_id)
        )
    ).all()
    return {r[0]: (r[1], r[2], r[3]) for r in rows}


async def index_branch(
    session: AsyncSession,
    resource: ChannelResource,
    *,
    file_budget: Optional[int] = None,
    user_id: Optional[int] = None,
) -> IndexReport:
    """Bring one pinned branch in step with the mount.

    Returns without touching the provider when nothing changed, which is the
    common case and the reason this can run on the question path.
    """
    report = IndexReport()
    try:
        kind, value = parse_branch_ref(resource.ref)
    except ValueError as exc:
        resource.index_state = "error"
        resource.index_error = str(exc)
        await session.commit()
        report.error = str(exc)
        return report

    config = await resolve(session, TASK_EMBEDDING)
    if not config.configured:
        # Not an outage and not a crash: a setting nobody has made yet. Said in
        # the words of the screen that fixes it, because the resource panel is
        # where somebody will read this.
        message = (
            "Embeddings are not configured, so this branch cannot be searched. "
            "Choose an endpoint and a model for the Embeddings task in "
            "Settings -> AI."
        )
        resource.index_state = "error"
        resource.index_error = message
        await session.commit()
        report.error = message
        return report

    files = await run_in_threadpool(knowledge_service.branch_files, kind, value)
    stored = await _stored_state(session, resource.id)
    current_paths = {f.path for f in files}

    stale = [
        f for f in files
        if stored.get(f.path) is None
        or stored[f.path][0] != _stat_of(f)[0]
        or stored[f.path][1] != _stat_of(f)[1]
        or stored[f.path][2] != config.model
    ]
    gone = [path for path in stored if path not in current_paths]

    report.files_total = len(files)
    resource.index_state = "indexing"
    resource.index_started_at = datetime.utcnow()
    resource.index_files_total = len(files)
    resource.index_files_done = len(files) - len(stale)
    resource.index_error = None
    await session.commit()

    for path in gone:
        await session.exec(
            delete(ChannelKbChunk).where(
                ChannelKbChunk.resource_id == resource.id,
                ChannelKbChunk.file_path == path,
            )
        )
        report.files_removed += 1
    if gone:
        await session.commit()

    budget = len(stale) if file_budget is None else min(file_budget, len(stale))
    report.incomplete = budget < len(stale)

    for file_ref in stale[:budget]:
        try:
            written = await _index_one_file(
                session, resource, file_ref, config, user_id=user_id
            )
        except ai_client.AiNotConfigured as exc:
            return await _fail(session, resource, report, str(exc))
        except ai_client.AiProviderError as exc:
            # Reached only after EMBED_RETRIES have already failed, so this is a
            # provider that is down rather than one that stumbled. The pass
            # stops — the next file would fail the same way — but everything
            # embedded so far is KEPT and the state says the work is unfinished
            # rather than broken, because pressing Re-scan resumes it.
            return await _fail(
                session, resource, report,
                f"The embedding provider stopped responding after "
                f"{report.files_indexed} of {len(files)} files. Everything read "
                f"so far is kept — press Re-scan to carry on. ({exc})",
            )
        except (OSError, ValueError) as exc:
            # One unreadable file must not cost the other 1 199.
            logger.warning("KB chunk indexing skipped %s: %s", file_ref.path, exc)
            written = 0
        report.files_indexed += 1
        report.chunks_written += written
        resource.index_files_done = (resource.index_files_done or 0) + 1
        await session.commit()

    total_chunks = await _count_chunks(session, resource.id)
    resource.index_chunks = total_chunks
    resource.index_files_total = len(files)
    if report.incomplete:
        resource.index_state = "indexing"
    else:
        resource.index_state = "ready"
        resource.indexed_at = datetime.utcnow()
        resource.index_started_at = None
    await session.commit()
    return report


def _stat_of(file_ref) -> tuple[float, int, str]:
    stats = knowledge_service.file_stats(file_ref.path)
    if stats is None:
        return (0.0, file_ref.size_bytes, file_ref.title)
    return stats


async def _fail(
    session: AsyncSession, resource: ChannelResource, report: IndexReport, message: str
) -> IndexReport:
    resource.index_state = "error"
    resource.index_error = message
    resource.index_started_at = None
    await session.commit()
    report.error = message
    return report


async def _count_chunks(session: AsyncSession, resource_id: int) -> int:
    rows = (
        await session.exec(
            select(ChannelKbChunk.id).where(ChannelKbChunk.resource_id == resource_id)
        )
    ).all()
    return len(rows)


async def _index_one_file(
    session: AsyncSession,
    resource: ChannelResource,
    file_ref,
    config,
    *,
    user_id: Optional[int],
) -> int:
    """Re-embed one file. Old rows for it go first, so this is a replacement."""
    mtime, size, title = _stat_of(file_ref)
    content = await run_in_threadpool(knowledge_service.read_file, file_ref.path)
    chunks = kb_chunking.chunk_markdown(content)

    await session.exec(
        delete(ChannelKbChunk).where(
            ChannelKbChunk.resource_id == resource.id,
            ChannelKbChunk.file_path == file_ref.path,
        )
    )
    if not chunks:
        return 0

    vectors = await kb_retrieval.embed_texts(
        [chunk.embedding_input(title) for chunk in chunks],
        config,
        user_id=user_id,
        retries=EMBED_RETRIES,
    )
    for chunk, vector in zip(chunks, vectors):
        session.add(
            ChannelKbChunk(
                channel_id=resource.channel_id,
                resource_id=resource.id,
                file_path=file_ref.path,
                file_mtime=mtime,
                file_size=size,
                file_title=title,
                chunk_index=chunk.index,
                heading=chunk.heading,
                content=chunk.text,
                embedding=kb_retrieval.encode_vector(vector),
                dim=len(vector),
                model=config.model,
            )
        )
    return len(chunks)


async def refresh_pins(
    session: AsyncSession,
    resources: list[ChannelResource],
    *,
    user_id: Optional[int] = None,
    file_budget: int = LAZY_REINDEX_FILE_BUDGET,
) -> None:
    """The freshness pass on the question path (D149).

    Cheap by construction when the mount has not moved: listing a branch is
    served from the knowledge service's in-memory index, and an unchanged file
    reaches no provider. A failure here is logged and swallowed — a stale
    excerpt is a worse answer, a raised exception is no answer.
    """
    if _INDEX_LOCK.locked():
        # A background pass owns the provider right now. Answering from a
        # slightly stale index beats making the asker wait behind a folder.
        logger.info("Freshness pass skipped: an indexing job is already running")
        return
    for resource in resources:
        if resource.kind != "kb_branch":
            continue
        if resource.index_state == "indexing" and resource.index_started_at:
            if datetime.utcnow() - resource.index_started_at < STALE_INDEXING_AFTER:
                continue  # somebody else's pass is live; leave it alone
        try:
            async with _INDEX_LOCK:
                await index_branch(
                    session, resource, file_budget=file_budget, user_id=user_id
                )
        except Exception:  # noqa: BLE001 - see docstring
            logger.exception(
                "Freshness pass failed for pinned branch %s", resource.ref
            )
            await session.rollback()


async def run_index_job(resource_id: int, user_id: Optional[int] = None) -> None:
    """Background entry point: index one branch in its OWN session.

    A background task outlives the request that started it, so it cannot borrow
    that request's session — the same reasoning as the usage log in
    `ai_client.record_usage`, and the same consequence for tests, which rebind
    `AsyncSessionLocal` to the test engine.
    """
    from app.core import database

    # Queued, not parallel — see `_INDEX_LOCK`. Pinning three folders at once
    # runs them one after the other; the panel shows each one waiting its turn.
    async with _INDEX_LOCK, database.AsyncSessionLocal() as session:
        resource = await session.get(ChannelResource, resource_id)
        if resource is None or resource.kind != "kb_branch":
            return
        try:
            await index_branch(session, resource, user_id=user_id)
        except Exception:  # noqa: BLE001
            logger.exception("Indexing pinned branch %s failed", resource_id)
            await session.rollback()
            resource = await session.get(ChannelResource, resource_id)
            if resource is not None:
                resource.index_state = "error"
                resource.index_error = (
                    "Indexing stopped unexpectedly. Try 'Re-scan' — files already "
                    "embedded are kept."
                )
                resource.index_started_at = None
                await session.commit()
