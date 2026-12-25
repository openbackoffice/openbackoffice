"""Permanently removing a user account, without orphaning anything.

Background: there has never been a user-delete endpoint, on purpose — a user id
is stamped onto invoices, leave decisions, notes and uploads, and a naive DELETE
either fails on a foreign key or (worse, in another schema) silently takes the
business record with it. The cost of not having one is that test and
verification accounts pile up: five deactivated logins in the dev database by
Session 12, which is the note that produced this module.

The design in one line: **audit stamps are cleared, owned rows are deleted, and
anything that cannot be either blocks the purge**.

Three buckets, derived from `SQLModel.metadata` rather than a hand-written list:

1. OWNED — rows that exist only to configure this account (permissions,
   dashboard layout). Deleted with it.
2. NULLABLE STAMPS — "who created this", "who approved that". Set to NULL. The
   invoice stays, it just no longer names a user who no longer exists. This is
   the same trade every audit trail makes when a person leaves.
3. NOT NULL REFERENCES — a task must have an owner, a note must have an author.
   These BLOCK the purge and are reported with counts, so an admin reassigns or
   deletes them deliberately. Never reassigned automatically: silently handing
   someone's private tasks to whoever clicked purge is a data leak wearing a
   convenience costume.

Deriving the buckets from the metadata rather than listing 33 tables by hand is
the point. A future session that adds `POS sales.created_by_user_id` gets
correct behaviour for free, and if it adds a NOT NULL reference the purge starts
refusing loudly instead of crashing on a constraint.
"""
import logging
from dataclasses import dataclass, field

from sqlalchemy import delete as sa_delete, func, select as sa_select, update as sa_update
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

# Not unused: reading SQLModel.metadata is only meaningful once every model
# module has been imported and registered itself. Without this the reference
# scan silently sees a near-empty schema and reports "nothing to clean up" —
# which is exactly how it failed the first time it was run.
import app.models  # noqa: F401

logger = logging.getLogger(__name__)

#: Tables whose rows belong to the account itself and die with it. Everything
#: else referencing a user is treated as a stamp on someone else's record.
OWNED_TABLES: frozenset[str] = frozenset({
    "user_module_permissions",
    "user_tenant_permissions",
    "user_dashboard_configs",
    # Session 18: a personal mailbox's credentials configure this account and
    # nothing else. Company mailboxes have owner_user_id NULL and are untouched.
    "mail_accounts",
    # CAL-MULTI: same shape. Clearing the owner instead would turn a private
    # calendar into one shared with everybody.
    "external_calendars",
    # Session 22-A: a channel membership is this account's unread marker and, in
    # a private channel, its access grant. Both die with the account — what the
    # person WROTE stays (channel_posts.author_user_id is a nullable stamp and
    # is cleared, with `author_kind` keeping it readable as a human's post).
    "channel_memberships",
    # Session SEC-2FA: a recovery code and a trusted browser are credentials FOR
    # this login and mean nothing without it. Listed here rather than left to the
    # scan, because both columns are NOT NULL and would otherwise land in bucket
    # 3 — every account that ever switched on 2FA would become unpurgeable, with
    # a blocker message about rows an admin has no screen for. The database
    # already agrees: both carry ON DELETE CASCADE.
    "totp_recovery_codes",
    "totp_trusted_devices",
})

#: (table, column) pairs that are nullable but must NOT be cleared. Nulling them
#: would not orphan a record, it would RE-CLASSIFY one — and in the wrong
#: direction. `mails.owner_user_id` is the whole personal-mailbox boundary
#: (D94): NULL means "shared company mailbox, visible to everyone holding the
#: company". Clearing it as an ordinary audit stamp would publish a purged
#: user's private mail to the other two the moment their account was deleted.
#: So it blocks instead, loudly, with a hint saying what to remove first.
PRIVACY_BLOCKERS: frozenset[tuple[str, str]] = frozenset({
    ("mails", "owner_user_id"),
    # GS-BTC made the column nullable for notes the SYSTEM writes (the
    # NightsBridge import has no person behind it). That must not turn a
    # human's note into an anonymous one on purge: the rule stays "notes keep
    # their author", so a nullable column still blocks, as when it was NOT NULL.
    ("crm_notes", "author_id"),
})

#: What to tell an admin about each blocker. Falls back to a generic line.
BLOCKER_HINTS: dict[str, str] = {
    "tasks": "Reassign or delete this user's tasks first (a task must have an owner).",
    "crm_notes": "Notes are append-only and keep their author. Delete them first if the account must go.",
    "communication_logs": "Communication entries keep their author. Delete them first if the account must go.",
    "ledger_entries": "Confirmed bank entries keep who confirmed them. Unconfirm or delete them first.",
    "proof_of_work_certificates": "Issued certificates name their issuer. Delete them first if the account must go.",
    "staff_access_tokens": "Revoke this user's self-service links first.",
    "thirteenth_cheque_decisions": "13th-cheque decisions keep who decided. Delete them first if the account must go.",
    "time_off_credits": "Time-off credits keep who booked them. Delete them first if the account must go.",
    "mails": (
        "This account has private mail from a personal mailbox. Deleting those "
        "mails is a deliberate step — they would otherwise become visible to "
        "everyone holding that company."
    ),
}


@dataclass
class PurgePlan:
    """What purging a user would do. Also the 409 body when it cannot."""

    clears: list[dict] = field(default_factory=list)   # table/column/rows -> NULL
    deletes: list[dict] = field(default_factory=list)  # table/rows -> gone
    blockers: list[dict] = field(default_factory=list) # table/column/rows/hint

    @property
    def blocked(self) -> bool:
        return bool(self.blockers)


def _user_references() -> list[tuple[str, str, bool]]:
    """(table, column, nullable) for every foreign key pointing at users.id."""
    refs = []
    for table in SQLModel.metadata.tables.values():
        for column in table.columns:
            for fk in column.foreign_keys:
                if fk.column.table.name == "users":
                    refs.append((table.name, column.name, bool(column.nullable)))
    return sorted(refs)


async def build_purge_plan(user_id: int, session: AsyncSession) -> PurgePlan:
    """Count what a purge would touch. Read-only — safe to call from a preview."""
    plan = PurgePlan()
    for table_name, column_name, nullable in _user_references():
        table = SQLModel.metadata.tables[table_name]
        column = table.columns[column_name]
        row = (await session.exec(
            sa_select(func.count()).select_from(table).where(column == user_id)
        )).one()
        # A Core select comes back as a Row, not a bare int — and a Row is NOT a
        # tuple instance, so an `isinstance(row, tuple)` check silently leaves
        # the Row in place and every later comparison misbehaves. Index it.
        count = int(row[0])
        if count == 0:
            continue
        entry = {"table": table_name, "column": column_name, "rows": count}
        if table_name in OWNED_TABLES:
            plan.deletes.append(entry)
        elif nullable and (table_name, column_name) not in PRIVACY_BLOCKERS:
            plan.clears.append(entry)
        else:
            plan.blockers.append({
                **entry,
                "hint": BLOCKER_HINTS.get(
                    table_name,
                    f"Rows in {table_name} require a user here. Remove or reassign them first.",
                ),
            })
    return plan


async def purge_user_references(user_id: int, session: AsyncSession) -> PurgePlan:
    """Clear stamps and delete owned rows. Caller deletes the user and commits.

    Raises ValueError when the plan is blocked — the caller turns that into a
    409 carrying the plan, so the admin sees exactly what is in the way.
    """
    plan = await build_purge_plan(user_id, session)
    if plan.blocked:
        raise ValueError("blocked")

    for entry in plan.deletes:
        table = SQLModel.metadata.tables[entry["table"]]
        await session.exec(
            sa_delete(table).where(table.columns[entry["column"]] == user_id)
        )
    for entry in plan.clears:
        table = SQLModel.metadata.tables[entry["table"]]
        column = table.columns[entry["column"]]
        await session.exec(sa_update(table).where(column == user_id).values({column: None}))

    logger.info(
        "purging user %s: cleared %s stamps, deleted %s owned rows",
        user_id,
        sum(e["rows"] for e in plan.clears),
        sum(e["rows"] for e in plan.deletes),
    )
    return plan
