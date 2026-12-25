"""HK-1: the three finished inventory guides, and ticks made through a link.

Revision ID: c4e9a2d7f1b3
Revises: b8e3f1a6d2c9
Create Date: 2026-10-16

Two things from the operator’s collection session on 2026-10-16.

1. **The inventory guides of all three units, as data.** the operator finished the
   Word guides ("Inventory Guide Sea View/Dumbo/Mountain View.docx" in
   OneDrive › Rentals) and asked for them to be entered directly. They are
   transcribed the way GS-1 transcribed the first Mountain View draft: every
   object is its own line with the count the document gives, because a
   check-out is counting and a paragraph cannot be ticked half-way. Where the
   document gives no count, there is none. Spelling is normalised ("Braai",
   "air freshener"); nothing is added that the documents do not list. One
   question mark is kept as written: Dumbo's flower stands "(4?)".

   Matched by `guest_slug`, which is stable, never by id (ids differ between
   production and every other database). "Dumbo" is the Nature Retreat
   (Cottage), confirmed by the operator at the scope sync. **A unit that already has
   a list is left alone** — on production all three were empty (measured
   2026-10-16), and a list someone edited by hand after that is newer than the
   Word file. A database without these slugs (tests, dev) gets nothing.

2. **`checklist_items.completed_by_name`**: housekeeping ticks items through a
   per-stay link without logging in (scope sync: "QR je Aufenthalt"). Such a
   tick has no user, so the name typed on the phone is stored instead —
   otherwise the office would see "done" and never by whom.

Downgrade drops the column and leaves the inventory rows: they are ordinary
master data from then on and may already have been edited.
"""
from datetime import datetime

import sqlalchemy as sa
from alembic import op

revision = "c4e9a2d7f1b3"
down_revision = "b8e3f1a6d2c9"
branch_labels = None
depends_on = None


def _rows(section: str, *items):
    return [(section, i, None) if isinstance(i, str) else (section, i[0], i[1]) for i in items]


# Shared between Mountain View and Sea View: the two studios were furnished
# alike, and the documents agree line for line in these blocks.
_STUDIO_TABLEWARE = (
    ("Dinner plates", "6"), ("Side plates", "6"), ("Bowls", "6"), ("Mugs", "6"),
    ("Small salad bowls", "2"), ("Big salad bowl", "1"), ("Glasses", "6"),
    ("Wine glasses", "6"), ("Coasters", "4"), ("Wooden fruit bowl", "1"),
    ("Knives", "6"), ("Forks", "6"), ("Spoons", "6"), ("Tablespoons", "6"),
    "Can opener", "Corkscrew", ("Cutting boards", "3"), "Peeler", "Small cutting knife",
    "Cheese grater", "Knife block with scissors", "Strainer",
    ("Silicone oven glove", "1"), ("Silicone pot holders", "2"),
    "Braai tongs", "Braai brush", ("Storage jars", "3"),
    ("Silicone kitchen helpers (egg lifter, salad spoon, soup spoon, spaghetti spoon)", "4"),
    "Dish drying tray",
)
_STUDIO_BATHROOM = _rows(
    "Bathroom",
    ("Bath towel", "1 per guest"), ("Hand towel", "1 per guest"), ("Beach towel", "1 per guest"),
    "Bath mat", "Shower caddy", "Toilet paper", "Toilet brush", "Soap dispenser",
    "Small bin", "Toothbrush cup", "Mirror", "Plant", "Air freshener", "Shower gel dispenser",
)
_STUDIO_BEDROOM = _rows(
    "Bedroom",
    ("Pillows", "2 per person"), "Duvets", ("Blanket", "1"), "Wardrobe / dresser",
    ("Coat hangers", "6"), ("Bedside tables", "2"), ("Lamps", "2"), "Black-out blinds",
    "Mirror", "Hairdryer", "Carpet", "Glass flower jar with 2 proteas", "Small basket",
)
_STUDIO_OUTSIDE = _rows(
    "Outside area / patio",
    "Gas braai", "Table and benches", ("Lounge seats", "2"), "Ashtray",
    ("Rechargeable outdoor lamp (with charger)", "1"), "Remote for the outside fairy lights",
)
_SAFETY = _rows("Safety", "First aid kit", "Fire extinguisher")


GUIDES: dict[str, list[tuple[str, str, str | None]]] = {
    # Inventory Guide Mountain View.docx (2026-10-14)
    "mountain-view-studio": (
        _rows(
            "Kitchen",
            "Gas cooker / oven", "Fridge / freezer", "Kettle", "Toaster", "Coffee machine",
            ("Cooking pots", "4"), ("Saucepan", "1"), ("Frying pans", "3"), ("Oven tray", "1"),
            *_STUDIO_TABLEWARE,
        )
        + _STUDIO_BATHROOM
        + _STUDIO_BEDROOM
        + _rows(
            "Living area",
            "Sofa (extra bed)", ("Sofa pillows", "4"), ("Coffee tables", "2"), ("Chairs", "2"),
            "Big carpet", "Dining table", ("Bar chairs", "4"),
            ("Glass flower jar with 4 flowers", "1"), ("Green flower on the coffee table", "1"),
            "TV with streaming and remote control", "Wi-Fi working",
        )
        + _STUDIO_OUTSIDE
        + _rows(
            "Cleaning & utility",
            "Broom and dustpan", "Clothes dryer", "Clothespins",
            "Dishwashing liquid dispenser (small)", ("Dishcloths", "2"), ("Dustbins", "2"),
            "Kitchen roll", ("Dish towels", "2"), ("Trays", "2"), "Salt and pepper mills",
            "Baking paper",
        )
        + _SAFETY
    ),
    # Inventory Guide Sea View.docx (2026-10-14)
    "sea-view-studio": (
        _rows(
            "Kitchen",
            ("Induction stoves", "2"), "Fridge / freezer", "Kettle", "Toaster", "Air fryer",
            "Coffee maker", ("Cooking pots", "4"), ("Saucepan", "1"), ("Frying pans", "2"),
            *_STUDIO_TABLEWARE,
        )
        + _STUDIO_BATHROOM
        + _STUDIO_BEDROOM
        + _rows(
            "Living area",
            "Sofa (extra bed)", ("Sofa pillows", "4"), "Coffee table", ("Chairs", "2"),
            "Big carpet", "Dining table", ("Bar chairs", "4"),
            ("Glass flower jar with 4 flowers", "1"), ("Green flower on the coffee table", "1"),
            "TV with streaming and remote control", "Wi-Fi working",
        )
        + _STUDIO_OUTSIDE
        + _rows(
            "Cleaning & utility",
            "Broom and dustpan", "Clothes dryer", "Clothespins",
            "Dishwashing liquid dispenser (small)", ("Dishcloths", "2"), ("Dustbin", "1"),
            "Kitchen roll", ("Dish towels", "2"), ("Trays", "2"), "Salt and pepper mills",
            "Baking paper for the air fryer",
        )
        + _SAFETY
    ),
    # Inventory Guide Dumbo.docx (2026-10-15) — the Nature Retreat (Cottage)
    "nature-retreat": (
        _rows(
            "Kitchen",
            ("Induction stoves", "2"), "Fridge / freezer", "Dishwasher", "Air fryer",
            ("Water can (10 litres)", "1"), "Kettle", "Toaster", "Coffee machine",
            ("Cooking pots", "2"), ("Saucepan", "1"), ("Frying pans", "2"), "Steak frying pan",
            ("Dinner plates", "8"), ("Side plates", "8"), ("Bowls", "8"), ("Mugs", "6"),
            ("Big salad bowl", "1"), ("Glasses", "6"), ("Wine glasses", "6"), ("Coasters", "2"),
            ("Glass bowls with bamboo lids", "2"), ("Wooden fruit bowl", "1"),
            ("Knives", "6"), ("Forks", "6"), ("Spoons", "6"), ("Tablespoons", "6"),
            "Can opener", "Corkscrew", ("Wooden cutting boards", "2"), "Peeler",
            "Cheese grater", "Knife block with scissors", "Strainer",
            ("Silicone oven glove", "1"), ("Black rubber pot holders", "2"),
            "Braai tongs", "Braai brush", ("Storage jars", "3"), "Egg lifter",
            ("Salad spoons", "2"), "Dish drying tray", "Glass water jar", "Whisk",
            ("Ice holders", "2"), ("Plastic bowls with lids", "3"), "Mixing bowl", "Drying mat",
        )
        + _rows(
            "Bathroom",
            ("Bath towel", "1 per guest"), ("Hand towel", "1 per guest"),
            ("Beach towel", "1 per guest"), ("Bath mats", "2"), "Shower caddy",
            "Toilet brush", "Soap dispenser", "Small bin", "Cupboard with mirror",
            "Air freshener", "Shower gel dispenser", "Washing basket",
        )
        + _rows(
            "Bedroom",
            ("Pillows", "2 per person"), "Duvets", ("Blanket", "1 per room"),
            "Wardrobe / dresser", ("Coat hangers", "8 per room"),
            ("Bedside table", "1 per room"), ("Bedside lamp", "1 per room"),
            "Black-out blinds", ("Mirror", "1 per room"), ("Hairdryer", "1"), "Tissue holder",
            ("Standing mirror at the top of the staircase", "1"),
        )
        + _rows(
            "Living area",
            "Sleeper couch / sofa", "Dining table", ("Chairs", "4"),
            ("Green flowers at the top of the staircase", "2"),
            ("Corner flower stands with handmade flowers (4?)", "2"),
            "TV with streaming and remote control", "Wi-Fi working",
            "Bookshelf inside the old fireplace",
        )
        + _rows(
            "Outside area / patio",
            "Gas braai", ("Table and benches", "2"), ("Lounge seats", "2"), "Ashtray",
            ("Rechargeable outdoor lamps (with charger)", "2"),
        )
        + _rows(
            "Cleaning & utility",
            "Broom and dustpan", "Clothes dryer", "Clothespins",
            "Dishwashing liquid dispenser (small)", ("Dishcloth", "1"), ("Dustbin", "1"),
            "Kitchen roll dispenser", ("Dish towels", "2"), "Salt and pepper dispensers",
            "Baking paper for the air fryer", "Lighter", ("Wooden place mats", "6"),
        )
        + _SAFETY
    ),
}


def upgrade() -> None:
    op.add_column("checklist_items", sa.Column("completed_by_name", sa.String(), nullable=True))

    bind = op.get_bind()
    properties = sa.table("properties", sa.column("id", sa.Integer), sa.column("guest_slug", sa.String))
    items = sa.table(
        "property_inventory_items",
        sa.column("property_id", sa.Integer), sa.column("section", sa.String),
        sa.column("name", sa.String), sa.column("quantity", sa.String),
        sa.column("sort_order", sa.Integer), sa.column("created_at", sa.DateTime),
        sa.column("updated_at", sa.DateTime),
    )
    now = datetime.utcnow()
    for slug, rows in GUIDES.items():
        property_id = bind.execute(
            sa.select(properties.c.id).where(properties.c.guest_slug == slug)
        ).scalar()
        if property_id is None:
            continue
        has_list = bind.execute(
            sa.select(sa.func.count()).select_from(items).where(items.c.property_id == property_id)
        ).scalar()
        if has_list:
            continue
        op.bulk_insert(items, [
            {
                "property_id": property_id, "section": section, "name": name,
                "quantity": quantity, "sort_order": order,
                "created_at": now, "updated_at": now,
            }
            for order, (section, name, quantity) in enumerate(rows)
        ])


def downgrade() -> None:
    op.drop_column("checklist_items", "completed_by_name")
