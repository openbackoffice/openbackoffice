"""Per-task LLM routing, the call log behind it, and the price list (Extra round
after Session 22, D140/D143/D144).

Until now there were exactly two hard-coded slots — mail drafting and OCR — each
living as six `app_settings` rows. That was enough while one PPQ account served
both. It stopped being enough the moment the goal became steering cost, because
cost is a property of the CALL, and the call has more shapes than two:

    mail_draft          a guest reply, quality matters, occasional
    ocr                 a scanned invoice, vision, ~1 cent, rare
    collaboration_chat  a question in a channel, chatty, cheap per call, frequent
    embedding           a vector, not a completion at all
    default             what an unconfigured task falls back to

`default` is a config row, never a task anyone calls.

The one asymmetry worth stating out loud, because it is the kind that breaks
silently: **`embedding` does NOT fall back to `default`.** Every other task
resolves task -> default -> environment, and that is right for them, because
they all POST to /chat/completions and a chat model is a chat model. An
embedding call goes to /embeddings and needs a model that produces vectors.
Handing it the chat default would send a text model to the wrong endpoint and
fail at the provider, which is a confusing way to learn about a fallback chain.
So it resolves task -> environment -> its own local default, and the chain
function refuses to consult `default` for it at all.
"""
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, Numeric
from sqlmodel import Field, SQLModel


class AiTaskConfig(SQLModel, table=True):
    """Where ONE kind of AI call goes, and how much context it may carry.

    Keyed on the task name rather than a surrogate id: the set is enumerated in
    `services/ai_provider.TASKS`, one row per task at most, and a string key
    makes the fallback lookup a dict access instead of a join. Same shape as
    `app_settings`, which these rows replace.

    Every field is optional in the "" sense rather than the NULL sense: an empty
    string means "not configured here, ask the next link in the chain". That
    keeps the migration from the old settings rows lossless — they used exactly
    the same convention — and it means clearing a field in the UI restores the
    fallback instead of storing a decision to be blank.
    """

    __tablename__ = "ai_task_configs"

    task: str = Field(primary_key=True)

    base_url: str = Field(default="")
    model: str = Field(default="")

    #: Fernet ciphertext, never returned by any endpoint. Empty for a local
    #: provider: Ollama has no billing relationship and therefore no key, which
    #: is why `configured` cannot simply mean "a key is set" any more.
    api_key_enc: str = Field(default="")

    #: The cost ceiling that is not about money (D143). NULL = use the built-in
    #: default for this task. Counted on the assembled request, so it bounds
    #: what any caller can possibly send, not what one caller remembered to trim.
    max_input_tokens: Optional[int] = Field(default=None)

    updated_at: datetime = Field(default_factory=datetime.utcnow)
    updated_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")


class AiUsageLog(SQLModel, table=True):
    """One row per LLM request, successful or not.

    New in this round. The premise of "show the usage data we already have" did
    not survive contact with the code: the shared client read
    `choices[0].message.content` and dropped the `usage` block on the floor, so
    there was nothing to show. Both providers in play return it — PPQ and
    Ollama alike — so the fix is to stop discarding it.

    Failures are logged too, with `ok=False`. A provider outage that burns a
    minute of timeout costs no money but is exactly what you want to see when
    asking "why did drafting feel broken on Tuesday".

    `cost` is a SNAPSHOT, computed at call time from whatever rate was on file
    then, and never recomputed. Same rule as the POS receipt (Session 16): a
    price list that changes must not silently rewrite what last month cost. A
    NULL cost means no rate was on file, which the panel says out loud rather
    than showing a confident zero.
    """

    __tablename__ = "ai_usage_log"

    id: Optional[int] = Field(default=None, primary_key=True)

    #: UTC, like every other stored timestamp; rendered in business time by the
    #: reader (D114).
    created_at: datetime = Field(default_factory=datetime.utcnow, index=True)

    task: str = Field(index=True)
    model: str = Field(index=True)

    #: Host only, never the full URL and never the key. Enough to tell a local
    #: endpoint from a cloud one in the panel, and to notice a task quietly
    #: pointing somewhere unexpected.
    endpoint_host: str = Field(default="")

    #: True when the endpoint is loopback or RFC1918, i.e. self-hosted. Decided
    #: from the URL rather than from a checkbox so it cannot be wrong: nobody
    #: invoices you for a call that never left the LAN, whatever the config says.
    local: bool = Field(default=False)

    prompt_tokens: int = Field(default=0)
    completion_tokens: int = Field(default=0)
    total_tokens: int = Field(default=0)

    #: Round trip including the provider's queue, not our own prompt building.
    duration_ms: int = Field(default=0)

    ok: bool = Field(default=True)
    #: Clipped provider message when `ok` is false. Never the request body.
    error: Optional[str] = Field(default=None)

    #: True when the input guard dropped context to fit the budget (D143). Makes
    #: "the answer ignored my attachment" answerable after the fact.
    context_trimmed: bool = Field(default=False)

    #: Money as of the moment of the call; NULL when no rate was on file.
    cost: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(14, 6)))
    #: Snapshot too. AI is billed in USD while the business runs in ZAR, and
    #: converting at read time would invent an exchange rate nobody agreed to.
    cost_currency: Optional[str] = Field(default=None)

    #: Who triggered it. A nullable stamp: the purge (D52) clears it and keeps
    #: the cost fact, which is the correct trade for an accounting row.
    user_id: Optional[int] = Field(default=None, foreign_key="users.id")


class AiModelRate(SQLModel, table=True):
    """What a provider charges for one model, per million tokens.

    Per MILLION rather than per thousand because that is the unit every provider
    quotes in today; the point of this table is that the operator can copy the number
    off a pricing page without doing arithmetic first.

    Deliberately NOT seeded with values. Inventing prices for models I cannot
    check would produce a cost panel that looks authoritative and is wrong,
    which is worse than one that says "no rate on file for claude-sonnet-5" and
    links to the field where you put it. Local models need no row at all: a call
    to a private address is free by construction, not by data entry.
    """

    __tablename__ = "ai_model_rates"

    #: The slug as the provider knows it, which is the same string the usage log
    #: records — so the join is exact and a renamed model shows up as unrated
    #: rather than silently inheriting the old price.
    model: str = Field(primary_key=True)

    input_per_million: Decimal = Field(sa_column=Column(Numeric(12, 4)))
    output_per_million: Decimal = Field(sa_column=Column(Numeric(12, 4)))

    #: Free text three-letter code. One currency per model, summed per currency
    #: in the panel: mixing USD and ZAR into one total would be a made-up number.
    currency: str = Field(default="USD")

    updated_at: datetime = Field(default_factory=datetime.utcnow)
    updated_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
