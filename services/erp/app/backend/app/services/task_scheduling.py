"""When a task actually wants attention, as opposed to when it is nominally due.

the operator’s payroll example (2026-07-25): salaries are due on the 24th of every
month, but a bank transfer on a Saturday does not happen — so if the 24th falls
on a weekend the reminder has to appear on the Friday before.

The rule lives here, applied at READ time, because the alternative (writing the
shifted date into `tasks.due_date`) breaks the recurrence chain: the next
occurrence is computed by adding a month to the stored date, and a chain
anchored on a shifted Friday drifts a little further backwards every time it
hits a weekend. Store the 24th, always; shift only what is shown.
"""
from datetime import datetime, timedelta
from typing import Optional

# Monday = 0 … Saturday = 5, Sunday = 6.
SATURDAY = 5
SUNDAY = 6


def effective_due_date(
    due_date: Optional[datetime], shift_weekend_to_friday: bool
) -> Optional[datetime]:
    """The date a task should surface on: its due date, pulled back off a weekend.

    Only ever moves BACKWARDS, and only when the task asks for it. The opposite
    convention (roll forward to Monday) is the right one for plenty of other
    deadlines, which is exactly why this is a per-task flag rather than a global
    rule — see `tasks.shift_weekend_to_friday`.
    """
    if due_date is None or not shift_weekend_to_friday:
        return due_date
    weekday = due_date.weekday()
    if weekday == SATURDAY:
        return due_date - timedelta(days=1)
    if weekday == SUNDAY:
        return due_date - timedelta(days=2)
    return due_date
