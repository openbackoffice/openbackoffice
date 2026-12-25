"""
Session 5 — property ledger + ROI: category validation per entry type, the
required known-numbers ROI test (100k investment, 30k income, 10k expense →
net 20k → 20%), aggregate summary, and the auto-entry lock (covered from the
booking side in test_bookings).
"""
from datetime import date, timedelta
from decimal import Decimal

from httpx import AsyncClient

from tests.conftest import auth_headers
from tests.test_properties import make_property


async def _add(client, headers, prop_id, entry_type, category, amount, entry_date, **kw):
    r = await client.post(f"/api/v1/properties/{prop_id}/ledger", headers=headers, json={
        "entry_type": entry_type, "category": category, "amount": amount,
        "entry_date": entry_date.isoformat(), **kw,
    })
    assert r.status_code == 201, r.text
    return r.json()


async def test_ledger_requires_auth(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Ledger Auth House")
    r = await client.get(f"/api/v1/properties/{prop['id']}/ledger")
    assert r.status_code == 401


async def test_category_must_match_entry_type(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Category House")
    today = date.today()

    r = await client.post(f"/api/v1/properties/{prop['id']}/ledger", headers=headers, json={
        "entry_type": "income", "category": "maintenance",   # expense category
        "amount": "100", "entry_date": today.isoformat(),
    })
    assert r.status_code == 422
    r = await client.post(f"/api/v1/properties/{prop['id']}/ledger", headers=headers, json={
        "entry_type": "bogus", "category": "airbnb",
        "amount": "100", "entry_date": today.isoformat(),
    })
    assert r.status_code == 422
    r = await client.post(f"/api/v1/properties/{prop['id']}/ledger", headers=headers, json={
        "entry_type": "income", "category": "airbnb",
        "amount": "0", "entry_date": today.isoformat(),     # amounts are strictly positive
    })
    assert r.status_code == 422


async def test_roi_known_numbers(client: AsyncClient, admin_user):
    """The required test: 100k investment, 30k income, 10k expense →
    net 20k → ROI 20.00%. Annualized must equal roi/years exactly as reported."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="ROI Numbers House")
    two_years_ago = date.today() - timedelta(days=730)

    await _add(client, headers, prop["id"], "investment", "acquisition", "100000.00", two_years_ago)
    await _add(client, headers, prop["id"], "income", "airbnb", "30000.00", date.today())
    await _add(client, headers, prop["id"], "expense", "maintenance", "10000.00", date.today())

    r = await client.get(f"/api/v1/properties/{prop['id']}/roi", headers=headers)
    assert r.status_code == 200
    roi = r.json()
    assert roi["total_investment"] == "100000.00"
    assert roi["total_income"] == "30000.00"
    assert roi["total_expense"] == "10000.00"
    assert roi["net_result"] == "20000.00"
    assert roi["roi_pct"] == "20.00"
    assert roi["first_investment_date"] == two_years_ago.isoformat()
    # Time-robust consistency check instead of a hardcoded year count:
    years = Decimal(roi["years_elapsed"])
    assert years > 0
    assert Decimal(roi["annualized_roi_pct"]) == (
        Decimal(roi["roi_pct"]) / years
    ).quantize(Decimal("0.01"))


async def test_roi_does_not_annualize_under_a_year(client: AsyncClient, admin_user):
    """FB3 — a fresh house read 1 695 % annualized.

    R200 000 in, 65 % returned, two weeks elapsed: 65 ÷ 0,04 is
    arithmetically correct and useless, and it sat in the same font as figures
    people act on. Below a year the annualized figure is simply not reported;
    ROI itself still is, because that one is a plain fact about money.
    """
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="ROI Fresh House")
    two_weeks_ago = date.today() - timedelta(days=14)

    await _add(client, headers, prop["id"], "investment", "acquisition", "200000.00", two_weeks_ago)
    await _add(client, headers, prop["id"], "income", "airbnb", "130000.00", date.today())

    roi = (await client.get(f"/api/v1/properties/{prop['id']}/roi", headers=headers)).json()
    assert roi["roi_pct"] == "65.00"          # the honest number is unaffected
    assert roi["annualized_roi_pct"] is None  # the misleading one is withheld
    # years_elapsed still comes back — the UI names the holding period instead,
    # which is the fact that answers "is this meaningful yet".
    assert Decimal(roi["years_elapsed"]) > 0


async def test_roi_annualizes_from_one_year_on(client: AsyncClient, admin_user):
    """The floor has to let the number through the moment it stops distorting.

    At exactly 365 days the divisor is ~1,00, so annualized ≈ ROI — which is
    precisely why one year is the right place to draw the line rather than an
    arbitrary "long enough" period.
    """
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="ROI One Year House")
    a_year_ago = date.today() - timedelta(days=366)

    await _add(client, headers, prop["id"], "investment", "acquisition", "100000.00", a_year_ago)
    await _add(client, headers, prop["id"], "income", "airbnb", "20000.00", date.today())

    roi = (await client.get(f"/api/v1/properties/{prop['id']}/roi", headers=headers)).json()
    assert roi["annualized_roi_pct"] is not None
    # Within a whisker of the plain ROI, not a multiple of it.
    assert abs(Decimal(roi["annualized_roi_pct"]) - Decimal(roi["roi_pct"])) < Decimal("1")


async def test_roi_without_investment_has_no_percentage(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="ROI No Investment House")
    await _add(client, headers, prop["id"], "income", "direct", "5000.00", date.today())

    r = await client.get(f"/api/v1/properties/{prop['id']}/roi", headers=headers)
    roi = r.json()
    assert roi["net_result"] == "5000.00"
    assert roi["roi_pct"] is None
    assert roi["annualized_roi_pct"] is None
    assert roi["first_investment_date"] is None


async def test_roi_summary_aggregates_and_badge_filters(
    client: AsyncClient, admin_user, tenants
):
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    prop_a = await make_property(client, headers, name="Summary A", tenant_id=fern42.id)
    prop_b = await make_property(client, headers, name="Summary B", tenant_id=fern42.id)
    anchor = date.today() - timedelta(days=365)
    await _add(client, headers, prop_a["id"], "investment", "renovation", "50000.00", anchor)
    await _add(client, headers, prop_a["id"], "income", "booking_com", "8000.00", date.today())
    await _add(client, headers, prop_b["id"], "investment", "furnishing", "20000.00", anchor)
    await _add(client, headers, prop_b["id"], "expense", "insurance", "3000.00", date.today())

    r = await client.get("/api/v1/properties/roi/summary", headers=headers)
    assert r.status_code == 200
    summary = r.json()
    ids = {i["property_id"] for i in summary["items"]}
    assert {prop_a["id"], prop_b["id"]} <= ids

    # Badge filter narrows the aggregate to fern42-badged properties. Other
    # tests add fern42 data too, so assert against the recomputed item sum
    # rather than fixed numbers.
    r = await client.get(f"/api/v1/properties/roi/summary?tenant={fern42.id}", headers=headers)
    filtered = r.json()
    item_investment = sum(Decimal(i["total_investment"]) for i in filtered["items"])
    assert Decimal(filtered["totals"]["total_investment"]) == item_investment
    assert item_investment >= Decimal("70000.00")


async def test_manual_entry_patch_and_delete(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Ledger CRUD House")
    entry = await _add(client, headers, prop["id"], "expense", "repair", "800.00", date.today())

    r = await client.patch(f"/api/v1/properties/ledger/{entry['id']}", headers=headers,
                           json={"amount": "850.00", "category": "maintenance"})
    assert r.status_code == 200
    assert r.json()["amount"] == "850.00"

    # Category revalidated against the immutable entry_type.
    r = await client.patch(f"/api/v1/properties/ledger/{entry['id']}", headers=headers,
                           json={"category": "airbnb"})
    assert r.status_code == 422

    r = await client.delete(f"/api/v1/properties/ledger/{entry['id']}", headers=headers)
    assert r.status_code == 204


async def test_ledger_booking_must_belong_to_property(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop_a = await make_property(client, headers, name="Ledger Owner A")
    prop_b = await make_property(client, headers, name="Ledger Owner B")
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": prop_b["id"],
        "check_in": "2032-01-10", "check_out": "2032-01-12",
    })
    foreign_booking = r.json()["id"]

    r = await client.post(f"/api/v1/properties/{prop_a['id']}/ledger", headers=headers, json={
        "entry_type": "income", "category": "direct", "amount": "100",
        "entry_date": "2032-01-12", "booking_id": foreign_booking,
    })
    assert r.status_code == 422
