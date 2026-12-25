"""Handing the receipt to the guest, and proving it (Session 16-B).

Three groups of claim are pinned here:

  * the RECEIPT GEOMETRY — that the PDF really is an 80mm roll and not the A4
    sheet Session 16 shipped by accident. This is the regression test for the
    bug the operator found by printing one;
  * the DELIVERY RECORD — that issued, retrieved and sent stay three separate
    facts and none of them gets stamped by the wrong action;
  * the PUBLIC ROUTE — that a token grants exactly one receipt, leaks nothing
    about the business behind it, and answers the same opaque 404 for every kind
    of miss.
"""
import io
import zipfile

import pytest
from httpx import AsyncClient
from pypdf import PdfReader

from app.models.user import User
from tests.conftest import auth_headers
from tests.test_pos import mark

# A4 is 595 x 842 pt. An 80mm roll is 226.77pt wide. The gap is enormous, so a
# generous tolerance still cannot confuse the two.
A4_WIDTH_PT = 595
EXPECTED_WIDTH_PT = 80 / 25.4 * 72  # 226.77


async def _product(client: AsyncClient, headers: dict, name: str, price: str) -> dict:
    r = await client.post(
        "/api/v1/pos/products", headers=headers, json={"name": name, "price": price}
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _sell(client: AsyncClient, headers: dict, lines: list[dict], **kwargs) -> dict:
    r = await client.post("/api/v1/pos/sales", headers=headers, json={"lines": lines, **kwargs})
    assert r.status_code == 201, r.text
    return r.json()


async def _link(client: AsyncClient, headers: dict, sale_id: int) -> dict:
    r = await client.post(f"/api/v1/pos/sales/{sale_id}/receipt-link", headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def _token(url: str) -> str:
    return url.rsplit("/", 1)[-1]


# ── Receipt geometry: the A4 bug ─────────────────────────────────

@pytest.mark.asyncio
async def test_receipt_is_an_80mm_roll_not_an_a4_page(client: AsyncClient, fern42_user: User):
    """Session 16 wrote `@page { size: 80mm auto }`.

    CSS has no `<length> auto` form for `size`, so WeasyPrint discarded the whole
    declaration and fell back to its default — A4. Nothing failed, nothing warned
    loudly, and the first receipt the operator printed came out as a full sheet. The
    page box is the only place that lie is visible, so this is where it is pinned.
    """
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Geometry Beer", "35.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])

    r = await client.get(f"/api/v1/pos/sales/{sale['id']}/receipt", headers=headers)
    assert r.status_code == 200
    box = PdfReader(io.BytesIO(r.content)).pages[0].mediabox
    assert float(box.width) == pytest.approx(EXPECTED_WIDTH_PT, abs=2)
    assert float(box.width) < A4_WIDTH_PT / 2
    # And the roll is cut to the content, not padded out to a fixed length: a
    # short sale must not feed a page of blank paper through the cutter.
    assert float(box.height) < 500


@pytest.mark.asyncio
async def test_a_longer_basket_gets_a_longer_roll(client: AsyncClient, fern42_user: User):
    """The height is measured, so it has to grow with the content — otherwise the
    fix would just be a different fixed page size with the same failure mode."""
    headers = auth_headers(fern42_user)
    short_product = await _product(client, headers, "Roll Short", "20.00")
    short = await _sell(client, headers, [{"product_id": short_product["id"], "quantity": "1"}])

    lines = []
    for i in range(12):
        product = await _product(client, headers, f"Roll Item {i}", "15.00")
        lines.append({"product_id": product["id"], "quantity": "1"})
    long_sale = await _sell(client, headers, lines)

    def height(content: bytes) -> float:
        return float(PdfReader(io.BytesIO(content)).pages[0].mediabox.height)

    short_pdf = await client.get(f"/api/v1/pos/sales/{short['id']}/receipt", headers=headers)
    long_pdf = await client.get(f"/api/v1/pos/sales/{long_sale['id']}/receipt", headers=headers)
    assert height(long_pdf.content) > height(short_pdf.content)
    # Still one continuous slip. A receipt split over two pages means a stray
    # scrap of paper falling out of the cutter.
    assert len(PdfReader(io.BytesIO(long_pdf.content)).pages) == 1


@pytest.mark.asyncio
async def test_receipt_carries_no_embedded_logo(client: AsyncClient, admin_user: User):
    """the operator, 2026-07-29: "wir lassen das logo weg".

    Two reasons pulling the same way — a thermal head renders a photographic mark
    as mud, and the full-resolution data URI made one receipt weigh 1.16 MB,
    which is what turned a 200-receipt archive into 230 MB. Size is the honest
    proxy: an embedded raster cannot hide inside a few kilobytes.
    """
    headers = auth_headers(admin_user)
    product = await _product(client, headers, "Logoless Wine", "180.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    r = await client.get(f"/api/v1/pos/sales/{sale['id']}/receipt", headers=headers)
    assert len(r.content) < 100_000


# ── Issuing a link ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_issuing_a_link_returns_the_plaintext_once(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Link Beer", "30.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])

    issued = await _link(client, headers, sale["id"])
    assert "/r/" in issued["url"]
    assert issued["delivery"]["link_count"] == 1
    assert issued["delivery"]["issued_at"] is not None
    # Nothing else has happened yet — the three facts must not move together.
    assert issued["delivery"]["retrieved_count"] == 0
    assert issued["delivery"]["sent_at"] is None


@pytest.mark.asyncio
async def test_issuing_again_keeps_the_earlier_link_alive(client: AsyncClient, fern42_user: User):
    """Re-showing the QR mints a second link and must not kill the first.

    The plaintext of a link cannot be recovered, so "show me that code again" can
    only mean a new one. If that replaced the old, it would silently break the
    bookmark of a guest who already scanned — and two live links are no more
    capability than one, since both read the same read-only receipt.
    """
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Twice Beer", "30.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])

    first = await _link(client, headers, sale["id"])
    second = await _link(client, headers, sale["id"])
    assert first["url"] != second["url"]
    assert second["delivery"]["link_count"] == 2

    for issued in (first, second):
        r = await client.get(f"/api/v1/receipts/{_token(issued['url'])}")
        assert r.status_code == 200


@pytest.mark.asyncio
async def test_a_sale_starts_with_no_delivery(client: AsyncClient, fern42_user: User):
    """Issuing is a fact of its own, not a side effect of selling.

    A till that crashed before the QR went up honestly has no issued link, and
    the day-end list should say so rather than claim the receipt was available.
    """
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Undelivered Beer", "25.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    assert sale["delivery"]["link_count"] == 0
    assert sale["delivery"]["issued_at"] is None


# ── The three facts ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_opening_the_page_records_a_retrieval(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Scanned Beer", "30.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    issued = await _link(client, headers, sale["id"])
    token = _token(issued["url"])

    assert (await client.get(f"/api/v1/receipts/{token}")).status_code == 200
    assert (await client.get(f"/api/v1/receipts/{token}")).status_code == 200

    r = await client.get(f"/api/v1/pos/sales/{sale['id']}", headers=headers)
    delivery = r.json()["delivery"]
    assert delivery["retrieved_count"] == 2
    assert delivery["first_retrieved_at"] is not None
    assert delivery["last_retrieved_at"] is not None
    # Retrieval must not imply a share: staff never touched the share sheet.
    assert delivery["sent_at"] is None


@pytest.mark.asyncio
async def test_downloading_the_pdf_also_counts_as_retrieval(client: AsyncClient, fern42_user: User):
    """A guest who only taps Download did get their receipt."""
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Downloaded Beer", "30.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    issued = await _link(client, headers, sale["id"])

    r = await client.get(f"/api/v1/receipts/{_token(issued['url'])}/pdf")
    assert r.status_code == 200
    assert r.content.startswith(b"%PDF")
    # attachment, not inline: this exists so the phone ends up with a FILE, which
    # is what the native share sheet hands to AirDrop.
    assert "attachment" in r.headers["content-disposition"]

    sale_after = await client.get(f"/api/v1/pos/sales/{sale['id']}", headers=headers)
    assert sale_after.json()["delivery"]["retrieved_count"] == 1


@pytest.mark.asyncio
async def test_recording_a_share_does_not_imply_retrieval(client: AsyncClient, fern42_user: User):
    """Sent and retrieved are different claims.

    Staff pushing a link out through their phone's share sheet proves the link
    left the building. It does not prove anybody opened it — and a WhatsApp
    message sitting unread is exactly that state.
    """
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Shared Beer", "30.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    issued = await _link(client, headers, sale["id"])

    r = await client.post(f"/api/v1/pos/receipt-links/{issued['link_id']}/sent", headers=headers)
    assert r.status_code == 200
    delivery = r.json()
    assert delivery["sent_at"] is not None
    assert delivery["retrieved_count"] == 0
    assert delivery["first_retrieved_at"] is None


# ── A receipt that reached the guest makes the sale real (FIN-PL-1) ──

@pytest.mark.asyncio
@pytest.mark.parametrize("way, via", [
    ("page", "receipt_opened"), ("pdf", "receipt_opened"), ("share", "receipt_shared")])
async def test_a_receipt_handed_over_records_the_sale(
    client: AsyncClient, fern42_user: User, way: str, via: str
):
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, f"Handed Over {way}", "30.00")

    async def hand_over(link: dict) -> dict:
        token = _token(link["url"])
        if way == "share":
            r = await client.post(f"/api/v1/pos/receipt-links/{link['link_id']}/sent", headers=headers)
        else:
            r = await client.get(f"/api/v1/receipts/{token}" + ("/pdf" if way == "pdf" else ""))
        assert r.status_code == 200
        return (await client.get(f"/api/v1/pos/sales/{sale['id']}", headers=headers)).json()

    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    link = await _link(client, headers, sale["id"])
    # Showing the code is not handing anything over.
    before = (await client.get(f"/api/v1/pos/sales/{sale['id']}", headers=headers)).json()
    assert before["recorded_at"] is None
    after = await hand_over(link)
    assert after["recorded_via"] == via and after["recorded_at"]

    # Set aside by a person, it stays out, however often the receipt is opened.
    await mark(client, headers, sale["id"], "internal")
    assert (await hand_over(link))["recorded_at"] is None


@pytest.mark.asyncio
async def test_a_sale_from_before_the_rule_is_not_counted_by_a_late_scan(
    client: AsyncClient, fern42_user: User, session_factory
):
    from app.models.sale import Sale

    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Old Test Beer", "30.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    link = await _link(client, headers, sale["id"])
    async with session_factory() as s:
        row = await s.get(Sale, sale["id"])
        row.recorded_via = "before_rule"
        s.add(row)
        await s.commit()
    assert (await client.get(f"/api/v1/receipts/{_token(link['url'])}")).status_code == 200
    assert (await mark(client, headers, sale["id"], "printed"))["recorded_at"] is None
    # A person still can.
    assert (await mark(client, headers, sale["id"]))["recorded_at"]


# ── The public route ─────────────────────────────────────────────

@pytest.mark.asyncio
async def test_public_receipt_shows_the_sale_and_nothing_about_the_business(
    client: AsyncClient, admin_user: User
):
    """Umber, so the VAT branch is exercised too."""
    headers = auth_headers(admin_user)
    product = await _product(client, headers, "Public Wine", "230.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "2"}])
    issued = await _link(client, headers, sale["id"])

    r = await client.get(f"/api/v1/receipts/{_token(issued['url'])}")
    assert r.status_code == 200
    body = r.json()

    assert body["receipt_number"] == sale["receipt_number"]
    assert body["total_amount"] == sale["total_amount"]
    assert body["lines"][0]["description"] == "Public Wine"
    # the operator’s choice: the seller IS on the guest copy, same as the printed slip.
    assert body["seller_name"] == admin_user.name
    # Company identity, which is the whole of what the guest gets about us.
    assert body["company"]["name"]
    # Umber is VAT-registered, so the receipt carries the VAT it backed out.
    assert body["vat_amount"] != "0.00"
    assert body["vat_rate_label"] == "15%"

    # Nothing that would let the holder of one receipt reason about the business.
    for leaked in ("tenant_id", "id", "sale_id", "seller_user_id", "payment_reference", "product_id"):
        assert leaked not in body


@pytest.mark.asyncio
async def test_vat_number_is_withheld_for_a_company_that_is_not_registered(
    client: AsyncClient, fern42_user: User
):
    """Fern42 is not VAT-registered. An empty VAT row on a receipt invites a
    question nobody wants to answer twice."""
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Unregistered Beer", "30.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    issued = await _link(client, headers, sale["id"])

    body = (await client.get(f"/api/v1/receipts/{_token(issued['url'])}")).json()
    assert body["company"]["vat_number"] is None
    assert body["vat_amount"] == "0.00"


@pytest.mark.asyncio
async def test_unknown_token_is_an_opaque_404(client: AsyncClient):
    r = await client.get("/api/v1/receipts/not-a-real-token")
    assert r.status_code == 404
    assert r.json()["detail"] == "Receipt not found"


@pytest.mark.asyncio
async def test_public_receipt_needs_no_login(client: AsyncClient, fern42_user: User):
    """The whole point: the guest has no account and never will."""
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Anonymous Beer", "30.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    issued = await _link(client, headers, sale["id"])

    # No Authorization header anywhere in this call.
    r = await client.get(f"/api/v1/receipts/{_token(issued['url'])}")
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_a_voided_sale_says_so_on_the_guest_copy(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Voided Beer", "30.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    issued = await _link(client, headers, sale["id"])
    await client.post(
        f"/api/v1/pos/sales/{sale['id']}/void", headers=headers, json={"reason": "Wrong drink"}
    )

    body = (await client.get(f"/api/v1/receipts/{_token(issued['url'])}")).json()
    assert body["voided"] is True
    assert body["void_reason"] == "Wrong drink"


# ── Tenant isolation (mandatory per CLAUDE.md section 4) ─────────

@pytest.mark.asyncio
async def test_issuing_a_link_is_bound_to_the_active_company(
    client: AsyncClient, admin_user: User, fern42_user: User
):
    """A till belongs to one company (D83), so the same 404 that guards the sale
    guards its link. 404 and not 403, so the id space cannot be walked."""
    farm_headers = auth_headers(fern42_user)
    umber_headers = auth_headers(admin_user)

    product = await _product(client, farm_headers, "Fern42 Link Beer", "31.00")
    sale = await _sell(client, farm_headers, [{"product_id": product["id"], "quantity": "1"}])

    r = await client.post(f"/api/v1/pos/sales/{sale['id']}/receipt-link", headers=umber_headers)
    assert r.status_code == 404

    issued = await _link(client, farm_headers, sale["id"])
    r = await client.post(
        f"/api/v1/pos/receipt-links/{issued['link_id']}/sent", headers=umber_headers
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_recording_a_share_on_an_unknown_link_is_404(client: AsyncClient, fern42_user: User):
    r = await client.post("/api/v1/pos/receipt-links/999999/sent", headers=auth_headers(fern42_user))
    assert r.status_code == 404


# ── Archive export ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_archive_holds_one_pdf_per_receipt(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Archive Beer", "28.00")
    first = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    second = await _sell(client, headers, [{"product_id": product["id"], "quantity": "3"}])
    for sale in (first, second):
        await mark(client, headers, sale["id"])
    unrecorded = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])

    r = await client.get("/api/v1/pos/journal/archive", headers=headers)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"

    archive = zipfile.ZipFile(io.BytesIO(r.content))
    names = archive.namelist()
    assert f"{first['receipt_number']}.pdf" in names
    assert f"{second['receipt_number']}.pdf" in names
    assert f"{unrecorded['receipt_number']}-NOT-RECORDED.pdf" in names
    assert archive.read(f"{first['receipt_number']}.pdf").startswith(b"%PDF")


@pytest.mark.asyncio
async def test_archive_marks_voided_receipts_in_the_filename(
    client: AsyncClient, fern42_user: User
):
    """A file listing should already tell the story, before anything is opened."""
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Archive Void Beer", "28.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])
    await client.post(f"/api/v1/pos/sales/{sale['id']}/void", headers=headers, json={})

    r = await client.get("/api/v1/pos/journal/archive", headers=headers)
    assert f"{sale['receipt_number']}-VOID.pdf" in zipfile.ZipFile(io.BytesIO(r.content)).namelist()


@pytest.mark.asyncio
async def test_archive_of_an_empty_period_says_so(client: AsyncClient, fern42_user: User):
    """A 22-byte empty ZIP is a worse answer than a sentence."""
    r = await client.get(
        "/api/v1/pos/journal/archive?from=2020-01-01&to=2020-01-01",
        headers=auth_headers(fern42_user),
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_archive_is_tenant_bound(client: AsyncClient, admin_user: User, fern42_user: User):
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Archive Isolation Beer", "28.00")
    sale = await _sell(client, headers, [{"product_id": product["id"], "quantity": "1"}])

    r = await client.get("/api/v1/pos/journal/archive", headers=auth_headers(admin_user))
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist() if r.status_code == 200 else []
    assert all(sale["receipt_number"] not in name for name in names)


@pytest.mark.asyncio
async def test_archive_rejects_a_backwards_range(client: AsyncClient, fern42_user: User):
    r = await client.get(
        "/api/v1/pos/journal/archive?from=2026-07-10&to=2026-07-01",
        headers=auth_headers(fern42_user),
    )
    assert r.status_code == 400
