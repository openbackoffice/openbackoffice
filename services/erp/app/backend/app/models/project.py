"""Projects (Session 22-A) — the grouping the task board hangs off.

Deliberately slim: a name, a company badge, an archive flag. It exists for two
jobs and no others.

1. **Grouping tasks on the board.** The session prompt left the choice open
   ("task.project_id oder schlanke Project-Entity"). A free-text label on the
   task would have been cheaper and wrong: "Website relaunch" typed four times
   is four projects, and renaming one renames nothing.
2. **Being something a channel can point at.** `context_type='project'` was in
   the scope-sync from the start, and an anchor needs a row to anchor to.

Tenant semantics follow TASKS, not Finance: `tenant_id` is a visible badge
(chosen at create, default = active company), never a view filter. A board that
hid the other company's projects would contradict the cross-tenant task list it
draws its cards from.

No status column. A project is open or archived; the STATE lives on the tasks
inside it, and a second status would immediately start disagreeing with them.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, Text
from sqlmodel import Field, SQLModel


class Project(SQLModel, table=True):
    __tablename__ = "projects"

    id: Optional[int] = Field(default=None, primary_key=True)
    #: Badge, not filter (see module docstring), and NULLABLE since the 22-B
    #: feedback round (D138): a project that spans both companies, or belongs to
    #: neither, has to be sayable. Read with `tenant_scope_or_global`.
    tenant_id: Optional[int] = Field(default=None, foreign_key="tenants.id", index=True)

    name: str
    description: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    #: Nullable so a project outlives the account that opened it — the purge
    #: clears stamps and blocks on NOT NULL references.
    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id", index=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    archived_at: Optional[datetime] = Field(default=None, index=True)
