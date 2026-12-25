from datetime import datetime
from typing import Final, Optional

from sqlmodel import Field, SQLModel

#: What may be proposed. One value today (the operator’s scope-sync 2026-08-10): a CRM
#: note is additive, deletable and carries no money, so a wrong suggestion costs
#: a click. A second kind is a decision with its own scope-sync, not a string
#: somebody adds — every kind needs a target module whose write right gates the
#: acceptance, and a builder that turns the row into a real record.
SUGGESTION_KINDS: Final[tuple[str, ...]] = ("note",)

#: Which contact a suggestion hangs off. Same vocabulary as `crm_notes`.
SUGGESTION_TARGET_TYPES: Final[tuple[str, ...]] = ("person", "company")

#: How a suggestion arrived. "bridge" is an API token (the the bot bot),
#: "web" a browser session. Recorded rather than assumed, because the two are
#: different facts about who typed the text.
SUGGESTION_ORIGINS: Final[tuple[str, ...]] = ("bridge", "web")

#: How a resolved suggestion ended.
SUGGESTION_ACTIONS: Final[tuple[str, ...]] = ("accepted", "dismissed")

#: Most suggestions one token may create per day (the operator’s pick, 2026-08-10).
#:
#: Not a rights check — the scope already decides what may be proposed at all.
#: This is the blast radius: a loop in the bot (10'400 untested lines, three
#: copies without a lock) hits a 429 after five rows instead of filling the
#: queue overnight. Five matches the real use; the refusal names the limit so a
#: legitimately busy day is a message, not a mystery.
SUGGESTIONS_PER_TOKEN_PER_DAY: Final[int] = 5


class AgentSuggestion(SQLModel, table=True):
    """Something the bot wants written, waiting for a human to say yes.

    **The queue exists so that the promise does not move.** Three gates keep the
    bot from writing today: the method cap on the credential (D116), the
    structural read cap on service accounts (D49), and the scope list that had
    exactly one value. Letting the bot write a CRM note directly would have had
    to loosen at least one of them. A row here loosens none: the new `propose`
    scope opens exactly ONE path (`POST /suggestions`), and this table is not a
    domain table — nothing here is visible in the CRM, in the KB export or on an
    invoice until a person accepts it in the browser.

    **There is no status column, on purpose.** Whether a suggestion is still
    open is `resolved_at IS NULL`, asked in the query rather than tracked in
    Python — the same movement as D80 (derive `paid` from the payments) and
    D135 (derive "done" from `completed_at`). A stored status is a second claim
    that can disagree with the fact underneath it, and the double-spend guard
    depends on there being only one fact: accepting is an UPDATE with
    `resolved_at IS NULL` in its WHERE, so two clicks in the same second cannot
    both write a note.

    **`created_by_user_id` is the HUMAN behind the token** (D115), never the
    bot: an `api_tokens` row names a person, and the queue is that person's. It
    is deliberately not a shared inbox — see the router for why.
    """

    __tablename__ = "agent_suggestions"

    id: Optional[int] = Field(default=None, primary_key=True)

    #: The person this was proposed FOR and BY (D115 — a token names a human).
    #: They are the only one who sees it and the only one who can resolve it.
    created_by_user_id: int = Field(foreign_key="users.id", index=True)

    #: "bridge" (an API token, i.e. the bot) or "web". Kept so the accepted note
    #: can say where it came from instead of looking like something typed by
    #: hand — the 16-B rule that a log states what is known, never more.
    origin: str = Field(default="bridge")

    #: WHICH credential filed this, NULL for a browser session.
    #:
    #: Two jobs, and the second is why it is a column rather than a counter.
    #: It is what the daily cap counts on, so the ceiling belongs to the
    #: credential that can loop rather than to the person who owns it. And after
    #: a token leaks it answers "what did that thing actually do?" — the same
    #: question `api_tokens.last_used_at` exists for, one level more specific.
    created_by_token_id: Optional[int] = Field(
        default=None, foreign_key="api_tokens.id", index=True
    )

    kind: str = Field(default="note")  # see SUGGESTION_KINDS
    target_type: str  # see SUGGESTION_TARGET_TYPES
    target_id: int = Field(index=True)

    #: The exact text that will be written if this is accepted. The acceptance
    #: endpoint takes NO content: what a person reads in the queue and what
    #: lands in the CRM are the same string by construction, not by agreement.
    content: str

    #: NULLABLE like `tasks`, `projects` and `channels` (D138). Today it is
    #: always filled from the target contact, which has a company; the column
    #: allows NULL so a future kind without one does not need a migration.
    #: **Read it with `tenant_scope_or_global`** — the plain scope drops NULL
    #: rows because `IN` is never true for NULL, which would hide exactly the
    #: rows nobody thinks to test for.
    tenant_id: Optional[int] = Field(default=None, foreign_key="tenants.id", index=True)

    created_at: datetime = Field(default_factory=datetime.utcnow, index=True)

    # ── Resolution: four columns that are set together or not at all ─────────
    #: NULL means open. This is the only "status" there is.
    resolved_at: Optional[datetime] = Field(default=None, index=True)
    resolved_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    resolved_action: Optional[str] = None  # see SUGGESTION_ACTIONS
    #: Which KIND OF CREDENTIAL resolved it — "web" for a browser session,
    #: "bridge" for an API token. Today it can only ever be "web", because
    #: `TOKEN_WRITE_PATHS` does not open the accept path to any scope. It is
    #: recorded anyway, and derived from the actual request rather than assumed:
    #: the day somebody widens that list, this column already tells the truth
    #: about which acceptances a human made in the ERP and which a bot asserted.
    #: The 16-B rule — a log states three separate facts rather than one that
    #: claims more than the system knows.
    resolved_via: Optional[str] = None  # see SUGGESTION_ORIGINS
    #: The row that was created by accepting — `crm_notes.id` for kind "note".
    #: NULL after a dismissal, which is the whole evidence that dismissing
    #: leaves no domain row behind.
    resulting_id: Optional[int] = None
