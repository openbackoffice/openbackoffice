"""
A unit's inventory list (GS-1, 2026-10-07) — what belongs in the unit, item by
item, grouped by topic ("Kitchen", "Bathroom", …).

It is MASTER DATA, not a checklist round: the list says what should be there,
and the check happens on paper. the operator wanted a printed A4 sheet with
checkboxes and fields for date, checker and remarks, laid out as a grid so
several items sit side by side — that sheet is rendered from these rows by the
frontend's print route. The check-out checklist item (`kind="inventory_check"`)
points at it, so the list is in front of somebody at every check-out.

Why not a `ChecklistTemplate` of kind "standalone": a template item has no
section and no quantity, and a round would make every printed check a set of
live rows to tick off online — work nobody asked for and nobody would do. The
inventory changes rarely and is edited by hand ("muss editierbar sein, da wir
mit den anderen noch nicht fertig sind"), so it is one plain list per unit,
replaced as a whole on save.

Belongs to the UNIT that guests book (the leaf), like the listing. Cross-tenant
like every rentals table; access follows the rentals module.
"""
from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel


class PropertyInventoryItem(SQLModel, table=True):
    __tablename__ = "property_inventory_items"

    id: Optional[int] = Field(default=None, primary_key=True)
    property_id: int = Field(foreign_key="properties.id", index=True)

    #: Topic heading on the sheet ("Kitchen", "Outside area"). Sections appear
    #: in the order of their first item.
    section: str
    name: str
    #: Free text on purpose: "6", "1 per guest", "2 per person" all occur in
    #: the Mountain Side list. NULL = no count, just "is it there".
    quantity: Optional[str] = None
    sort_order: int = Field(default=0)

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
