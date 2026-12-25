"""
AI reply drafting (Session 8) — provider-agnostic LLM client.

Decision D25 (scope-sync 2026-07-24): the draft call goes through a backend
proxy speaking the OpenAI-compatible chat-completions dialect. Start provider
is PPQ (account already exists for the bot); after the the production box migration
the same code can point at a local model (e.g. Ollama) by changing
MAIL_AI_BASE_URL / MAIL_AI_MODEL in .env — zero code change. That
swappability is why this is deliberately a thin HTTP client and not a
provider SDK.

Prompt structure (D27): fixed brand system prompt + optional per-draft
instructions + style imitation whenever a context item is flagged as a style
sample. The model returns PLAIN TEXT paragraphs — the frontend converts them
to editor paragraphs; asking an LLM for well-formed HTML fails too often to
be worth it for a draft the user edits anyway.

_call_llm is the single HTTP touchpoint — tests monkeypatch exactly there
(same pattern as mail_smtp._deliver).
"""
import logging
from dataclasses import dataclass, replace
from typing import Awaitable, Callable

from app.services import ai_client
from app.services.ai_provider import AiProviderConfig

logger = logging.getLogger(__name__)

# Per-item caps keep any single piece of context from dominating; oversized
# items are truncated, not refused (a cut-off context beats a failed draft).
#
# These were the ONLY limits until the extra round after Session 22, and that
# was the bug: eight items each inside its own 15,000-character allowance is a
# 31k-token request that violates nothing. The total now lives in
# `ai_client.context_budget`, which is what actually bounds the bill.
MAX_MAIL_BODY_CHARS = 8_000
MAX_CONTEXT_ITEM_CHARS = 15_000
MAX_DRAFT_CHARS = 20_000

# Aliases, not subclasses. The shared client raises these exact classes, so
# every existing `except mail_ai.MailAiProviderError` keeps catching the same
# thing. Session 22-A found the alternative the hard way: an `except` on a
# subclass nobody raised, which let every real provider failure through.
MailAiNotConfigured = ai_client.AiNotConfigured
MailAiProviderError = ai_client.AiProviderError


@dataclass(frozen=True)
class ContextItem:
    """One piece of drafting context, already resolved to text.

    is_style_sample: the item shows HOW to write (tone/register), not facts —
    the system prompt switches from brand voice to imitation when any item
    carries this flag (the operator 2026-07-19: "Ton/Stil aus Beispieltext ableiten").
    """
    label: str
    text: str
    is_style_sample: bool = False


def build_system_prompt(
    brand_name: str, has_style_reference: bool, business_about: str = "",
) -> str:
    tone_rule = (
        "- Style reference texts are provided in the context. Imitate their "
        "tone, register and typical phrasing INSTEAD of the default brand "
        "voice. Never copy facts out of a style reference — it shows how to "
        "write, not what is true."
        if has_style_reference
        else (
            "- Tone: warm, personal and professional (\"African warmth with "
            "Swiss precision\") — concise, no corporate filler."
        )
    )
    # ID-2: what the business is and where, from the installation
    # (`instance_values.AI_BUSINESS_ABOUT`), not instance A's town in the code.
    about = business_about.strip().rstrip(".")
    return (
        f"You draft email replies on behalf of a team member at {brand_name}."
        + (f" The business: {about}." if about else "")
        + "\n"
        "Rules:\n"
        "- Write ONLY the reply body as plain-text paragraphs separated by "
        "blank lines. No subject line, no markdown syntax, no HTML tags.\n"
        "- Reply in the language of the original mail.\n"
        f"{tone_rule}\n"
        "- You may close with a short sign-off line (e.g. \"Kind regards\") "
        "but do NOT add a name, job title or contact details — the system "
        "appends the sender's signature automatically.\n"
        "- Base every factual statement only on the original mail and the "
        "provided context. Where information is missing, phrase around it or "
        "leave a clearly visible placeholder like [DATE]."
    )


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "\n[... truncated ...]"


def build_user_prompt(
    original_from: str,
    original_subject: str,
    original_body: str,
    context_items: list[ContextItem],
    instructions: str | None = None,
    current_draft: str | None = None,
) -> str:
    parts = [
        "# Original mail",
        f"From: {original_from}",
        f"Subject: {original_subject}",
        "",
        _clip(original_body, MAX_MAIL_BODY_CHARS) or "(no body)",
    ]
    for item in context_items:
        marker = " [style reference]" if item.is_style_sample else ""
        parts += ["", f"# Context: {item.label}{marker}",
                  _clip(item.text, MAX_CONTEXT_ITEM_CHARS)]
    if instructions and instructions.strip():
        parts += ["", "# Instructions from the user", instructions.strip()]
    if current_draft and current_draft.strip():
        parts += [
            "", "# Current draft",
            _clip(current_draft, MAX_DRAFT_CHARS),
            "",
            "# Task",
            "Revise the current draft according to the instructions above. "
            "Return only the revised draft.",
        ]
    else:
        parts += ["", "# Task", "Write the reply now."]
    return "\n".join(parts)


async def _call_llm(
    messages: list[dict],
    config: AiProviderConfig,
    *,
    user_id: int | None = None,
    dropped_context_labels: tuple[str, ...] = (),
) -> str:
    """The seam the tests monkeypatch, kept where it has always been.

    The HTTP send, the input guard and the usage log moved to `ai_client` in the
    extra round after Session 22, because the channel assistant and the invoice
    scanner needed the same three things and had two copies between them. This
    stays as the named touchpoint so every existing test patch keeps working.
    """
    result = await ai_client.call_chat(
        messages, config, user_id=user_id, dropped_context_labels=dropped_context_labels
    )
    return result.content


@dataclass(frozen=True)
class DraftResult:
    text: str
    #: Context the budget could not fit. Named rather than silently absent: the
    #: user attached these on purpose, and "the draft ignored my attachment" has
    #: to be answerable.
    dropped_context_labels: tuple[str, ...] = ()
    #: Context that was kept but shortened to its relevant part (Session 22-C).
    #: A different fact from the one above and reported separately: "your
    #: attachment was ignored" and "your attachment was read in part" call for
    #: different reactions from the person about to press send.
    condensed_context_labels: tuple[str, ...] = ()


#: `(text, budget_chars, label) -> (text, dropped_window_count)`. Injected by the
#: caller rather than imported, because condensing needs an embedding provider
#: and this module must keep working without one — and because a service that
#: resolves its own provider config would need a database session, which is the
#: line this file has never crossed.
Condenser = Callable[[str, int, str], Awaitable[tuple[str, int]]]


#: An item is never condensed below this — under it, the extract is too small to
#: carry an answer and dropping the item outright is the more honest outcome.
MIN_CONDENSED_CHARS = 1_200


async def _condense_oversized(
    context_items: list[ContextItem],
    budget_tokens: int,
    condenser: "Condenser",
) -> tuple[list[ContextItem], list[str]]:
    """Shrink items by relevance before anything gets dropped (Session 22-C).

    The order matters and is the whole improvement: **condense first, drop
    second.** Before this, an attachment that did not fit was removed whole and
    named in "Left out to stay within the size limit" — the user attached a rate
    card and the draft went out without the rates. Now it keeps the part that
    answers this mail.

    **Style samples are never condensed.** They are in the context to show HOW
    the team writes, so ranking their paragraphs against the topic of the mail
    would keep the passages that talk about the subject and throw away the ones
    that demonstrate the voice — precisely backwards (D27).
    """
    if not context_items:
        return context_items, []
    fair_share = max(
        (budget_tokens * ai_client.CHARS_PER_TOKEN) // len(context_items),
        MIN_CONDENSED_CHARS,
    )
    out: list[ContextItem] = []
    notes: list[str] = []
    for item in context_items:
        if item.is_style_sample or len(item.text) <= fair_share:
            out.append(item)
            continue
        text, dropped = await condenser(item.text, fair_share, item.label)
        out.append(replace(item, text=text))
        if dropped:
            notes.append(f"{item.label} (kept the {dropped and 'relevant'} part)")
    return out, notes


async def _fit_context(
    context_items: list[ContextItem],
    config: AiProviderConfig,
    fixed_text: str,
    condenser: "Condenser | None" = None,
) -> tuple[list[ContextItem], tuple[str, ...], list[str]]:
    """Fit the context to the task budget: condense what is oversized, drop the rest.

    Only context is touched. The mail being replied to, the user's own
    instructions and the draft under revision are the question itself, and a
    question trimmed to fit is a different question (the operator’s choice in the
    scope-sync: "Kontext kürzen, Frage nie").
    """
    if not context_items:
        return [], (), []
    budget = ai_client.context_budget(config, ai_client.estimate_tokens(fixed_text))
    condensed_notes: list[str] = []
    if condenser is not None:
        context_items, condensed_notes = await _condense_oversized(
            context_items, budget, condenser
        )
    texts = [_clip(item.text, MAX_CONTEXT_ITEM_CHARS) for item in context_items]
    fitted = ai_client.fit_context_items(texts, [i.label for i in context_items], budget)
    kept = [context_items[i] for i in fitted.kept_indexes]
    if fitted.dropped_labels:
        logger.info(
            "AI draft context trimmed to fit %s tokens: dropped %s",
            config.max_input_tokens,
            ", ".join(fitted.dropped_labels),
        )
    return kept, fitted.dropped_labels, condensed_notes


async def generate_draft(
    brand_name: str,
    original_from: str,
    original_subject: str,
    original_body: str,
    context_items: list[ContextItem],
    config: AiProviderConfig,
    instructions: str | None = None,
    current_draft: str | None = None,
    user_id: int | None = None,
    condenser: Condenser | None = None,
    business_about: str = "",
) -> DraftResult:
    if not config.configured:
        raise MailAiNotConfigured(
            "AI drafting is not configured. Add an endpoint, a model and (for a cloud "
            "provider) a key in Settings -> AI."
        )

    # The un-droppable half, priced first so the context budget is what is
    # genuinely left over rather than a guess.
    fixed = build_user_prompt(
        original_from, original_subject, original_body, [], instructions, current_draft
    ) + build_system_prompt(brand_name, has_style_reference=False, business_about=business_about)
    kept_items, dropped_labels, condensed = await _fit_context(
        context_items, config, fixed, condenser
    )

    messages = [
        {
            "role": "system",
            "content": build_system_prompt(
                brand_name,
                has_style_reference=any(i.is_style_sample for i in kept_items),
                business_about=business_about,
            ),
        },
        {
            "role": "user",
            "content": build_user_prompt(
                original_from, original_subject, original_body,
                kept_items, instructions, current_draft,
            ),
        },
    ]
    draft = await _call_llm(
        messages, config, user_id=user_id, dropped_context_labels=dropped_labels
    )
    logger.info("AI draft generated via %s (%s chars)", config.model, len(draft))
    return DraftResult(
        text=draft,
        dropped_context_labels=dropped_labels,
        condensed_context_labels=tuple(condensed),
    )
