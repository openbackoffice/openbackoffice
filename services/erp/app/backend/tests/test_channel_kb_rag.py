"""Session 22-C: pinned KB branches, chunking, retrieval, and its boundary.

The load-bearing test in this file is
`test_a_passage_indexed_for_one_channel_never_reaches_another`. Everything else
here protects a feature; that one protects a promise. Retrieval turns a channel
into a place where documents get quoted, and the whole reason that is
acceptable is that a pin belongs to exactly one channel.

The embedding provider is stubbed at `ai_client._post` — the same seam the cost
tests use, one layer BELOW `call_embedding`, so batching, normalisation and the
usage log all really run. The stub is a bag-of-words embedder over a fixed
vocabulary rather than random vectors: that makes similarity mean what it says,
so "which passage answers this question" is genuinely being tested and not
merely "some row came back".
"""
import re

import pytest
import pytest_asyncio
from sqlmodel import select

from app.models.collaboration import ChannelKbChunk, ChannelResource
from app.services import (
    ai_client,
    channel_context,
    channel_kb_index,
    kb_chunking,
    kb_retrieval,
    knowledge,
)
from tests.conftest import auth_headers


@pytest.fixture
def headers(admin_user):
    return auth_headers(admin_user)


@pytest_asyncio.fixture
async def db(session_factory):
    """A session in the TEST's own event loop.

    Never `fixture_session`: that one is session-scoped, and using it from a
    test leaks state into whichever test runs next — the teardown failure from
    Session 21 that pointed at the wrong test for an hour.
    """
    async with session_factory() as session:
        yield session

# ── The stub embedder ────────────────────────────────────────────────────────

VOCAB = [
    "december", "january", "price", "prices", "rate", "rates", "night",
    "minimum", "stay", "season", "peak", "cleaning", "fee", "checkout",
    "wifi", "password", "gate", "code", "tractor", "service", "diesel",
    "invoice", "vat", "deposit", "booking", "guest",
]


def _bag_of_words(text: str) -> list[float]:
    words = re.findall(r"[a-z]+", text.lower())
    counts = [float(words.count(term)) for term in VOCAB]
    # A constant tail keeps a text with no vocabulary hit from being the zero
    # vector, which would make every score 0 and hide ordering bugs.
    return counts + [0.5]


class _FakeResponse:
    def __init__(self, payload):
        self.status_code = 200
        self._payload = payload
        self.text = "stub"

    def json(self):
        return self._payload


@pytest.fixture
def stub_embeddings(monkeypatch):
    """Deterministic embeddings; records every call for assertions.

    `MIN_SCORE` is lowered here on purpose. It is tuned for bge-m3, whose
    similarities for related text sit around 0.6-0.8; a bag-of-words stub over a
    26-word vocabulary lives on a different scale entirely. Leaving it in place
    would mean these tests passed or failed on the stub's arithmetic rather than
    on the behaviour they name. The threshold has its own test below, with
    scores written out by hand.
    """
    monkeypatch.setattr(channel_context, "MIN_SCORE", 0.0)
    calls = []

    async def fake_post(url, payload, headers, timeout):
        if url.endswith("/embeddings"):
            inputs = payload["input"]
            calls.append(inputs)
            return _FakeResponse({
                "data": [{"embedding": _bag_of_words(t)} for t in inputs],
                "usage": {"prompt_tokens": 10, "total_tokens": 10},
            })
        return _FakeResponse({
            "choices": [{"message": {"content": "stub answer"}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
        })

    monkeypatch.setattr(ai_client, "_post", fake_post)
    return calls


TOUCHED_TASKS = ("embedding", "collaboration_chat")


@pytest_asyncio.fixture
async def ai_tasks_configured(client, headers, db):
    """Point the embedding AND chat tasks at a local stub endpoint, then undo it.

    **The teardown is not optional.** `ai_task_configs` rows are persistent and
    the schema is built once per session, so without it these tests hand their
    configuration to every file that runs afterwards. That really happened: the
    900-token budget written by the trimming test below became the budget of
    `test_collaboration.py`'s assistant (whose transcript then vanished), and a
    configured chat endpoint turned "the assistant is off, not broken" into a
    test that tried to dial a provider. Neither failure pointed anywhere near
    this file.
    """
    for task, model in zip(TOUCHED_TASKS, ("bge-m3", "gemma3:12b")):
        resp = await client.put(
            f"/api/v1/settings/ai-provider/{task}",
            headers=headers,
            json={"base_url": "http://127.0.0.1:11434/v1", "model": model},
        )
        assert resp.status_code == 200, resp.text
    yield
    from app.models.ai_config import AiTaskConfig
    from sqlmodel import delete as sql_delete

    await db.exec(sql_delete(AiTaskConfig).where(AiTaskConfig.task.in_(TOUCHED_TASKS)))
    await db.commit()


# ── The test corpus ──────────────────────────────────────────────────────────

RATES_MD = """# Fern42 platform rates

Nightly rates for the cottages, 2026 season.

## Seasonal pricing

| Month | Nightly rate | Minimum stay |
|---|---|---|
| October | R1 800 | 2 nights |
| November | R2 100 | 2 nights |
| December | R2 950 | 5 nights |
| January | R2 950 | 5 nights |

## Cleaning

Cleaning fee R450 per stay, charged on checkout.
"""

GATE_MD = """# Gate and wifi

Gate code 1234. Wifi password is example-guest-wifi.
"""

TRACTOR_MD = """# Tractor service

Diesel service every 250 hours. Invoice from the dealer includes VAT.
"""


@pytest.fixture
def kb_root(monkeypatch, tmp_path):
    """A temp KB with two company folders, and the service pointed at it."""
    fern42 = tmp_path / "wiki" / "company" / "Fern42 Pty Ltd"
    (fern42 / "Rentals").mkdir(parents=True)
    (fern42 / "Rentals" / "Rates.md").write_text(RATES_MD, encoding="utf-8")
    (fern42 / "Rentals" / "GateAndWifi.md").write_text(GATE_MD, encoding="utf-8")
    umber = tmp_path / "wiki" / "company" / "Umber Works" / "Vehicles"
    umber.mkdir(parents=True)
    (umber / "Tractor.md").write_text(TRACTOR_MD, encoding="utf-8")

    monkeypatch.setattr(knowledge.settings, "knowledge_base_path", str(tmp_path))
    knowledge.knowledge_service.warm()
    yield tmp_path
    knowledge.knowledge_service.warm()


RATES_BRANCH = "folder:wiki/company/Fern42 Pty Ltd/Rentals"
VEHICLES_BRANCH = "folder:wiki/company/Umber Works/Vehicles"


async def _make_channel(client, headers, name):
    resp = await client.post(
        "/api/v1/channels", headers=headers, json={"name": name}
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _pin_branch(client, headers, channel_id, ref, label="Branch"):
    return await client.post(
        f"/api/v1/channels/{channel_id}/resources",
        headers=headers,
        json={"kind": "kb_branch", "label": label, "ref": ref},
    )


async def _chunks_of(db, resource_id: int):
    """Chunks of ONE pin.

    Every query in this file is scoped, and the reason is worth stating: the
    schema is built once per session, so an unfiltered `select(ChannelKbChunk)`
    also returns rows from every earlier test. Three assertions here passed
    alone and failed in the file before this helper existed — in tests about
    scoping, which is the joke that earns the comment.
    """
    return (
        await db.exec(
            select(ChannelKbChunk).where(ChannelKbChunk.resource_id == resource_id)
        )
    ).all()


async def _sole_resource_id(db, channel_id: int) -> int:
    """The pin's id as a plain int, not the ORM row.

    Deliberate: the writes under test happen in the endpoint's session and in
    the background job's, so anything held here goes stale. An int cannot go
    stale, and it cannot trigger the implicit lazy reload that an expired
    attribute would attempt in the middle of an async test.
    """
    row = (
        await db.exec(
            select(ChannelResource.id).where(ChannelResource.channel_id == channel_id)
        )
    ).first()
    return row


# ── Chunking (pure) ──────────────────────────────────────────────────────────

def test_a_split_table_keeps_its_header_in_every_piece():
    """The acceptance case in miniature: a price row without its header is
    a row of numbers with no meaning."""
    rows = "\n".join(f"| Row{i} | R{i * 100} |" for i in range(300))
    doc = "# Rates\n\n| Item | Price |\n|---|---|\n" + rows
    chunks = kb_chunking.chunk_markdown(doc)
    assert len(chunks) > 1, "a 300-row table should not fit in one window"
    for chunk in chunks:
        assert chunk.text.startswith("| Item | Price |")


def test_size_split_windows_overlap_but_sections_do_not():
    doc = "# A\n\n" + ("alpha " * 900) + "\n\n## B\n\n" + ("beta " * 100)
    chunks = kb_chunking.chunk_markdown(doc)
    assert len(chunks) >= 2
    beta_chunks = [c for c in chunks if "beta" in c.text]
    assert beta_chunks, "the second section must survive"
    assert "alpha" not in beta_chunks[-1].text, (
        "a new section must not inherit the previous section's tail"
    )


def test_an_empty_document_yields_no_chunks():
    assert kb_chunking.chunk_markdown("   \n\n  ") == []


def test_the_embedding_input_carries_the_title_and_heading():
    chunk = kb_chunking.Chunk(index=0, heading="Seasonal pricing", text="| December |")
    enriched = chunk.embedding_input("Fern42 platform rates")
    assert "Fern42 platform rates" in enriched
    assert "Seasonal pricing" in enriched
    assert "| December |" in enriched


# ── Vectors ──────────────────────────────────────────────────────────────────

def test_a_vector_survives_the_round_trip_through_storage():
    vector = kb_retrieval.normalise([0.5, -0.25, 0.75, 0.1])
    restored = kb_retrieval.decode_vector(kb_retrieval.encode_vector(vector))
    assert len(restored) == len(vector)
    for original, back in zip(vector, restored):
        assert abs(original - back) < 1e-6


def test_vectors_of_different_dimensions_score_zero_rather_than_raising():
    """A stored index outlives a change of embedding model; one stale row must
    not take the whole answer down with it."""
    assert kb_retrieval.dot([1.0, 0.0], [1.0, 0.0, 0.0]) == 0.0


# ── Branch pinning ───────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_branch_can_be_pinned_and_lists_its_files(
    client, headers, kb_root, ai_tasks_configured, stub_embeddings
):
    channel_id = await _make_channel(client, headers, "Rentals talk")
    resp = await _pin_branch(client, headers, channel_id, RATES_BRANCH, "Rentals")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["kind"] == "kb_branch"
    assert body["ref"] == RATES_BRANCH

    resources = await client.get(
        f"/api/v1/channels/{channel_id}/resources", headers=headers
    )
    row = resources.json()[0]
    assert row["index_state"] == "ready", row.get("index_error")
    assert row["index_files_total"] == 2
    assert row["index_chunks"] >= 2


@pytest.mark.asyncio
async def test_the_branch_picker_offers_folders_and_topics(
    client, headers, kb_root
):
    folders = await client.get(
        "/api/v1/channels/kb-branches?kind=folder", headers=headers
    )
    assert folders.status_code == 200
    values = {b["value"]: b for b in folders.json()}
    rentals = values["wiki/company/Fern42 Pty Ltd/Rentals"]
    assert rentals["file_count"] == 2
    assert rentals["ref"] == RATES_BRANCH
    # The count is RECURSIVE: pinning a parent has to mean the whole subtree,
    # because that is what "pin the accounting folder" means to a human.
    assert values["wiki/company/Fern42 Pty Ltd"]["file_count"] == 2

    topics = await client.get(
        "/api/v1/channels/kb-branches?kind=topic", headers=headers
    )
    assert topics.status_code == 200
    assert any(b["label"] == "Rentals" for b in topics.json())


@pytest.mark.asyncio
async def test_a_branch_outside_the_whitelist_is_refused(client, headers, kb_root):
    channel_id = await _make_channel(client, headers, "Sneaky")
    resp = await _pin_branch(client, headers, channel_id, "folder:topics/bitcoin")
    assert resp.status_code == 422
    assert "knowledge base" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_a_malformed_branch_reference_is_refused(client, headers, kb_root):
    channel_id = await _make_channel(client, headers, "Malformed")
    resp = await _pin_branch(client, headers, channel_id, "wiki/company/Fern42")
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_an_empty_branch_is_refused_rather_than_pinned_silently(
    client, headers, kb_root
):
    channel_id = await _make_channel(client, headers, "Empty")
    resp = await _pin_branch(
        client, headers, channel_id, "folder:wiki/company/Nowhere"
    )
    assert resp.status_code == 422
    assert "no files" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_an_oversized_branch_is_refused_with_its_count(
    client, headers, kb_root, monkeypatch
):
    """A silent cap would leave a pin that looks complete and answers from a
    third of the folder."""
    monkeypatch.setattr(channel_kb_index, "MAX_BRANCH_FILES", 1)
    channel_id = await _make_channel(client, headers, "Too big")
    resp = await _pin_branch(client, headers, channel_id, RATES_BRANCH)
    assert resp.status_code == 422
    assert "2 files" in resp.json()["detail"]


@pytest.fixture
def no_embedding_provider(monkeypatch):
    """Make the embedding task resolve as unconfigured, for this test only.

    Patched rather than deleted from the database. The first version cleared
    `ai_task_configs` — which made this test pass and then broke two assistant
    tests in other files, because the schema is created once per session and
    those rows are shared. A fixture that mutates shared state and does not put
    it back is a test that fails somebody else's.
    """
    from app.services import ai_provider, channel_kb_index as index_module

    async def unconfigured(session, task_key):
        return ai_provider.AiProviderConfig(
            task=task_key, base_url="", model="", api_key="",
            timeout_seconds=30, max_input_tokens=8_000,
        )

    monkeypatch.setattr(index_module, "resolve", unconfigured)


@pytest.mark.asyncio
async def test_without_an_embedding_provider_the_pin_says_so_instead_of_failing(
    client, headers, kb_root, no_embedding_provider
):
    channel_id = await _make_channel(client, headers, "No provider")
    resp = await _pin_branch(client, headers, channel_id, RATES_BRANCH)
    assert resp.status_code == 201
    resources = await client.get(
        f"/api/v1/channels/{channel_id}/resources", headers=headers
    )
    row = resources.json()[0]
    assert row["index_state"] == "error"
    assert "Settings" in row["index_error"]


# ── The boundary ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_passage_indexed_for_one_channel_never_reaches_another(
    client, headers, db, kb_root, ai_tasks_configured, stub_embeddings
):
    """THE test of this session.

    Two channels, two different branches. The question asked in the second one
    is answered by a file pinned only in the first. Retrieval must return
    nothing rather than the better match, because the boundary is the channel
    and not the quality of the hit.
    """
    rentals = await _make_channel(client, headers, "Rentals")
    vehicles = await _make_channel(client, headers, "Vehicles")
    assert (await _pin_branch(client, headers, rentals, RATES_BRANCH)).status_code == 201
    assert (await _pin_branch(client, headers, vehicles, VEHICLES_BRANCH)).status_code == 201

    question = "what is the december price per night"
    here = await channel_context.retrieve_passages(db, rentals, question)
    assert here, "the channel that pinned the rates must find them"
    assert any("Rates.md" in p.source for p in here)

    there = await channel_context.retrieve_passages(db, vehicles, question)
    assert all("Rates.md" not in p.source for p in there), (
        "a passage pinned in another channel must be unreachable, however well it matches"
    )


@pytest.mark.asyncio
async def test_every_stored_chunk_carries_the_channel_that_pinned_it(
    client, headers, db, kb_root, ai_tasks_configured, stub_embeddings
):
    """The scope is a column, so it is worth asserting it is actually filled."""
    channel_id = await _make_channel(client, headers, "Scoped")
    await _pin_branch(client, headers, channel_id, RATES_BRANCH)
    resource_id = await _sole_resource_id(db, channel_id)
    rows = await _chunks_of(db, resource_id)
    assert rows
    assert {r.channel_id for r in rows} == {channel_id}


# ── Idempotence and freshness ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_indexing_twice_writes_no_duplicate_chunks(
    client, headers, db, kb_root, ai_tasks_configured, stub_embeddings
):
    channel_id = await _make_channel(client, headers, "Twice")
    await _pin_branch(client, headers, channel_id, RATES_BRANCH)
    resource_id = await _sole_resource_id(db, channel_id)
    before = await _chunks_of(db, resource_id)
    assert before
    calls_before = len(stub_embeddings)

    resp = await client.post(
        f"/api/v1/channels/{channel_id}/resources/{resource_id}/rescan",
        headers=headers,
    )
    assert resp.status_code == 200

    after = await _chunks_of(db, resource_id)
    assert len(after) == len(before)
    assert len(stub_embeddings) == calls_before, (
        "an unchanged file must not be sent to the provider again"
    )


@pytest.mark.asyncio
async def test_a_changed_file_is_re_embedded_and_a_deleted_one_disappears(
    client, headers, db, kb_root, ai_tasks_configured, stub_embeddings
):
    channel_id = await _make_channel(client, headers, "Fresh")
    await _pin_branch(client, headers, channel_id, RATES_BRANCH)
    resource_id = await _sole_resource_id(db, channel_id)
    original = {r.file_path for r in await _chunks_of(db, resource_id)}
    assert any("GateAndWifi" in p for p in original)

    rentals = kb_root / "wiki" / "company" / "Fern42 Pty Ltd" / "Rentals"
    (rentals / "Rates.md").write_text(
        RATES_MD.replace("R2 950", "R3 400"), encoding="utf-8"
    )
    (rentals / "GateAndWifi.md").unlink()
    knowledge.knowledge_service.warm()

    await client.post(
        f"/api/v1/channels/{channel_id}/resources/{resource_id}/rescan",
        headers=headers,
    )
    rows = await _chunks_of(db, resource_id)
    assert all("GateAndWifi" not in r.file_path for r in rows), (
        "a file removed from the branch must lose its chunks"
    )
    assert any("R3 400" in r.content for r in rows), "the changed file must be re-read"


@pytest.mark.asyncio
async def test_unpinning_a_branch_purges_its_chunks(
    client, headers, db, kb_root, ai_tasks_configured, stub_embeddings
):
    """Pinning is sharing (D148); unpinning has to be the other direction."""
    channel_id = await _make_channel(client, headers, "Purge")
    await _pin_branch(client, headers, channel_id, RATES_BRANCH)
    resource_id = await _sole_resource_id(db, channel_id)
    assert await _chunks_of(db, resource_id)

    resp = await client.delete(
        f"/api/v1/channels/{channel_id}/resources/{resource_id}", headers=headers
    )
    assert resp.status_code == 204
    assert await _chunks_of(db, resource_id) == []


# ── Surviving the provider (walkthrough round, 2026-08-01) ───────────────────

@pytest.mark.asyncio
async def test_a_batch_that_fails_once_is_retried_rather_than_lost():
    """the operator pinned three overlapping folders at once. Ollama's ROCm runner
    segfaulted under the concurrent load and came back seconds later; without a
    retry that transient crash killed a 24-file branch at file 10."""
    from app.services.ai_provider import AiProviderConfig

    calls = {"n": 0}

    async def flaky(batch, config, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ai_client.AiProviderError("connection refused")
        return [_bag_of_words(t) for t in batch]

    import app.services.kb_retrieval as module
    original = ai_client.call_embedding
    ai_client.call_embedding = flaky
    module.RETRY_PAUSE_SECONDS = 0
    try:
        config = AiProviderConfig(
            task="embedding", base_url="http://127.0.0.1:1/v1", model="bge-m3",
            api_key="", timeout_seconds=5, max_input_tokens=8_000,
        )
        vectors = await kb_retrieval.embed_texts(["a", "b"], config, retries=2)
        assert len(vectors) == 2
        assert calls["n"] == 2, "the second attempt is what makes this work"
    finally:
        ai_client.call_embedding = original
        module.RETRY_PAUSE_SECONDS = 3


@pytest.mark.asyncio
async def test_a_live_call_does_not_retry():
    """A person is waiting on a question or a draft; three backoffs would turn a
    hiccup into a twenty-second stare."""
    from app.services.ai_provider import AiProviderConfig

    calls = {"n": 0}

    async def always_fails(batch, config, **kwargs):
        calls["n"] += 1
        raise ai_client.AiProviderError("down")

    original = ai_client.call_embedding
    ai_client.call_embedding = always_fails
    try:
        config = AiProviderConfig(
            task="embedding", base_url="http://127.0.0.1:1/v1", model="bge-m3",
            api_key="", timeout_seconds=5, max_input_tokens=8_000,
        )
        with pytest.raises(ai_client.AiProviderError):
            await kb_retrieval.embed_texts(["a"], config)
        assert calls["n"] == 1
    finally:
        ai_client.call_embedding = original


@pytest.mark.asyncio
async def test_indexing_jobs_run_one_at_a_time(
    client, headers, kb_root, ai_tasks_configured, stub_embeddings
):
    """The lock is the fix for the walkthrough's blocker: one box, one GPU, and
    the chat model shares it. Parallel index jobs buy nothing and take the
    provider away from whoever is asking a question."""
    import app.services.channel_kb_index as index_module

    overlap = {"max": 0, "now": 0}
    original = index_module.index_branch

    async def counting(*args, **kwargs):
        overlap["now"] += 1
        overlap["max"] = max(overlap["max"], overlap["now"])
        try:
            return await original(*args, **kwargs)
        finally:
            overlap["now"] -= 1

    index_module.index_branch = counting
    try:
        channel_id = await _make_channel(client, headers, "Three at once")
        # The exact shape the operator hit: a folder and two of its children.
        for ref in (
            RATES_BRANCH,
            VEHICLES_BRANCH,
            "folder:wiki/company/Fern42 Pty Ltd",
        ):
            assert (await _pin_branch(client, headers, channel_id, ref, ref[-12:])).status_code == 201
    finally:
        index_module.index_branch = original
    assert overlap["max"] == 1, f"{overlap['max']} index jobs ran concurrently"


# ── Retrieval behaviour ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_retrieval_finds_the_passage_that_answers_the_question(
    client, headers, db, kb_root, ai_tasks_configured, stub_embeddings
):
    channel_id = await _make_channel(client, headers, "Prices")
    await _pin_branch(client, headers, channel_id, RATES_BRANCH)

    passages = await channel_context.retrieve_passages(
        db, channel_id, "what is the december rate per night"
    )
    assert passages
    top = passages[0]
    assert "Rates.md" in top.source
    assert "December" in top.text
    assert "R2 950" in top.text, "the figure has to survive chunking to be quotable"
    assert top.citation.startswith("wiki/company/Fern42 Pty Ltd/Rentals/Rates.md")


@pytest.mark.asyncio
async def test_a_weak_match_is_left_out_rather_than_quoted(
    client, headers, db, kb_root, ai_tasks_configured, stub_embeddings, monkeypatch
):
    """The threshold, on its own, with the stub's scale taken out of it.

    A passage that merely shares a word with the question is worse than no
    passage: the assistant is told to answer FROM the excerpts, so a weak one
    invites a confident answer built on the wrong document.
    """
    channel_id = await _make_channel(client, headers, "Threshold")
    await _pin_branch(client, headers, channel_id, RATES_BRANCH)

    monkeypatch.setattr(channel_context, "MIN_SCORE", 0.99)
    assert await channel_context.retrieve_passages(
        db, channel_id, "what is the december rate per night"
    ) == []

    monkeypatch.setattr(channel_context, "MIN_SCORE", 0.0)
    assert await channel_context.retrieve_passages(
        db, channel_id, "what is the december rate per night"
    )


@pytest.mark.asyncio
async def test_a_channel_with_no_branch_retrieves_nothing(
    client, headers, db, kb_root, ai_tasks_configured, stub_embeddings
):
    channel_id = await _make_channel(client, headers, "Bare")
    assert await channel_context.retrieve_passages(
        db, channel_id, "december price"
    ) == []


@pytest.mark.asyncio
async def test_the_assistant_answers_from_a_pinned_branch_and_is_told_to_cite(
    client, headers, kb_root, ai_tasks_configured, stub_embeddings, monkeypatch
):
    """End to end through the endpoint, capturing what the model was shown."""
    seen = {}

    async def fake_call(messages, config, **kwargs):
        seen["prompt"] = messages[-1]["content"]
        seen["system"] = messages[0]["content"]
        return "December is R2 950 per night (from Rates.md)."

    from app.services import mail_ai
    monkeypatch.setattr(mail_ai, "_call_llm", fake_call)

    channel_id = await _make_channel(client, headers, "Ask")
    await _pin_branch(client, headers, channel_id, RATES_BRANCH)
    resp = await client.post(
        f"/api/v1/channels/{channel_id}/assistant",
        headers=headers,
        json={"question": "wie sind unsere preise im dezember"},
    )
    assert resp.status_code == 201, resp.text
    assert "R2 950" in resp.json()["body_md"]

    assert "R2 950" in seen["prompt"], "the figure must actually reach the model"
    assert "Source: wiki/company/Fern42 Pty Ltd/Rentals/Rates.md" in seen["prompt"]
    assert "name that source" in seen["system"].lower()
    assert "never name a document that is not listed" in seen["system"].lower()


@pytest.mark.asyncio
async def test_a_channel_with_nothing_pinned_tells_the_model_so_explicitly(
    client, headers, kb_root, ai_tasks_configured, stub_embeddings, monkeypatch
):
    """Found in the browser, against the real local model, not in this suite.

    Asked "wie sind unsere preise im dezember?" in a channel with nothing
    pinned, gemma3:12b invented a filename (`.../Rates.md`, which does not
    exist — the API returns 404 for it) and invented the rates inside it. The
    citation rule added earlier in this session made the fabrication MORE
    convincing, because the answer now came with a source.

    The cause was the shape of the prompt: with no excerpts, the whole section
    was omitted, and silence is not a constraint. It now says NONE out loud.
    """
    seen = {}

    async def fake_call(messages, config, **kwargs):
        seen["prompt"] = messages[-1]["content"]
        return "I do not have that here."

    from app.services import mail_ai
    monkeypatch.setattr(mail_ai, "_call_llm", fake_call)

    channel_id = await _make_channel(client, headers, "Nothing pinned")
    resp = await client.post(
        f"/api/v1/channels/{channel_id}/assistant",
        headers=headers,
        json={"question": "wie sind unsere preise im dezember?"},
    )
    assert resp.status_code == 201, resp.text
    assert "# Knowledge base excerpts" in seen["prompt"]
    assert "NONE" in seen["prompt"]
    # Case-folded on 2026-09-03. The sentence gained a clause that day ("the
    # conversation below is still a source for what was said in it", so a
    # follow-up stops being refused), which moved this phrase out of the
    # sentence opening and lower-cased its D. The guarantee this test exists for
    # is the PHRASE, not its capital letter — and the phrase is still there.
    assert "do not name a file" in seen["prompt"].lower()


def test_the_citation_check_catches_an_invented_source():
    """Unit form of the browser finding, with the real strings.

    `gemma3:12b`, asked for December rates in a channel with nothing pinned,
    answered: Laut dem Dokument "wiki/company/Fern42 Pty Ltd/Rates.md"… That
    file returns 404 from the KB API. The figures were invented too.
    """
    from app.services.collaboration_ai import ChannelContext, check_citations

    empty = ChannelContext(channel_name="Townplanning")
    invented = check_citations(
        'Laut dem Dokument "wiki/company/Fern42 Pty Ltd/Rates.md" sind die '
        "Preise im Dezember ZAR 1.350 pro Person.",
        empty,
    )
    assert invented == ["rates.md"]

    # And no false alarm on a real citation — that is what makes the warning
    # worth reading when it does appear.
    with_source = ChannelContext(
        channel_name="Rates",
        knowledge=[
            ("wiki/company/Fern42 Pty Ltd/Rentals/Platform Rates 2026.md — Seasonal pricing", "…"),
        ],
    )
    assert check_citations(
        "R2 950 (aus wiki/company/Fern42 Pty Ltd/Rentals/Platform Rates 2026.md)",
        with_source,
    ) == []
    assert check_citations("Ich habe dazu keine Unterlagen hier.", empty) == []


@pytest.mark.asyncio
async def test_an_invented_citation_is_flagged_on_the_post_itself(
    client, headers, ai_tasks_configured, stub_embeddings, monkeypatch
):
    """The warning has to reach the channel, not a log file: the answer is a
    message other people read and act on."""
    from app.services import mail_ai

    async def fake_call(messages, config, **kwargs):
        return 'Laut "wiki/company/Fern42 Pty Ltd/Rates.md" kostet Dezember R1 350.'

    monkeypatch.setattr(mail_ai, "_call_llm", fake_call)
    channel_id = await _make_channel(client, headers, "Invented")
    resp = await client.post(
        f"/api/v1/channels/{channel_id}/assistant",
        headers=headers,
        json={"question": "preise im dezember?"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()["body_md"]
    assert "Check this answer" in body
    assert "rates.md" in body


def test_the_citation_check_does_not_fire_on_a_correct_answer():
    """The false positive from the walkthrough, verbatim.

    The first regex allowed spaces, dots and parentheses freely, so it swallowed
    half a German sentence and reported it as an invented citation. A warning
    that fires on a correct answer is worse than no warning: it teaches the
    reader to ignore the real ones.
    """
    from app.services.collaboration_ai import ChannelContext, check_citations

    ctx = ChannelContext(
        channel_name="Townplanning",
        knowledge=[
            (
                "wiki/company/Umber Works/Town Planning/Pre-Application/"
                "Pr1000 -Oakhill Erf 100 - Pre-Application Form.md — Page 2",
                "…",
            )
        ],
    )
    reply = (
        "Es geht um eine Vorabklärung (Pr1000 -Oakhill Erf 100 - "
        "Pre-Application Form.md). Mögliche Anwendungen sind eine Umnutzung des "
        "Landes oder eine dauerhafte Abweichung von den Bebauungsparametern des "
        "Bebauungsplans (Pr1000 -Oakhill Erf 100 - Pre-Application Form.md)."
    )
    assert check_citations(reply, ctx) == []


@pytest.mark.asyncio
async def test_a_failed_search_never_reads_as_nothing_pinned(
    client, headers, kb_root, ai_tasks_configured, stub_embeddings, monkeypatch
):
    """The second walkthrough finding, and the one that was a lie.

    The query embedding failed (the box's runner had crashed), retrieval
    returned nothing, and the answer said "No knowledge base material is pinned
    to this channel" — while 913 chunks sat in that channel. Wrong in a way that
    sends someone to re-pin a folder that was fine.
    """
    channel_id = await _make_channel(client, headers, "Search down")
    await _pin_branch(client, headers, channel_id, RATES_BRANCH)

    async def refuse(*args, **kwargs):
        raise ai_client.AiProviderError("connection refused")

    monkeypatch.setattr(channel_context.kb_retrieval, "embed_query", refuse)

    from app.services import mail_ai
    async def fake_call(messages, config, **kwargs):
        return "December is usually busy."
    monkeypatch.setattr(mail_ai, "_call_llm", fake_call)

    resp = await client.post(
        f"/api/v1/channels/{channel_id}/assistant",
        headers=headers,
        json={"question": "preise im dezember?"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()["body_md"]
    assert "could not be searched" in body
    assert "No knowledge base material is pinned" not in body


@pytest.mark.asyncio
async def test_an_answer_without_any_pinned_material_says_so(
    client, headers, ai_tasks_configured, stub_embeddings, monkeypatch
):
    from app.services import mail_ai

    async def fake_call(messages, config, **kwargs):
        return "December is usually our busiest month."

    monkeypatch.setattr(mail_ai, "_call_llm", fake_call)
    channel_id = await _make_channel(client, headers, "Unsourced")
    resp = await client.post(
        f"/api/v1/channels/{channel_id}/assistant",
        headers=headers,
        json={"question": "how is december?"},
    )
    assert "not based on any document" in resp.json()["body_md"]


@pytest.mark.asyncio
async def test_retrieved_passages_are_trimmed_by_the_budget_but_the_question_is_not(
    client, headers, kb_root, ai_tasks_configured, stub_embeddings, monkeypatch
):
    """D143 one layer up: retrieval feeds the same budget everything else does."""
    seen = {}

    async def fake_call(messages, config, **kwargs):
        seen["prompt"] = messages[-1]["content"]
        seen["dropped"] = kwargs.get("dropped_context_labels", ())
        return "ok"

    from app.services import mail_ai
    monkeypatch.setattr(mail_ai, "_call_llm", fake_call)

    resp = await client.put(
        "/api/v1/settings/ai-provider/collaboration_chat",
        headers=headers,
        json={
            "base_url": "http://127.0.0.1:11434/v1",
            "model": "gemma3:12b",
            "max_input_tokens": 900,
        },
    )
    assert resp.status_code == 200, resp.text

    channel_id = await _make_channel(client, headers, "Tight")
    await _pin_branch(client, headers, channel_id, RATES_BRANCH)
    question = "wie sind unsere preise im dezember und im januar"
    resp = await client.post(
        f"/api/v1/channels/{channel_id}/assistant",
        headers=headers,
        json={"question": question},
    )
    assert resp.status_code == 201, resp.text
    assert question in seen["prompt"], "the question is never trimmed"
    assert seen["dropped"], "an over-budget context must report what it left out"


# ── Entity and mail snapshots (D147) ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_pinned_booking_reaches_the_model_as_fields_not_just_a_label(
    client, headers, db, tenants, monkeypatch
):
    """Before 22-C a pinned booking arrived as `- Label (booking #41)`, which is
    why asking about it produced nothing."""
    _umber, fern42 = tenants
    prop = await client.post(
        "/api/v1/properties",
        headers=headers,
        json={"name": "Bruno Cottage", "tenant_id": fern42.id, "max_guests": 4},
    )
    assert prop.status_code == 201, prop.text
    booking = await client.post(
        "/api/v1/bookings",
        headers=headers,
        json={
            "property_id": prop.json()["id"],
            "guest_name": "Karla Sampson",
            "check_in": "2026-12-20",
            "check_out": "2026-12-27",
            "guests_count": 3,
        },
    )
    assert booking.status_code == 201, booking.text

    channel_id = await _make_channel(client, headers, "Booking talk")
    resp = await client.post(
        f"/api/v1/channels/{channel_id}/resources",
        headers=headers,
        json={
            "kind": "entity", "label": "Karla December",
            "entity_type": "booking", "entity_id": booking.json()["id"],
        },
    )
    assert resp.status_code == 201, resp.text

    resources = list(
        (
            await db.exec(
                select(ChannelResource).where(ChannelResource.channel_id == channel_id)
            )
        ).all()
    )
    lines, _knowledge = await channel_context.build_resource_context(
        db, resources
    )
    assert len(lines) == 1
    assert "Karla Sampson" in lines[0]
    assert "Bruno Cottage" in lines[0]
    assert "2026-12-20" in lines[0]


@pytest.mark.asyncio
async def test_an_external_link_is_labelled_as_unreadable(
    client, headers, db
):
    """The honest sentence. A model told only "here is a link" invents what is
    behind it — this is the OneDrive case that started the session."""
    channel_id = await _make_channel(client, headers, "Links")
    await client.post(
        f"/api/v1/channels/{channel_id}/resources",
        headers=headers,
        json={"kind": "link", "label": "Price list", "ref": "https://1drv.ms/x/abc"},
    )
    resources = list(
        (
            await db.exec(
                select(ChannelResource).where(ChannelResource.channel_id == channel_id)
            )
        ).all()
    )
    lines, _ = await channel_context.build_resource_context(db, resources)
    assert "NOT readable" in lines[0]


# ── The shared layer: mail drafting condenses instead of dropping ────────────
#
# the operator, 2026-08-01: "was wir hier für streams bauen, kann auch in der
# mail-ai-draft-assistentin angewendet werden". The channel side stores its
# chunks; the mail side chunks ad-hoc. Same splitter, same embeddings, same
# ranking — and it replaces the behaviour that produced the 31k call.


def _stub_config():
    from app.services.ai_provider import AiProviderConfig
    return AiProviderConfig(
        task="embedding", base_url="http://127.0.0.1:11434/v1", model="bge-m3",
        api_key="", timeout_seconds=30, max_input_tokens=2_000,
    )


@pytest.mark.asyncio
async def test_condensing_keeps_the_part_that_answers_and_marks_the_gaps(
    stub_embeddings
):
    document = "\n\n".join([
        "# Handbook",
        "## Gate\n" + ("The gate code is 1234. " * 60),
        "## Rates\n" + ("December costs R2 950 per night. " * 60),
        "## Tractor\n" + ("Diesel service every 250 hours. " * 60),
    ])
    text, dropped = await kb_retrieval.condense_to_budget(
        document, "what is the december price", 1_200, _stub_config(), title="Handbook"
    )
    assert len(text) <= 1_200, "the budget is a cap, including for the best window"
    assert "December costs R2 950" in text
    assert "gate code" not in text.lower(), "the irrelevant section is what gives way"
    assert dropped > 0


@pytest.mark.asyncio
async def test_condensing_falls_back_to_truncation_without_a_provider():
    """Drafting must never start failing because embeddings are unconfigured."""
    unconfigured = _stub_config()
    from dataclasses import replace as dc_replace
    unconfigured = dc_replace(unconfigured, base_url="", model="")
    text, dropped = await kb_retrieval.condense_to_budget(
        "x" * 5_000, "anything", 1_000, unconfigured
    )
    assert len(text) == 1_000
    assert dropped == 0


@pytest.mark.asyncio
async def test_an_oversized_attachment_is_condensed_rather_than_dropped(
    stub_embeddings, monkeypatch
):
    """The 31k bug, from the other end.

    Before this, an attachment that did not fit was removed whole and named in
    "Left out to stay within the size limit" — the user attached a rate card and
    the draft went out without the rates.
    """
    from app.services import mail_ai

    captured = {}

    async def fake_call(messages, config, **kwargs):
        captured["prompt"] = messages[-1]["content"]
        return "draft"

    monkeypatch.setattr(mail_ai, "_call_llm", fake_call)

    async def condenser(text, budget_chars, label):
        return await kb_retrieval.condense_to_budget(
            text, "december price", budget_chars, _stub_config(), title=label
        )

    big = "\n\n".join([
        "## Gate\n" + ("The gate code is 1234. " * 80),
        "## Rates\n" + ("December costs R2 950 per night. " * 80),
    ])
    result = await mail_ai.generate_draft(
        brand_name="Fern42",
        original_from="guest@example.com",
        original_subject="December booking",
        original_body="What does a night in December cost?",
        context_items=[mail_ai.ContextItem(label="KB: Rates.md", text=big)],
        config=dc_config(),
        condenser=condenser,
    )
    assert result.dropped_context_labels == (), "the attachment must not be dropped"
    assert result.condensed_context_labels, "and the user must be told it was shortened"
    assert "December costs R2 950" in captured["prompt"]


def dc_config():
    from app.services.ai_provider import AiProviderConfig
    return AiProviderConfig(
        task="mail_draft", base_url="http://127.0.0.1:11434/v1", model="gemma3:12b",
        api_key="", timeout_seconds=30, max_input_tokens=1_500,
    )


@pytest.mark.asyncio
async def test_a_style_sample_is_never_condensed(stub_embeddings, monkeypatch):
    """D27, protected. A style sample shows HOW the team writes; ranking its
    paragraphs against the topic would keep the ones that discuss the subject
    and throw away the ones that demonstrate the voice — exactly backwards."""
    from app.services import mail_ai

    calls = []

    async def condenser(text, budget_chars, label):
        calls.append(label)
        return text[:budget_chars], 1

    async def fake_call(messages, config, **kwargs):
        return "draft"

    monkeypatch.setattr(mail_ai, "_call_llm", fake_call)
    long_text = "Dear guest, we are delighted. " * 400
    await mail_ai.generate_draft(
        brand_name="Fern42",
        original_from="a@b.example",
        original_subject="s",
        original_body="b",
        context_items=[
            mail_ai.ContextItem(label="Tone", text=long_text, is_style_sample=True),
            mail_ai.ContextItem(label="Facts", text=long_text),
        ],
        config=dc_config(),
        condenser=condenser,
    )
    assert calls == ["Facts"]


@pytest.mark.asyncio
async def test_a_deleted_entity_is_reported_as_gone_not_omitted(
    client, headers, db, tenants
):
    channel_id = await _make_channel(client, headers, "Ghost")
    resource = ChannelResource(
        channel_id=channel_id, kind="entity", label="Gone",
        entity_type="booking", entity_id=999_999,
    )
    db.add(resource)
    await db.commit()
    lines, _ = await channel_context.build_resource_context(
        db, [resource]
    )
    assert "no longer exists" in lines[0]
