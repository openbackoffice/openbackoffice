"""
Checklists with SHARED completion — a NEW concept, deliberately not a Task
extension (the operator: "wer ihn zuerst erledigt deaktiviert den Todo auch bei den
anderen"). Tasks stay single-owner; a checklist item is visible to all three
users and completable exactly once — whoever gets there first closes it for
everyone, no duplicate work.

Two layers:

- Templates describe the RECURRING flow around a guest stay. Items carry a
  relative due point (anchor check_in/check_out + offset_days) so the operator can
  maintain the schedule himself instead of it being hardcoded — only the
  "prepare 2 days before check-in" seed value is his fixed requirement.
  Template resolution: property-specific templates win; properties without
  their own fall back to the default templates (property_id NULL).

- Items are the live instances. Booking-bound items are generated at booking
  creation (generate-on-event, no scheduler — project pattern) with due dates
  computed from the anchors; standalone items (booking_id NULL) cover the old
  module-6 idea of a per-property checklist (maintenance etc.).

`kind` marks the two meter-reading items so the frontend (Session 6) can offer
the reading input right on the item; the reading itself is stored on the
Booking, the item is the reminder.
"""
from datetime import date, datetime
from typing import Optional

from sqlmodel import Field, SQLModel

CHECKLIST_ITEM_KINDS = [
    "generic", "meter_reading_start", "meter_reading_end",
    # GS-1: the item carries a link to the unit's printable inventory list.
    "inventory_check",
    # GS-1: ticks itself when the guest's online indemnity is matched to the
    # stay; a human may still tick it (paper form signed at check-in).
    "indemnity",
]
CHECKLIST_ANCHORS = ["check_in", "check_out"]

# Finetuning round 1 (2026-07-21): templates now come in two kinds.
# - "booking": instantiated automatically for every confirmed stay (the
#   original behaviour) — items carry anchors relative to check-in/-out.
# - "standalone": a named property list (maintenance, amenities). Its items
#   ARE the master list (e.g. the amenities inventory); a ROUND materialises
#   them as live items to tick off. recurrence_months (optional) auto-starts
#   the next round once the previous one is fully completed — recurrence on
#   completion, no scheduler (project pattern).
CHECKLIST_TEMPLATE_KINDS = ["booking", "standalone"]


class ChecklistTemplate(SQLModel, table=True):
    __tablename__ = "checklist_templates"

    id: Optional[int] = Field(default=None, primary_key=True)
    # NULL = default template for every property without its own.
    property_id: Optional[int] = Field(default=None, foreign_key="properties.id", index=True)
    name: str
    kind: str = Field(default="booking")     # see CHECKLIST_TEMPLATE_KINDS
    # Standalone only: months between rounds; NULL = no recurrence.
    recurrence_months: Optional[int] = None

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class ChecklistTemplateItem(SQLModel, table=True):
    __tablename__ = "checklist_template_items"

    id: Optional[int] = Field(default=None, primary_key=True)
    template_id: int = Field(foreign_key="checklist_templates.id", index=True)

    title: str
    kind: str = Field(default="generic")     # see CHECKLIST_ITEM_KINDS
    # anchor None = item without a due date (appears at booking creation,
    # undated). offset_days may be negative (before the anchor day).
    anchor: Optional[str] = None             # see CHECKLIST_ANCHORS
    offset_days: int = Field(default=0)
    sort_order: int = Field(default=0)


class ChecklistItem(SQLModel, table=True):
    __tablename__ = "checklist_items"

    id: Optional[int] = Field(default=None, primary_key=True)
    property_id: int = Field(foreign_key="properties.id", index=True)
    # NULL = standalone property checklist item (not tied to a stay).
    booking_id: Optional[int] = Field(default=None, foreign_key="bookings.id", index=True)
    # Provenance only; nulled in the app layer when template items are replaced.
    template_item_id: Optional[int] = Field(
        default=None, foreign_key="checklist_template_items.id"
    )

    title: str
    kind: str = Field(default="generic")
    # Snapshot of the list name this item belongs to (template name at
    # instantiation time, or a round's name) — survives template edits, which
    # null the provenance link. NULL = ad-hoc item ("General").
    group_name: Optional[str] = None
    due_date: Optional[date] = Field(default=None, index=True)
    sort_order: int = Field(default=0)

    # The shared-completion core: first completer wins, visible to everyone.
    completed_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    completed_at: Optional[datetime] = None
    # HK-1: a tick made through the housekeeping link has no user — the name
    # typed on the phone stands in, so the office still sees WHO. Always NULL
    # when completed_by_user_id is set.
    completed_by_name: Optional[str] = None

    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")  # NULL = auto-instantiated
    created_at: datetime = Field(default_factory=datetime.utcnow)
