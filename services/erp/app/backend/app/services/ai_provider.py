"""Which model answers which kind of question, and where that model lives.

Session 20 put the PPQ key in the database instead of `.env`, for the reason
Session 18 had already established with the mailboxes: a credential you have to
SSH in to change is a credential that silently expires. This round keeps that
and generalises the other axis. There used to be two hard-coded capabilities,
mail drafting and OCR. There are now five enumerated TASKS, because the thing
worth steering is cost, and cost is a property of the call:

    a channel question is cheap, frequent, and tolerant  -> a local model
    an invoice scan is rare, needs vision, ~1 cent       -> the cloud
    a guest reply is occasional and quality-sensitive    -> your choice

Resolution, per field, first non-empty wins:

    task row  ->  `default` row  ->  environment

with ONE deliberate exception, spelled out in `models/ai_config.py` and
enforced by `_chain()` below: **`embedding` never consults `default`.** The
chat default is a chat model at /chat/completions; an embedding call goes to
/embeddings and needs a model that returns vectors. Letting the generic chain
apply would turn a missing embedding config into a provider-side type error
instead of an honest "not configured".

`configured` also changed meaning, and had to. It used to be "a key is set".
A self-hosted Ollama has no billing relationship and therefore no key, so under
the old rule the local option would have reported itself broken. It now means
"we know where to go and what to ask for, and either we can authenticate or the
endpoint is on our own network".
"""
import ipaddress
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional
from urllib.parse import urlparse

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.core.secrets import SecretDecryptionError, decrypt_secret
from app.models.ai_config import AiTaskConfig
from app.services import model_catalog

logger = logging.getLogger(__name__)

# ── The task registry ────────────────────────────────────────────

TASK_DEFAULT = "default"
TASK_MAIL_DRAFT = "mail_draft"
TASK_OCR = "ocr"
TASK_COLLABORATION_CHAT = "collaboration_chat"
TASK_EMBEDDING = "embedding"
TASK_CONTENT_DRAFT = "content_draft"
TASK_CONTENT_TRANSLATE = "content_translate"
TASK_MEETING_MINUTES = "meeting_minutes"
TASK_MEETING_MINUTES_PRIVATE = "meeting_minutes_private"
TASK_INTERVIEW_ARTICLE = "interview_article"
TASK_INTERVIEW_ARTICLE_PRIVATE = "interview_article_private"
TASK_BOT_PLAN = "bot_plan"
TASK_BOT_DISTILL = "bot_distill"
TASK_BOT_ANSWER = "bot_answer"
TASK_BOT_ANSWER_CLOUD = "bot_answer_cloud"
TASK_BOT_PLAN_CLOUD = "bot_plan_cloud"
TASK_BOT_DRAFT = "bot_draft"
TASK_BOT_DRAFT_CLOUD = "bot_draft_cloud"

#: The assistant's local stages (D199) and the catalog lane each takes its model
#: from when nothing else names one. Their environment layer is the local model
#: server (`AI_LOCAL_BASE_URL`), never the chat default.
LOCAL_BOT_LANES: dict[str, str] = {
    TASK_BOT_PLAN: "plan.local",
    TASK_BOT_DISTILL: "distill.local",
    TASK_BOT_ANSWER: "chat.local",
    # BOT-1c (D200): a voice message to a CRM draft, a fixed JSON shape like
    # the plan, so it takes the planning lane.
    TASK_BOT_DRAFT: "plan.local",
}

#: The tasks that go through the private (TEE) proxy and must never inherit the
#: ordinary chat configuration. One environment branch serves both.
PRIVATE_LANE_TASKS: tuple[str, ...] = (TASK_MEETING_MINUTES_PRIVATE, TASK_INTERVIEW_ARTICLE_PRIVATE)

KIND_CHAT = "chat"
KIND_VISION = "vision"
KIND_EMBEDDING = "embedding"


# ── Groups on Settings → AI (AI-SET-1, the operator 2026-11-30) ─────────────────
#
# The screen had grown into one list of task cards in registry order. Each task
# belongs to the module (or feature) that makes the call, so the screen groups
# by that, and a group whose module is off on this installation is not shown:
# a task nobody here can trigger is a setting nobody here can reason about.
# Hiding is a matter of the SCREEN only. The stored row, its key and the cost
# history stay, and come back the moment the module is switched on again.

GROUP_GENERAL = "general"
GROUP_MAIL = "mail"
GROUP_DOCUMENTS = "documents"
GROUP_STREAMS = "streams"
GROUP_MARKETING = "marketing"
GROUP_MEETINGS = "meetings"
GROUP_ASSISTANT = "assistant"


@dataclass(frozen=True)
class AiGroup:
    key: str
    label: str
    #: The module (`app.core.permissions.MODULES`) the group's calls come from.
    #: None = shown on every installation.
    module: Optional[str]


#: In the order the screen shows them.
GROUPS: tuple[AiGroup, ...] = (
    AiGroup(GROUP_GENERAL, "General", None),
    AiGroup(GROUP_MAIL, "Mail", "mail"),
    AiGroup(GROUP_DOCUMENTS, "Documents", "finance"),
    AiGroup(GROUP_STREAMS, "Streams", "collaboration"),
    AiGroup(GROUP_MARKETING, "Marketing and content", "marketing"),
    AiGroup(GROUP_MEETINGS, "Meetings", "contacts"),
    # Not a module: the messenger bot is a CHANNEL (`instance_arming`), and the
    # stages exist on an installation that uses it. See `task_unavailable`.
    AiGroup(GROUP_ASSISTANT, "Messenger assistant", None),
)
_GROUP_BY_KEY: dict[str, AiGroup] = {g.key: g for g in GROUPS}


@dataclass(frozen=True)
class AiTask:
    key: str
    label: str
    description: str
    kind: str
    #: Used when the row leaves `max_input_tokens` NULL. Chosen per task rather
    #: than one global number because the shapes differ by an order of
    #: magnitude: a channel question is a paragraph, an invoice is three images.
    default_max_input_tokens: int
    #: False only for `embedding` (and for `default` itself, which IS the link).
    inherits_default: bool = True
    #: The endpoint holds the key itself and a client key must NOT be sent:
    #: PPQ's private-mode proxy encrypts every header into the enclave request,
    #: and a stray `Authorization` makes the enclave answer 500 (known-context,
    #: FB4). A stored key is ignored for such a task, by construction.
    keyless: bool = False
    #: Which section of Settings → AI shows it (`GROUPS`). Required in effect:
    #: a task that names none raises at import, because it would otherwise land
    #: in "General" and show on installations that cannot make the call. The
    #: one exception is a `bot_*` key, which is the messenger assistant by
    #: naming convention. That exception exists so parallel sessions can add a
    #: stage (BOT-1f: `bot_draft_cloud`) without both PRs having to touch the
    #: same lines, whichever merges second.
    group: str = ""

    def __post_init__(self) -> None:
        if self.group:
            if self.group not in _GROUP_BY_KEY:
                raise ValueError(f"AI task {self.key!r} names an unknown group {self.group!r}")
            return
        if self.key.startswith("bot_"):
            object.__setattr__(self, "group", GROUP_ASSISTANT)
            return
        raise ValueError(f"AI task {self.key!r} needs a group (ai_provider.GROUPS)")


TASKS: tuple[AiTask, ...] = (
    AiTask(
        key=TASK_DEFAULT,
        group=GROUP_GENERAL,
        label="Default",
        description=(
            "What every other task falls back to when its own fields are empty. "
            "Not called directly."
        ),
        kind=KIND_CHAT,
        default_max_input_tokens=12_000,
        inherits_default=False,
    ),
    AiTask(
        key=TASK_MAIL_DRAFT,
        group=GROUP_MAIL,
        label="Mail drafting",
        description="Reply drafts in the mail module, including style samples and pinned context.",
        kind=KIND_CHAT,
        # The measured 31k call was a mail draft: every context item was inside
        # its own 15,000-character clip, and there was no total. 12k is roughly
        # a long mail plus three substantial attachments.
        default_max_input_tokens=12_000,
    ),
    AiTask(
        key=TASK_OCR,
        group=GROUP_DOCUMENTS,
        label="Document scanning (OCR)",
        description="Reading supplier invoices. Needs a vision model; a text model cannot do this.",
        kind=KIND_VISION,
        # A backstop, not the real control: `document_scanner.MAX_PDF_PAGES`
        # already caps a scan at three images, which lands near 5k by the
        # estimate below. If this number ever bites, something upstream changed.
        default_max_input_tokens=16_000,
    ),
    AiTask(
        key=TASK_COLLABORATION_CHAT,
        group=GROUP_STREAMS,
        label="Channel assistant",
        description="The assistant in a Streams channel (@ and its name). The most frequent call, and the cheapest to move.",
        kind=KIND_CHAT,
        default_max_input_tokens=8_000,
    ),
    AiTask(
        key=TASK_CONTENT_DRAFT,
        group=GROUP_MARKETING,
        label="Article drafting",
        description=(
            "Blog article variants in the marketing composer, written against the company's "
            "voice specification and its own published articles as style anchors."
        ),
        kind=KIND_CHAT,
        # ⚠️ **Its own row rather than borrowing `mail_draft`**, and the reason
        # is that the two calls want different answers to the same question. A
        # mail reply is short and frequent; an article is one long answer built
        # on a ~15,000-character style corpus, and it is the call most worth
        # pointing at a stronger model. Sharing a row would have made "use the
        # cheap local model for replies" and "use a good model for articles"
        # mutually exclusive.
        #
        # It costs one registry entry and one seeded row. Deliberately NOT the
        # `id_ocr` case the operator declined in S26 (F3): that one would have needed
        # its own branch in `_env_layer` or it would have silently inherited the
        # wrong environment. This key needs no branch — it falls through to the
        # generic `mail_ai_*` layer below, which is the correct fallback for any
        # chat task.
        #
        # 12k like mail drafting: measured, the assembled prompt is ~6,600
        # tokens (voice spec ~375, six style anchors ~3,750, material and its
        # picture descriptions ~2,500). The headroom is what lets the corpus
        # grow before `fit_context_items` starts dropping anchors.
        default_max_input_tokens=12_000,
    ),
    AiTask(
        key=TASK_CONTENT_TRANSLATE,
        group=GROUP_MARKETING,
        label="Article translation",
        description=(
            "The German reading copy of an article, mailed to its author when the English "
            "one goes to WordPress. Never published: it exists so the person who wrote it "
            "can check it in their own language."
        ),
        kind=KIND_CHAT,
        # ⚠️ **Its own row rather than borrowing `content_draft`**, for the same
        # reason that one does not borrow `mail_draft`: the two calls want
        # different answers. Drafting invents an article from material and a
        # voice specification; translating must NOT invent — it carries a
        # finished text across, and the cheapest model that keeps a register is
        # the right one here, while drafting is the call most worth paying for.
        # One row per task is also what makes the cost table readable: with a
        # shared key, "what did the articles cost" and "what did the German
        # copies cost" would be one number that answers neither question.
        default_max_input_tokens=20_000,
    ),
    AiTask(
        key=TASK_MEETING_MINUTES,
        group=GROUP_MEETINGS,
        label="Meeting minutes",
        description=(
            "Minutes from a recorded meeting at a contact. The transcript is made on this "
            "machine; only the text goes to the model, always answered in English. With "
            "nothing set here it runs on the catalog's cloud chat lane: on a machine where "
            "cloud AI is not armed the recording fails with a reason instead of switching models."
        ),
        kind=KIND_CHAT,
        # ⚠️ **The one task whose input is long by design.** Measured shape, not
        # guessed: speech runs at ~150 words a minute, so a 3-hour meeting (the
        # recorder's hard stop) is ~27,000 words ≈ 160,000 characters ≈ 40,000
        # tokens by `ai_client`'s estimate, plus a minute marker per paragraph.
        # 60k leaves room for that and the instructions; a longer transcript is
        # refused by `call_chat` and the recording fails with that sentence —
        # never trimmed, because minutes from the first two hours of a
        # three-hour meeting read as complete and are not.
        #
        # Its own row rather than `content_draft` for the reason every row here
        # has: the cost panel must be able to answer "what did meetings cost".
        default_max_input_tokens=60_000,
    ),
    AiTask(
        key=TASK_MEETING_MINUTES_PRIVATE,
        group=GROUP_MEETINGS,
        label="Meeting minutes (private)",
        description=(
            "Minutes for a recording marked sensitive at the start. Goes through this "
            "installation's private-mode proxy to a model running in a hardware enclave "
            "(the catalog's private lane), so the provider cannot read the transcript. "
            "Never falls back to the ordinary minutes model."
        ),
        kind=KIND_CHAT,
        default_max_input_tokens=60_000,
        # ⚠️ Not `default`: the default row carries the ordinary PPQ URL and key,
        # and inheriting them would quietly send a SENSITIVE transcript down the
        # ordinary lane — the exact silent switch the operator ruled out.
        inherits_default=False,
        keyless=True,
    ),
    AiTask(
        key=TASK_INTERVIEW_ARTICLE,
        group=GROUP_MARKETING,
        label="Interview articles",
        description=(
            "An article written from a recorded interview, for the blog or the magazine: the "
            "transcript without its off-the-record parts, the company's voice for that target, "
            "and a list of the quotes it used, which the code checks against the transcript."
        ),
        kind=KIND_CHAT,
        # ⚠️ **Its own row, because `content_draft`'s 12k cannot hold the input.**
        # Measured shape (INTERVIEW-1 step 0, from the MEET-2 measurement of 52
        # minutes of dense speech): a 60-90 minute interview is 13,000-20,000
        # words, ~20,000-30,000 tokens for the transcript ALONE, before the
        # voice specification and the style anchors. Same cap as the minutes and
        # for the same reason: a 3-hour recording fits, and anything larger is
        # refused by `call_chat` rather than trimmed — an article written from
        # the first two hours of an interview reads as complete and is not.
        default_max_input_tokens=60_000,
    ),
    AiTask(
        key=TASK_INTERVIEW_ARTICLE_PRIVATE,
        group=GROUP_MARKETING,
        label="Interview articles (private)",
        description=(
            "The article for an interview recorded as a sensitive meeting. Goes through the "
            "private-mode proxy to the enclave model, like the private minutes. Never falls back "
            "to the ordinary interview model."
        ),
        kind=KIND_CHAT,
        default_max_input_tokens=60_000,
        # The same two properties as `meeting_minutes_private`, for the same
        # reason: inheriting `default` would send a sensitive transcript down
        # the ordinary lane, the silent switch the operator ruled out.
        inherits_default=False,
        keyless=True,
    ),
    # `x_reply` (XE-1, "X reply drafting") stood here until XE-2 (2026-10-15)
    # took the drafting out of the X search: the operator answers by hand. Its five
    # rows in `ai_usage_log` stay and show under their raw key in the cost
    # panel; a config row for it, if one exists, is deleted by migration
    # e7c3a9f1b5d2.
    # `x_relevance` (XE-3, "X search relevance check") stood here until
    # 2026-12-16, when the operator had the X search removed altogether. Its rows in
    # `ai_usage_log` stay and show under their raw key in the cost panel, like
    # `x_reply` above; a config row for it is deleted by migration
    # b7d4e2c8a916.
    # ── BOT-1b (D199): the messenger assistant's route, one row per stage ──
    # Three LOCAL stages that never inherit `default` (that row usually points
    # at the cloud, and a local stage silently landing there is the switch the
    # ERP rules out), plus one cloud answer the route escalates to by rule.
    # Separate rows so the cost panel can say what each stage costs and so a
    # stronger model can be set for one stage without touching the others.
    AiTask(
        key=TASK_BOT_PLAN,
        group=GROUP_ASSISTANT,
        label="Assistant: planning",
        description=(
            "Turns a free question to the messenger assistant into a short plan of reads "
            "(which ERP data to fetch). Local by default; answers in a fixed JSON shape, which "
            "the ERP checks before anything is fetched."
        ),
        kind=KIND_CHAT,
        # The capability list (~1.5k) + a follow-up context + the question.
        default_max_input_tokens=6_000,
        inherits_default=False,
    ),
    AiTask(
        key=TASK_BOT_DISTILL,
        group=GROUP_ASSISTANT,
        label="Assistant: condensing",
        description=(
            "Reads a slice of what the plan fetched (mails, documents, records) and keeps only "
            "the facts that answer the question, each with its source. Local by default; runs "
            "once per slice, so it carries most of the work."
        ),
        kind=KIND_CHAT,
        default_max_input_tokens=6_000,
        inherits_default=False,
    ),
    AiTask(
        key=TASK_BOT_ANSWER,
        group=GROUP_ASSISTANT,
        label="Assistant: answer (local)",
        description=(
            "Writes the answer from the condensed facts when one or two sources are enough. "
            "Local by default."
        ),
        kind=KIND_CHAT,
        default_max_input_tokens=8_000,
        inherits_default=False,
    ),
    AiTask(
        key=TASK_BOT_ANSWER_CLOUD,
        group=GROUP_ASSISTANT,
        label="Assistant: answer (cloud)",
        description=(
            "Writes the answer when facts from several sources have to be brought together, "
            "if the rule in this section allows it and cloud AI is armed on this machine. It "
            "receives only the condensed facts, never whole mails or documents."
        ),
        kind=KIND_CHAT,
        default_max_input_tokens=16_000,
    ),
    # BOT-1e (blueprint E105): the plan in the cloud while cloud AI is armed.
    # It sees the question, the list of what the user may read, today's date and,
    # for a follow-up, the earlier question and its plan; never the earlier
    # answer and never anything read from the ERP. Reading stays in-process
    # with the user's token. Inherits `default` like the cloud answer.
    AiTask(
        key=TASK_BOT_PLAN_CLOUD,
        group=GROUP_ASSISTANT,
        label="Assistant: planning (cloud)",
        description=(
            "Plans a free question to the messenger assistant when cloud AI is armed on this "
            "machine. It receives only the question, the list of data the user may read and, for "
            "a follow-up, the earlier question and plan; never anything read from the ERP. "
            "Without cloud AI, \"Assistant: planning\" plans locally."
        ),
        kind=KIND_CHAT,
        default_max_input_tokens=6_000,
    ),
    AiTask(
        key=TASK_BOT_DRAFT,
        group=GROUP_ASSISTANT,
        label="Assistant: CRM draft from a voice message",
        description=(
            "Turns the transcript of a voice message to the messenger bot into a draft CRM "
            "entry: who it is about, the note, and the next steps. Used when cloud AI is not armed "
            "(otherwise \"Assistant: CRM draft (cloud)\" writes it from the text); the draft is "
            "saved only when its user taps Save in the chat. The audio never leaves this machine."
        ),
        kind=KIND_CHAT,
        default_max_input_tokens=4_000,
        inherits_default=False,
    ),
    # BOT-1f: the draft from the cloud while cloud AI is armed. Measured on the
    # eval set first (12 cases on B): cloud 12/12, median 1.7 s; local qwen3:4b
    # 11/12, median 31 s, and it still dropped "Dienstag" from "Dienstag nächste
    # Woche". the operator chose the cloud on those numbers (2026-11-30). It gets the
    # transcript or the typed text, never the audio, which stays on the machine
    # (as with MEET-1's minutes). Inherits `default` like the other cloud stages.
    AiTask(
        key=TASK_BOT_DRAFT_CLOUD,
        label="Assistant: CRM draft (cloud)",
        description=(
            "Turns the text of a messenger note (typed, or the transcript of a voice message) into "
            "a draft CRM entry when cloud AI is armed on this machine. The audio never leaves this "
            "machine; the draft is saved only when its user taps Save in the chat. Without cloud "
            "AI, \"Assistant: CRM draft from a voice message\" drafts locally."
        ),
        kind=KIND_CHAT,
        default_max_input_tokens=4_000,
    ),
    AiTask(
        key=TASK_EMBEDDING,
        group=GROUP_GENERAL,
        label="Embeddings",
        description=(
            "Vectors for retrieval: the channel assistant indexes the knowledge-base folders "
            "pinned to a channel with it. A different endpoint (/embeddings) and a different kind "
            "of model, so it never falls back to the chat default. Use the catalog's CPU model "
            "(see AI instance): changing the model re-embeds every pinned folder."
        ),
        kind=KIND_EMBEDDING,
        default_max_input_tokens=8_000,
        inherits_default=False,
    ),
)

TASK_KEYS: tuple[str, ...] = tuple(t.key for t in TASKS)
_TASK_BY_KEY: dict[str, AiTask] = {t.key: t for t in TASKS}
#: Tasks an admin actually routes, i.e. everything but the fallback row.
CALLABLE_TASK_KEYS: tuple[str, ...] = tuple(k for k in TASK_KEYS if k != TASK_DEFAULT)


def get_task(key: str) -> AiTask:
    task = _TASK_BY_KEY.get(key)
    if task is None:
        raise KeyError(key)
    return task


def get_group(key: str) -> AiGroup:
    return _GROUP_BY_KEY[key]


@dataclass(frozen=True)
class InstanceFacts:
    """What this installation runs, as far as Settings → AI cares.

    Gathered by the caller (the settings API) so this module stays free of the
    X search and the arming state; the rule itself lives here, beside the
    registry it is about."""

    modules: frozenset[str]
    #: `MEETING_PRIVATE_BASE_URL` is set, i.e. a private (enclave) lane exists.
    private_lane_on: bool
    #: The messenger channel is in use here (`instance_arming.in_use`).
    messenger_in_use: bool


def task_unavailable(task: AiTask, facts: InstanceFacts) -> Optional[str]:
    """Why `task` cannot be called on this installation, or None if it can.

    The reason is a sentence for the screen and the tests, not a code: the
    screen hides such a task, and the test reads which rule hid it.
    """
    group = get_group(task.group)
    if group.module and group.module not in facts.modules:
        return f"The {group.module} module is switched off on this installation."
    if task.group == GROUP_ASSISTANT and not facts.messenger_in_use:
        return "The messenger bot is not in use on this installation."
    if task.key in PRIVATE_LANE_TASKS and not facts.private_lane_on:
        return "No private (enclave) lane is set up on this installation."
    return None


# ── Provider presets ─────────────────────────────────────────────

@dataclass(frozen=True)
class ProviderPreset:
    key: str
    label: str
    base_url: str
    #: Whether the endpoint bills, which decides if the key field is required.
    needs_api_key: bool
    #: The catalog provider whose models are offered when the live list cannot
    #: be fetched (AI-1a: the ids live in `ai/models.catalog.json`, not here).
    catalog_provider: str
    hint: str


#: A local Ollama, as the preset PREFILLS it. Only a starting value for the form:
#: every installation has its own address (on the bot the LAN IP of the box, which
#: is what its stored rows carry). NI-1 took the bot's address out of the code;
#: `preset_for_base_url` recognises any local endpoint on Ollama's port, so a row
#: saved with the old preset still shows as "Ollama (local)".
LOCAL_OLLAMA_BASE_URL = "http://localhost:11434/v1"
OLLAMA_PORT = 11434

PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        key="ppq",
        label="PPQ (cloud)",
        base_url="https://api.ppq.ai",
        needs_api_key=True,
        catalog_provider="ppq",
        hint="Billed per token. Model slugs are PPQ's, which can differ from the vendor's own ids.",
    ),
    ProviderPreset(
        key="ollama_local",
        label="Ollama (local)",
        base_url=LOCAL_OLLAMA_BASE_URL,
        needs_api_key=False,
        catalog_provider="ollama",
        hint="Self-hosted, no key, no per-call cost. Slower than the cloud and weaker at long prose.",
    ),
)

_PRESET_BY_KEY = {p.key: p for p in PRESETS}


def preset_for_base_url(base_url: str) -> Optional[ProviderPreset]:
    """Which preset a stored URL corresponds to, if any. Freeform stays freeform."""
    normalised = (base_url or "").rstrip("/").lower()
    for preset in PRESETS:
        if preset.base_url.rstrip("/").lower() == normalised:
            return preset
    # A local Ollama is recognised by where it listens, not by one address:
    # the preset's host is only a prefill (NI-1).
    try:
        port = urlparse(normalised).port
    except ValueError:
        port = None
    if port == OLLAMA_PORT and is_local_endpoint(normalised):
        return _PRESET_BY_KEY["ollama_local"]
    return None


def get_preset(key: str) -> Optional[ProviderPreset]:
    return _PRESET_BY_KEY.get(key)


def suggested_models(preset: ProviderPreset) -> list[str]:
    return model_catalog.suggested_models(preset.catalog_provider)


# ── Local vs. billed ─────────────────────────────────────────────

_LOCAL_HOSTNAMES = {"localhost", "host.docker.internal"}
_LOCAL_SUFFIXES = (".local", ".lan", ".internal")


def endpoint_host(base_url: str) -> str:
    try:
        return (urlparse(base_url).hostname or "").lower()
    except ValueError:
        return ""


def is_local_endpoint(base_url: str) -> bool:
    """True when a call to this URL cannot possibly generate an invoice.

    Derived from the address rather than from a checkbox on the config, because
    "is this free" is a fact about where the packet goes, not an opinion an
    admin can mis-tick. Loopback and RFC1918 are the whole rule; a hostname is
    only trusted when it is one we can name.
    """
    host = endpoint_host(base_url)
    if not host:
        return False
    if host in _LOCAL_HOSTNAMES or host.endswith(_LOCAL_SUFFIXES):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private or address.is_link_local


# ── Resolved config ──────────────────────────────────────────────

@dataclass(frozen=True)
class AiProviderConfig:
    """Everything one call needs, with the provenance of each field."""

    task: str
    base_url: str
    model: str
    api_key: str
    timeout_seconds: int
    max_input_tokens: int
    #: field name -> "task" | "default" | "env" | "catalog" (model only) | "" (nothing anywhere)
    sources: dict[str, str] = field(default_factory=dict)
    #: See `AiTask.keyless`: configured without a key, and no header is sent.
    keyless: bool = False
    #: Rows ("task" / "default") that hold a key this installation cannot open.
    #: Non-empty means a key IS saved and is being ignored — see `_decrypt`.
    unreadable_key_rows: tuple[str, ...] = ()

    @property
    def key_from_settings(self) -> bool:
        return self.sources.get("api_key") in {"task", "default"}

    @property
    def stored_key_unreadable(self) -> bool:
        return bool(self.unreadable_key_rows)

    @property
    def local(self) -> bool:
        return is_local_endpoint(self.base_url)

    @property
    def configured(self) -> bool:
        """Enough to make a call that can succeed.

        A key is required only where one is meaningful. Self-hosted endpoints
        authenticate by being on our own network; demanding a key there would
        report the free option as broken, which is exactly backwards.
        """
        if not self.base_url or not self.model:
            return False
        return bool(self.api_key) or self.local or self.keyless

    @property
    def status_detail(self) -> str:
        if self.configured:
            return ""
        if not self.base_url:
            return "No endpoint set."
        if not self.model:
            return "No model set."
        return "No API key, and the endpoint is not on the local network."


# ── Loading and resolution ───────────────────────────────────────

async def load_rows(session: AsyncSession) -> dict[str, AiTaskConfig]:
    rows = (await session.exec(select(AiTaskConfig))).all()
    return {row.task: row for row in rows}


def _decrypt(ciphertext: str, *, task: str = "", origin: str = "") -> str | None:
    """The stored key, "" when there is none, **None when it cannot be read**.

    A key that cannot be read counts as absent, not as a crash: SECRET_KEY
    rotation is the realistic cause (see core/secrets.py), and falling through
    to the next link keeps drafting alive while the admin re-enters the value.

    ⚠️ **The third answer is what this function was missing.** It returned ""
    for both "nothing stored" and "stored but unreadable", so the fallback was
    silent: measured on production 2026-12-16, the rows for `ocr` and
    `mail_draft` had been written under an earlier application secret and could
    not be opened, while `default`'s key could — so every scan quietly ran on
    `default`'s key and the only trace was ten identical log lines in 48 hours,
    with no task named. The docstring claimed "the settings screen is where the
    problem gets named"; the screen could not name what it was never told, and
    showed a confident "Key set" instead. `None` is what lets it.
    """
    if not ciphertext:
        return ""
    try:
        return decrypt_secret(ciphertext)
    except SecretDecryptionError:
        logger.warning(
            "Stored AI key for task %r (%s row) could not be decrypted; falling back",
            task or "?", origin or "?",
        )
        return None


@dataclass(frozen=True)
class _EnvLayer:
    base_url: str
    model: str
    api_key: str
    timeout_seconds: int
    #: "env" when `.env` named the model, "catalog" when it came from the
    #: shared catalog because nothing else did (AI-1a).
    model_source: str = "env"


def _model_or_catalog(env_model: str, kind: str) -> tuple[str, str]:
    if env_model:
        return env_model, "env"
    return model_catalog.default_model(kind), "catalog"


def _env_layer(task_key: str) -> _EnvLayer:
    """What `.env` contributes for a task.

    The environment stays a working fallback rather than a legacy path: a fresh
    checkout and the test suite have to run without anyone first clicking
    through a settings screen. The DB simply shadows it.
    """
    if task_key == TASK_OCR:
        model, source = _model_or_catalog(settings.doc_ai_effective_model, KIND_VISION)
        return _EnvLayer(
            # doc_ai_* already falls back to mail_ai_* field by field (Session 15).
            base_url=settings.doc_ai_effective_base_url,
            model=model,
            api_key=settings.doc_ai_effective_api_key,
            timeout_seconds=settings.doc_ai_timeout_seconds,
            model_source=source,
        )
    if task_key in PRIVATE_LANE_TASKS:
        # Its own URL and the catalog's private lane, never the chat fallback:
        # an unset private lane must read "not configured", not "the cloud".
        # INTERVIEW-1 shares the branch: one proxy, one enclave model, one place
        # where "private" is defined.
        return _EnvLayer(
            base_url=settings.meeting_private_base_url,
            model=model_catalog.lane_model("chat.cloud.private"),
            api_key="",
            timeout_seconds=settings.mail_ai_timeout_seconds,
            model_source="catalog",
        )
    if task_key in LOCAL_BOT_LANES:
        # BOT-1b (D199): the local model server and the catalog's local lane for
        # this stage, resolved against the measured hardware tier. No cloud URL
        # and no key from the mail settings: unset means "not configured".
        return _EnvLayer(
            base_url=settings.ai_local_base_url,
            model=model_catalog.local_lane_model(LOCAL_BOT_LANES[task_key]),
            api_key="",
            timeout_seconds=settings.ai_local_timeout_seconds,
            model_source="catalog",
        )
    if task_key == TASK_EMBEDDING:
        # No environment variables of its own and deliberately no inheritance
        # from the chat settings: an embedding endpoint is not a chat endpoint.
        # The seeded row carries the local default instead, where it is visible
        # and editable rather than buried in a container's environment.
        return _EnvLayer(base_url="", model="", api_key="", timeout_seconds=60)
    model, source = _model_or_catalog(settings.mail_ai_model, KIND_CHAT)
    return _EnvLayer(
        base_url=settings.mail_ai_base_url,
        model=model,
        api_key=settings.mail_ai_api_key,
        timeout_seconds=settings.mail_ai_timeout_seconds,
        model_source=source,
    )


def _chain(task: AiTask, rows: dict[str, AiTaskConfig]) -> list[tuple[str, AiTaskConfig]]:
    """The rows consulted for this task, nearest first.

    This function is the whole of D140's asymmetry. `embedding` gets a chain of
    length one; everything else may fall through to `default`.
    """
    links: list[tuple[str, AiTaskConfig]] = []
    own = rows.get(task.key)
    if own is not None:
        links.append(("task", own))
    if task.inherits_default:
        fallback = rows.get(TASK_DEFAULT)
        if fallback is not None:
            links.append(("default", fallback))
    return links


def resolve_from(task_key: str, rows: dict[str, AiTaskConfig]) -> AiProviderConfig:
    task = get_task(task_key)
    links = _chain(task, rows)
    env = _env_layer(task_key)
    sources: dict[str, str] = {}

    unreadable: list[str] = []

    def pick(attr: str, env_value: str, decrypt: bool = False) -> str:
        for origin, row in links:
            raw = getattr(row, attr) or ""
            if decrypt:
                opened = _decrypt(raw, task=task_key, origin=origin)
                if opened is None:
                    # A key IS stored here, this installation just cannot open
                    # it. Keep walking the chain so drafting survives, but
                    # remember the row so the settings screen can say so.
                    unreadable.append(origin)
                    continue
                value = opened
            else:
                value = raw
            if value:
                sources[attr if not decrypt else "api_key"] = origin
                return value
        if env_value:
            sources[attr if not decrypt else "api_key"] = "env"
            return env_value
        sources[attr if not decrypt else "api_key"] = ""
        return ""

    base_url = pick("base_url", env.base_url)
    model = pick("model", env.model)
    if sources.get("model") == "env":
        sources["model"] = env.model_source
    api_key = pick("api_key_enc", env.api_key, decrypt=True)
    if task.keyless:
        api_key = ""
        sources["api_key"] = ""

    max_input_tokens = task.default_max_input_tokens
    for _origin, row in links:
        if row.max_input_tokens is not None:
            max_input_tokens = row.max_input_tokens
            break

    return AiProviderConfig(
        task=task_key,
        base_url=base_url,
        model=model,
        api_key=api_key,
        timeout_seconds=env.timeout_seconds,
        max_input_tokens=max_input_tokens,
        sources=sources,
        keyless=task.keyless,
        unreadable_key_rows=tuple(unreadable),
    )


async def resolve(session: AsyncSession, task_key: str) -> AiProviderConfig:
    return resolve_from(task_key, await load_rows(session))


async def upsert_row(
    session: AsyncSession, task_key: str, user_id: Optional[int]
) -> AiTaskConfig:
    """Get or create the row for a task. Caller sets fields and commits."""
    get_task(task_key)  # raises KeyError on an unknown task
    row = await session.get(AiTaskConfig, task_key)
    if row is None:
        row = AiTaskConfig(task=task_key)
    row.updated_at = datetime.utcnow()
    row.updated_by_user_id = user_id
    session.add(row)
    return row


# ── Compatibility shims for the two original capabilities ────────
# Callers that predate the task table keep working; each is now one task.

async def resolve_mail_ai(session: AsyncSession) -> AiProviderConfig:
    return await resolve(session, TASK_MAIL_DRAFT)


async def resolve_doc_ai(session: AsyncSession) -> AiProviderConfig:
    return await resolve(session, TASK_OCR)


#: Any AppSetting whose key ends in this holds ciphertext and must never be
#: listed. A suffix rather than a hand-kept set: the next secret someone stores
#: is then protected by naming it correctly, not by remembering a list. Still
#: used by `GET /settings` even though the AI keys have moved out of that table.
SECRET_SETTING_SUFFIX = "_enc"


def is_secret_setting(key: str) -> bool:
    return key.endswith(SECRET_SETTING_SUFFIX)
