"""NI-2 a: tenants created in the UI, slug/prefix rules, logos, instance branding.

The measured facts these tests hold (docs/SESSION-OUTCOMES.md → NI-0/NI-2):
  * the slug is a path and key component — derived, frozen once used;
  * `name[:1]` as prefix collides on a shared initial — so it is derived unique;
  * a 1947×1080 logo made the invoice 119.7 KB — uploads are shrunk to 600 px;
  * admin is not a master key (D45) — the creator gets the new company's rights.
"""
from __future__ import annotations

import io
import uuid
from datetime import date
from decimal import Decimal

import pytest
from httpx import AsyncClient
from PIL import Image, ImageDraw
from sqlmodel import select

from app.models.company import Company
from app.models.invoice import Invoice
from app.models.tenant import Tenant
from app.models.user import User
from app.models.user_permission import UserTenantPermission
from app.services import branding, tenant_admin
from app.services.pdf import _logo_data_uri
from tests.conftest import auth_headers


# ── helpers ──────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
async def _close_the_shared_read(fixture_session):
    """End the read transaction a test opened on the SHARED session.

    Measured: three tests that only `select` through `fixture_session` left its
    connection checked out until the end of the run, and its close then failed
    in teardown ("attached to a different loop") — reported against whichever
    test happened to run last.
    """
    yield
    # commit, not rollback: a rollback expires every object in the session,
    # including the shared users, and the next test's `user.id` then fails
    # with MissingGreenlet. There is nothing pending to write.
    await fixture_session.commit()


def _logo_bytes(size=(1947, 1080), mode="RGB", fmt="JPEG") -> bytes:
    """A logo-like picture: flat colours and a few shapes, like real artwork.

    Not random noise — noise is the one image JPEG cannot compress, and a
    test that measures a size limit against it measures the wrong thing.
    """
    bg = (255, 255, 255, 0) if mode == "RGBA" else (250, 248, 240)
    img = Image.new(mode, size, bg)
    d = ImageDraw.Draw(img)
    w, h = size
    d.ellipse((w * 0.05, h * 0.1, w * 0.45, h * 0.9), fill=(255, 166, 48) + ((255,) if mode == "RGBA" else ()))
    d.rectangle((w * 0.5, h * 0.35, w * 0.95, h * 0.65), fill=(16, 70, 78) + ((255,) if mode == "RGBA" else ()))
    buf = io.BytesIO()
    img.save(buf, fmt)
    return buf.getvalue()


def _unique(label: str) -> str:
    return f"{label} {uuid.uuid4().hex[:8]}"


async def _create(client: AsyncClient, admin: User, **body) -> dict:
    r = await client.post("/api/v1/tenants", headers=auth_headers(admin), json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _delete(client: AsyncClient, admin: User, tenant_id: int) -> None:
    r = await client.delete(f"/api/v1/tenants/{tenant_id}", headers=auth_headers(admin))
    assert r.status_code in (204, 404), r.text


# ── derivation (pure) ────────────────────────────────────────────────────────


def test_slug_drops_legal_forms_and_accents():
    assert tenant_admin.slugify("Bergkraut AG") == "bergkraut"
    assert tenant_admin.slugify("Tobias Hazel") == "tobias_hazel"
    assert tenant_admin.slugify("Müller & Söhne GmbH") == "muller_sohne"
    assert tenant_admin.slugify("  !!!  ") == "tenant"
    # A name that IS only a legal form keeps it rather than becoming empty.
    assert tenant_admin.slugify("AG") == "ag"


def test_slug_is_filesystem_and_key_safe():
    slug = tenant_admin.slugify("A/B\\C..D  E" * 10)
    assert tenant_admin.SLUG_RE.match(slug), slug
    assert len(slug) <= tenant_admin.SLUG_MAX


@pytest.mark.asyncio
async def test_derived_prefix_avoids_the_shared_initial(fixture_session, tenants):
    """Before NI-2, `name[:1]` gave a second U-company the prefix U — and with
    it the first one's invoice series."""
    prefix = await tenant_admin.derive_prefix(fixture_session, "Umbrella Works")
    assert prefix != "U"
    assert prefix not in await tenant_admin.taken_prefixes(fixture_session)


# ── create / update / delete ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_requires_admin(client: AsyncClient, fern42_user: User):
    r = await client.post(
        "/api/v1/tenants", headers=auth_headers(fern42_user),
        json={"display_name": _unique("Not Allowed")},
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_create_derives_identity_and_grants_the_creator(
    client: AsyncClient, admin_user: User, fixture_session
):
    name = _unique("Bergkraut AG")
    body = await _create(client, admin_user, display_name=name, kind="company", accent_color="#1A7F5A")
    try:
        assert body["kind"] == "company"
        assert body["name"].startswith("bergkraut_")
        assert body["accent_color"] == "#1a7f5a"  # normalised
        assert tenant_admin.PREFIX_RE.match(body["invoice_prefix"])
        assert body["locked_by"] == []

        perm = (await fixture_session.exec(select(UserTenantPermission).where(
            UserTenantPermission.user_id == admin_user.id,
            UserTenantPermission.tenant_id == body["id"],
        ))).first()
        assert perm is not None, "the creating admin could not open the company it just made"
        assert body["crm_company_id"] is not None
    finally:
        await _delete(client, admin_user, body["id"])


@pytest.mark.asyncio
async def test_a_person_is_a_tenant(client: AsyncClient, admin_user: User):
    body = await _create(client, admin_user, display_name=_unique("Tobias Private"), kind="person")
    try:
        assert body["kind"] == "person"
    finally:
        await _delete(client, admin_user, body["id"])


@pytest.mark.asyncio
async def test_create_rejects_a_taken_prefix_and_bad_values(client: AsyncClient, admin_user: User, tenants):
    h = auth_headers(admin_user)
    r = await client.post("/api/v1/tenants", headers=h, json={"display_name": _unique("X"), "invoice_prefix": "u"})
    assert r.status_code == 400 and "prefix" in r.json()["detail"]
    r = await client.post("/api/v1/tenants", headers=h, json={"display_name": _unique("X"), "name": "Bad Slug!"})
    assert r.status_code == 400
    r = await client.post("/api/v1/tenants", headers=h, json={"display_name": _unique("X"), "kind": "robot"})
    assert r.status_code == 400
    r = await client.post("/api/v1/tenants", headers=h, json={"display_name": _unique("X"), "accent_color": "orange"})
    assert r.status_code == 400
    r = await client.post("/api/v1/tenants", headers=h, json={"display_name": "x", "unknown": 1})
    assert r.status_code == 422  # extra="forbid"


@pytest.mark.asyncio
async def test_suggest_matches_what_create_does(client: AsyncClient, admin_user: User):
    name = _unique("Suggest Co")
    r = await client.get("/api/v1/tenants/suggest", params={"display_name": name}, headers=auth_headers(admin_user))
    assert r.status_code == 200
    body = await _create(client, admin_user, display_name=name)
    try:
        assert (body["name"], body["invoice_prefix"]) == (r.json()["name"], r.json()["invoice_prefix"])
    finally:
        await _delete(client, admin_user, body["id"])


@pytest.mark.asyncio
async def test_slug_and_prefix_freeze_with_the_first_invoice(
    client: AsyncClient, admin_user: User, fixture_session
):
    h = auth_headers(admin_user)
    body = await _create(client, admin_user, display_name=_unique("Freeze Test"))
    tid = body["id"]
    new_slug = f"freeze_{uuid.uuid4().hex[:6]}"
    new_prefix = "Z" + uuid.uuid4().hex[:3].upper().replace("0", "Q")
    # Before any use: both may still be corrected.
    r = await client.put(f"/api/v1/tenants/{tid}", headers=h, json={"name": new_slug, "invoice_prefix": new_prefix})
    assert r.status_code == 200, r.text
    assert (r.json()["name"], r.json()["invoice_prefix"]) == (new_slug, new_prefix)

    inv = Invoice(
        tenant_id=tid, invoice_number=f"INV_{new_prefix}_{uuid.uuid4().hex[:6]}",
        issue_date=date.today(), due_date=date.today(),
        subtotal_amount=Decimal("1.00"), total_amount=Decimal("1.00"),
    )
    fixture_session.add(inv)
    await fixture_session.commit()
    try:
        r = await client.get(f"/api/v1/tenants/{tid}", headers=h)
        assert r.json()["locked_by"] == ["invoices"]
        r = await client.put(f"/api/v1/tenants/{tid}", headers=h, json={"name": new_slug + "x"})
        assert r.status_code == 400 and "invoices" in r.json()["detail"]
        r = await client.put(f"/api/v1/tenants/{tid}", headers=h, json={"invoice_prefix": "ZZZZZZ"})
        assert r.status_code == 400
        # Posting the unchanged values back (the form sends every field) is fine.
        r = await client.put(
            f"/api/v1/tenants/{tid}", headers=h,
            json={"name": new_slug, "invoice_prefix": new_prefix, "late_payment_note": "ok"},
        )
        assert r.status_code == 200, r.text

        # And it cannot be deleted: it has data now.
        r = await client.delete(f"/api/v1/tenants/{tid}", headers=h)
        assert r.status_code == 409 and "invoices (1)" in r.json()["detail"]
    finally:
        await fixture_session.delete(inv)
        await fixture_session.commit()
        await _delete(client, admin_user, tid)


@pytest.mark.asyncio
async def test_delete_an_empty_tenant_removes_its_card_and_rights(
    client: AsyncClient, admin_user: User, fixture_session
):
    body = await _create(client, admin_user, display_name=_unique("Short Lived"))
    card_id = body["crm_company_id"]
    r = await client.delete(f"/api/v1/tenants/{body['id']}", headers=auth_headers(admin_user))
    assert r.status_code == 204
    # `select`, not `session.get`: get answers from the identity map, and this
    # session is shared by the whole suite (memory: session.get liest aus der
    # Identity-Map). expire_all would be worse: it expires the shared users.
    assert (await fixture_session.exec(select(Tenant.id).where(Tenant.id == body["id"]))).first() is None
    assert (await fixture_session.exec(select(Company.id).where(Company.id == card_id))).first() is None
    rows = (await fixture_session.exec(
        select(UserTenantPermission).where(UserTenantPermission.tenant_id == body["id"])
    )).all()
    assert rows == []


@pytest.mark.asyncio
async def test_tenant_admin_routes_are_closed_to_a_non_admin(
    client: AsyncClient, fern42_user: User, tenants
):
    """Isolation: a user holding a company cannot rename, recolour, re-logo or
    delete it — or any other. These are installation decisions."""
    umber, fern42 = tenants
    h = auth_headers(fern42_user)
    for tid in (umber.id, fern42.id):
        assert (await client.put(f"/api/v1/tenants/{tid}", headers=h, json={"accent_color": "#000000"})).status_code == 403
        assert (await client.delete(f"/api/v1/tenants/{tid}", headers=h)).status_code == 403
        files = {"file": ("l.png", _logo_bytes((50, 50), fmt="PNG"), "image/png")}
        assert (await client.post(f"/api/v1/tenants/{tid}/logo", headers=h, files=files)).status_code == 403
        assert (await client.delete(f"/api/v1/tenants/{tid}/logo", headers=h)).status_code == 403
    assert (await client.get("/api/v1/tenants/suggest", params={"display_name": "x"}, headers=h)).status_code == 403


@pytest.mark.asyncio
async def test_basic_listing_carries_the_colours(client: AsyncClient, fern42_user: User, admin_user: User):
    body = await _create(client, admin_user, display_name=_unique("Colour Co"), accent_color="#224466")
    try:
        # The creator holds the new company (NI-2 a); a colleague without it
        # no longer sees it here at all since NI-2 b (test_ni2b_modules.py).
        r = await client.get("/api/v1/tenants/basic", headers=auth_headers(admin_user))
        row = next(t for t in r.json() if t["id"] == body["id"])
        assert row["accent_color"] == "#224466" and row["kind"] == "company"
        assert "bank_account_number" not in row
    finally:
        await _delete(client, admin_user, body["id"])


# ── logos ────────────────────────────────────────────────────────────────────


def test_a_big_photo_logo_is_shrunk_to_the_invoice_budget():
    """The NI-0 measurement, as a gate: 1947×1080 in, ≤600 px and ≤40 KB out."""
    out = branding.process_logo(_logo_bytes())
    assert out.ext == "jpg"
    assert max(out.width, out.height) == branding.LOGO_EDGE
    assert len(out.data) <= 40 * 1024, len(out.data)
    mail = Image.open(io.BytesIO(out.mail_png))
    assert mail.format == "PNG" and max(mail.size) == branding.MAIL_LOGO_EDGE


def test_transparency_stays_png_and_small_logos_are_not_enlarged():
    out = branding.process_logo(_logo_bytes((300, 120), mode="RGBA", fmt="PNG"))
    assert out.ext == "png"
    assert (out.width, out.height) == (300, 120)
    assert Image.open(io.BytesIO(out.data)).mode in ("RGBA", "P")


@pytest.mark.parametrize("raw,reason", [
    (b"", "empty"),
    (b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", "not an image"),
    (b"GIF89a" + b"\x00" * 20, "not an image"),
])
def test_what_is_not_a_logo_is_refused(raw, reason):
    with pytest.raises(branding.LogoError):
        branding.process_logo(raw)


def test_a_gif_is_refused_by_format():
    buf = io.BytesIO()
    Image.new("RGB", (10, 10)).save(buf, "GIF")
    with pytest.raises(branding.LogoError, match="PNG, JPEG or WebP"):
        branding.process_logo(buf.getvalue())


def test_the_resolver_does_not_leave_its_directory():
    assert branding.logo_file("logos/../../etc/passwd") is None
    assert branding.logo_file("static/../main.py") is None
    assert branding.logo_file("/etc/passwd") is None
    assert branding.logo_file(None) is None


@pytest.mark.asyncio
async def test_upload_replaces_the_logo_and_the_pdf_uses_it(client: AsyncClient, admin_user: User):
    h = auth_headers(admin_user)
    body = await _create(client, admin_user, display_name=_unique("Logo Co"))
    tid = body["id"]
    try:
        files = {"file": ("logo.jpg", _logo_bytes(), "image/jpeg")}
        r = await client.post(f"/api/v1/tenants/{tid}/logo", headers=h, files=files)
        assert r.status_code == 200, r.text
        first = r.json()["logo_url"]
        assert first.startswith("/media/logos/tenant-")
        first_file = branding.LOGOS_DIR / first.rsplit("/", 1)[1]
        assert first_file.is_file()
        assert branding.logo_file(branding.mail_sibling("logos/" + first_file.name)).is_file()

        # Replacing removes the old pair, so the volume does not collect them.
        files = {"file": ("logo.png", _logo_bytes((400, 200), mode="RGBA", fmt="PNG"), "image/png")}
        r = await client.post(f"/api/v1/tenants/{tid}/logo", headers=h, files=files)
        assert r.status_code == 200
        assert not first_file.exists()

        # The invoice renders from the new file.
        class _T:
            logo_path = "logos/" + r.json()["logo_url"].rsplit("/", 1)[1]
            logo_document_path = None
        assert _logo_data_uri(_T()).startswith("data:image/png;base64,")

        r = await client.post(
            f"/api/v1/tenants/{tid}/logo", headers=h,
            files={"file": ("x.svg", b"<svg/>", "image/svg+xml")},
        )
        assert r.status_code == 400

        r = await client.delete(f"/api/v1/tenants/{tid}/logo", headers=h)
        assert r.status_code == 200 and r.json()["logo_url"] is None
    finally:
        await _delete(client, admin_user, tid)


@pytest.mark.asyncio
async def test_a_document_logo_is_printed_instead_of_the_app_logo(
    client: AsyncClient, admin_user: User, fixture_session,
):
    """the test box-1 ②: documents print on white, so a company may keep a second logo
    for them. Without one, documents print the app logo as before."""
    from app.models.tenant import Tenant

    h = auth_headers(admin_user)
    tid = (await _create(client, admin_user, display_name=_unique("Doc Logo Co")))["id"]
    try:
        app_logo = {"file": ("a.png", _logo_bytes((400, 200), mode="RGBA", fmt="PNG"), "image/png")}
        r = await client.post(f"/api/v1/tenants/{tid}/logo", headers=h, files=app_logo)
        assert r.status_code == 200 and r.json()["logo_document_url"] is None

        tenant = await fixture_session.get(Tenant, tid)
        await fixture_session.refresh(tenant)
        assert _logo_data_uri(tenant).startswith("data:image/png;base64,")  # the app logo

        doc_logo = {"file": ("d.jpg", _logo_bytes(), "image/jpeg")}
        r = await client.post(f"/api/v1/tenants/{tid}/logo?variant=document", headers=h, files=doc_logo)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["logo_document_url"].startswith(f"/media/logos/tenant-{tid}-document-")
        assert body["logo_url"] and body["logo_url"] != body["logo_document_url"]

        await fixture_session.refresh(tenant)
        assert _logo_data_uri(tenant).startswith("data:image/jpeg;base64,")  # the document logo

        bad = await client.post(f"/api/v1/tenants/{tid}/logo?variant=letterhead", headers=h, files=doc_logo)
        assert bad.status_code == 422

        doc_file = branding.LOGOS_DIR / body["logo_document_url"].rsplit("/", 1)[1]
        r = await client.delete(f"/api/v1/tenants/{tid}/logo?variant=document", headers=h)
        assert r.status_code == 200
        assert r.json()["logo_document_url"] is None and r.json()["logo_url"] is not None
        assert not doc_file.exists()
    finally:
        await _delete(client, admin_user, tid)


# ── the installation's own name and logo ─────────────────────────────────────


@pytest.mark.asyncio
async def test_branding_is_public_to_read_and_admin_to_write(
    client: AsyncClient, admin_user: User, fern42_user: User
):
    r = await client.get("/api/v1/branding")  # no token: the login page
    assert r.status_code == 200
    # NI-2 b2 added the three display values the login page formats with.
    # ID-2 added the assistant's name: every screen that names it reads it from
    # here, and it is what any channel shows anyway (no secret, no tenant).
    assert set(r.json()) == {
        "name", "logo_url", "logo_dark_url", "time_zone", "currency", "locale", "assistant_name",
    }

    assert (await client.put("/api/v1/branding", json={"name": "x"})).status_code == 401
    assert (await client.put(
        "/api/v1/branding", headers=auth_headers(fern42_user), json={"name": "x"}
    )).status_code == 403

    h = auth_headers(admin_user)
    try:
        r = await client.put("/api/v1/branding", headers=h, json={"name": "  Bergkraut  "})
        assert r.status_code == 200 and r.json()["name"] == "Bergkraut"

        files = {"file": ("a.png", _logo_bytes((800, 300), mode="RGBA", fmt="PNG"), "image/png")}
        r = await client.post("/api/v1/branding/logo/dark", headers=h, files=files)
        assert r.status_code == 200 and r.json()["logo_dark_url"].startswith("/media/logos/app-dark-")
        assert r.json()["logo_url"] is None  # the light one is independent

        assert (await client.post("/api/v1/branding/logo/blue", headers=h, files=files)).status_code == 404
        r = await client.post(
            "/api/v1/branding/logo/light", headers=auth_headers(fern42_user), files=files
        )
        assert r.status_code == 403
    finally:
        await client.delete("/api/v1/branding/logo/dark", headers=h)
        await client.put("/api/v1/branding", headers=h, json={"name": ""})
    r = await client.get("/api/v1/branding")
    assert r.json() == {
        "name": "", "logo_url": None, "logo_dark_url": None,
        # NI-2 b2: the suite runs on the bot's values (conftest `regional_as_the bot`).
        "time_zone": "Africa/Johannesburg", "currency": "ZAR", "locale": "en-ZA",
        # ID-2: no row in the suite, so the neutral default.
        "assistant_name": "Assistant",
    }
