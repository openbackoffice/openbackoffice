"""
The trash: archive a row on delete, put it back on request (FB10).

The whole reason this exists, in one sentence the operator wrote: two board cards read
"Pumba renovations", their DESCRIPTIONS differed, the board does not show
descriptions, and one of them is now gone. A delete that cannot be undone turns
a misreading into data loss.

WHAT IS AND IS NOT COVERED
Tasks, today. The table is generic (see models/deleted_row.py) so the next
delete path can join without new plumbing, but nothing else writes here yet —
and a screen that implied otherwise would be worse than no screen. The Trash
page says so in as many words.

RESTORING IS NOT THE INVERSE OF DELETING
Time passed. Three things can have changed underneath, and each is handled
rather than hoped about:

  * The id may have been re-issued. Postgres sequences do not reuse ids by
    themselves, but a restore into a database that was itself restored from a
    backup can collide. So the id is a PREFERENCE: taken if free, replaced if not.
  * A foreign key target may be gone — the project, or the recurring parent. Both
    are nulled rather than blocking the restore: getting the task back with a
    missing grouping beats not getting it back.
  * The row may already be back. Restoring twice is a normal double-click, so
    the second one is a no-op that reports the id, not an error.
"""
import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.deleted_row import DeletedRow
from app.models.project import Project
from app.models.task import Task

logger = logging.getLogger(__name__)

#: How long a deleted row stays recoverable. Thirty days is the span in which
#: somebody notices a mistake; beyond it the trash is just an unsupervised copy
#: of data somebody asked to be rid of, which is its own liability.
RETENTION_DAYS = 30

#: Tables this service can put back. A row whose table is not here can still be
#: LISTED (so a person sees what happened), but the restore button is not
#: offered — better an honest gap than a half-restore of a shape nobody checked.
RESTORABLE = {"tasks"}


async def archive_task(session: AsyncSession, task: Task, user_id: Optional[int]) -> DeletedRow:
    """Copy a task into the trash. The CALLER still deletes it — this only
    remembers, so the delete path keeps its existing shape and its 403/404s."""
    entry = DeletedRow(
        table_name="tasks",
        original_id=task.id,
        payload=task.model_dump(mode="json"),
        tenant_id=task.tenant_id,
        deleted_by_user_id=user_id,
        label=task.title,
    )
    session.add(entry)
    return entry


async def restore(session: AsyncSession, entry: DeletedRow) -> tuple[int, list[str]]:
    """Put the row back. Returns (id it now has, notes about what was adjusted).

    Caller commits. Raises ValueError for a table this service cannot restore.
    """
    if entry.table_name not in RESTORABLE:
        raise ValueError(f"{entry.table_name} cannot be restored automatically")

    payload = dict(entry.payload)
    notes: list[str] = []

    # The id is a preference, not a promise.
    wanted = payload.get("id")
    if wanted is not None and await session.get(Task, wanted) is not None:
        payload.pop("id", None)
        notes.append("the original id was taken, so it came back with a new one")

    # FK targets that may have gone away while the row sat in the trash.
    # `contact_id` is deliberately NOT checked: it is not a foreign key (that is
    # what let the onboarding tasks outlive their employee in the first place),
    # and a dangling contact link renders as plain text rather than breaking.
    project_id = payload.get("project_id")
    if project_id is not None and await session.get(Project, project_id) is None:
        payload["project_id"] = None
        notes.append("its project no longer exists, so it came back ungrouped")

    parent_id = payload.get("recurrence_parent_id")
    if parent_id is not None and await session.get(Task, parent_id) is None:
        payload["recurrence_parent_id"] = None
        notes.append("the recurring task it was spawned from is gone")

    # `model_validate`, NOT `Task(**payload)` — the payload was dumped in JSON
    # mode, so its datetimes are ISO STRINGS and the constructor would hand
    # them straight to asyncpg, which rejects a str for a timestamp column.
    # Session 26 paid for this exact boundary once already ("wer Payload-Werte
    # in Spalten schreibt, überquert eine Typgrenze") and it cost a whole
    # debugging round because the error names the driver, not the field.
    task = Task.model_validate(payload)
    session.add(task)
    await session.delete(entry)
    await session.flush()
    logger.info(
        "Trash: restored %s row %s as task %s%s",
        entry.table_name, entry.original_id, task.id,
        f" ({'; '.join(notes)})" if notes else "",
    )
    return task.id, notes


async def purge_expired(session: AsyncSession, now: Optional[datetime] = None) -> int:
    """Drop trash older than the retention window. Returns how many went.

    Called from the delete path rather than from a timer, deliberately: a timer
    is a host mechanism, and CLAUDE.md's abnahme rule says one of those needs a
    unit, an install and an audit check. This costs one indexed query on an
    action that already writes, and the trash cannot grow without that action.
    """
    cutoff = (now or datetime.utcnow()) - timedelta(days=RETENTION_DAYS)
    rows = (await session.exec(
        select(DeletedRow).where(DeletedRow.deleted_at < cutoff)
    )).all()
    for row in rows:
        await session.delete(row)
    if rows:
        logger.info("Trash: purged %d row(s) older than %d days", len(rows), RETENTION_DAYS)
    return len(rows)
