"""The one place an LLM request leaves this system.

Before this round there were two HTTP touchpoints — `mail_ai._call_llm` for
text (used by drafting AND the channel assistant) and
`document_scanner._call_vision` for images. Same dialect, same response shape,
two copies of the error handling, and no place to put anything that had to be
true of every call. Cost control needs exactly such a place, so both now come
through `call_chat`.

Two things happen here that could not happen anywhere else:

**The input budget (D143).** Per-item clips existed already; a total did not.
That is how a real mail draft reached 31k input tokens without violating any
limit: eight context items, each comfortably inside its own 15,000-character
allowance. The guard counts the ASSEMBLED request, which is the only number
that bounds what a provider bills for. Shaping happens upstream where the
structure is known (`fit_context_items`), and this function is the backstop
that refuses rather than sends when shaping was not enough. The user's own
question is never trimmed — only context is.

**The usage log (D144).** Providers return a `usage` block and both of ours do,
PPQ and Ollama alike; the old client read `choices[0].message.content` and threw
the rest away. Now every call leaves a row, including failures.

A note on the estimate: token counting here is a heuristic (characters over
four), deliberately, because the tokenizers of the models in play differ and
none of them ships in this container. That is fine for its job — a guard that
keeps a request near 12k rather than at 31k. It is NOT what the cost panel
reports: those numbers come from the provider's own `usage` block, so the
money is exact even though the gate is approximate.
"""
import logging
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional

import httpx
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import database
from app.models.ai_config import AiModelRate, AiUsageLog
from app.services.ai_provider import AiProviderConfig, endpoint_host, is_local_endpoint
from app.services import instance_arming, outbound_http

logger = logging.getLogger(__name__)

#: Characters per token. English lands near 4; German compounds a little above.
#: Under-estimating would let a request through, so the callers add headroom
#: rather than this constant being tuned optimistically.
CHARS_PER_TOKEN = 4

#: What one page image costs, roughly, on a vision endpoint. A base64 blob is
#: ~1.4 million characters for a page render, so measuring images the way text
#: is measured would make every scan look 300x over budget and block OCR
#: entirely. Three pages (document_scanner.MAX_PDF_PAGES) land near 4,800.
IMAGE_TOKEN_ESTIMATE = 1_600

#: Left free for the answer inside the input budget, so a task configured at
#: 12,000 does not produce a request that is exactly 12,000 and an answer that
#: has nowhere to go.
RESPONSE_HEADROOM_TOKENS = 600

#: The default ceiling on an answer. Deliberately still module-wide: a mail
#: reply and an OCR read have no business being longer, and a per-task setting
#: for them would be a knob nobody turns.
#:
#: ⚠️ **It is a DEFAULT since BLOG-3, not a law, and that came out of a
#: measurement.** Generating one article against the richer style corpus
#: produced exactly 2,000 completion tokens on production and stopped
#: mid-word — "…that had to thread" — which cost the draft its last gallery
#: marker. A cut-off article does not look like a budget running out; it looks
#: like a model losing the thread, and it silently drops content the push then
#: has to refuse. Callers whose answer is genuinely long-form pass their own.
MAX_OUTPUT_TOKENS = 2_000


class AiNotConfigured(RuntimeError):
    """No endpoint, no model, or no key where one is needed. Off, not broken."""


class AiProviderError(RuntimeError):
    """The provider answered with an error, or with something unusable."""


class AiInputTooLarge(AiProviderError):
    """The request exceeded its budget even after context was dropped.

    A subclass of the provider error on purpose, so callers that only catch the
    general case still behave sanely — Session 22-A found the opposite mistake
    (an `except` on a subclass that the raiser never used, which let every real
    provider failure through) and this is the shape that does not repeat it.
    """


# ── Estimating ───────────────────────────────────────────────────

def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, len(text) // CHARS_PER_TOKEN)


def estimate_message_tokens(messages: list[dict]) -> int:
    """Rough size of an assembled chat request, images included."""
    total = 0
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            total += estimate_tokens(content)
            continue
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    total += estimate_tokens(part.get("text", ""))
                else:
                    total += IMAGE_TOKEN_ESTIMATE
    return total


# ── Shaping context to fit ───────────────────────────────────────

@dataclass(frozen=True)
class FittedContext:
    kept_indexes: tuple[int, ...]
    dropped_labels: tuple[str, ...]

    @property
    def trimmed(self) -> bool:
        return bool(self.dropped_labels)


def fit_context_items(texts: list[str], labels: list[str], budget_tokens: int) -> FittedContext:
    """Choose which context blocks survive a budget, largest dropped first.

    Largest-first maximises how many pieces of context the model still sees:
    dropping one 9,000-token attachment keeps seven small ones, where dropping
    from the end would lose all seven to keep the big one. What falls out is
    named to the caller, and from there to the user — silent trimming would
    turn "the model ignored my attachment" into an unanswerable complaint.

    Whole blocks are dropped rather than shortened. A half-read invoice invites
    a confident answer built on the half that survived, which is a worse failure
    than a visibly missing one.
    """
    if budget_tokens <= 0:
        return FittedContext(kept_indexes=(), dropped_labels=tuple(labels))

    sizes = [estimate_tokens(text) for text in texts]
    order = sorted(range(len(texts)), key=lambda i: sizes[i], reverse=True)
    kept = set(range(len(texts)))
    running = sum(sizes)
    dropped: list[int] = []
    for index in order:
        if running <= budget_tokens:
            break
        kept.discard(index)
        dropped.append(index)
        running -= sizes[index]

    return FittedContext(
        kept_indexes=tuple(sorted(kept)),
        # Reported in the caller's original order, which is the order the user
        # attached them in and therefore the order they think about them in.
        dropped_labels=tuple(labels[i] for i in sorted(dropped)),
    )


def context_budget(config: AiProviderConfig, fixed_tokens: int) -> int:
    """What is left for droppable context once the un-droppable parts are counted."""
    return config.max_input_tokens - RESPONSE_HEADROOM_TOKENS - fixed_tokens


# ── Usage accounting ─────────────────────────────────────────────

@dataclass
class UsageRecord:
    task: str
    model: str
    base_url: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    duration_ms: int = 0
    ok: bool = True
    error: Optional[str] = None
    context_trimmed: bool = False
    user_id: Optional[int] = None


async def _price(session: AsyncSession, model: str, usage: UsageRecord) -> tuple[
    Optional[Decimal], Optional[str]
]:
    """Money for this call, as of now, or (None, None) when unknowable.

    A local endpoint is free by construction, not by data entry: nobody invoices
    for a packet that stayed on the LAN. Everything else needs a rate on file,
    and its absence is reported as unknown rather than as zero — a cost panel
    that shows a confident 0.00 for an unrated cloud model is worse than one
    that says which model needs a price.
    """
    if is_local_endpoint(usage.base_url):
        return Decimal("0"), None
    rate = await session.get(AiModelRate, model)
    if rate is None:
        return None, None
    cost = (
        Decimal(usage.prompt_tokens) * rate.input_per_million
        + Decimal(usage.completion_tokens) * rate.output_per_million
    ) / Decimal(1_000_000)
    return cost.quantize(Decimal("0.000001")), rate.currency


async def record_usage(usage: UsageRecord) -> None:
    """Persist one call, in a session of its own.

    Deliberately NOT the caller's request session. A cost fact should survive
    the rollback of whatever business operation failed around it, and the
    automatic intake loop holds uncommitted state across its scan call — writing
    through its session would quietly commit a half-updated file record as a
    side effect of logging. Logging must not be able to change the caller's
    transaction.

    Never raises: a failed write here would turn a working draft into an error.
    """
    try:
        async with database.AsyncSessionLocal() as session:
            cost, currency = await _price(session, usage.model, usage)
            session.add(
                AiUsageLog(
                    task=usage.task,
                    model=usage.model,
                    endpoint_host=endpoint_host(usage.base_url),
                    local=is_local_endpoint(usage.base_url),
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    total_tokens=usage.total_tokens,
                    duration_ms=usage.duration_ms,
                    ok=usage.ok,
                    error=(usage.error or None),
                    context_trimmed=usage.context_trimmed,
                    cost=cost,
                    cost_currency=currency,
                    user_id=usage.user_id,
                )
            )
            await session.commit()
    except Exception:  # pragma: no cover - logging must never break a call
        logger.warning("Could not record AI usage for task %s", usage.task, exc_info=True)


# ── The call ─────────────────────────────────────────────────────

async def _post(url: str, payload: dict, headers: dict, timeout: int) -> httpx.Response:
    """The single HTTP send. Tests monkeypatch exactly here.

    The channel follows the destination, not the task: the same task can be
    routed to Ollama today and to PPQ tomorrow (`is_local_endpoint`).
    """
    async with outbound_http.client(
        instance_arming.ai_channel_for(url), context=f"AI call to {endpoint_host(url)}",
        timeout=timeout,
    ) as client:
        return await client.post(url, json=payload, headers=headers)


def _headers(config: AiProviderConfig) -> dict:
    # A local Ollama ignores Authorization; sending an empty bearer to a cloud
    # provider produces a confusing 401, so the header is simply omitted when
    # there is no key.
    if config.keyless:  # the proxy holds the key; a header would break the enclave call
        return {}
    return {"Authorization": f"Bearer {config.api_key}"} if config.api_key else {}


@dataclass(frozen=True)
class ChatResult:
    content: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    dropped_context_labels: tuple[str, ...] = field(default_factory=tuple)


async def call_chat(
    messages: list[dict],
    config: AiProviderConfig,
    *,
    user_id: Optional[int] = None,
    dropped_context_labels: tuple[str, ...] = (),
    max_output_tokens: Optional[int] = None,
    response_format: Optional[dict] = None,
    reasoning_effort: Optional[str] = None,
    temperature: Optional[float] = None,
) -> ChatResult:
    """Send one chat completion, guarded and logged.

    `response_format` and `reasoning_effort` (BOT-1b, D199) are passed through
    only when given, so no existing caller's request changes. The assistant's
    local stages use them: a JSON schema the server constrains the output to,
    and "none" for a model that thinks by default (measured with a 4B model on
    Ollama 0.20.6: without it the thinking used the whole output budget and the
    answer came back empty). The caller still validates what comes back: a
    schema constrains the shape, never the content.

    `temperature` likewise. The assistant sends 0 with every local call that
    fills a schema: picking facts out of a record is not a place for chance.

    `dropped_context_labels` is what the caller already removed to fit the
    budget; it travels through so the usage row records that this answer saw
    less than the user attached.

    `max_output_tokens` overrides `MAX_OUTPUT_TOKENS` for a caller whose answer
    is legitimately long — see the constant for the measurement that made it a
    default rather than a law. It does NOT touch the input budget: the two are
    separate limits, and `config.max_input_tokens` still governs what goes in.
    """
    if not config.configured:
        raise AiNotConfigured(
            f"{config.task} is not configured. Set an endpoint, a model and (for a cloud "
            "provider) a key in Settings -> AI."
        )

    estimated = estimate_message_tokens(messages)
    if estimated > config.max_input_tokens:
        # The backstop. Reached only when shaping upstream was not enough — for
        # example a single un-droppable body larger than the whole budget. A
        # clear refusal beats sending it: the point of the limit is that the
        # expensive request cannot happen, not that it happens with a warning.
        raise AiInputTooLarge(
            f"This request is about {estimated:,} tokens, over the {config.max_input_tokens:,} "
            f"limit for {config.task}. Remove some context, or raise the limit in "
            "Settings -> AI."
        )

    usage = UsageRecord(
        task=config.task,
        model=config.model,
        base_url=config.base_url,
        context_trimmed=bool(dropped_context_labels),
        user_id=user_id,
    )
    url = config.base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": config.model,
        "messages": messages,
        "max_tokens": max_output_tokens or MAX_OUTPUT_TOKENS,
    }
    if response_format is not None:
        payload["response_format"] = response_format
    if reasoning_effort is not None:
        payload["reasoning_effort"] = reasoning_effort
    if temperature is not None:
        payload["temperature"] = temperature

    started = time.monotonic()
    try:
        response = await _post(url, payload, _headers(config), config.timeout_seconds)
    except httpx.HTTPError as exc:
        # ⚠️ **`str()` on an httpx TIMEOUT is the empty string**, so the obvious
        # f-string produced "AI provider unreachable: " and stopped there —
        # measured in BLOG-2 against a local model that could not finish three
        # article generations inside the 90 second budget. Three of those
        # sentences on one screen say nothing at all about what went wrong, and
        # "unreachable" is actively misleading: the provider answered every
        # connection, it just answered slowly.
        #
        # The class name is the fallback because it is never empty, and a
        # timeout additionally names the number that has to change and where it
        # lives. Nothing else about this path is altered — mail drafting and
        # OCR get the same sentence, and they had the same silence.
        # ⚠️ And a timeout does not say "unreachable" any more, because it was
        # not: every connection was accepted. Two different sentences for two
        # different problems, one of which is fixed by a number and the other
        # by a network.
        if isinstance(exc, httpx.TimeoutException):
            detail = (
                f"The AI provider did not answer within {config.timeout_seconds}s "
                f"({type(exc).__name__}). A long generation can need more time "
                "than the configured timeout allows."
            )
        else:
            detail = f"AI provider unreachable: {str(exc) or type(exc).__name__}"
        usage.ok = False
        usage.error = detail[:500]
        usage.duration_ms = int((time.monotonic() - started) * 1000)
        await record_usage(usage)
        raise AiProviderError(detail) from exc

    usage.duration_ms = int((time.monotonic() - started) * 1000)

    if response.status_code != 200:
        # Provider error bodies name the problem (bad model slug, quota, ...) —
        # surface a clipped version, same trusted-3-users pragma as /mail/poll.
        detail = f"AI provider returned {response.status_code}: {response.text[:300]}"
        usage.ok = False
        usage.error = detail[:500]
        await record_usage(usage)
        raise AiProviderError(detail)

    try:
        body = response.json()
        content = body["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        usage.ok = False
        usage.error = f"unexpected payload: {response.text[:200]}"
        await record_usage(usage)
        raise AiProviderError(
            f"AI provider returned an unexpected payload: {response.text[:300]}"
        ) from exc

    reported = body.get("usage") or {}
    # BOT-1e, measured on instance B (2026-11-30): PPQ answers a model named
    # in the catalog's form ("anthropic/claude-sonnet-5") with Anthropic's
    # field names, `input_tokens`/`output_tokens`. Read only the OpenAI names
    # and every such call lands in the cost log with 0 tokens, priced 0.
    # Run-through BOT-1e (2026-11-30): in that form the input is split three
    # ways, and PPQ put almost all of it in `cache_creation_input_tokens`
    # (measured 3,774 against 2 `input_tokens`). All three are input; the operator
    # chose to count them at the input price (a cache write costs ~25% more
    # there, a read less; no columns of their own). OpenAI's `prompt_tokens`
    # already includes its cached tokens, so it is taken as it is.
    if "prompt_tokens" in reported:
        usage.prompt_tokens = int(reported.get("prompt_tokens") or 0)
    else:
        usage.prompt_tokens = sum(int(reported.get(k) or 0) for k in (
            "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    usage.completion_tokens = int(reported.get("completion_tokens") or reported.get("output_tokens") or 0)
    usage.total_tokens = int(
        reported.get("total_tokens") or usage.prompt_tokens + usage.completion_tokens
    )

    if not isinstance(content, str) or not content.strip():
        usage.ok = False
        usage.error = "empty completion"
        await record_usage(usage)
        raise AiProviderError("AI provider returned an empty answer")

    await record_usage(usage)
    return ChatResult(
        content=content.strip(),
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        dropped_context_labels=tuple(dropped_context_labels),
    )


async def call_embedding(
    texts: list[str], config: AiProviderConfig, *, user_id: Optional[int] = None
) -> list[list[float]]:
    """Vectors for a batch of texts.

    Wired and tested, called by nothing yet (D140). It exists now because the
    embedding slot exists now, and a configuration slot whose call path was
    never exercised is a slot that turns out to be wrong on the day something
    needs it. The endpoint differs from every other call here — /embeddings, not
    /chat/completions — which is the whole reason this task never falls back to
    the chat default.
    """
    if not config.configured:
        raise AiNotConfigured("Embeddings are not configured.")

    usage = UsageRecord(
        task=config.task, model=config.model, base_url=config.base_url, user_id=user_id
    )
    url = config.base_url.rstrip("/") + "/embeddings"
    started = time.monotonic()
    try:
        response = await _post(
            url, {"model": config.model, "input": texts}, _headers(config), config.timeout_seconds
        )
    except httpx.HTTPError as exc:
        usage.ok = False
        usage.error = str(exc)[:500]
        usage.duration_ms = int((time.monotonic() - started) * 1000)
        await record_usage(usage)
        raise AiProviderError(f"Embedding provider unreachable: {exc}") from exc

    usage.duration_ms = int((time.monotonic() - started) * 1000)
    if response.status_code != 200:
        usage.ok = False
        usage.error = f"{response.status_code}: {response.text[:200]}"
        await record_usage(usage)
        raise AiProviderError(
            f"Embedding provider returned {response.status_code}: {response.text[:300]}"
        )
    try:
        body = response.json()
        vectors = [item["embedding"] for item in body["data"]]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        usage.ok = False
        usage.error = f"unexpected payload: {response.text[:200]}"
        await record_usage(usage)
        raise AiProviderError("Embedding provider returned an unexpected payload") from exc

    reported = body.get("usage") or {}
    usage.prompt_tokens = int(reported.get("prompt_tokens") or 0)
    usage.total_tokens = int(reported.get("total_tokens") or usage.prompt_tokens)
    await record_usage(usage)
    return vectors


def probe_models_url(base_url: str) -> str:
    return base_url.rstrip("/") + "/models"


async def _model_list_payload(base_url: str, api_key: str, timeout: int) -> list[dict]:
    """The `data` array of an endpoint's /models answer. Raises `AiProviderError`."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        async with outbound_http.client(
            instance_arming.ai_channel_for(base_url),
            context=f"model list from {endpoint_host(base_url)}", timeout=timeout,
        ) as client:
            response = await client.get(probe_models_url(base_url), headers=headers)
    except httpx.HTTPError as exc:
        raise AiProviderError(str(exc)) from exc
    if response.status_code != 200:
        raise AiProviderError(f"{response.status_code}: {response.text[:200]}")
    try:
        data = response.json()["data"]
    except (ValueError, KeyError, TypeError) as exc:
        raise AiProviderError("unexpected model list payload") from exc
    if not isinstance(data, list):
        raise AiProviderError("unexpected model list payload")
    return [item for item in data if isinstance(item, dict)]


async def list_provider_models(base_url: str, api_key: str, timeout: int = 8) -> list[str]:
    """The models an OpenAI-compatible endpoint admits to having.

    Both providers implement it: Ollama lists what is pulled, PPQ lists what the
    account may call. Raises `AiProviderError` on anything else, and the caller
    degrades to a free-text field rather than blocking the save — an admin must
    be able to configure a provider that happens to be down right now.
    """
    data = await _model_list_payload(base_url, api_key, timeout)
    return sorted({str(item["id"]) for item in data if item.get("id")})


@dataclass(frozen=True)
class ProviderPrice:
    input_per_million: Decimal
    output_per_million: Decimal
    currency: str


def parse_model_prices(data: list[dict]) -> dict[str, ProviderPrice]:
    """Per-token prices from a /models payload, keyed by id AND by every alias.

    PPQ publishes `pricing.input_per_1M_tokens` / `output_per_1M_tokens` with a
    currency on each model (AI-SET-1, read 2026-11-30: 388 models, all priced,
    all USD). Aliases count because the usage log records the name the call
    was made with, and `claude-sonnet-5.5` is the same model as
    `anthropic/claude-sonnet-5.5` there. Anything that is not a per-token price
    with two numbers and a currency is skipped rather than guessed: a wrong
    prefilled price is worse than an empty field. Ollama has no `pricing`, so
    it yields nothing, which is right — local calls cost nothing.
    """
    prices: dict[str, ProviderPrice] = {}
    #: short name -> {model id: price}; keyed by id so a model whose id AND
    #: alias carry a vendor prefix still counts once.
    short_names: dict[str, dict[str, ProviderPrice]] = {}
    for item in data:
        pricing = item.get("pricing")
        if not isinstance(pricing, dict) or pricing.get("type", "per_token") != "per_token":
            continue
        try:
            price = ProviderPrice(
                input_per_million=Decimal(str(pricing["input_per_1M_tokens"])),
                output_per_million=Decimal(str(pricing["output_per_1M_tokens"])),
                currency=str(pricing.get("currency") or "").strip().upper(),
            )
        except (KeyError, TypeError, ArithmeticError, ValueError):
            continue
        if len(price.currency) != 3 or price.input_per_million < 0 or price.output_per_million < 0:
            continue
        names = [item.get("id"), *(item.get("aliases") or [])]
        for name in names:
            if isinstance(name, str) and name.strip():
                prices.setdefault(name.strip(), price)
                short = name.strip().rsplit("/", 1)[-1]
                if short != name.strip():
                    short_names.setdefault(short, {})[str(item.get("id"))] = price
    # The vendor-less name, measured on the dev log (2026-11-30): calls went out
    # as `claude-sonnet-5`, PPQ accepted it, and lists the model only as
    # `anthropic/claude-sonnet-5` with no alias. Matched by the part after the
    # last "/" — but only when exactly ONE model has that short name, so two
    # vendors' `…/large` can never lend each other a price.
    for short, found in short_names.items():
        if short not in prices and len(found) == 1:
            prices[short] = next(iter(found.values()))
    return prices


async def list_provider_prices(base_url: str, api_key: str, timeout: int = 8) -> dict[str, ProviderPrice]:
    """`parse_model_prices` over the endpoint's live list. Raises `AiProviderError`.

    Asked WITHOUT a key first: a price list is public at PPQ, and measured on
    the dev box (2026-11-30) PPQ answers 401 to a revoked key where the same
    request without one gets the full list. The key is the fallback for a
    provider that only lists models to its customers.
    """
    try:
        return parse_model_prices(await _model_list_payload(base_url, "", timeout))
    except AiProviderError:
        if not api_key:
            raise
    return parse_model_prices(await _model_list_payload(base_url, api_key, timeout))
