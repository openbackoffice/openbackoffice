"""
Session 8 — AI reply drafting + reply-all cc.

Prompt builders are tested pure; the ai-draft endpoint runs with
mail_ai._call_llm monkeypatched (the single HTTP touchpoint, same pattern
as mail_smtp._deliver). No LLM provider is ever contacted — with a real
MAIL_AI_API_KEY in .env an unpatched test would spend real money, so the
configured-state is always set explicitly per test.
"""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from tests.test_mail import (  # noqa: F401
    FARM_ACCOUNT,
    farm_account,
    ingest,
    make_raw,
    patch_accounts,
    smtp_capture,
)
from app.core.config import settings
from app.services import mail_ai


@pytest.fixture
async def db(session_factory):
    """Fresh AsyncSession in the test's own event loop (test_mail pattern)."""
    async with session_factory() as s:
        yield s


@pytest.fixture
def ai_configured(monkeypatch):
    monkeypatch.setattr(settings, "mail_ai_api_key", "test-key")
    monkeypatch.setattr(settings, "mail_ai_model", "test-model")


@pytest.fixture
def llm_capture(monkeypatch):
    """Capture the messages sent to the provider; return a canned draft.

    Session 20 gave `_call_llm` a resolved config argument (the key may now come
    from the database instead of .env), so the stub takes it too and ignores it.
    """
    calls = []

    async def fake_call(messages, config, **kwargs):
        calls.append(messages)
        return "Dear guest,\n\nCheck-in opens at 14:00.\n\nKind regards"

    monkeypatch.setattr(mail_ai, "_call_llm", fake_call)
    return calls


# ── Prompt builders (pure) ───────────────────────────────────────


def test_system_prompt_brand_voice_by_default():
    prompt = mail_ai.build_system_prompt("Fern42", has_style_reference=False)
    assert "Fern42" in prompt
    assert "African warmth" in prompt
    assert "Imitate" not in prompt
    # The server appends the signature — the model must not sign.
    assert "signature" in prompt


def test_system_prompt_switches_to_style_imitation():
    prompt = mail_ai.build_system_prompt("Fern42", has_style_reference=True)
    assert "Imitate" in prompt
    assert "African warmth" not in prompt


def test_user_prompt_sections_and_write_task():
    prompt = mail_ai.build_user_prompt(
        original_from="Gill <gill@example.com>",
        original_subject="Booking",
        original_body="When is check-in?",
        context_items=[
            mail_ai.ContextItem(label="KB: wiki/company/x.md", text="Check-in 14:00"),
            mail_ai.ContextItem(label="Old reply", text="Howzit!", is_style_sample=True),
        ],
        instructions="keep it short",
    )
    assert "From: Gill <gill@example.com>" in prompt
    assert "# Context: KB: wiki/company/x.md" in prompt
    assert "# Context: Old reply [style reference]" in prompt
    assert "# Instructions from the user\nkeep it short" in prompt
    assert prompt.rstrip().endswith("Write the reply now.")


def test_user_prompt_refine_mode():
    prompt = mail_ai.build_user_prompt(
        original_from="a@x", original_subject="S", original_body="B",
        context_items=[], instructions="shorter",
        current_draft="Dear guest, a very long draft",
    )
    assert "# Current draft" in prompt
    assert "Revise the current draft" in prompt
    assert "Write the reply now." not in prompt


def test_clip_truncates_oversized_context():
    clipped = mail_ai._clip("x" * 20_000, mail_ai.MAX_CONTEXT_ITEM_CHARS)
    assert len(clipped) < 20_000
    assert clipped.endswith("[... truncated ...]")


# ── Endpoint ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ai_draft_happy_path(client: AsyncClient, db, tenants, fern42_user, ai_configured, llm_capture):
    mail = await ingest(db, tenants, make_raw(
        subject="Check-in time?", from_addr="guest@example.com",
        message_id="<ai-1@x.example>", body="What time can we arrive?",
    ))
    r = await client.post(
        f"/api/v1/mail/{mail.id}/ai-draft", headers=auth_headers(fern42_user),
        json={"snippets": [{"label": "Pasted", "text": "Check-in is 14:00 sharp."}]},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["draft_text"].startswith("Dear guest")
    assert body["model"] == "test-model"
    # The snippet and the original mail both reached the provider prompt.
    user_prompt = llm_capture[0][1]["content"]
    assert "Check-in is 14:00 sharp." in user_prompt
    assert "What time can we arrive?" in user_prompt


@pytest.mark.asyncio
async def test_ai_draft_not_configured_400(client: AsyncClient, db, tenants, fern42_user, monkeypatch):
    monkeypatch.setattr(settings, "mail_ai_api_key", "")
    mail = await ingest(db, tenants, make_raw(message_id="<ai-nc@x.example>"))
    r = await client.post(
        f"/api/v1/mail/{mail.id}/ai-draft", headers=auth_headers(fern42_user), json={},
    )
    assert r.status_code == 400
    assert "not configured" in r.json()["detail"]


@pytest.mark.asyncio
async def test_ai_draft_kb_whitelist_enforced(client: AsyncClient, db, tenants, fern42_user, ai_configured, llm_capture):
    """A private-topics path must be rejected BEFORE any provider call —
    the KB whitelist is the same one the bot's private topics hide behind."""
    mail = await ingest(db, tenants, make_raw(message_id="<ai-kb@x.example>"))
    r = await client.post(
        f"/api/v1/mail/{mail.id}/ai-draft", headers=auth_headers(fern42_user),
        json={"kb_paths": ["topics/private/secret.md"]},
    )
    assert r.status_code == 400
    assert "whitelist" in r.json()["detail"]
    assert llm_capture == []


@pytest.mark.asyncio
async def test_ai_draft_kb_missing_file_400(client: AsyncClient, db, tenants, fern42_user, ai_configured, llm_capture):
    mail = await ingest(db, tenants, make_raw(message_id="<ai-kbm@x.example>"))
    r = await client.post(
        f"/api/v1/mail/{mail.id}/ai-draft", headers=auth_headers(fern42_user),
        json={"kb_paths": ["wiki/company/does-not-exist.md"]},
    )
    assert r.status_code == 400
    assert "not found" in r.json()["detail"]
    assert llm_capture == []


@pytest.mark.asyncio
async def test_ai_draft_cross_tenant_and_bogus_reference(client: AsyncClient, db, tenants, admin_user, fern42_user, ai_configured, llm_capture):
    """D29: a user on Umber drafts replies for Fern42 mail (shared mailbox);
    a reference mail id that doesn't exist still 404s."""
    mail = await ingest(db, tenants, make_raw(message_id="<ai-xt@x.example>"))

    # admin_user's active company is Umber → still allowed to draft
    r = await client.post(
        f"/api/v1/mail/{mail.id}/ai-draft", headers=auth_headers(admin_user), json={},
    )
    assert r.status_code == 200, r.text

    # bogus reference mail id → 404, no provider call for it
    calls_before = len(llm_capture)
    r = await client.post(
        f"/api/v1/mail/{mail.id}/ai-draft", headers=auth_headers(fern42_user),
        json={"reference_mails": [{"mail_id": 999999}]},
    )
    assert r.status_code == 404
    assert len(llm_capture) == calls_before


@pytest.mark.asyncio
async def test_ai_draft_reference_mail_in_context(client: AsyncClient, db, tenants, fern42_user, ai_configured, llm_capture):
    mail = await ingest(db, tenants, make_raw(
        subject="New question", message_id="<ai-ref-t@x.example>",
    ))
    reference = await ingest(db, tenants, make_raw(
        subject="Earlier thread", message_id="<ai-ref-r@x.example>",
        body="Our standard rate is R950 per night.",
    ))
    r = await client.post(
        f"/api/v1/mail/{mail.id}/ai-draft", headers=auth_headers(fern42_user),
        json={"reference_mails": [{"mail_id": reference.id, "is_style_sample": True}]},
    )
    assert r.status_code == 200, r.text
    system_prompt = llm_capture[0][0]["content"]
    user_prompt = llm_capture[0][1]["content"]
    assert "Imitate" in system_prompt          # style flag switched the rules
    assert "R950 per night" in user_prompt
    assert "[style reference]" in user_prompt


@pytest.mark.asyncio
async def test_ai_draft_provider_error_502(client: AsyncClient, db, tenants, fern42_user, ai_configured, monkeypatch):
    async def boom(messages, config, **kwargs):
        raise mail_ai.MailAiProviderError("AI provider returned 401: bad key")

    monkeypatch.setattr(mail_ai, "_call_llm", boom)
    mail = await ingest(db, tenants, make_raw(message_id="<ai-err@x.example>"))
    r = await client.post(
        f"/api/v1/mail/{mail.id}/ai-draft", headers=auth_headers(fern42_user), json={},
    )
    assert r.status_code == 502
    assert "bad key" in r.json()["detail"]


@pytest.mark.asyncio
async def test_ai_draft_context_limits(client: AsyncClient, db, tenants, fern42_user, ai_configured, llm_capture):
    mail = await ingest(db, tenants, make_raw(message_id="<ai-lim@x.example>"))
    r = await client.post(
        f"/api/v1/mail/{mail.id}/ai-draft", headers=auth_headers(fern42_user),
        json={"kb_paths": [f"wiki/company/{i}.md" for i in range(11)]},
    )
    assert r.status_code == 400
    assert "Too many KB files" in r.json()["detail"]
    assert llm_capture == []


# ── Reply-all cc (Session 8 addition to the reply endpoint) ──────


@pytest.mark.asyncio
async def test_reply_with_cc(client: AsyncClient, db, tenants, fern42_user, smtp_capture, monkeypatch):  # noqa: F811
    patch_accounts(monkeypatch, farm_account(tenants[1].id))

    parent = await ingest(db, tenants, make_raw(
        subject="Group booking", from_addr="organizer@example.com",
        cc=("friend@example.com",), message_id="<cc-1@x.example>",
    ))
    r = await client.post(
        f"/api/v1/mail/{parent.id}/reply", headers=auth_headers(fern42_user),
        data={"body_html": "<p>All confirmed.</p>", "cc": "friend@example.com, third@example.com"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["to_addrs"] == ["organizer@example.com"]
    assert body["cc_addrs"] == ["friend@example.com", "third@example.com"]
    wire = smtp_capture[0]
    assert wire["Cc"] == "friend@example.com, third@example.com"


@pytest.mark.asyncio
async def test_mail_accounts_visible_from_any_tenant(client: AsyncClient, tenants, admin_user, monkeypatch):
    """S8: GET /mail/accounts names each mailbox's owning company — readable
    from the OTHER tenant on purpose (existence only, D17 precedent), so the
    UI can explain an empty inbox instead of looking broken."""
    patch_accounts(monkeypatch, farm_account(tenants[1].id))

    _, fern42 = tenants
    # admin_user's active company is Umber — exactly the confusing case.
    r = await client.get("/api/v1/mail/accounts", headers=auth_headers(admin_user))
    assert r.status_code == 200
    accounts = r.json()
    assert len(accounts) == 1
    assert accounts[0]["address"] == "info@fern42.example"
    assert accounts[0]["tenant_id"] == fern42.id
    assert accounts[0]["tenant_display_name"] == fern42.display_name


@pytest.mark.asyncio
async def test_inbox_contact_filter(client: AsyncClient, db, tenants, fern42_user):
    """S8: ?contact_person_id= narrows the inbox to mails linked to that person
    (auto-link via exact address here)."""
    from app.models.person import Person

    umber, _ = tenants
    person = Person(
        tenant_id=umber.id, first_name="Carla", last_name="Contact",
        primary_email="carla@contactfilter.test",
    )
    db.add(person)
    await db.commit()
    await db.refresh(person)

    linked = await ingest(db, tenants, make_raw(
        from_addr="carla@contactfilter.test", message_id="<cf-1@x.example>",
    ))
    other = await ingest(db, tenants, make_raw(
        from_addr="nobody@elsewhere.test", message_id="<cf-2@x.example>",
    ))
    r = await client.get(
        "/api/v1/mail/inbox", headers=auth_headers(fern42_user),
        params={"contact_person_id": person.id},
    )
    assert r.status_code == 200
    ids = [m["id"] for m in r.json()["items"]]
    assert linked.id in ids
    assert other.id not in ids


@pytest.mark.asyncio
async def test_company_inbox_includes_mail_of_its_people(
    client: AsyncClient, db, tenants, fern42_user
):
    """FB4 — the operator marked this "important", and the reason is what a company
    page is for.

    Correspondence with a business almost never carries the company's own
    address: it comes from Edwin, or from whoever does the accounts. The
    auto-matcher therefore files it on the PERSON, and the company page — the
    one screen you check before making a call — showed nothing at all.
    """
    from app.models.company import Company
    from app.models.person import Person
    from app.models.relationship import Relationship

    umber, _ = tenants
    company = Company(tenant_id=umber.id, name="Riverbend Roofing FB4")
    staffer = Person(
        tenant_id=umber.id, first_name="Edwin", last_name="Roofer",
        primary_email="edwin@riverbendroofing.test",
    )
    stranger = Person(
        tenant_id=umber.id, first_name="Unrelated", last_name="Person",
        primary_email="unrelated@elsewhere.test",
    )
    db.add_all([company, staffer, stranger])
    await db.commit()
    await db.refresh(company)
    await db.refresh(staffer)
    await db.refresh(stranger)
    db.add(Relationship(person_id=staffer.id, company_id=company.id, role="Owner"))
    await db.commit()

    from_person = await ingest(db, tenants, make_raw(
        from_addr="edwin@riverbendroofing.test", message_id="<fb4-person@x.example>",
    ))
    from_nobody = await ingest(db, tenants, make_raw(
        from_addr="unrelated@elsewhere.test", message_id="<fb4-stranger@x.example>",
    ))

    r = await client.get(
        "/api/v1/mail/inbox", headers=auth_headers(fern42_user),
        params={"contact_company_id": company.id},
    )
    assert r.status_code == 200, r.text
    ids = [m["id"] for m in r.json()["items"]]
    assert from_person.id in ids, "a mail from someone at the company must reach its page"
    # The widening is via `relationships`, not "everyone in the CRM" — a person
    # with no affiliation stays out.
    assert from_nobody.id not in ids


@pytest.mark.asyncio
async def test_reply_invalid_cc_rejected(client: AsyncClient, db, tenants, fern42_user, monkeypatch):
    patch_accounts(monkeypatch, farm_account(tenants[1].id))

    parent = await ingest(db, tenants, make_raw(message_id="<cc-bad@x.example>"))
    r = await client.post(
        f"/api/v1/mail/{parent.id}/reply", headers=auth_headers(fern42_user),
        data={"body_html": "<p>x</p>", "cc": "not-an-address"},
    )
    assert r.status_code == 400
    assert "Invalid email address" in r.json()["detail"]
