from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel

# What a token may do. The column is a value rather than a boolean so that a
# second scope costs a list entry and a branch, not a migration — the same
# reason `LeaveType.accrual_mode` replaced a boolean in 4d. Session 27 collected
# on exactly that.
#
# What each one MAY WRITE is not here but in `TOKEN_WRITE_PATHS`
# (`app/api/v1/deps.py`), deny-by-default and matched on (METHOD, PATH). Read
# that comment before adding a third value: until Session 27 the gate was
# phrased as "if scope == read", which would have let any new scope write
# everywhere.
#
#   read     Session 20. Reads whatever its user may read, writes nothing.
#   propose  Session 27. The same reads, plus ONE path: `POST /suggestions`,
#            which files a CRM note for a human to accept in the browser. It
#            cannot accept its own suggestion — that would make the human's
#            approval something the caller asserts instead of something the ERP
#            observes.
#   publish  SO-2 Teil C. The same reads, plus ONE path:
#            `POST /content/publications`, which records that a planned channel
#            was reached — or was not. ⚠️ **This is the first scope that writes a
#            DOMAIN row**, and the difference from `propose` is deliberate and
#            named rather than glossed over: a suggestion is a note for a human
#            to act on, while this changes the catalogue itself.
#
#            It is allowed because the row is a FACT ABOUT THE OUTSIDE WORLD
#            that only the caller can know. Facebook answered with a post id;
#            the ERP holds no channel token and cannot go and look. Routing it
#            through a human, or through an ERP-side executor fed by the same
#            caller, would be a ceremony around the same assertion — the honest
#            shape is a narrow path rather than a wide one behind a curtain.
#
#            ⚠️ **Scopes are not cumulative.** A `publish` token cannot file a
#            suggestion and a `propose` token cannot record a publication. The
#            Telegram bot therefore holds TWO credentials, and that is the
#            point: the background job that posts carries no rights over the CRM.
#   whatsapp WA-FWD-1 (2026-10-25). ONE path, `POST /whatsapp/inbound`, and
#            — the first scope to break the pattern above — NO reads at all
#            (`TOKEN_WRITE_ONLY_SCOPES` in deps.py). It lives on the tenant B
#            phone in a forwarding app, not in a file on the box.
#   bot      BOT-1a (D198). Reads like `read`, writes nothing. Minted ONLY by
#            pairing a messenger account (`api/v1/messenger.py`), never in
#            Settings -> API access: the token belongs to the binding row that
#            names it, and revoking the binding revokes the token in the same
#            transaction. A separate value rather than `read` so that the admin
#            list can say where a token lives and the pairing route can refuse
#            to touch any other kind.
TOKEN_SCOPES = ["read", "propose", "publish", "whatsapp", "bot"]

#: Scopes that are minted by a flow of their own, never by an admin in
#: Settings -> API access (`api/v1/api_tokens.py` refuses them).
FLOW_ONLY_SCOPES = frozenset({"bot"})


class ApiToken(SQLModel, table=True):
    """A long-lived bearer token that authenticates AS A PERSON (Session 20).

    Built for the the bot Telegram bot, but deliberately not modelled as "the
    bot's token": the operator’s scope-sync answer was that /tasks in Telegram must
    show "die des eingeloggten user", and a single service account structurally
    cannot do that — it only ever sees `visibility == "company"` rows, so every
    private task would silently vanish from the briefing.

    So the token names a USER. Two consequences worth stating, because both are
    the point rather than side effects:

    1. It resolves to a real `users` row, which means every existing rule keeps
       applying unchanged — the tenant axis, the module axis, task visibility.
       There is no second authorisation path for a later session to forget.
    2. It is capped at reading, structurally, in `auth_context()` — on the HTTP
       METHOD, before any router-level gate runs. the operator’s own token therefore
       cannot write even though the operator can, and that holds for admin-only
       surfaces (`PUT /settings/{key}`, user management) which no module gate
       covers. Same reasoning as D49's service cap: a guarantee should not
       depend on nobody ever clicking wrong.

    Only sha256(token) is stored. The plaintext exists exactly once, in the
    creation response — a lost token is replaced, never recovered (4f pattern).
    """

    __tablename__ = "api_tokens"

    id: Optional[int] = Field(default=None, primary_key=True)

    #: The user this token acts as. Its rights ARE this user's rights, minus writes.
    user_id: int = Field(foreign_key="users.id", index=True)

    #: Human label for the admin screen, e.g. "the bot Telegram (the operator)".
    label: str

    token_hash: str = Field(unique=True, index=True)  # sha256 hex, never the plaintext
    scope: str = Field(default="read")  # see TOKEN_SCOPES

    #: Stamped on every successful authentication. The cheapest possible answer
    #: to "is this token still in use, or can I revoke it?" — and the only way
    #: to notice a token that leaked and is being used from somewhere else.
    last_used_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None

    created_by_user_id: int = Field(foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
