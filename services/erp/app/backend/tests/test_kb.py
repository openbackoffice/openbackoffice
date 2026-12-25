"""
Knowledge-Base service tests.

CRITICAL: test_kb_blocks_private_topics verifies the whitelist enforcement.
This must never be removed or weakened.
"""
import os
import tempfile
from pathlib import Path

import pytest

from app.services.knowledge import KnowledgeService, _is_allowed


# ── Whitelist Unit Tests ──────────────────────────────────────────

def test_whitelist_allows_raw_company():
    assert _is_allowed("raw/company/umber-works.md") is True


def test_whitelist_allows_wiki_company():
    assert _is_allowed("wiki/company/fern42.md") is True


def test_kb_blocks_private_topics():
    """CRITICAL: private topics must never be accessible via ERP."""
    blocked = [
        "topics/bitcoin/lightning.md",
        "topics/personal/diary.md",
        "topics/health/medications.md",
        "wiki/personal/tobias.md",
        "raw/private/contract.md",
        "_stil-refs/writing-style.md",
        "ideas/startup.md",
        "../etc/passwd",
        "/etc/shadow",
    ]
    for path in blocked:
        assert _is_allowed(path) is False, f"Should be blocked: {path!r}"


def test_whitelist_leading_slash_normalized():
    assert _is_allowed("/raw/company/test.md") is True
    assert _is_allowed("/topics/bitcoin/x.md") is False


# ── Integration Tests with temp KB ───────────────────────────────

@pytest.fixture
def temp_kb(monkeypatch, tmp_path):
    """Create a minimal temp KB structure and patch settings."""
    (tmp_path / "raw" / "company").mkdir(parents=True)
    (tmp_path / "wiki" / "company").mkdir(parents=True)
    (tmp_path / "topics" / "bitcoin").mkdir(parents=True)

    (tmp_path / "raw" / "company" / "umber-works.md").write_text(
        "# Umber Works\n\nProperty holding company in Riverbend, Western Cape."
    )
    (tmp_path / "wiki" / "company" / "fern42.md").write_text(
        "# Fern42\n\nEco-resort. Contact: info@fern42.example"
    )
    (tmp_path / "topics" / "bitcoin" / "lightning.md").write_text(
        "# Lightning Network\n\nPrivate notes about Bitcoin."
    )

    # Real-world-shaped nested paths (mirrors Umber Works/Accounting/Creditors|Debtors)
    creditors = tmp_path / "wiki" / "company" / "Umber Works" / "Accounting" / "Creditors" / "Invoices"
    creditors.mkdir(parents=True)
    (creditors / "nart-invoice.md").write_text(
        "Northern Alarm Response Force (Pty) Ltd\nEmail: admin@nart.example"
    )

    debtors = tmp_path / "wiki" / "company" / "Umber Works" / "Accounting" / "Debtors" / "Invoices"
    debtors.mkdir(parents=True)
    (debtors / "karla-sampson-invoice.md").write_text(
        "Bill To: Karla Sampson\nFarm Cottage rental"
    )

    # Umlaut fixture: file spells the name without umlauts, CRM person has one
    (tmp_path / "wiki" / "company" / "mueller-vertrag.md").write_text(
        "# Contract\n\nCounterparty: Mueller Consulting"
    )

    from app.core import config
    monkeypatch.setattr(config.settings, "knowledge_base_path", str(tmp_path))
    return tmp_path


@pytest.fixture
def disconnected_kb(monkeypatch, tmp_path):
    """Point settings at a KB path that does not exist on disk."""
    from app.core import config
    monkeypatch.setattr(config.settings, "knowledge_base_path", str(tmp_path / "does-not-exist"))
    return tmp_path


def test_list_files_only_returns_whitelisted(temp_kb):
    svc = KnowledgeService()
    files = svc.list_files()
    paths = [f.path for f in files]
    assert any("raw/company/umber-works.md" in p for p in paths)
    assert any("wiki/company/fern42.md" in p for p in paths)
    assert not any("bitcoin" in p for p in paths)
    assert not any("topics" in p for p in paths)


def test_search_returns_hits(temp_kb):
    svc = KnowledgeService()
    hits = svc.search("Umber")
    assert len(hits) >= 1
    assert any("umber" in h.path.lower() for h in hits)


def test_search_blocked_for_private(temp_kb):
    svc = KnowledgeService()
    hits = svc.search("Lightning")
    # The word appears only in the private topics/ file — must not be returned
    assert not any("bitcoin" in h.path for h in hits)
    assert not any("topics" in h.path for h in hits)


def test_read_file_allowed(temp_kb):
    svc = KnowledgeService()
    content = svc.read_file("raw/company/umber-works.md")
    assert "Umber Works" in content


def test_read_file_blocked(temp_kb):
    svc = KnowledgeService()
    with pytest.raises(ValueError, match="whitelist"):
        svc.read_file("topics/bitcoin/lightning.md")


def test_auto_match_by_name(temp_kb):
    svc = KnowledgeService()
    matches = svc.auto_match(name="Fern42")
    assert any("fern42" in m.path.lower() for m in matches)


def test_auto_match_by_email_domain(temp_kb):
    svc = KnowledgeService()
    matches = svc.auto_match(name="Irrelevant Name", email_domain="fern42.example")
    assert any("fern42" in m.path.lower() for m in matches)


def test_auto_match_excludes_private(temp_kb):
    svc = KnowledgeService()
    # Even if name matches something in a private file, it must not appear
    matches = svc.auto_match(name="Lightning")
    assert not any("bitcoin" in m.path for m in matches)


# ── Real-data-shaped: relation hints + umlaut folding ────────────

def test_auto_match_creditors_path_hints_supplier(temp_kb):
    svc = KnowledgeService()
    matches = svc.auto_match(name="Northern Alarm Response")
    assert len(matches) >= 1
    assert any(m.relation_hint == "supplier" for m in matches)


def test_auto_match_debtors_path_hints_customer(temp_kb):
    svc = KnowledgeService()
    matches = svc.auto_match(name="Karla Sampson")
    assert len(matches) >= 1
    assert any(m.relation_hint == "customer" for m in matches)


def test_list_files_no_hint_outside_creditors_debtors(temp_kb):
    svc = KnowledgeService()
    files = svc.list_files()
    fern42_file = next(f for f in files if f.path.endswith("wiki/company/fern42.md"))
    assert fern42_file.relation_hint is None


def test_auto_match_umlaut_finds_ascii_spelling(temp_kb):
    """CRM person 'Müller' must find a KB file spelling it 'Mueller'."""
    svc = KnowledgeService()
    matches = svc.auto_match(name="Müller")
    assert any("mueller-vertrag" in m.path for m in matches)


def test_auto_match_ascii_finds_umlaut_spelling(temp_kb, tmp_path):
    """CRM person 'Mueller' must find a KB file spelling it 'Müller'."""
    (tmp_path / "wiki" / "company" / "muller-umlaut.md").write_text(
        "Counterparty: Müller GmbH"
    )
    svc = KnowledgeService()
    matches = svc.auto_match(name="Mueller GmbH")
    assert any("muller-umlaut" in m.path for m in matches)


def test_kb_status_connected(temp_kb):
    svc = KnowledgeService()
    assert svc.is_connected() is True


def test_kb_status_not_connected(disconnected_kb):
    svc = KnowledgeService()
    assert svc.is_connected() is False


# ── API Tests ─────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_kb_search_requires_auth(client):
    r = await client.get("/api/v1/kb/search?q=test")
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_kb_status_endpoint(client, admin_user, temp_kb):
    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    r = await client.get("/api/v1/kb/status", headers=headers)
    assert r.status_code == 200
    assert r.json() == {"connected": True}


@pytest.mark.asyncio
async def test_company_auto_match_uses_primary_email_domain(client, fern42_user, temp_kb):
    """
    Regression test: kb.py used to read entity.email (doesn't exist on Company,
    the field is primary_email) via hasattr(), so domain matching for companies
    silently never fired. Name here deliberately does NOT match anything in the
    KB — only the email domain should produce a hit.
    """
    from tests.conftest import auth_headers
    headers = auth_headers(fern42_user)
    company = await client.post("/api/v1/companies", headers=headers, json={
        "name": "Acme Trading Co",
        "primary_email": "billing@fern42.example",
    })
    company_id = company.json()["id"]

    r = await client.get(
        "/api/v1/kb/auto-match",
        headers=headers,
        params={"entity_type": "company", "entity_id": company_id},
    )
    assert r.status_code == 200
    paths = [m["path"] for m in r.json()]
    assert any("fern42.md" in p for p in paths)


@pytest.mark.asyncio
async def test_kb_manual_link_rejects_private_path(client, admin_user):
    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    # Create a person to link to
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "KB", "last_name": "LinkTest",
    })
    person_id = p.json()["id"]
    r = await client.post("/api/v1/kb/links/manual", headers=headers, json={
        "target_type": "person",
        "target_id": person_id,
        "kb_path": "topics/bitcoin/lightning.md",
    })
    assert r.status_code == 400
    assert "whitelist" in r.json()["detail"].lower()


@pytest.mark.asyncio
async def test_kb_manual_link_create_and_list(client, admin_user):
    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "KB", "last_name": "ManualLink",
    })
    person_id = p.json()["id"]
    r = await client.post("/api/v1/kb/links/manual", headers=headers, json={
        "target_type": "person",
        "target_id": person_id,
        "kb_path": "wiki/company/fern42.md",
    })
    assert r.status_code == 201
    assert r.json()["source"] == "manual"

    links = await client.get(
        f"/api/v1/kb/links?target_type=person&target_id={person_id}", headers=headers
    )
    assert links.status_code == 200
    assert any(lnk["kb_path"] == "wiki/company/fern42.md" for lnk in links.json())


# ── kb_links: target must exist; CRM is cross-tenant ─────────────
# Decision 2026-07-10 (Optimierungsrunde CRM): contacts are shared across
# tenants, so KB links are readable/deletable by every user. What remains:
# the link target must EXIST (404 for garbage IDs).

@pytest.mark.asyncio
async def test_kb_links_cross_tenant_and_existence(client, admin_user, fern42_user):
    from tests.conftest import auth_headers
    umber = auth_headers(admin_user)
    fern42 = auth_headers(fern42_user)

    p = await client.post("/api/v1/persons", headers=umber, json={
        "first_name": "KB", "last_name": "CrossTenant",
    })
    person_id = p.json()["id"]
    r = await client.post("/api/v1/kb/links/manual", headers=umber, json={
        "target_type": "person",
        "target_id": person_id,
        "kb_path": "wiki/company/fern42.md",
    })
    assert r.status_code == 201
    link_id = r.json()["id"]

    # Other-tenant user can read the links (contacts are shared) ...
    r = await client.get(
        f"/api/v1/kb/links?target_type=person&target_id={person_id}", headers=fern42
    )
    assert r.status_code == 200
    assert any(lnk["id"] == link_id for lnk in r.json())

    # ... and correct a wrong link (delete)
    r = await client.delete(f"/api/v1/kb/links/{link_id}", headers=fern42)
    assert r.status_code == 204

    # Nonexistent target still 404s
    r = await client.get(
        "/api/v1/kb/links?target_type=person&target_id=999999", headers=umber
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_kb_manual_link_rejects_bad_target_type(client, admin_user):
    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/kb/links/manual", headers=headers, json={
        "target_type": "task",
        "target_id": 1,
        "kb_path": "wiki/company/fern42.md",
    })
    assert r.status_code == 422


# ── Search: OR-of-AND-groups (Optimierungsrunde Knowledge 2026-07-14) ──
# space/comma = OR (either word suffices), '+' = AND (all words required).

def test_search_space_is_or(temp_kb):
    svc = KnowledgeService()
    # 'riverbend' only in umber-works.md, 'eco-resort' only in fern42.md ->
    # OR returns BOTH files.
    paths = {h.path for h in svc.search("Riverbend Eco-resort")}
    assert any("umber-works.md" in p for p in paths)
    assert any("fern42.md" in p for p in paths)


def test_search_comma_is_or(temp_kb):
    svc = KnowledgeService()
    paths = {h.path for h in svc.search("Riverbend, Eco-resort")}
    assert any("umber-works.md" in p for p in paths)
    assert any("fern42.md" in p for p in paths)


def test_search_plus_is_and(temp_kb):
    svc = KnowledgeService()
    # Both words live in umber-works.md -> AND matches it.
    assert any("umber-works.md" in h.path for h in svc.search("Umber+Riverbend"))
    # Words from two different files -> AND matches nothing.
    assert svc.search("Riverbend+Eco-resort") == []


def test_search_mixed_or_and(temp_kb):
    svc = KnowledgeService()
    # (umber AND riverbend) -> umber-works.md ; OR eco-resort -> fern42.md
    paths = {h.path for h in svc.search("Umber+Riverbend Eco-resort")}
    assert any("umber-works.md" in p for p in paths)
    assert any("fern42.md" in p for p in paths)


def test_search_single_word_still_matches(temp_kb):
    svc = KnowledgeService()
    hits = svc.search("Eco-resort")
    assert any("fern42.md" in h.path for h in hits)


# ── Search: filename/path matching + hit metadata (Optimierungsrunde Knowledge) ──

def test_search_matches_path_segment(temp_kb):
    """A word that only appears in the path/filename is still found.

    Mirrors the operator’s 'toyota' case: the file surfaced by auto-match on the
    filename must also be findable via search. 'creditors' is only in the
    nart-invoice path, never in its content.
    """
    svc = KnowledgeService()
    hits = svc.search("creditors")
    assert any("nart-invoice" in h.path for h in hits)


def test_search_hit_carries_snippet_and_relation_hint(temp_kb):
    svc = KnowledgeService()
    hits = svc.search("Northern Alarm")
    nart = next(h for h in hits if "nart-invoice" in h.path)
    assert nart.relation_hint == "supplier"
    assert nart.snippet  # non-empty content preview


def test_search_plus_is_not_literal_token(temp_kb):
    """the operator types 'riverbend+umber' — '+' is a separator, not part of a token."""
    svc = KnowledgeService()
    assert any("umber-works.md" in h.path for h in svc.search("Riverbend+Umber"))


# ── File preview endpoint (Optimierungsrunde Knowledge) ──────────

@pytest.mark.asyncio
async def test_kb_file_preview_requires_auth(client):
    r = await client.get("/api/v1/kb/file?path=wiki/company/fern42.md")
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_kb_file_preview_allowed(client, admin_user, temp_kb):
    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    r = await client.get("/api/v1/kb/file", headers=headers, params={"path": "wiki/company/fern42.md"})
    assert r.status_code == 200
    body = r.json()
    assert body["path"] == "wiki/company/fern42.md"
    assert "Fern42" in body["content"]


@pytest.mark.asyncio
async def test_kb_file_preview_blocks_private(client, admin_user, temp_kb):
    """CRITICAL: the preview endpoint must never serve a private topics/ file."""
    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    r = await client.get("/api/v1/kb/file", headers=headers, params={"path": "topics/bitcoin/lightning.md"})
    assert r.status_code == 400
    assert "whitelist" in r.json()["detail"].lower()


@pytest.mark.asyncio
async def test_kb_file_preview_missing_returns_404(client, admin_user, temp_kb):
    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    r = await client.get("/api/v1/kb/file", headers=headers, params={"path": "wiki/company/does-not-exist.md"})
    assert r.status_code == 404
