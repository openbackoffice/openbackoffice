from datetime import datetime
from typing import Optional
from sqlalchemy import Column, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

# ── Board lanes (Session 22-A) ───────────────────────────────────────────────
# `stage` holds the OPEN lanes only. "Done" is not one of them: it is derived
# from `completed_at`, exactly as D80 derived `paid` from the payment rows
# instead of letting anyone set it. A task cannot then sit in the Done column
# while it is still open, or read as completed while its card says "In progress"
# — the two could not disagree, because there is only one fact.
#
# Consequence, and it is the desirable one: dropping a card in Done completes
# the task through the normal path (including spawning the next instance of a
# recurring task), and dragging it back out clears `completed_at` and returns it
# to whichever lane it names.
TASK_STAGES: tuple[str, ...] = ("todo", "doing", "blocked")
DONE_COLUMN = "done"
BOARD_COLUMNS: tuple[str, ...] = (*TASK_STAGES, DONE_COLUMN)

# ── Contact vocabulary ───────────────────────────────────────────────────────
# Moved down here from `api/v1/tasks.py` in FB8, next to the other task
# vocabularies, because a second writer appeared: `invoices._send_reminder_task`
# builds a Task object directly and now has to name a contact type. It cannot
# import from the API layer without inverting the dependency, and the
# alternative — a bare "company" literal in invoices.py — is how the two drift.
#
# A TUPLE, not the set it used to be: the values are written into a column and
# read back, so the order is part of what a reader (and a migration) sees. The
# API keeps validating against it exactly as before.
CONTACT_TYPES: tuple[str, ...] = ("person", "company")


class Task(SQLModel, table=True):
    __tablename__ = "tasks"

    id: Optional[int] = Field(default=None, primary_key=True)
    #: NULLABLE since the 22-B feedback round (D138). NULL means the task is not
    #: a matter of one company — the operator: "es soll auch tasks geben wo kein
    #: firmenbezug nötig ist, oder beide". It is the shape `channels.tenant_id`
    #: has carried since D131, and every read of this table therefore uses
    #: `tenant_scope_or_global`, not `tenant_scope`: `IN` is never true for
    #: NULL, so the plain scope would make such a task invisible to everyone,
    #: including the person who just created it.
    tenant_id: Optional[int] = Field(default=None, foreign_key="tenants.id", index=True)
    owner_user_id: int = Field(foreign_key="users.id", index=True)
    title: str
    description: Optional[str] = None
    due_date: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    # Legacy free-text cron field (Session 2.9). Superseded by the structured
    # `recurrence`/`recurrence_interval` fields below (Optimierungsrunde
    # Tasks/Calendar 2026-07-14) which actually spawn follow-up instances.
    # Kept (not dropped) so no historical data is lost.
    recurring_pattern: Optional[str] = None
    # Structured recurrence: None = one-off. Otherwise one of
    # 'daily' | 'weekly' | 'monthly' | 'yearly', repeated every
    # `recurrence_interval` units (e.g. monthly + 2 = every second month).
    # On completion the API spawns the next instance (generate-on-complete —
    # no background scheduler needed for a self-hosted 3-user setup).
    recurrence: Optional[str] = None
    recurrence_interval: int = Field(default=1)
    # Lineage: the task this one was auto-spawned from (nullable for the first
    # instance and for non-recurring tasks).
    recurrence_parent_id: Optional[int] = Field(default=None, foreign_key="tasks.id")
    # Which module surface owns this task (2026-07-25, the operator’s pre-design round).
    # None = a plain task created from the dashboard. 'staff' = a staff reminder,
    # which is what the Staff → Reminders tab lists and what the absence calendar
    # draws its task layer from. A marker, not a permission: task visibility is
    # still owner + visibility, and the Staff module gate applies to the /staff
    # routes that read this, not to the tasks table.
    module: Optional[str] = Field(default=None, index=True)
    # Payroll falls due on the 24th; when the 24th is a Saturday or Sunday the
    # money has to move on the Friday before, so that is when the reminder has to
    # appear (the operator’s example, 2026-07-25). Stored per task rather than derived,
    # because the opposite convention (act on the next working day) is the right
    # one for most other deadlines and we should not guess which is meant.
    shift_weekend_to_friday: bool = Field(default=False)
    # Optional list of URLs attached to the task (OneDrive docs, invoices, etc.).
    # nullable=False + server_default mirror what the table already has; without them
    # every autogenerate run proposes dropping the constraint (see migration 6324e56b45ef).
    links: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )
    # Board grouping (Session 22-A). Both nullable/defaulted, so every task that
    # existed before the board keeps working and simply sits in "To do" with no
    # project — the board is a second VIEW of the task list, not a second list.
    project_id: Optional[int] = Field(default=None, foreign_key="projects.id", index=True)
    stage: str = Field(default="todo", index=True)  # see TASK_STAGES
    visibility: str = Field(default="company")  # 'private', 'company'
    contact_id: Optional[int] = None
    contact_type: Optional[str] = None  # 'person', 'company'
    # Back-reference to the CRM note this task was created from (Session 10:
    # follow-ups became real tasks — decision the operator 2026-07-25). Set only by
    # the notes API, never by task clients; NULLed when a completed task
    # outlives its note.
    crm_note_id: Optional[int] = Field(default=None, foreign_key="crm_notes.id", index=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)
