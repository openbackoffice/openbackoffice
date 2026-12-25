from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, Numeric, UniqueConstraint
from sqlmodel import Field, SQLModel


class Product(SQLModel, table=True):
    """Something sold over the counter — a beer, a coffee, a bag of crisps.

    Tenant-BOUND like Finance and Staff, not cross-tenant like CRM: a price list
    belongs to one company, and whoever opens the POS sells in their active
    company (D83, 2026-07-28). Both companies may hold a catalogue; in practice
    tenant B does the selling.

    The name is unique per company so the catalogue cannot grow two "Castle
    Lager" rows that the seller has to tell apart by price. Case-insensitively
    unique would be nicer still, but that needs a functional index and the
    duplicate this guards against is a slip of the hand, not a spelling variant.

    Stock is deliberately absent (the operator: "kein Lager, minimal"). It docks on
    without touching anything here: a `stock_on_hand` column plus a movement
    table keyed on product_id, fed from SaleLine rows, which already record what
    left the shelf and when. Nothing in the sale flow would have to change.
    """

    __tablename__ = "products"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_product_tenant_name"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    name: str
    #: Free text, not an enum (scope-sync 2026-07-28). A resort bar invents
    #: "Sundowners" halfway through a season; the UI offers what the catalogue
    #: already uses as suggestions, which gives the tidiness of a list without
    #: needing a migration to add one.
    category: Optional[str] = Field(default=None, index=True)

    #: GROSS — what the guest hands over. VAT is backed out of this at sale time
    #: for a VAT-registered company (tenant A), never added on top: a price list
    #: behind a bar is what you pay, and tenant B is not VAT-registered at all.
    price: Decimal = Field(sa_column=Column(Numeric(12, 2)))

    #: Deactivated products stay in the catalogue and on old receipts; they just
    #: leave the sell grid. Deleting is only possible while nothing was ever sold.
    active: bool = Field(default=True)

    #: Quick keys for the dashboard till widget (Session 21, D126). A property of
    #: the PRODUCT rather than of the user's widget settings, because the till is
    #: shared: all three of them sell the same six things over the same counter,
    #: and a favourites list stored per user would have to be curated three times.
    #: It also survives what a stored list of product ids would not — a product
    #: that gets deleted takes its own flag with it.
    is_favourite: bool = Field(default=False)

    #: Bare filename under /app/data/products, served from the public /media
    #: mount like avatars. A photo of a beer bottle is not PII.
    image_path: Optional[str] = None

    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
