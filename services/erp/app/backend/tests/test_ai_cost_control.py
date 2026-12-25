"""The input budget, the local routing and the usage log (D143/D144).

These tests patch `ai_client._post` rather than `mail_ai._call_llm`, which is
what the older AI tests patch. That is the whole point: the guard and the log
live BELOW the old seam, so a test that stubs the old seam proves nothing about
either. Patching one layer down means every assertion here is about the request
that would actually have gone out.

`ai_usage_to_the_test_db` (conftest, autouse) rebinds the log's own session to
the test engine. Without it these would write into the dev database's real
usage history.
"""
from datetime import datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.ai_config import AiModelRate, AiUsageLog
from app.services import ai_client, mail_ai
from app.services.ai_provider import (
    LOCAL_OLLAMA_BASE_URL,
    TASK_COLLABORATION_CHAT,
    TASK_EMBEDDING,
    TASK_MAIL_DRAFT,
    AiProviderConfig,
)
from tests.conftest import auth_headers


def _config(
    task: str = TASK_MAIL_DRAFT,
    base_url: str = "https://api.ppq.ai",
    model: str = "claude-sonnet-5",
    api_key: str = "sk-test",
    max_input_tokens: int = 4_000,
) -> AiProviderConfig:
    return AiProviderConfig(
        task=task,
        base_url=base_url,
        model=model,
        api_key=api_key,
        timeout_seconds=30,
        max_input_tokens=max_input_tokens,
        sources={},
    )


def _completion(text: str = "Drafted.", prompt_tokens: int = 120, completion_tokens: int = 30):
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": text}}],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        },
    )


@pytest.fixture
def sent(monkeypatch):
    """Capture what would have gone to the provider, and answer plausibly."""
    calls = []

    async def fake_post(url, payload, headers, timeout):
        calls.append({"url": url, "payload": payload, "headers": headers})
        return _completion()

    monkeypatch.setattr(ai_client, "_post", fake_post)
    return calls


async def _usage_rows(session_factory) -> list[AiUsageLog]:
    async with session_factory() as session:
        rows = (
            await session.exec(select(AiUsageLog).order_by(AiUsageLog.id.desc()))
        ).all()
        return list(rows)


# ── The budget ───────────────────────────────────────────────────────────────

def test_context_is_dropped_largest_first_and_named():
    texts = ["a" * 40_000, "b" * 400, "c" * 400, "d" * 400]
    labels = ["huge.pdf", "note one", "note two", "note three"]
    fitted = ai_client.fit_context_items(texts, labels, budget_tokens=1_000)

    # The one 10k-token item goes; the three small ones stay.
    assert fitted.dropped_labels == ("huge.pdf",)
    assert fitted.kept_indexes == (1, 2, 3)
    assert fitted.trimmed is True


def test_context_that_fits_is_left_alone():
    fitted = ai_client.fit_context_items(["short"], ["note"], budget_tokens=1_000)
    assert fitted.dropped_labels == ()
    assert fitted.kept_indexes == (0,)


async def test_over_budget_context_is_dropped_before_sending(sent):
    """The 31k call, reproduced and prevented.

    Eight context items, each well inside `MAX_CONTEXT_ITEM_CHARS`, is exactly
    the shape that produced a 31,000-token request while violating no limit.
    """
    items = [
        mail_ai.ContextItem(label=f"Attachment {i}", text="x" * 14_000)
        for i in range(8)
    ]
    result = await mail_ai.generate_draft(
        brand_name="Fern42",
        original_from="guest@example.com",
        original_subject="Booking",
        original_body="When can we check in?",
        context_items=items,
        config=_config(max_input_tokens=4_000),
    )

    assert len(sent) == 1
    prompt = sent[0]["payload"]["messages"][1]["content"]
    assert ai_client.estimate_tokens(prompt) <= 4_000
    # It did not silently keep everything, and it says what it left out.
    assert result.dropped_context_labels
    for label in result.dropped_context_labels:
        assert label not in prompt


async def test_the_question_survives_when_the_context_does_not(sent):
    await mail_ai.generate_draft(
        brand_name="Fern42",
        original_from="guest@example.com",
        original_subject="Booking",
        original_body="MARKER-the-actual-question",
        context_items=[mail_ai.ContextItem(label="Big", text="x" * 60_000)],
        config=_config(max_input_tokens=2_000),
    )
    prompt = sent[0]["payload"]["messages"][1]["content"]
    assert "MARKER-the-actual-question" in prompt
    assert "Big" not in prompt


async def test_an_undroppable_request_is_refused_not_sent(sent):
    """The backstop. Nothing droppable is left, so the call must not happen.

    "Refused" rather than "truncated" is the decision from the scope-sync: the
    point of a limit is that the expensive request cannot occur, not that it
    occurs with a warning attached.
    """
    with pytest.raises(ai_client.AiInputTooLarge) as exc:
        await mail_ai.generate_draft(
            brand_name="Fern42",
            original_from="guest@example.com",
            original_subject="Booking",
            original_body="y" * 8_000,          # clipped to MAX_MAIL_BODY_CHARS, still huge
            context_items=[],
            config=_config(max_input_tokens=300),
        )
    assert "over the 300" in str(exc.value)
    assert sent == []                            # the load-bearing assertion


def test_images_are_not_measured_as_text():
    """A base64 page is ~1.4M characters; measuring it as text would block OCR.

    Three pages have to land near the OCR budget, not three hundred times over
    it, or the guard would disable the feature it is supposed to bound.
    """
    messages = [
        {"role": "system", "content": "Read this invoice."},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Read this invoice and return JSON."},
                *[
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 1_400_000}}
                    for _ in range(3)
                ],
            ],
        },
    ]
    estimated = ai_client.estimate_message_tokens(messages)
    assert 4_000 < estimated < 16_000


# ── Local routing ────────────────────────────────────────────────────────────

async def test_a_local_task_calls_the_local_url_without_a_key(sent):
    """D142's default for the channel assistant, proven at the wire."""
    config = _config(
        task=TASK_COLLABORATION_CHAT,
        base_url=LOCAL_OLLAMA_BASE_URL,
        model="gemma3:12b",
        api_key="",
    )
    await ai_client.call_chat([{"role": "user", "content": "hi"}], config)

    assert sent[0]["url"] == f"{LOCAL_OLLAMA_BASE_URL}/chat/completions"
    assert sent[0]["payload"]["model"] == "gemma3:12b"
    # No bearer at all rather than an empty one: an empty bearer produces a
    # confusing 401 at a cloud provider and means nothing to Ollama.
    assert "Authorization" not in sent[0]["headers"]


async def test_a_cloud_task_still_sends_its_key(sent):
    await ai_client.call_chat([{"role": "user", "content": "hi"}], _config())
    assert sent[0]["url"] == "https://api.ppq.ai/chat/completions"
    assert sent[0]["headers"]["Authorization"] == "Bearer sk-test"


async def test_embeddings_go_to_the_embeddings_endpoint(monkeypatch):
    """A different endpoint, which is why this task never inherits the chat default."""
    seen = {}

    async def fake_post(url, payload, headers, timeout):
        seen["url"] = url
        seen["payload"] = payload
        return httpx.Response(
            200,
            json={"data": [{"embedding": [0.1, 0.2]}], "usage": {"prompt_tokens": 7}},
        )

    monkeypatch.setattr(ai_client, "_post", fake_post)
    config = _config(
        task=TASK_EMBEDDING, base_url=LOCAL_OLLAMA_BASE_URL, model="bge-m3", api_key=""
    )
    vectors = await ai_client.call_embedding(["hello"], config)

    assert seen["url"] == f"{LOCAL_OLLAMA_BASE_URL}/embeddings"
    assert seen["payload"]["input"] == ["hello"]
    assert vectors == [[0.1, 0.2]]


# ── The usage log ────────────────────────────────────────────────────────────

async def test_usage_is_logged_with_the_providers_own_token_counts(sent, session_factory):
    before = len(await _usage_rows(session_factory))
    await ai_client.call_chat([{"role": "user", "content": "hi"}], _config(), user_id=None)

    rows = await _usage_rows(session_factory)
    assert len(rows) == before + 1
    row = rows[0]
    assert row.task == TASK_MAIL_DRAFT
    assert row.model == "claude-sonnet-5"
    # From the provider's `usage` block, not from our estimate — the gate is
    # approximate, the accounting is not.
    assert (row.prompt_tokens, row.completion_tokens) == (120, 30)
    assert row.ok is True
    assert row.local is False
    assert row.endpoint_host == "api.ppq.ai"


async def test_usage_in_anthropic_field_names_is_counted_too(monkeypatch, session_factory):
    """BOT-1e, measured on instance B: PPQ answers "anthropic/claude-sonnet-5"
    with `input_tokens`/`output_tokens`; read as zero, every call cost 0."""
    async def fake_post(url, payload, headers, timeout):
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}],
                                         "usage": {"input_tokens": 11, "output_tokens": 5,
                                                   "cache_read_input_tokens": 0}})

    monkeypatch.setattr(ai_client, "_post", fake_post)
    result = await ai_client.call_chat([{"role": "user", "content": "hi"}], _config(), user_id=None)
    assert (result.prompt_tokens, result.completion_tokens) == (11, 5)
    row = (await _usage_rows(session_factory))[0]
    assert (row.prompt_tokens, row.completion_tokens, row.total_tokens) == (11, 5, 16)


async def test_cached_input_in_anthropic_form_counts_as_input(monkeypatch, session_factory):
    """Run-through BOT-1e, measured on B: 3,774 tokens came back as a cache
    write and 2 as `input_tokens`; the panel showed 8 tokens for 4 plans."""
    async def fake_post(url, payload, headers, timeout):
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}],
                                         "usage": {"input_tokens": 2, "output_tokens": 5,
                                                   "cache_creation_input_tokens": 3774,
                                                   "cache_read_input_tokens": 100}})

    monkeypatch.setattr(ai_client, "_post", fake_post)
    result = await ai_client.call_chat([{"role": "user", "content": "hi"}], _config(), user_id=None)
    assert result.prompt_tokens == 3876
    # OpenAI's form already counts its cached tokens inside prompt_tokens.
    async def openai_post(url, payload, headers, timeout):
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}],
                                         "usage": {"prompt_tokens": 900, "completion_tokens": 5,
                                                   "prompt_tokens_details": {"cached_tokens": 800}}})

    monkeypatch.setattr(ai_client, "_post", openai_post)
    result = await ai_client.call_chat([{"role": "user", "content": "hi"}], _config(), user_id=None)
    assert result.prompt_tokens == 900


async def test_a_failed_call_is_logged_too(monkeypatch, session_factory):
    async def refuse(url, payload, headers, timeout):
        return httpx.Response(429, text="rate limited")

    monkeypatch.setattr(ai_client, "_post", refuse)
    before = len(await _usage_rows(session_factory))

    with pytest.raises(ai_client.AiProviderError):
        await ai_client.call_chat([{"role": "user", "content": "hi"}], _config())

    rows = await _usage_rows(session_factory)
    assert len(rows) == before + 1
    assert rows[0].ok is False
    assert "429" in rows[0].error


async def test_a_timeout_says_so_instead_of_ending_at_a_colon(
    monkeypatch, session_factory
):
    """A slow provider and an unreachable one are different sentences.

    ⚠️ **Measured in BLOG-2, on a real screen.** Three article variants against
    a local model came back as three lines reading `AI provider unreachable: `
    — nothing after the colon — because `str()` on an httpx timeout is the
    EMPTY STRING and the message was an f-string around it. Both halves were
    wrong: the text said nothing, and "unreachable" was false, since every
    connection had been accepted and the model was simply still writing.

    The timeout names the number that has to change; the connection error falls
    back to the exception class, which is never empty.
    """
    async def time_out(url, payload, headers, timeout):
        raise httpx.ReadTimeout("")

    monkeypatch.setattr(ai_client, "_post", time_out)
    with pytest.raises(ai_client.AiProviderError) as slow:
        await ai_client.call_chat([{"role": "user", "content": "hi"}], _config())
    assert "did not answer within 30s" in str(slow.value)
    assert "ReadTimeout" in str(slow.value)
    assert "unreachable" not in str(slow.value), "it was reachable, just slow"

    async def refuse(url, payload, headers, timeout):
        raise httpx.ConnectError("")

    monkeypatch.setattr(ai_client, "_post", refuse)
    with pytest.raises(ai_client.AiProviderError) as dead:
        await ai_client.call_chat([{"role": "user", "content": "hi"}], _config())
    # The empty-message case again, this time on the branch that IS unreachable.
    assert str(dead.value) == "AI provider unreachable: ConnectError"

    # Both left a row, and the row carries the sentence rather than the silence.
    rows = await _usage_rows(session_factory)
    assert rows[0].ok is False and rows[0].error, "an empty error column says nothing"


async def test_a_trimmed_call_is_marked_as_trimmed(sent, session_factory):
    await mail_ai.generate_draft(
        brand_name="Fern42",
        original_from="g@example.com",
        original_subject="s",
        original_body="q",
        context_items=[mail_ai.ContextItem(label="Big", text="x" * 60_000)],
        config=_config(max_input_tokens=2_000),
    )
    rows = await _usage_rows(session_factory)
    assert rows[0].context_trimmed is True


# ── Money ────────────────────────────────────────────────────────────────────

async def test_cost_uses_the_rate_on_file_and_never_changes_afterwards(
    sent, session_factory, admin_user, client
):
    """The POS receipt rule (Session 16), one domain over.

    A price list that changes must not silently rewrite what last month cost.
    """
    headers = auth_headers(admin_user)
    r = await client.put(
        "/api/v1/settings/ai-rates/claude-sonnet-5",
        headers=headers,
        json={"input_per_million": "3.00", "output_per_million": "15.00", "currency": "USD"},
    )
    assert r.status_code == 200, r.text

    await ai_client.call_chat([{"role": "user", "content": "hi"}], _config())
    rows = await _usage_rows(session_factory)
    # 120 in at 3.00/M + 30 out at 15.00/M = 0.00036 + 0.00045
    assert rows[0].cost == Decimal("0.000810")
    assert rows[0].cost_currency == "USD"
    logged_id = rows[0].id

    await client.put(
        "/api/v1/settings/ai-rates/claude-sonnet-5",
        headers=headers,
        json={"input_per_million": "30.00", "output_per_million": "150.00", "currency": "USD"},
    )
    async with session_factory() as session:
        unchanged = await session.get(AiUsageLog, logged_id)
        assert unchanged.cost == Decimal("0.000810")

    await client.delete("/api/v1/settings/ai-rates/claude-sonnet-5", headers=headers)


async def test_a_provider_prefixed_model_can_have_a_rate(
    sent, session_factory, admin_user, client
):
    """The catalog names models as the provider lists them, "anthropic/claude-
    sonnet-5" since 2026-11-04. The frontend encodes the slash, the server
    decodes it before routing, and `{model}` matched one segment only: the operator
    got "Could not save price", and every call of that model would have been
    logged without a cost, for good."""
    headers = auth_headers(admin_user)
    model = "anthropic/claude-sonnet-5"
    r = await client.put(
        "/api/v1/settings/ai-rates/anthropic%2Fclaude-sonnet-5",
        headers=headers,
        json={"input_per_million": "2.11", "output_per_million": "10.55", "currency": "USD"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["model"] == model

    await ai_client.call_chat([{"role": "user", "content": "hi"}], _config(model=model))
    row = (await _usage_rows(session_factory))[0]
    # 120 in at 2.11/M + 30 out at 10.55/M = 0.0002532 + 0.0003165
    assert row.model == model and row.cost == Decimal("0.000570")

    r = await client.delete("/api/v1/settings/ai-rates/anthropic%2Fclaude-sonnet-5",
                            headers=headers)
    assert r.status_code == 204, r.text


async def test_a_local_call_costs_zero_without_any_rate(sent, session_factory):
    config = _config(base_url=LOCAL_OLLAMA_BASE_URL, model="gemma3:12b", api_key="")
    await ai_client.call_chat([{"role": "user", "content": "hi"}], config)
    row = (await _usage_rows(session_factory))[0]
    assert row.local is True
    assert row.cost == Decimal("0")


async def test_an_unrated_cloud_model_reports_unknown_not_zero(sent, session_factory):
    config = _config(model="some-unrated-model")
    await ai_client.call_chat([{"role": "user", "content": "hi"}], config)
    row = (await _usage_rows(session_factory))[0]
    assert row.cost is None
    assert row.local is False


# ── The endpoints ────────────────────────────────────────────────────────────

async def test_usage_endpoint_is_admin_only(client, admin_user, tenants):
    from tests.conftest import create_user_via_api

    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    await create_user_via_api(client, admin_headers, umber.id, "ai_usage_plain@example.com")
    r = await client.post(
        "/api/v1/auth/login",
        data={"username": "ai_usage_plain@example.com", "password": "TestPass123"},
    )
    plain = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert (await client.get("/api/v1/settings/ai-usage", headers=plain)).status_code == 403
    assert (await client.get("/api/v1/settings/ai-usage", headers=admin_headers)).status_code == 200


async def test_usage_endpoint_groups_by_month_task_and_model(sent, client, admin_user):
    headers = auth_headers(admin_user)
    await ai_client.call_chat([{"role": "user", "content": "hi"}], _config())
    await ai_client.call_chat(
        [{"role": "user", "content": "hi"}],
        _config(task=TASK_COLLABORATION_CHAT, base_url=LOCAL_OLLAMA_BASE_URL,
                model="gemma3:12b", api_key=""),
    )

    body = (await client.get("/api/v1/settings/ai-usage", headers=headers)).json()
    tasks = {b["key"]: b for b in body["by_task"]}
    models = {b["key"]: b for b in body["by_model"]}
    assert tasks[TASK_MAIL_DRAFT]["calls"] >= 1
    assert tasks[TASK_COLLABORATION_CHAT]["calls"] >= 1
    assert models["gemma3:12b"]["calls"] >= 1
    assert len(body["by_month"]) >= 1
    # The unrated cloud model is named rather than counted as free.
    assert "claude-sonnet-5" in body["unrated_models"]
    assert body["recent"]


async def test_rate_validation_refuses_nonsense(client, admin_user):
    headers = auth_headers(admin_user)
    bad_currency = await client.put(
        "/api/v1/settings/ai-rates/x", headers=headers,
        json={"input_per_million": "1", "output_per_million": "1", "currency": "DOLLARS"},
    )
    assert bad_currency.status_code == 422

    negative = await client.put(
        "/api/v1/settings/ai-rates/x", headers=headers,
        json={"input_per_million": "-1", "output_per_million": "1"},
    )
    assert negative.status_code == 422

    missing = await client.delete("/api/v1/settings/ai-rates/never-set", headers=headers)
    assert missing.status_code == 404


async def test_rates_round_trip(client, admin_user):
    headers = auth_headers(admin_user)
    await client.put(
        "/api/v1/settings/ai-rates/gpt-4o", headers=headers,
        json={"input_per_million": "2.5000", "output_per_million": "10.0000", "currency": "usd"},
    )
    listed = (await client.get("/api/v1/settings/ai-rates", headers=headers)).json()
    row = next(r for r in listed if r["model"] == "gpt-4o")
    assert row["currency"] == "USD"           # normalised on the way in
    assert Decimal(row["input_per_million"]) == Decimal("2.5")
    await client.delete("/api/v1/settings/ai-rates/gpt-4o", headers=headers)
