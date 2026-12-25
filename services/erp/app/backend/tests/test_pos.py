"""POS: catalogue, selling, receipts, day-end, tenant isolation (Session 16).

The test that matters most is the price-snapshot one. Everything else here
protects a rule that is easy to state; that one protects a rule that is easy to
break by accident, because "read the price through product_id" is the natural
way to write the code and it silently rewrites receipts that were already handed
to a guest.
"""
import csv
import io

import pytest
from httpx import AsyncClient

from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.user import User
from tests.conftest import auth_headers, create_user_via_api


async def _product(
    client: AsyncClient, headers: dict, name: str, price, category: str | None = None
) -> dict:
    r = await client.post(
        "/api/v1/pos/products",
        headers=headers,
        json={"name": name, "price": str(price), "category": category},
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _sell(client: AsyncClient, headers: dict, lines: list[dict], **kwargs) -> dict:
    r = await client.post(
        "/api/v1/pos/sales", headers=headers, json={"lines": lines, **kwargs}
    )
    assert r.status_code == 201, r.text
    return r.json()


# ── Catalogue ────────────────────────────────────────────────────

async def mark(client: AsyncClient, headers: dict, sale_id: int, action: str = "record") -> dict:
    """What somebody says the sale was. Only a recorded one counts."""
    r = await client.put(f"/api/v1/pos/sales/{sale_id}/books", headers=headers, json={"action": action})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_create_and_list_product(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    created = await _product(client, headers, "Castle Lager", "35.00", "Beverages")
    assert created["active"] is True
    assert created["was_sold"] is False
    assert created["image_url"] is None

    r = await client.get("/api/v1/pos/products", headers=headers)
    assert r.status_code == 200
    assert any(p["id"] == created["id"] for p in r.json())


@pytest.mark.asyncio
async def test_duplicate_product_name_is_refused(client: AsyncClient, fern42_user: User):
    """One price list must not hold two rows the seller can only tell apart by price."""
    headers = auth_headers(fern42_user)
    await _product(client, headers, "Savanna Dry", "38.00")
    r = await client.post(
        "/api/v1/pos/products", headers=headers, json={"name": "Savanna Dry", "price": "40.00"}
    )
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_price_must_be_positive(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    r = await client.post(
        "/api/v1/pos/products", headers=headers, json={"name": "Free beer", "price": "0"}
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_product_schema_forbids_unknown_fields(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    r = await client.post(
        "/api/v1/pos/products",
        headers=headers,
        json={"name": "Stealth", "price": "10.00", "stock": 5},
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_categories_are_suggested_from_the_catalogue(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    await _product(client, headers, "Biltong", "45.00", "Snacks")
    r = await client.get("/api/v1/pos/categories", headers=headers)
    assert r.status_code == 200
    assert "Snacks" in r.json()


@pytest.mark.asyncio
async def test_blank_category_does_not_become_a_category(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    created = await _product(client, headers, "Water 500ml", "15.00", "   ")
    assert created["category"] is None
    r = await client.get("/api/v1/pos/categories", headers=headers)
    assert "" not in r.json() and "   " not in r.json()


@pytest.mark.asyncio
async def test_unsold_product_can_be_deleted(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    created = await _product(client, headers, "Typo Product", "10.00")
    r = await client.delete(f"/api/v1/pos/products/{created['id']}", headers=headers)
    assert r.status_code == 204
    assert (await client.get(f"/api/v1/pos/products/{created['id']}", headers=headers)).status_code == 404


@pytest.mark.asyncio
async def test_sold_product_cannot_be_deleted(client: AsyncClient, fern42_user: User):
    """Its receipts point at it — deactivating is the only honest way to retire it."""
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Coke 330ml", "20.00")
    await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])

    r = await client.delete(f"/api/v1/pos/products/{product['id']}", headers=headers)
    assert r.status_code == 409
    assert "deactivate" in r.json()["detail"].lower()

    fetched = await client.get(f"/api/v1/pos/products/{product['id']}", headers=headers)
    assert fetched.json()["was_sold"] is True


@pytest.mark.asyncio
async def test_deactivated_product_cannot_be_sold(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Discontinued Cider", "30.00")
    await client.put(
        f"/api/v1/pos/products/{product['id']}",
        headers=headers,
        json={"name": "Discontinued Cider", "price": "30.00", "active": False},
    )
    r = await client.post(
        "/api/v1/pos/sales",
        headers=headers,
        json={"lines": [{"product_id": product["id"], "quantity": "1"}]},
    )
    assert r.status_code == 400


# ── Selling ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_sale_fern42_carries_no_vat(client: AsyncClient, fern42_user: User):
    """Fern42 is not VAT-registered: the shelf price is the whole total."""
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Windhoek Draught", "40.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "2"}])

    assert sale["receipt_number"].startswith("RCP_F")
    assert float(sale["total_amount"]) == 80.0
    assert float(sale["vat_amount"]) == 0.0
    assert float(sale["subtotal_amount"]) == 80.0
    assert sale["payment_status"] == "settled"
    assert sale["payment_label"] == "Cash"
    assert sale["seller_name"] == fern42_user.name


@pytest.mark.asyncio
async def test_sale_umber_backs_vat_out_of_the_shelf_price(client: AsyncClient, admin_user: User):
    """Umber is VAT-registered. The guest still pays 115.00 — VAT comes OUT of it,
    it is not added on top the way an invoice does it."""
    headers = auth_headers(admin_user)
    product = await _product(client, headers, "Umber Sundowner", "115.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])

    assert sale["receipt_number"].startswith("RCP_U")
    assert float(sale["total_amount"]) == 115.0
    assert float(sale["vat_amount"]) == 15.0
    assert float(sale["subtotal_amount"]) == 100.0
    # The property the receipt is read by: the parts add up to the total.
    assert float(sale["subtotal_amount"]) + float(sale["vat_amount"]) == float(sale["total_amount"])


@pytest.mark.asyncio
async def test_price_change_does_not_rewrite_an_old_receipt(client: AsyncClient, fern42_user: User):
    """THE rule of this module (D84 snapshot).

    A receipt was handed to a guest. Raising the price afterwards must leave it
    completely untouched — the line, the total, and the re-rendered PDF.
    """
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Snapshot Beer", "30.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "2"}])
    assert float(sale["total_amount"]) == 60.0

    bumped = await client.put(
        f"/api/v1/pos/products/{product['id']}",
        headers=headers,
        json={"name": "Snapshot Beer", "price": "45.00", "active": True},
    )
    assert bumped.status_code == 200
    assert float(bumped.json()["price"]) == 45.0

    again = await client.get(f"/api/v1/pos/sales/{sale['id']}", headers=headers)
    reread = again.json()
    assert float(reread["total_amount"]) == 60.0
    assert float(reread["lines"][0]["unit_price"]) == 30.0
    assert reread["lines"][0]["description"] == "Snapshot Beer"

    # And a renamed product must not rename the old line either.
    await client.put(
        f"/api/v1/pos/products/{product['id']}",
        headers=headers,
        json={"name": "Snapshot Beer (large)", "price": "45.00", "active": True},
    )
    third = await client.get(f"/api/v1/pos/sales/{sale['id']}", headers=headers)
    assert third.json()["lines"][0]["description"] == "Snapshot Beer"


@pytest.mark.asyncio
async def test_repeated_taps_merge_into_one_line(client: AsyncClient, fern42_user: User):
    """Tapping the same tile three times prints 3x, not three lines to add up."""
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Merge Test Cola", "12.00")
    sale = await _sell(
        client,
        headers,
        [
            {"product_id": product["id"], "quantity": "1"},
            {"product_id": product["id"], "quantity": "1"},
            {"product_id": product["id"], "quantity": "1"},
        ],
    )
    assert len(sale["lines"]) == 1
    assert float(sale["lines"][0]["quantity"]) == 3.0
    assert float(sale["total_amount"]) == 36.0


@pytest.mark.asyncio
async def test_empty_cart_is_refused(client: AsyncClient, fern42_user: User):
    r = await client.post(
        "/api/v1/pos/sales", headers=auth_headers(fern42_user), json={"lines": []}
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_client_cannot_dictate_a_price(client: AsyncClient, fern42_user: User):
    """A till that accepts an amount from the request body can be talked into any
    number. The unit price only ever comes from the catalogue."""
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Fixed Price Rum", "60.00")
    r = await client.post(
        "/api/v1/pos/sales",
        headers=headers,
        json={"lines": [{"product_id": product["id"], "quantity": "1", "unit_price": "1.00"}]},
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_receipt_numbers_run_sequentially(client: AsyncClient, fern42_user: User):
    """Counted, not drawn at random — a gap at day-end has to mean something."""
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Sequence Test Water", "10.00")
    first = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    second = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])

    prefix_a, seq_a = first["receipt_number"].rsplit("-", 1)
    prefix_b, seq_b = second["receipt_number"].rsplit("-", 1)
    assert prefix_a == prefix_b
    assert int(seq_b) == int(seq_a) + 1
    assert len(seq_a) == 3  # zero-padded


# ── Payment methods (the "vorbauen" seam) ────────────────────────

@pytest.mark.asyncio
async def test_payment_methods_list_planned_ones_too(client: AsyncClient, fern42_user: User):
    r = await client.get("/api/v1/pos/payment-methods", headers=auth_headers(fern42_user))
    assert r.status_code == 200
    methods = {m["code"]: m for m in r.json()}
    assert methods["cash"]["available"] is True
    # Registered but not wired — the till shows them greyed out rather than
    # pretending they were never planned.
    assert methods["card"]["available"] is False
    # POS-BTC-1: Bitcoin is wired now, but greyed out for as long as BTCPay is
    # not configured — which the suite guarantees (conftest blanks the settings).
    assert methods["bitcoin"]["available"] is False
    assert "not set up" in methods["bitcoin"]["unavailable_reason"]
    # POS-BTC-2 (the operator): the till shows two buttons, cash and Bitcoin. Card is
    # still LISTED — the API keeps the plan visible — but not offered there.
    assert {code for code, m in methods.items() if m["shown"]} == {"cash", "bitcoin"}
    assert methods["card"]["shown"] is False


@pytest.mark.asyncio
async def test_unwired_payment_method_is_refused_with_a_readable_reason(
    client: AsyncClient, fern42_user: User
):
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Card Test Beer", "50.00")
    r = await client.post(
        "/api/v1/pos/sales",
        headers=headers,
        json={
            "payment_method": "card",
            "lines": [{"product_id": product["id"], "quantity": "1"}],
        },
    )
    assert r.status_code == 400
    assert "not connected yet" in r.json()["detail"]


@pytest.mark.asyncio
async def test_bitcoin_without_configuration_is_refused_before_a_number_is_spent(
    client: AsyncClient, fern42_user: User
):
    """Greyed out while BTCPay is not configured — and refused BEFORE the sale is
    written, so trying it costs no receipt number (POS-BTC-1)."""
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Bitcoin Test Beer", "50.00")
    before = (await client.get("/api/v1/pos/sales", headers=headers)).json()
    r = await client.post(
        "/api/v1/pos/sales",
        headers=headers,
        json={
            "payment_method": "bitcoin",
            "lines": [{"product_id": product["id"], "quantity": "1"}],
        },
    )
    assert r.status_code == 400
    assert "not set up" in r.json()["detail"]
    after = (await client.get("/api/v1/pos/sales", headers=headers)).json()
    assert [s["id"] for s in after] == [s["id"] for s in before]


@pytest.mark.asyncio
async def test_unknown_payment_method_is_refused(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Barter Beer", "50.00")
    r = await client.post(
        "/api/v1/pos/sales",
        headers=headers,
        json={"payment_method": "goats", "lines": [{"product_id": product["id"], "quantity": "1"}]},
    )
    assert r.status_code == 400


# ── Voiding ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_void_keeps_the_row_and_stops_it_counting(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Void Test Gin", "70.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])

    r = await client.post(
        f"/api/v1/pos/sales/{sale['id']}/void",
        headers=headers,
        json={"reason": "Rang up the wrong drink"},
    )
    assert r.status_code == 200
    voided = r.json()
    assert voided["voided_at"] is not None
    assert voided["void_reason"] == "Rang up the wrong drink"

    # Still there: the receipt number was handed out, so the row stays.
    assert (await client.get(f"/api/v1/pos/sales/{sale['id']}", headers=headers)).status_code == 200

    # Voiding twice is a mistake, not an idempotent no-op.
    assert (
        await client.post(f"/api/v1/pos/sales/{sale['id']}/void", headers=headers, json={})
    ).status_code == 409


# ── Receipt ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_receipt_renders_as_pdf(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Receipt Test Beer", "42.50", "Beverages")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "2"}])

    r = await client.get(f"/api/v1/pos/sales/{sale['id']}/receipt", headers=headers)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content.startswith(b"%PDF")
    assert sale["receipt_number"] in r.headers["content-disposition"]


@pytest.mark.asyncio
async def test_receipt_of_a_vat_registered_company_renders(client: AsyncClient, admin_user: User):
    """The VAT branch of the template is only reachable for Umber."""
    headers = auth_headers(admin_user)
    product = await _product(client, headers, "Umber Receipt Wine", "230.00", "Wine")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    r = await client.get(f"/api/v1/pos/sales/{sale['id']}/receipt", headers=headers)
    assert r.status_code == 200
    assert r.content.startswith(b"%PDF")


# ── Day-end ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_journal_totals_exclude_voided_sales(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Journal Test Beer", "25.00", "Beverages")

    before = await client.get("/api/v1/pos/journal", headers=headers)
    assert before.status_code == 200
    base_total = float(before.json()["total_gross"])
    base_count = before.json()["sale_count"]

    kept = await _sell(client, headers, [{"product_id": product["id"], "quantity": "2"}])
    dropped = await _sell(client, headers, [{"product_id": product["id"], "quantity": "4"}])
    for sale in (kept, dropped):
        await mark(client, headers, sale["id"])
    await client.post(f"/api/v1/pos/sales/{dropped['id']}/void", headers=headers, json={})

    after = await client.get("/api/v1/pos/journal", headers=headers)
    data = after.json()
    assert data["sale_count"] == base_count + 1
    assert float(data["total_gross"]) == base_total + 50.0
    assert data["voided_count"] >= 1
    assert float(kept["total_amount"]) == 50.0

    methods = {g["key"]: g for g in data["by_payment_method"]}
    assert "cash" in methods
    # The groups add up to the headline. Not "cash == everything": since
    # POS-BTC-1 the shared test database can hold settled Bitcoin sales from
    # today, and whether it does depended on which file ran first.
    assert sum(g["count"] for g in data["by_payment_method"]) == data["sale_count"]
    assert any(g["key"] == "Beverages" for g in data["by_category"])


# ── Which sales are real (FIN-PL-1) ──────────────────────────────

@pytest.mark.asyncio
async def test_a_sale_counts_once_it_is_recorded_and_not_before(client: AsyncClient, fern42_user: User):
    """the operator, 2026-12-19: everything at the till so far was a test or internal
    use, and all of it was income."""
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Real Or Not Beer", "40.00")

    async def day_end() -> tuple:
        j = (await client.get("/api/v1/pos/journal", headers=headers)).json()
        return (j["sale_count"], float(j["total_gross"]), j["undecided_count"],
                float(j["undecided_total"]), j["internal_count"])

    n, total, open_n, open_total, internal = await day_end()
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    assert (sale["recorded_at"], sale["recorded_via"]) == (None, None)
    assert await day_end() == (n, total, open_n + 1, open_total + 40, internal)

    # Looking at the receipt on the screen is not handing it over.
    assert (await client.get(f"/api/v1/pos/sales/{sale['id']}/receipt", headers=headers)).status_code == 200
    assert (await day_end())[0] == n

    printed = await mark(client, headers, sale["id"], "printed")
    assert printed["recorded_via"] == "receipt_printed" and printed["recorded_at"]
    assert await day_end() == (n + 1, total + 40, open_n, open_total, internal)

    # A person's word wins, and a reprint does not take it back.
    assert (await mark(client, headers, sale["id"], "internal"))["recorded_at"] is None
    await mark(client, headers, sale["id"], "printed")
    assert await day_end() == (n, total, open_n, open_total, internal + 1)
    rows = (await client.get("/api/v1/pos/journal/export", headers=headers)).text.splitlines()
    column = rows[0].split(",").index("in_the_books")
    assert next(r for r in rows if sale["receipt_number"] in r).split(",")[column] == "no"

    assert (await mark(client, headers, sale["id"]))["recorded_via"] == "manual"
    assert await day_end() == (n + 1, total + 40, open_n, open_total, internal)


@pytest.mark.asyncio
async def test_recording_a_sale_stays_in_its_company_and_leaves_a_void_alone(
    client: AsyncClient, admin_user: User, fern42_user: User
):
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Books Tenant Beer", "10.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    url = f"/api/v1/pos/sales/{sale['id']}/books"
    assert (await client.put(url, headers=auth_headers(admin_user), json={"action": "record"})).status_code == 404
    assert (await client.put(url, headers=headers, json={"action": "nonsense"})).status_code == 422
    await client.post(f"/api/v1/pos/sales/{sale['id']}/void", headers=headers, json={})
    assert (await client.put(url, headers=headers, json={"action": "record"})).status_code == 409
    assert (await client.get(f"/api/v1/pos/sales/{sale['id']}", headers=headers)).json()["recorded_at"] is None


@pytest.mark.asyncio
async def test_recording_a_sale_needs_the_till_right(client: AsyncClient, fern42_user: User, admin_user: User):
    from tests.conftest import create_user_with_modules

    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Books Right Beer", "10.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    reader = await create_user_with_modules(
        client, auth_headers(admin_user), fern42_user.default_tenant_id,
        f"books.reader.{sale['id']}@example.com", {"pos": "view"})
    r = await client.put(f"/api/v1/pos/sales/{sale['id']}/books", headers=reader, json={"action": "record"})
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_journal_rejects_a_backwards_range(client: AsyncClient, fern42_user: User):
    r = await client.get(
        "/api/v1/pos/journal?from=2026-07-10&to=2026-07-01", headers=auth_headers(fern42_user)
    )
    assert r.status_code == 400


# ── Tenant isolation (mandatory per CLAUDE.md section 4) ─────────

@pytest.mark.asyncio
async def test_products_and_sales_are_tenant_bound(
    client: AsyncClient, admin_user: User, fern42_user: User
):
    """POS is tenant-BOUND like Finance and Staff, not cross-tenant like CRM.

    Since the feedback round the two halves are scoped differently ON PURPOSE:

      the TILL is strictly the active company — you sell for one company at a
      time, and a foreign product cannot be rung up;
      the CATALOGUE spans the companies the caller holds, because the create
      form can now target either and a product you just made for Fern42 has to
      stay findable and editable from Umber.

    A caller who does not hold the company still sees nothing either way — that
    boundary is `tenant_scope` and it is checked in
    `test_products_of_a_forbidden_company_never_appear_in_all`.
    """
    farm_headers = auth_headers(fern42_user)
    umber_headers = auth_headers(admin_user)

    farm_product = await _product(client, farm_headers, "Fern42 Only Beer", "33.00")
    farm_sale = await _sell(client, farm_headers, [{"product_id": farm_product["id"], "quantity": "1"}])

    # The default catalogue view is still just the active company...
    listed = await client.get("/api/v1/pos/products", headers=umber_headers)
    assert all(p["id"] != farm_product["id"] for p in listed.json())
    # ...but the product is reachable by id for maintenance.
    assert (
        await client.get(f"/api/v1/pos/products/{farm_product['id']}", headers=umber_headers)
    ).status_code == 200

    # Sales, by contrast, stay strictly bound to the active company.
    assert (
        await client.get(f"/api/v1/pos/sales/{farm_sale['id']}", headers=umber_headers)
    ).status_code == 404
    assert (
        await client.get(f"/api/v1/pos/sales/{farm_sale['id']}/receipt", headers=umber_headers)
    ).status_code == 404
    assert (
        await client.post(
            f"/api/v1/pos/sales/{farm_sale['id']}/void", headers=umber_headers, json={}
        )
    ).status_code == 404

    # And selling a foreign product from the wrong till is refused outright.
    r = await client.post(
        "/api/v1/pos/sales",
        headers=umber_headers,
        json={"lines": [{"product_id": farm_product["id"], "quantity": "1"}]},
    )
    assert r.status_code == 404

    umber_journal = await client.get("/api/v1/pos/journal", headers=umber_headers)
    farm_journal = await client.get("/api/v1/pos/journal", headers=farm_headers)
    assert umber_journal.json()["tenant_id"] != farm_journal.json()["tenant_id"]


# ── Feedback round, 2026-07-28 ───────────────────────────────────
# the operator: "wenn ich ein produkt hinzufüge, soll es automatisch fragen, für
# welchen tenant es verfügbar sein soll" and "day end soll exportierbar sein".


async def _pos_user_with_one_company(
    client: AsyncClient, admin_headers: dict, tenant_id: int, email: str
) -> dict:
    """A POS user who may work in exactly ONE company. Returns their headers."""
    created = await create_user_via_api(
        client, admin_headers, tenant_id, email, full_access=False
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions",
        headers=admin_headers,
        json={"role_preset": "pos_operator", "modules": {"pos": "manage"}, "tenant_ids": [tenant_id]},
    )
    assert r.status_code == 200, r.text
    login = await client.post(
        "/api/v1/auth/login", data={"username": email, "password": "TestPass123"}
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


@pytest.mark.asyncio
async def test_product_can_be_created_for_the_other_company(
    client: AsyncClient, admin_user: User, fern42_user: User
):
    """The point of the feature: stocking the other bar without switching first."""
    umber_headers = auth_headers(admin_user)
    other_tenant = fern42_user.default_tenant_id

    r = await client.post(
        "/api/v1/pos/products",
        headers=umber_headers,
        json={"name": "Cross-tenant Cider", "price": "37.00", "tenant_id": other_tenant},
    )
    assert r.status_code == 201, r.text
    assert r.json()["tenant_id"] == other_tenant

    # It is NOT in the active company's list...
    active = await client.get("/api/v1/pos/products", headers=umber_headers)
    assert all(p["name"] != "Cross-tenant Cider" for p in active.json())

    # ...but it is findable without switching, which is what makes the feature
    # whole rather than a way to lose a product.
    both = await client.get("/api/v1/pos/products?tenant=all", headers=umber_headers)
    assert any(p["name"] == "Cross-tenant Cider" for p in both.json())

    # And it stays editable from here.
    created_id = r.json()["id"]
    edit = await client.put(
        f"/api/v1/pos/products/{created_id}",
        headers=umber_headers,
        json={"name": "Cross-tenant Cider", "price": "39.00", "active": True},
    )
    assert edit.status_code == 200
    assert float(edit.json()["price"]) == 39.0


@pytest.mark.asyncio
async def test_product_defaults_to_the_active_company(client: AsyncClient, fern42_user: User):
    """Omitting the company keeps the old behaviour, so nothing that worked breaks."""
    headers = auth_headers(fern42_user)
    r = await client.post(
        "/api/v1/pos/products", headers=headers, json={"name": "Default Tenant Beer", "price": "30.00"}
    )
    assert r.status_code == 201
    assert r.json()["tenant_id"] == fern42_user.default_tenant_id


@pytest.mark.asyncio
async def test_product_cannot_be_created_for_a_forbidden_company(
    client: AsyncClient, admin_user: User, tenants
):
    """A company the caller does not hold is refused, even though it exists."""
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    headers = await _pos_user_with_one_company(
        client, admin_headers, umber.id, "pos_one_company@example.com"
    )
    r = await client.post(
        "/api/v1/pos/products",
        headers=headers,
        json={"name": "Forbidden Company Beer", "price": "30.00", "tenant_id": fern42.id},
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_company_cannot_be_changed_after_creation(client: AsyncClient, fern42_user: User):
    """A product cannot move companies: its receipts were issued in one name.

    The edit schema simply has no such field, so the attempt fails loudly at 422
    instead of being silently ignored — which is what `extra='forbid'` is for.
    """
    headers = auth_headers(fern42_user)
    created = await _product(client, headers, "Immovable Rum", "55.00")
    r = await client.put(
        f"/api/v1/pos/products/{created['id']}",
        headers=headers,
        json={"name": "Immovable Rum", "price": "55.00", "active": True, "tenant_id": 1},
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_products_of_a_forbidden_company_never_appear_in_all(
    client: AsyncClient, admin_user: User, fern42_user: User, tenants
):
    """`?tenant=all` means "every company I hold", never "every company"."""
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    await _product(client, auth_headers(fern42_user), "Fern42 Secret Snack", "12.00")

    headers = await _pos_user_with_one_company(
        client, admin_headers, umber.id, "pos_umber_only@example.com"
    )
    r = await client.get("/api/v1/pos/products?tenant=all", headers=headers)
    assert r.status_code == 200
    assert all(p["tenant_id"] == umber.id for p in r.json())


@pytest.mark.asyncio
async def test_day_end_exports_as_csv(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Export Test Lager", "28.00", "Beverages")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "3"}])

    r = await client.get("/api/v1/pos/journal/export", headers=headers)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert "pos-day-end-fern42" in r.headers["content-disposition"]

    rows = list(csv.DictReader(io.StringIO(r.text)))
    mine = [row for row in rows if row["receipt_number"] == sale["receipt_number"]]
    assert len(mine) == 1, "one row per sale line"
    row = mine[0]
    assert row["product"] == "Export Test Lager"
    assert row["category"] == "Beverages"
    assert row["quantity"] == "3"
    assert row["unit_price"] == "28.00"
    assert row["line_total"] == "84.00"
    assert row["sale_total"] == "84.00"
    assert row["voided"] == "no"
    assert row["payment_method"] == "Cash"
    # Plain decimals — the file is opened by a spreadsheet, so no currency
    # symbol and no thousands separator to undo first.
    assert "R" not in row["sale_total"] and "," not in row["sale_total"]


@pytest.mark.asyncio
async def test_export_includes_voided_sales_with_their_reason(
    client: AsyncClient, fern42_user: User
):
    """The export must agree with the screen, and a short drawer's explanation is
    exactly the thing worth exporting."""
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Voided Export Gin", "60.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    await client.post(
        f"/api/v1/pos/sales/{sale['id']}/void", headers=headers, json={"reason": "Wrong drink"}
    )

    r = await client.get("/api/v1/pos/journal/export", headers=headers)
    rows = {row["receipt_number"]: row for row in csv.DictReader(io.StringIO(r.text))}
    assert rows[sale["receipt_number"]]["voided"] == "yes"
    assert rows[sale["receipt_number"]]["void_reason"] == "Wrong drink"


@pytest.mark.asyncio
async def test_export_is_tenant_bound(client: AsyncClient, admin_user: User, fern42_user: User):
    """Like the journal it exports: the active company only, never both."""
    farm_headers = auth_headers(fern42_user)
    product = await _product(client, farm_headers, "Fern42 Export Isolation", "21.00")
    sale = await _sell(client, farm_headers, [{"product_id": product["id"], "quantity": "1"}])

    r = await client.get("/api/v1/pos/journal/export", headers=auth_headers(admin_user))
    assert r.status_code == 200
    assert sale["receipt_number"] not in r.text


@pytest.mark.asyncio
async def test_export_rejects_a_backwards_range(client: AsyncClient, fern42_user: User):
    r = await client.get(
        "/api/v1/pos/journal/export?from=2026-07-10&to=2026-07-01",
        headers=auth_headers(fern42_user),
    )
    assert r.status_code == 400


# ── Business time (extra round, 2026-07-29) ──────────────────────────
#
# the operator: "zeitstempel auf den receipts: es sind zwei stunden zurück (utc?)".
# It was. The receipt showed a naive UTC value and the day-end asked for a UTC
# day, which also filed the first two hours of every business day under the day
# before. Storage stays UTC; the boundary is what moved.

def test_business_day_bounds_translate_from_local_midnight():
    from datetime import date, datetime
    from app.core.timezone import business_date, business_day_bounds, to_business

    start, end = business_day_bounds(date(2026, 7, 28), date(2026, 7, 28))
    # 00:00 SAST on the 28th is 22:00 UTC on the 27th.
    assert start == datetime(2026, 7, 27, 22, 0)
    assert end == datetime(2026, 7, 28, 22, 0)
    # A sale rung up at 00:30 at the bar is stored as 22:30 UTC and belongs to
    # the 28th, not the 27th.
    late = datetime(2026, 7, 27, 22, 30)
    assert start <= late < end
    assert business_date(late) == date(2026, 7, 28)
    assert to_business(late).strftime("%H:%M") == "00:30"


@pytest.mark.asyncio
async def test_receipt_pdf_prints_the_time_at_the_till(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession
):
    """The printed receipt says when it was printed, not what UTC thought."""
    from datetime import datetime
    from app.models.sale import Sale
    from app.services import pdf as pdf_service

    headers = auth_headers(admin_user)
    product = await _product(client, headers, "Timezone Beer", "35.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    sale_id = sale["id"]

    row = await fixture_session.get(Sale, sale_id)
    row.sold_at = datetime(2026, 7, 28, 12, 5)  # stored UTC
    fixture_session.add(row)
    await fixture_session.commit()

    rendered = {}
    original = pdf_service.HTML

    class _Capture:
        """Records the HTML on its way into WeasyPrint and otherwise gets out of
        the way — the receipt renderer calls .render() first to measure the roll
        height and .write_pdf() second."""

        def __init__(self, string, **kwargs):
            rendered["html"] = string
            # **kwargs forwards `url_fetcher` (B/1, SEC-B-17). Passing it on
            # rather than dropping it keeps this stand-in honest: the real
            # renderer refuses anything but data: URIs, and a double that
            # quietly allowed them would hide a regression in exactly the
            # place this test walks through.
            self._inner = original(string=string, **kwargs)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    pdf_service.HTML = lambda string, **kwargs: _Capture(string, **kwargs)
    try:
        r = await client.get(f"/api/v1/pos/sales/{sale_id}/receipt", headers=headers)
        assert r.status_code == 200
    finally:
        pdf_service.HTML = original

    assert "14:05" in rendered["html"]   # SAST, two hours on
    assert "12:05" not in rendered["html"]


# ── Session 21: quick keys for the dashboard till widget (D126) ──


@pytest.mark.asyncio
async def test_favourites_filter_selects_the_quick_keys(
    client: AsyncClient, fern42_user: User
):
    headers = auth_headers(fern42_user)
    r = await client.post("/api/v1/pos/products", headers=headers,
                          json={"name": "Quick Lager", "price": "35.00", "is_favourite": True})
    assert r.status_code == 201, r.text
    assert r.json()["is_favourite"] is True

    r = await client.post("/api/v1/pos/products", headers=headers,
                          json={"name": "Slow Cordial", "price": "18.00"})
    assert r.status_code == 201
    assert r.json()["is_favourite"] is False, "not a favourite unless asked for"

    r = await client.get("/api/v1/pos/products",
                         headers=headers, params={"favourites": True, "active": True})
    assert r.status_code == 200
    names = [p["name"] for p in r.json()]
    assert "Quick Lager" in names
    assert "Slow Cordial" not in names


@pytest.mark.asyncio
async def test_quick_keys_can_be_read_across_companies(
    client: AsyncClient, admin_user: User, tenants
):
    """D145 — the dashboard till widget must not empty when a module switches company.

    the operator hit this on the real screen: a company switch inside Staff blanked
    the quick keys on a dashboard that is otherwise company-independent, and the
    products looked deleted. The widget now asks for `tenant=all`.

    The SALE stays bound to the active company (D83) — that is `create_sale`'s
    job and is tested separately. What this pins is that the catalogue read can
    see both, so the widget has something to show and something to badge.
    """
    umber, fern42 = tenants
    headers = auth_headers(admin_user)

    await client.patch("/api/v1/users/me/tenant", headers=headers, json={"tenant_id": fern42.id})
    r = await client.post("/api/v1/pos/products", headers=headers,
                          json={"name": "Cross Farm Beer", "price": "35.00",
                                "is_favourite": True, "tenant_id": fern42.id})
    assert r.status_code == 201, r.text

    await client.patch("/api/v1/users/me/tenant", headers=headers, json={"tenant_id": umber.id})
    r = await client.post("/api/v1/pos/products", headers=headers,
                          json={"name": "Cross Umber Water", "price": "15.00",
                                "is_favourite": True, "tenant_id": umber.id})
    assert r.status_code == 201, r.text

    # Active company only: one of them, which is the behaviour the operator saw.
    active_only = await client.get("/api/v1/pos/products", headers=headers,
                                   params={"favourites": True, "active": True})
    names = [p["name"] for p in active_only.json()]
    assert "Cross Umber Water" in names
    assert "Cross Farm Beer" not in names

    # What the widget asks for: both, each carrying the company it rings into.
    both = await client.get("/api/v1/pos/products", headers=headers,
                            params={"favourites": True, "active": True, "tenant": "all"})
    assert both.status_code == 200
    rows = {p["name"]: p["tenant_id"] for p in both.json()}
    assert rows["Cross Umber Water"] == umber.id
    assert rows["Cross Farm Beer"] == fern42.id


@pytest.mark.asyncio
async def test_editing_a_product_does_not_silently_clear_its_quick_key(
    client: AsyncClient, fern42_user: User
):
    """PUT replaces the whole product, so a field left out falls back to the
    schema default. The screen therefore has to spell `is_favourite` out on every
    save — including the unrelated Deactivate button, which is where a quiet
    reset would actually have bitten. This pins the contract the UI relies on."""
    headers = auth_headers(fern42_user)
    r = await client.post("/api/v1/pos/products", headers=headers,
                          json={"name": "Sticky Star", "price": "42.00", "is_favourite": True})
    product_id = r.json()["id"]

    # Sending the flag through keeps it, which is what the products screen does.
    r = await client.put(f"/api/v1/pos/products/{product_id}", headers=headers,
                         json={"name": "Sticky Star", "price": "42.00",
                               "active": False, "is_favourite": True})
    assert r.status_code == 200
    assert r.json()["is_favourite"] is True and r.json()["active"] is False

    # And omitting it clears it — documented here so the default is a decision
    # rather than a surprise for the next caller.
    r = await client.put(f"/api/v1/pos/products/{product_id}", headers=headers,
                         json={"name": "Sticky Star", "price": "42.00", "active": True})
    assert r.status_code == 200
    assert r.json()["is_favourite"] is False
