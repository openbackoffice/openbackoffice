"""
Rentals core (Session 5, restructured in Session RS 2026-08-15).

A Property is one of TWO things, and which one is derived from the tree, never
stored: a BUILDING is a property that has children, a UNIT is a property that
has none. Only units are bookable — `parent_id` is what splits the two roles.

Until Session RS this docstring said "the Property is the unit guests book",
and with a single house that was true. It stopped being true with two
apartments under one roof: address, electricity meter and guest booklet belong
to the building, while the listing, the iCal feed and the bed count belong to
the unit. A house rented out as a whole is therefore itself a UNIT (with its
own listing) — possibly next to the apartments under the same root.

Deliberately NO `is_building` flag: the role follows from "has children", and a
second field would be a second truth that drifts. Deliberately exactly TWO
levels (enforced in the API layer): "building -> unit" covers the inventory,
and it keeps the inheritance helper and the aggregation loop-free.

Five fields are INHERITED by a unit from its building when the unit leaves them
empty (`services/property_tree.INHERITED_FIELDS`): address, google_maps_url,
guest_booklet_url, electricity_meter_number, electricity_price_per_kwh. The
rest belongs to the unit because there is one listing per rentable unit.

Tenant semantics — CROSS-TENANT like the CRM, NOT class 4 like staff (the operator,
scope-sync 2026-07-20): "rentals laufen nur über tenant B (operative — public
facing firma) aber viele ausgaben liefen durch tenant A. wir pflegen dies
firmenübergreifend […] wir wollen nur die nackten zahlen sehen." tenant_id is a
visible badge (chosen at create, default = active company), never a view
filter; by-id access checks existence only. The session-5 prompt assumed
class-4 binding — the operator’s answer overrode it.

`type` is free text with suggestions (like CRM relationship roles) — the
inventory will grow beyond today's values, so no enum.
"""
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, Numeric, Text
from sqlmodel import Field, SQLModel

# Suggestions only — the API validates nothing against this list.
PROPERTY_TYPE_SUGGESTIONS = ["house", "apartment", "cottage", "room", "campsite"]

# "image" was removed in the test round 2026-07-23 (#32, the operator: "photos kann
# weg, wir verlinken den onedrive ordner mit den fotos") — photo archives live
# in linked OneDrive folders; only plan PDFs stay ERP-local.
PROPERTY_FILE_KINDS = ["plan"]


class Property(SQLModel, table=True):
    __tablename__ = "properties"

    id: Optional[int] = Field(default=None, primary_key=True)
    # Badge, not filter (see module docstring).
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    # The building this unit belongs to; NULL means this property IS a root.
    # A root with no children is a standalone rental — the state every property
    # was in before Session RS, and still the default.
    #
    # Four invariants, all enforced in the API layer (`_validate_parent` in
    # api/v1/properties.py), each with its own 422: no self-reference, the
    # parent must itself be a root (exactly two levels), parent and child share
    # a tenant, and a property that has children cannot become one.
    #
    # No `ondelete` on the FK: nothing in this module cascades in the database
    # (migration e7a2c5f19d84 declares every property FK without a rule), the
    # delete path is driven by the handler, and DELETE refuses with 409 while
    # children exist.
    parent_id: Optional[int] = Field(
        default=None, foreign_key="properties.id", index=True
    )

    name: str
    type: Optional[str] = None
    description: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    address: Optional[str] = None
    # One pasted Google-Maps link instead of separate lat/lon fields (the operator,
    # finetuning round 2026-07-21: "nicht separat längen- und breitengrad").
    google_maps_url: Optional[str] = None

    bedrooms: Optional[int] = None
    max_guests: Optional[int] = None

    # Listing pages (for humans) and iCal export feeds (for the sync endpoint) —
    # neither platform offers a direct API to individual hosts (researched
    # 2026-07-19), the iCal feed is the only machine channel we get.
    listing_url_airbnb: Optional[str] = None
    listing_url_booking: Optional[str] = None
    # Booking.com's own number of this listing, as its statements and invoices
    # print it. Learned from the first payout statement whose reservations are
    # all stays of this property (RENT-FIN-5), never typed.
    booking_com_ref: Optional[str] = Field(default=None, index=True)
    ical_url_airbnb: Optional[str] = None
    ical_url_booking: Optional[str] = None

    # The guest booklet / house guide the booking-day mail links to (Session 21).
    # A field of its own rather than a PropertyLink row: it is the one link a
    # TEMPLATE resolves ({{booklet_url}}), and a placeholder that silently renders
    # empty because somebody renamed a link label is exactly the failure the
    # placeholder validation exists to prevent.
    #
    # Since GS-1 this is only the FALLBACK for units the guest site does not
    # cover: `guest_slug` wins (see below). Keep it filled on every unit that
    # has a slug, with that unit's own guest folder — the field is INHERITED
    # from the building (property_tree.effective_values), and a building that
    # holds two units cannot carry one booklet link for both, so an empty unit
    # field means an empty {{booklet_url}} the day the guest site's base URL is
    # missing (restore, fresh instance). Measured on 2026-12-10: the cottage
    # still carried the retired June PDF with the wrong wifi, both studios
    # carried nothing; all three now carry their folder.
    guest_booklet_url: Optional[str] = None

    # The unit's slug on the guest site (GS-1, 2026-10-07), e.g.
    # "mountain-view-studio". From it and the guest's language the ERP BUILDS
    # the links to the guest folder, the before-booking page and the online
    # indemnity (services/guest_site.py) — and it is the key an indemnity
    # submission names its unit by. Belongs to the UNIT, never inherited: two
    # apartments under one roof have two guest folders. Unique where set.
    # When set, it wins over `guest_booklet_url` for {{booklet_url}}.
    guest_slug: Optional[str] = Field(default=None, index=True)

    # The unit's colour in both calendars (GS-2, 2026-10-09; the operator: "wie die
    # Schlüssel: Cottage grün, Mountain Side rot, Sea Side blau"). One of the
    # tokens in `property_tree.CALENDAR_COLORS`, never a free hex: the eight
    # are a contrast-validated set (docs/design-system.md → Data colour).
    # DATA, not a literal in the code (NI-1). Empty → the building's colour,
    # else the automatic one by id (`property_tree.calendar_color`).
    calendar_color: Optional[str] = None

    # RENT-FIN-3: the unit's bed can be set up as a double or as two singles.
    # Such a unit gets the pre-arrival mail WITH the bed question,
    # automatically (E5/E6), and its stays carry `Booking.bed_setup`. A tick
    # on the unit, not a name in the code: it says what the unit can do.
    bed_can_be_split: bool = Field(
        default=False, sa_column_kwargs={"server_default": "false", "nullable": False}
    )

    # Prepaid ELECTRICITY meter, read per guest (start/end live on the
    # Booking). The price is fixed per property; the utility cost is DERIVED,
    # never typed in. Numeric(8,4): ZA tariffs quote fractions of a cent.
    # Water was removed entirely in finetuning round 1 (the operator 2026-07-21:
    # only one rental has its own water meter — water costs are recorded
    # manually in the ledger when needed, category utilities_water stays).
    electricity_meter_number: Optional[str] = None
    electricity_price_per_kwh: Optional[Decimal] = Field(
        default=None, sa_column=Column(Numeric(8, 4), nullable=True)
    )

    # Deactivate instead of delete (project-wide pattern); hard delete is
    # admin-only and refuses while bookings/ledger history exists.
    is_active: bool = Field(default=True)

    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class PropertyLink(SQLModel, table=True):
    """Named external links of a property — primarily OneDrive FOLDERS picked
    via the shared picker (the operator, finetuning round 2026-07-21: uploads live
    only in the ERP, he also needs the OneDrive world linked). Same
    link-not-upload philosophy as the 4e document links; plain URLs are fine
    too (paste fallback)."""
    __tablename__ = "property_links"

    id: Optional[int] = Field(default=None, primary_key=True)
    property_id: int = Field(foreign_key="properties.id", index=True)

    label: str
    url: str
    # 'general' = Files tab (OneDrive folders etc.); 'booking_admin' = master
    # data — direct links to the platforms' reservation admin pages (the operator’s
    # test round #1: Airbnb / Booking.com / Hodlstay, extensible).
    category: str = Field(default="general")

    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)


class PropertyFile(SQLModel, table=True):
    """Plan PDFs and photos of a property.

    Same storage discipline as employee_documents: file on disk under
    /app/data/property-files/{property_id}/, never StaticFiles-mounted, served
    only through the authenticated download endpoint.
    """
    __tablename__ = "property_files"

    id: Optional[int] = Field(default=None, primary_key=True)
    property_id: int = Field(foreign_key="properties.id", index=True)

    kind: str                                # see PROPERTY_FILE_KINDS
    file_path: str                           # relative to /app/data
    filename: str                            # original upload name
    mime_type: str
    size_bytes: int

    uploaded_at: datetime = Field(default_factory=datetime.utcnow)
    uploaded_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
