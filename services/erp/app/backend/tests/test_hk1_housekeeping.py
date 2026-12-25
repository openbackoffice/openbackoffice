"""HK-1 (2026-10-16) — the week sheet and the housekeeping link of a stay.

the operator: a Monday sheet with who, where, how long, contact and what is open,
and a checklist that can be ticked "ohne Login" from a QR. Scope sync: one link
per stay, the "Housekeeping turnover" list attaches on first open when the stay
has none, open = payment (direct bookings only) + notes + open checklist items.

What is pinned here:
  * the token: derived, tamper-proof, names one booking
  * first open attaches the list ONCE; a hand-attached list is kept as is
  * a link tick carries the typed name and shows as "(link)" in the office
  * the link cannot undo an office tick, nor touch another stay's item
  * the link dies three days after check-out and with a cancellation
  * the response carries no guest name, contact or money
  * week sheet: a Monday departure is on it, platform stays owe nothing
  * tenant isolation for the week sheet and the link route
"""
from __future__ import annotations

from datetime import date, timedelta

from httpx import AsyncClient

from app.models.user import User as UserModel
from app.services import booking_bitcoin, housekeeping_links
from tests.conftest import auth_headers, create_user_via_api
from tests.test_properties import make_property


async def _stay(client, headers, property_id: int, check_in: date, nights=2, **extra) -> dict:
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": property_id,
        "check_in": check_in.isoformat(),
        "check_out": (check_in + timedelta(days=nights)).isoformat(),
        **extra,
    })
    assert r.status_code == 201, r.text
    return r.json()


def _hk(booking_id: int) -> str:
    return f"/api/v1/housekeeping/{housekeeping_links.token_for(booking_id)}"


def test_token_names_one_booking_and_resists_tampering():
    token = housekeeping_links.token_for(41)
    assert housekeeping_links.booking_id_of(token) == 41
    head, _, mac = token.partition("-")
    assert housekeeping_links.booking_id_of(f"42-{mac}") is None   # id swapped
    assert housekeeping_links.booking_id_of(f"{head}-{mac[:-1]}x") is None
    assert housekeeping_links.booking_id_of("41") is None
    assert housekeeping_links.booking_id_of("abc-def") is None


async def test_first_open_attaches_the_list_once_and_ticks_by_name(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="HK Cottage")
    today = booking_bitcoin.local_today()
    stay = await _stay(
        client, headers, prop["id"], today + timedelta(days=1), guest_name="Ada Secretguest",
        guest_phone="+27 82 555 0101", guests_count=2, booking_value="3000",
    )

    r = await client.get(_hk(stay["id"]))           # no Authorization header
    assert r.status_code == 200, r.text
    page = r.json()
    assert page["unit_name"] == "HK Cottage"
    assert page["guests_count"] == 2
    assert len(page["items"]) == len(housekeeping_links.TEMPLATE_ITEMS)
    assert {i["group_name"] for i in page["items"]} == {housekeeping_links.TEMPLATE_NAME}
    # Nothing about the guest or the money leaves through the link.
    for secret in ("Secretguest", "555 0101", "3000"):
        assert secret not in r.text

    again = await client.get(_hk(stay["id"]))
    assert len(again.json()["items"]) == len(page["items"])   # attached once

    item = page["items"][0]
    r = await client.post(f"{_hk(stay['id'])}/items/{item['id']}", json={"done": True, "name": "Nomsa"})
    assert r.status_code == 200, r.text
    ticked = next(i for i in r.json()["items"] if i["id"] == item["id"])
    assert ticked["done"] is True and ticked["done_by"] == "Nomsa" and ticked["can_untick"]

    office = await client.get(f"/api/v1/bookings/{stay['id']}/checklist", headers=headers)
    row = next(i for i in office.json() if i["id"] == item["id"])
    assert row["completed_by_name"] == "Nomsa (link)"
    assert row["completed_by_user_id"] is None

    r = await client.post(f"{_hk(stay['id'])}/items/{item['id']}", json={"done": False, "name": "Nomsa"})
    assert next(i for i in r.json()["items"] if i["id"] == item["id"])["done"] is False


async def test_link_keeps_a_hand_attached_list(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="HK Own List")
    stay = await _stay(client, headers, prop["id"], booking_bitcoin.local_today() + timedelta(days=3))
    r = await client.post(f"/api/v1/properties/{prop['id']}/checklist", headers=headers,
                          json={"title": "Bring the spare key", "booking_id": stay["id"]})
    assert r.status_code == 201, r.text

    page = (await client.get(_hk(stay["id"]))).json()
    assert [i["title"] for i in page["items"]] == ["Bring the spare key"]


async def test_link_cannot_undo_an_office_tick_or_reach_another_stay(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="HK Guarded")
    today = booking_bitcoin.local_today()
    a = await _stay(client, headers, prop["id"], today + timedelta(days=5))
    b = await _stay(client, headers, prop["id"], today + timedelta(days=9))
    item_a = (await client.get(_hk(a["id"]))).json()["items"][0]
    item_b = (await client.get(_hk(b["id"]))).json()["items"][0]

    r = await client.patch(f"/api/v1/checklists/items/{item_a['id']}", headers=headers,
                           json={"completed": True})
    assert r.status_code == 200, r.text
    r = await client.post(f"{_hk(a['id'])}/items/{item_a['id']}", json={"done": False, "name": "X"})
    assert r.status_code == 409

    r = await client.post(f"{_hk(a['id'])}/items/{item_b['id']}", json={"done": True, "name": "X"})
    assert r.status_code == 404

    r = await client.post(f"{_hk(a['id'])}/items/{item_a['id']}", json={"done": True, "name": " "})
    assert r.status_code == 422


async def test_link_dies_three_days_after_check_out_and_with_cancellation(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="HK Expiry")
    today = booking_bitcoin.local_today()
    last_day = await _stay(client, headers, prop["id"], today - timedelta(days=5), nights=2)  # out today-3
    expired = await _stay(client, headers, prop["id"], today - timedelta(days=9), nights=2)   # out today-7
    assert (await client.get(_hk(last_day["id"]))).status_code == 200
    assert (await client.get(_hk(expired["id"]))).status_code == 404

    live = await _stay(client, headers, prop["id"], today + timedelta(days=20))
    assert (await client.get(_hk(live["id"]))).status_code == 200
    r = await client.post(f"/api/v1/bookings/{live['id']}/cancel", headers=headers)
    assert r.status_code == 200, r.text
    assert (await client.get(_hk(live["id"]))).status_code == 404

    r = await client.get(f"/api/v1/housekeeping/{live['id']}-forgedforgedforgedforg")
    assert r.status_code == 404


async def test_week_sheet_lists_who_where_and_what_is_open(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="HK Week Unit")
    # A far-future week nobody else books, starting on its Monday.
    monday = date(2031, 3, 3)
    assert monday.weekday() == 0
    leaving_monday = await _stay(client, headers, prop["id"], monday - timedelta(days=3), nights=3,
                                 channel="airbnb", booking_value="5000")
    direct = await _stay(client, headers, prop["id"], monday + timedelta(days=2), nights=3,
                         channel="direct", guest_name="Ben Direct", guest_phone="+27 82 555 0199",
                         booking_value="4000", notes="Arrives around 21:00")
    # RENT-FIN-1: the deposit is a payment row, not the retired field.
    r = await client.post(f"/api/v1/bookings/{direct['id']}/payments", headers=headers, json={
        "source": "paybridge_card", "paid_on": "2031-02-01", "amount": "1500"})
    assert r.status_code == 201, r.text
    await _stay(client, headers, prop["id"], monday - timedelta(days=10), nights=2)        # before
    await _stay(client, headers, prop["id"], monday + timedelta(days=5), status="blocked")  # a block

    r = await client.get("/api/v1/bookings/week", headers=headers, params={"start": monday.isoformat()})
    assert r.status_code == 200, r.text
    week = r.json()
    assert week["start"] == monday.isoformat()
    assert week["end"] == (monday + timedelta(days=6)).isoformat()
    mine = {s["booking_id"]: s for s in week["stays"] if s["property_id"] == prop["id"]}
    assert set(mine) == {leaving_monday["id"], direct["id"]}

    assert mine[leaving_monday["id"]]["open_amount"] is None          # Airbnb pays out
    d = mine[direct["id"]]
    assert d["property_name"] == "HK Week Unit"
    assert d["nights"] == 3 and d["guest_name"] == "Ben Direct"
    assert float(d["open_amount"]) == 2500.0
    assert d["notes"] == "Arrives around 21:00"
    assert d["chat_url"] == "https://wa.me/27825550199"
    assert d["housekeeping_url"].endswith(f"/hk/{housekeeping_links.token_for(direct['id'])}")
    assert d["checklist_total"] == 0


async def test_week_sheet_and_link_route_respect_the_company_axis(client: AsyncClient, admin_user, tenants):
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    farm_prop = await make_property(client, headers, name="HK Farm Only", tenant_id=fern42.id)
    monday = date(2031, 4, 7)
    assert monday.weekday() == 0
    farm_stay = await _stay(client, headers, farm_prop["id"], monday + timedelta(days=1))

    restricted = await create_user_via_api(
        client, headers, umber.id, "hk1_umber_only@example.com", tenant_ids=[umber.id],
    )
    r_headers = auth_headers(UserModel(
        id=restricted["id"], email=restricted["email"], name=restricted["name"],
        role="user", password_hash="x",
    ))
    r = await client.get("/api/v1/bookings/week", headers=r_headers, params={"start": monday.isoformat()})
    assert r.status_code == 200, r.text
    assert farm_stay["id"] not in {s["booking_id"] for s in r.json()["stays"]}

    r = await client.get(f"/api/v1/bookings/{farm_stay['id']}/housekeeping-link", headers=r_headers)
    assert r.status_code in (403, 404)
    r = await client.get(f"/api/v1/bookings/{farm_stay['id']}/housekeeping-link", headers=headers)
    assert r.status_code == 200 and r.json()["url"].endswith(housekeeping_links.token_for(farm_stay["id"]))


# ── HK-1b: agreed arrival and departure times ───────────────────

async def test_times_default_to_the_house_rule_and_can_be_agreed(client: AsyncClient, admin_user):
    """the operator: standard 15:00 in, 10:00 out, per guest changeable. NULL is the
    house rule; an agreed time travels to the booking, the week sheet and the
    housekeeping page, each marked as agreed."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="HK Times")
    monday = date(2031, 5, 5)
    assert monday.weekday() == 0
    stay = await _stay(client, headers, prop["id"], monday + timedelta(days=1), nights=2)
    assert stay["arrival_time"] is None and stay["arrival_time_effective"] == "15:00:00"
    assert stay["departure_time"] is None and stay["departure_time_effective"] == "10:00:00"

    r = await client.put(f"/api/v1/bookings/{stay['id']}", headers=headers,
                         json={"arrival_time": "16:30", "departure_time": "09:00"})
    assert r.status_code == 200, r.text
    assert r.json()["arrival_time_effective"] == "16:30:00"
    assert r.json()["departure_time_effective"] == "09:00:00"

    week = (await client.get("/api/v1/bookings/week", headers=headers,
                             params={"start": monday.isoformat()})).json()
    row = next(s for s in week["stays"] if s["booking_id"] == stay["id"])
    assert (row["arrival_time"], row["arrival_time_set"]) == ("16:30:00", True)
    assert (row["departure_time"], row["departure_time_set"]) == ("09:00:00", True)

    # Clearing the field returns to the house rule.
    r = await client.put(f"/api/v1/bookings/{stay['id']}", headers=headers, json={"departure_time": None})
    assert r.json()["departure_time"] is None and r.json()["departure_time_effective"] == "10:00:00"


async def test_housekeeping_page_shows_the_times(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="HK Times Public")
    stay = await _stay(client, headers, prop["id"], booking_bitcoin.local_today() + timedelta(days=2),
                       arrival_time="17:00")
    page = (await client.get(_hk(stay["id"]))).json()
    assert (page["arrival_time"], page["arrival_time_set"]) == ("17:00:00", True)
    assert (page["departure_time"], page["departure_time_set"]) == ("10:00:00", False)
