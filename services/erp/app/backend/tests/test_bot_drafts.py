"""BOT-1c (D200) — a voice message becomes a CRM draft, saved only by a tap.

The gates of the blueprint's BOT-1c prompt, one test each at least:

1. **Nothing is saved without the tap**
   (`test_a_voice_message_becomes_a_draft_and_nothing_is_saved_before_the_tap`).
2. **A draft is approvable only by its account, from its chat, on its message,
   with its nonce** (`test_every_binding_of_the_tap_is_checked_on_its_own`,
   `test_someone_elses_draft_is_404`).
3. **A draft expires** (`test_an_expired_draft_saves_nothing_and_is_forgotten`).
4. **The bot writes nothing the user could not write in the browser**
   (`test_a_user_who_may_only_view_contacts_gets_no_draft`,
   `test_rights_lost_after_drafting_refuse_the_save`,
   `test_the_draft_sees_only_the_users_companies`,
   `test_without_dashboard_the_next_steps_stay_in_the_note`).
5. **No model call past the AI client, costs logged; audio stays here**
   (`test_the_draft_model_is_local_and_in_the_cost_log`,
   `test_the_audio_is_deleted_after_transcription`).
6. **Only the bot of the binding may decide**
   (`test_a_browser_session_or_another_token_cannot_decide`).
"""
import json
import uuid
from datetime import date, datetime, timedelta

import httpx
import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.api.v1.bot_drafts import nonce_for
from app.core.config import settings
from app.models.ai_config import AiUsageLog
from app.models.bot_draft import BotDraft
from app.models.crm_note import CrmNote
from app.models.task import Task
from app.services import ai_client, instance_arming, meeting_pipeline, messenger_presence
from app.services.bot_assistant import voice
from tests.conftest import auth_headers, create_user_with_modules

SECRET = "s" * 48
BOT = {"X-Messenger-Secret": SECRET}
LOCAL = "http://localhost:11434/v1"
CLOUD = "https://api.ppq.ai"
OGG = b"OggS" + b"\0" * 200  # never decoded: the transcriber is replaced


@pytest.fixture(autouse=True)
def installed(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "messenger_bot_secret", SECRET)
    monkeypatch.setattr(settings, "ai_local_base_url", LOCAL)
    monkeypatch.setattr(settings, "mail_ai_base_url", CLOUD)
    monkeypatch.setattr(settings, "mail_ai_api_key", "sk-test")
    monkeypatch.setattr(voice, "VOICE_DIR", tmp_path / "voice")
    messenger_presence.reset()
    yield
    messenger_presence.reset()


class Fakes:
    """The transcriber and the draft model, as a script says."""

    def __init__(self):
        # The test database lives for the whole run: a name of its own per test.
        self.last = "Quorvath" + uuid.uuid4().hex[:8]
        self.transcript = f"Ich habe heute Fennella {self.last} getroffen, wir sprechen über das Angebot."
        self.draft = {"contact": f"Fennella {self.last}",
                      "note": "Met Fennella Quorvath today about the offer.",
                      "tasks": [{"title": "Send Fennella the price list", "due": "morgen"},
                                {"title": "Think about it", "due": "irgendwann"}]}
        self.calls: list[dict] = []
        self.jobs: list[dict] = []
        self.audio_seen: list[bool] = []

    async def transcriber(self, job):
        self.jobs.append(job)
        self.audio_seen.append(all(__import__("os").path.exists(f) for f in job["files"]))
        return {"language": "de", "duration_seconds": 12,
                "segments": [{"start": 0, "end": 12, "text": self.transcript}]}

    async def post(self, url, payload, headers, timeout):
        self.calls.append({"url": url, "payload": payload})
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(self.draft)}}],
                                         "usage": {"prompt_tokens": 300, "completion_tokens": 80}},
                              request=httpx.Request("POST", "http://x"))


@pytest.fixture
def fakes(monkeypatch):
    f = Fakes()
    monkeypatch.setattr(meeting_pipeline, "run_transcriber", f.transcriber)
    monkeypatch.setattr(ai_client, "_post", f.post)
    return f


def arm_only(*channels: str) -> None:
    state = instance_arming.get_state()
    instance_arming.set_state({**state, "channels": {
        k: v for k, v in state["channels"].items() if k in channels or not k.startswith("ai_")}})


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def paired(client: AsyncClient, headers: dict, account: str) -> str:
    r = await client.post("/api/v1/messenger/pairing-codes", headers=headers)
    assert r.status_code == 201, r.text
    r = await client.post("/api/v1/messenger/pair", headers=BOT, json={
        "code": r.json()["code"], "messenger": "telegram", "account_id": account,
        "chat_id": account, "display": "@probe"})
    assert r.status_code == 200, r.text
    return r.json()["token"]


async def person(client, headers, first, last, tenant_id=None, company=None) -> int:
    body = {"first_name": first, "last_name": last}
    if tenant_id:
        body["tenant_id"] = tenant_id
    r = await client.post("/api/v1/persons", headers=headers, json=body)
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    if company:
        r = await client.post(f"/api/v1/persons/{pid}/relationships", headers=headers,
                              json={"company_id": company, "role": "Director"})
        assert r.status_code in (200, 201), r.text
    return pid


async def draft_ready(client, token: str) -> dict:
    r = await client.post("/api/v1/bot/drafts", headers=bearer(token),
                          files={"audio": ("voice.ogg", OGG, "audio/ogg")}, data={"seconds": "12"})
    assert r.status_code == 202, r.text
    task = voice.running_task(r.json()["id"])
    if task is not None:
        await task
    r = await client.get(f"/api/v1/bot/drafts/{r.json()['id']}", headers=bearer(token))
    assert r.status_code == 200, r.text
    return r.json()


async def shown(client, token, d, account, message="77"):
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/shown", headers=bearer(token),
                          json={"chat_id": account, "message_id": message})
    assert r.status_code == 200, r.text


def decision(d, account, **over):
    body = {"action": "save", "choice": 0, "nonce": d["nonce"], "chat_id": account,
            "account_id": account, "message_id": "77"}
    body.update(over)
    return body


async def notes_for(session_factory, target_type, target_id) -> list[CrmNote]:
    async with session_factory() as s:
        return list((await s.exec(select(CrmNote).where(
            CrmNote.target_type == target_type, CrmNote.target_id == target_id))).all())


async def tasks_for(session_factory, pid) -> list[Task]:
    async with session_factory() as s:
        return list((await s.exec(select(Task).where(
            Task.contact_type == "person", Task.contact_id == pid))).all())


# ── 1. nothing without the tap, then exactly what the card showed ─────────

async def test_a_voice_message_becomes_a_draft_and_nothing_is_saved_before_the_tap(
    client: AsyncClient, admin_user, fakes, session_factory
):
    h = auth_headers(admin_user)
    pid = await person(client, h, "Fennella", fakes.last)
    token = await paired(client, h, "6001")
    d = await draft_ready(client, token)
    assert d["status"] == "ready", d
    assert d["candidates"] == [{"id": pid, "name": f"Fennella {fakes.last}", "company": None, "kind": "person"}]
    assert d["note"] == "Met Fennella Quorvath today about the offer."
    assert d["heard"].startswith("Ich habe heute Fennella")
    tomorrow = (datetime.utcnow().date() + timedelta(days=1))
    assert [t["due"] for t in d["tasks"]] in ([tomorrow.isoformat(), None],
                                              [(tomorrow + timedelta(days=1)).isoformat(), None])
    assert d["nonce"] and len(d["nonce"]) == 16
    assert await notes_for(session_factory, "person", pid) == []
    assert await tasks_for(session_factory, pid) == []


async def test_save_writes_the_stored_note_its_tasks_and_the_company_note(
    client: AsyncClient, admin_user, fakes, session_factory
):
    h = auth_headers(admin_user)
    r = await client.post("/api/v1/companies", headers=h, json={"name": "Quorvath Holdings"})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    pid = await person(client, h, "Fennella", fakes.last, company=cid)
    token = await paired(client, h, "6002")
    d = await draft_ready(client, token)
    assert d["candidates"][0]["company"] == "Quorvath Holdings"
    await shown(client, token, d, "6002")
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/decision", headers=bearer(token),
                          json=decision(d, "6002"))
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "saved" and out["person_id"] == pid
    assert out["person_url"].endswith(f"/contacts/persons/{pid}")
    notes = await notes_for(session_factory, "person", pid)
    assert [n.content for n in notes] == ["Met Fennella Quorvath today about the offer."]
    assert notes[0].author_id == admin_user.id
    cnotes = await notes_for(session_factory, "company", cid)
    assert [n.content for n in cnotes] == [f"Fennella {fakes.last}: Met Fennella Quorvath today about the offer."]
    tasks = await tasks_for(session_factory, pid)
    assert sorted(t.title for t in tasks) == ["Send Fennella the price list", "Think about it"]
    assert all(t.crm_note_id == notes[0].id and t.owner_user_id == admin_user.id for t in tasks)
    assert sorted(out["task_ids"]) == sorted(t.id for t in tasks)
    # A resolved draft keeps no text.
    assert out["note"] is None and out["heard"] is None and out["nonce"] is None
    async with session_factory() as s:
        row = await s.get(BotDraft, d["id"])
        assert row.transcript is None and row.draft is None and row.candidates == []
    # The second tap saves nothing more.
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/decision", headers=bearer(token),
                          json=decision(d, "6002"))
    assert r.status_code == 409
    assert r.json()["detail"] == "This draft was already saved, so nothing more was saved."
    assert len(await notes_for(session_factory, "person", pid)) == 1


async def test_discard_saves_nothing_and_forgets(client: AsyncClient, admin_user, fakes, session_factory):
    h = auth_headers(admin_user)
    pid = await person(client, h, "Fennella", fakes.last)
    token = await paired(client, h, "6003")
    d = await draft_ready(client, token)
    await shown(client, token, d, "6003")
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/decision", headers=bearer(token),
                          json=decision(d, "6003", action="discard"))
    assert r.status_code == 200 and r.json()["status"] == "discarded"
    assert await notes_for(session_factory, "person", pid) == []
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/decision", headers=bearer(token),
                          json=decision(d, "6003"))
    assert r.status_code == 409


# ── 2. the tap is bound to its message, chat, account and nonce ───────────

async def test_every_binding_of_the_tap_is_checked_on_its_own(
    client: AsyncClient, admin_user, fakes, session_factory
):
    h = auth_headers(admin_user)
    pid = await person(client, h, "Fennella", fakes.last)
    token = await paired(client, h, "6004")
    d = await draft_ready(client, token)
    url = f"/api/v1/bot/drafts/{d['id']}/decision"
    # Before the card was reported shown, no message is bound: refused.
    r = await client.post(url, headers=bearer(token), json=decision(d, "6004"))
    assert r.status_code == 403
    # Shown from another chat: refused, and the message stays unbound.
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/shown", headers=bearer(token),
                          json={"chat_id": "9999", "message_id": "77"})
    assert r.status_code == 403
    await shown(client, token, d, "6004")
    # Re-reported as another message: refused (first report wins).
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/shown", headers=bearer(token),
                          json={"chat_id": "6004", "message_id": "78"})
    assert r.status_code == 409
    for wrong in ({"chat_id": "9999"}, {"account_id": "9999"}, {"message_id": "78"},
                  {"nonce": "A" * 16}, {"nonce": d["nonce"][:-1] + ("B" if d["nonce"][-1] != "B" else "C")}):
        r = await client.post(url, headers=bearer(token), json=decision(d, "6004", **wrong))
        assert r.status_code == 403, (wrong, r.text)
    assert await notes_for(session_factory, "person", pid) == []
    # And still the right tap works.
    r = await client.post(url, headers=bearer(token), json=decision(d, "6004"))
    assert r.status_code == 200, r.text


async def test_someone_elses_draft_is_404(client: AsyncClient, admin_user, tenants, fakes, session_factory):
    umber, _ = tenants
    h = auth_headers(admin_user)
    pid = await person(client, h, "Fennella", fakes.last)
    token = await paired(client, h, "6005")
    d = await draft_ready(client, token)
    await shown(client, token, d, "6005")
    other = await create_user_with_modules(client, h, umber.id, "draft_other@example.com",
                                           {"contacts": "manage", "dashboard": "manage"})
    other_token = await paired(client, other, "6006")
    r = await client.get(f"/api/v1/bot/drafts/{d['id']}", headers=bearer(other_token))
    assert r.status_code == 404
    # Even holding the right nonce, chat and message, from the other account.
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/decision", headers=bearer(other_token),
                          json=decision(d, "6005"))
    assert r.status_code == 404
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/decision", headers=bearer(other_token),
                          json=decision(d, "6006"))
    assert r.status_code == 404
    assert await notes_for(session_factory, "person", pid) == []


async def test_a_browser_session_or_another_token_cannot_decide(
    client: AsyncClient, admin_user, fakes, session_factory
):
    h = auth_headers(admin_user)
    pid = await person(client, h, "Fennella", fakes.last)
    token = await paired(client, h, "6007")
    d = await draft_ready(client, token)
    await shown(client, token, d, "6007")
    url = f"/api/v1/bot/drafts/{d['id']}/decision"
    r = await client.post(url, headers=h, json=decision(d, "6007"))
    assert r.status_code == 403  # the browser has the person page, not this path
    r = await client.post("/api/v1/api-tokens", headers=h,
                          json={"user_id": admin_user.id, "label": "ro", "scope": "read"})
    ro = r.json()["token"]
    r = await client.post(url, headers=bearer(ro), json=decision(d, "6007"))
    assert r.status_code == 403  # not a write path of the `read` scope
    r = await client.post("/api/v1/bot/drafts", headers=bearer(ro),
                          files={"audio": ("v.ogg", OGG, "audio/ogg")})
    assert r.status_code == 403
    # The bot token still writes nothing else: the draft paths only.
    r = await client.post(f"/api/v1/persons/{pid}/notes", headers=bearer(token), json={"content": "x"})
    assert r.status_code == 403
    assert await notes_for(session_factory, "person", pid) == []


# ── 3. a draft expires ───────────────────────────────────────────────────

async def test_an_expired_draft_saves_nothing_and_is_forgotten(
    client: AsyncClient, admin_user, fakes, session_factory
):
    h = auth_headers(admin_user)
    pid = await person(client, h, "Fennella", fakes.last)
    token = await paired(client, h, "6008")
    d = await draft_ready(client, token)
    await shown(client, token, d, "6008")
    async with session_factory() as s:
        row = await s.get(BotDraft, d["id"])
        assert row.expires_at - row.created_at >= timedelta(hours=voice.DRAFT_HOURS - 1)
        row.expires_at = datetime.utcnow() - timedelta(minutes=1)
        s.add(row)
        await s.commit()
    r = await client.get(f"/api/v1/bot/drafts/{d['id']}", headers=bearer(token))
    assert r.json()["status"] == "expired" and r.json()["nonce"] is None
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/decision", headers=bearer(token),
                          json=decision(d, "6008"))
    assert r.status_code == 410
    async with session_factory() as s:
        assert await voice.expire(s) >= 1
        row = await s.get(BotDraft, d["id"])
        await s.refresh(row)
        assert row.status == "expired" and row.transcript is None and row.draft is None
    assert await notes_for(session_factory, "person", pid) == []


# ── 4. nothing the user could not write in the browser ───────────────────

async def test_a_user_who_may_only_view_contacts_gets_no_draft(client: AsyncClient, admin_user, tenants, fakes):
    umber, _ = tenants
    viewer = await create_user_with_modules(client, auth_headers(admin_user), umber.id,
                                            "draft_viewer@example.com", {"contacts": "view"})
    token = await paired(client, viewer, "6009")
    r = await client.post("/api/v1/bot/drafts", headers=bearer(token),
                          files={"audio": ("v.ogg", OGG, "audio/ogg")})
    assert r.status_code == 403
    assert fakes.jobs == [] and fakes.calls == []
    nocontacts = await create_user_with_modules(client, auth_headers(admin_user), umber.id,
                                                "draft_nocontacts@example.com", {"dashboard": "manage"})
    token = await paired(client, nocontacts, "6010")
    r = await client.post("/api/v1/bot/drafts", headers=bearer(token),
                          files={"audio": ("v.ogg", OGG, "audio/ogg")})
    assert r.status_code == 403


async def test_rights_lost_after_drafting_refuse_the_save(
    client: AsyncClient, admin_user, tenants, fakes, session_factory
):
    umber, _ = tenants
    admin = auth_headers(admin_user)
    pid = await person(client, admin, "Fennella", fakes.last, tenant_id=umber.id)
    h = await create_user_with_modules(client, admin, umber.id, "draft_loses@example.com",
                                       {"contacts": "manage", "dashboard": "manage"})
    token = await paired(client, h, "6011")
    d = await draft_ready(client, token)
    assert [c["id"] for c in d["candidates"]] == [pid]
    await shown(client, token, d, "6011")
    me = (await client.get("/api/v1/auth/me", headers=h)).json()
    r = await client.put(f"/api/v1/users/{me['id']}/permissions", headers=admin, json={
        "role_preset": None, "modules": {"contacts": "view", "dashboard": "manage"},
        "tenant_ids": [umber.id]})
    assert r.status_code == 200, r.text
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/decision", headers=bearer(token),
                          json=decision(d, "6011"))
    assert r.status_code == 403
    assert await notes_for(session_factory, "person", pid) == []


async def test_the_draft_sees_only_the_users_companies(
    client: AsyncClient, admin_user, tenants, fakes, session_factory
):
    """Tenant isolation: the contact is matched with the user's own token, so a
    namesake in a company the user does not hold is never offered."""
    umber, fern42 = tenants
    admin = auth_headers(admin_user)
    mine = await person(client, admin, "Fennella", fakes.last, tenant_id=umber.id)
    theirs = await person(client, admin, "Fennella", fakes.last, tenant_id=fern42.id)
    h = await create_user_with_modules(client, admin, umber.id, "draft_iso@example.com",
                                       {"contacts": "manage", "dashboard": "manage"}, tenant_ids=[umber.id])
    token = await paired(client, h, "6012")
    d = await draft_ready(client, token)
    assert [c["id"] for c in d["candidates"]] == [mine]
    # The admin sees both, and the choice is the user's, by button.
    admin_token = await paired(client, admin, "6013")
    d2 = await draft_ready(client, admin_token)
    assert sorted(c["id"] for c in d2["candidates"]) == sorted([mine, theirs])
    await shown(client, admin_token, d2, "6013")
    second = d2["candidates"][1]["id"]
    r = await client.post(f"/api/v1/bot/drafts/{d2['id']}/decision", headers=bearer(admin_token),
                          json=decision(d2, "6013", choice=1))
    assert r.status_code == 200, r.text
    assert len(await notes_for(session_factory, "person", second)) == 1
    other = mine if second == theirs else theirs
    assert await notes_for(session_factory, "person", other) == []


async def test_without_dashboard_the_next_steps_stay_in_the_note(
    client: AsyncClient, admin_user, tenants, fakes, session_factory
):
    umber, _ = tenants
    admin = auth_headers(admin_user)
    pid = await person(client, admin, "Fennella", fakes.last, tenant_id=umber.id)
    h = await create_user_with_modules(client, admin, umber.id, "draft_notasks@example.com",
                                       {"contacts": "manage"})
    token = await paired(client, h, "6014")
    d = await draft_ready(client, token)
    assert d["tasks"] == [] and "Next steps:" in d["note"] and "Send Fennella the price list" in d["note"]
    await shown(client, token, d, "6014")
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/decision", headers=bearer(token),
                          json=decision(d, "6014"))
    assert r.status_code == 200, r.text
    assert await tasks_for(session_factory, pid) == []


async def test_no_contact_found_offers_nothing_to_save_to(
    client: AsyncClient, admin_user, fakes, session_factory
):
    h = auth_headers(admin_user)
    fakes.draft = {**fakes.draft, "contact": "Nobody Atallhere"}
    token = await paired(client, h, "6015")
    d = await draft_ready(client, token)
    assert d["status"] == "ready" and d["candidates"] == []
    await shown(client, token, d, "6015")
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/decision", headers=bearer(token),
                          json=decision(d, "6015"))
    assert r.status_code == 409


# ── 5. the model, the costs, the audio ───────────────────────────────────

async def test_the_draft_model_is_local_and_in_the_cost_log(
    client: AsyncClient, admin_user, fakes, session_factory
):
    arm_only("ai_local")  # BOT-1f: with ai_cloud armed the draft may go to the cloud
    h = auth_headers(admin_user)
    await person(client, h, "Fennella", fakes.last)
    token = await paired(client, h, "6016")
    d = await draft_ready(client, token)
    assert d["status"] == "ready"
    assert [c["url"].startswith(LOCAL) for c in fakes.calls] == [True]
    prompt = fakes.calls[0]["payload"]["messages"]
    assert "<<<DATA" in prompt[1]["content"] and fakes.transcript in prompt[1]["content"]
    assert fakes.calls[0]["payload"]["response_format"]["json_schema"]["name"] == "crm_draft"
    async with session_factory() as s:
        rows = (await s.exec(select(AiUsageLog).where(AiUsageLog.task == "bot_draft"))).all()
        assert rows and rows[-1].user_id == admin_user.id


async def test_the_audio_is_deleted_after_transcription(client: AsyncClient, admin_user, fakes):
    h = auth_headers(admin_user)
    token = await paired(client, h, "6017")
    d = await draft_ready(client, token)
    assert fakes.audio_seen == [True]
    assert not voice.audio_path(d["id"]).exists()
    assert fakes.jobs[0]["language"] == "mixed" and fakes.jobs[0]["model"]


async def test_a_failed_transcription_says_so_and_deletes_the_audio(
    client: AsyncClient, admin_user, fakes, monkeypatch
):
    async def boom(job):
        raise RuntimeError("Transcription failed (exit 1).")
    monkeypatch.setattr(meeting_pipeline, "run_transcriber", boom)
    token = await paired(client, auth_headers(admin_user), "6018")
    d = await draft_ready(client, token)
    assert d["status"] == "failed" and "could not be transcribed" in d["error"]
    assert not voice.audio_path(d["id"]).exists()
    assert fakes.calls == []  # no model call without a transcript


# ── the code that must be right ──────────────────────────────────────────

def test_due_dates_are_made_by_code_from_the_words_said():
    wed = date(2026, 11, 25)  # a Wednesday
    assert voice.due_date("morgen", wed) == date(2026, 11, 26)
    assert voice.due_date("übermorgen", wed) == date(2026, 11, 27)
    assert voice.due_date("bis Freitag", wed) == date(2026, 11, 27)
    assert voice.due_date("Mittwoch", wed) == date(2026, 12, 2)  # never today
    assert voice.due_date("next week", wed) == date(2026, 11, 30)
    assert voice.due_date("nächste Woche", wed) == date(2026, 11, 30)
    assert voice.due_date("3. Dezember", wed) == date(2026, 12, 3)
    assert voice.due_date("December 3", wed) == date(2026, 12, 3)
    assert voice.due_date("the 3rd of December", wed) == date(2026, 12, 3)
    assert voice.due_date("December 3rd", wed) == date(2026, 12, 3)
    assert voice.due_date("end of the month", wed) == date(2026, 11, 30)  # "of the" still read
    assert voice.due_date("3.1.", wed) == date(2027, 1, 3)
    assert voice.due_date("2026-12-24", wed) == date(2026, 12, 24)
    assert voice.due_date("in 10 Tagen", wed) == date(2026, 12, 5)
    assert voice.due_date("in two weeks", wed) is None  # words for numbers: no guess
    assert voice.due_date("Ende des Monats", wed) == date(2026, 11, 30)
    assert voice.due_date("bald", wed) is None
    assert voice.due_date("", wed) is None
    assert voice.due_date("31.2.", wed) is None
    # Run-through BOT-1e, on a Monday: "Dienstag nächste Woche" must be next
    # week's Tuesday, not tomorrow; the week's Monday stays what "next week" is.
    mon = date(2026, 11, 30)
    assert voice.due_date("Dienstag nächste Woche", mon) == date(2026, 12, 8)
    assert voice.due_date("nächsten Woche am Dienstag", mon) == date(2026, 12, 8)
    assert voice.due_date("next week Friday", wed) == date(2026, 12, 4)
    assert voice.due_date("Dienstag", mon) == date(2026, 12, 1)
    assert voice.due_date("nächste Woche", mon) == date(2026, 12, 7)


def test_the_nonce_is_derived_and_differs_per_draft():
    a = BotDraft(id=1, user_id=1, binding_id=1, chat_id="1", created_at=datetime(2026, 11, 26, 10))
    b = BotDraft(id=2, user_id=1, binding_id=1, chat_id="1", created_at=datetime(2026, 11, 26, 10))
    assert nonce_for(a) == nonce_for(a) and nonce_for(a) != nonce_for(b)
    assert len(nonce_for(a)) == 16


def test_voice_model_prefers_small_from_the_cache(monkeypatch, tmp_path):
    for name in ("medium",):
        snap = tmp_path / "hub" / f"models--Systran--faster-whisper-{name}" / "snapshots" / "x"
        snap.mkdir(parents=True)
        (snap / "model.bin").write_bytes(b"")
    monkeypatch.setattr(settings, "meeting_hf_cache_path", str(tmp_path))
    monkeypatch.setattr(settings, "bot_voice_whisper_model", "")
    assert voice.voice_model() == "medium"  # instance A: only medium there
    snap = tmp_path / "hub" / "models--Systran--faster-whisper-small" / "snapshots" / "x"
    snap.mkdir(parents=True)
    (snap / "model.bin").write_bytes(b"")
    assert voice.voice_model() == "small"
    monkeypatch.setattr(settings, "bot_voice_whisper_model", "base")
    assert voice.voice_model() == "base"


def test_a_placeholder_for_no_name_is_no_name_and_dates_come_from_code():
    """Measured with qwen3:4b: "nobody in particular" for a message naming no one."""
    today = date(2026, 11, 26)
    for said in ("nobody", "nobody in particular", "Niemand", "-", "  "):
        assert voice.parse_draft({"contact": said, "note": "x", "tasks": []}, today)["contact"] == ""
    out = voice.parse_draft({"contact": "Peter Muster", "note": "n",
                             "tasks": [{"title": "Lageplan schicken", "due": "Montag"},
                                       {"title": "", "due": "morgen"}]}, today)
    assert out["contact"] == "Peter Muster"
    assert out["tasks"] == [{"title": "Lageplan schicken", "due": "2026-11-30", "said": "Montag"}]
    with pytest.raises(Exception):
        voice.parse_draft({"contact": "x", "note": "  ", "tasks": []}, today)


def test_a_contact_counts_only_when_its_name_was_said():
    """Measured: "nicht spezifiziert" for a message that names no one. The
    code checks the name against the transcript instead of listing phrases."""
    today = date(2026, 11, 26)
    heard = "Habe heute Peter Muster von der Gemeinde getroffen."
    assert voice.parse_draft({"contact": "Peter Muster", "note": "n", "tasks": []}, today, heard)["contact"] == "Peter Muster"
    assert voice.parse_draft({"contact": "peter", "note": "n", "tasks": []}, today, heard)["contact"] == "peter"
    for made_up in ("nicht spezifiziert", "Anna Muster", "Peter Musterner"):
        assert voice.parse_draft({"contact": made_up, "note": "n", "tasks": []}, today, heard)["contact"] == ""


async def test_a_company_taken_away_after_drafting_refuses_the_save(
    client: AsyncClient, admin_user, tenants, fakes, session_factory
):
    """Tenant isolation at the write: the person's company is checked again at
    the tap, with the rights the user has then, not those of the draft."""
    umber, fern42 = tenants
    admin = auth_headers(admin_user)
    pid = await person(client, admin, "Fennella", fakes.last, tenant_id=fern42.id)
    h = await create_user_with_modules(client, admin, umber.id, "draft_loses_tenant@example.com",
                                       {"contacts": "manage", "dashboard": "manage"},
                                       tenant_ids=[umber.id, fern42.id])
    token = await paired(client, h, "6019")
    d = await draft_ready(client, token)
    assert [c["id"] for c in d["candidates"]] == [pid]
    await shown(client, token, d, "6019")
    me = (await client.get("/api/v1/auth/me", headers=h)).json()
    r = await client.put(f"/api/v1/users/{me['id']}/permissions", headers=admin, json={
        "role_preset": None, "modules": {"contacts": "manage", "dashboard": "manage"},
        "tenant_ids": [umber.id]})
    assert r.status_code == 200, r.text
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/decision", headers=bearer(token),
                          json=decision(d, "6019"))
    assert r.status_code in (403, 404)
    assert await notes_for(session_factory, "person", pid) == []


async def test_without_contacts_the_draft_routes_are_closed(client: AsyncClient, admin_user, tenants, fakes):
    """Rights per route: the router is gated on Contacts (view), every route."""
    umber, _ = tenants
    admin = auth_headers(admin_user)
    token = await paired(client, admin, "6020")
    d = await draft_ready(client, token)
    h = await create_user_with_modules(client, admin, umber.id, "draft_nomodule@example.com",
                                       {"dashboard": "manage"})
    other = await paired(client, h, "6021")
    for method, url, kw in (
        ("get", f"/api/v1/bot/drafts/{d['id']}", {}),
        ("post", f"/api/v1/bot/drafts/{d['id']}/shown", {"json": {"chat_id": "6021", "message_id": "1"}}),
        ("post", f"/api/v1/bot/drafts/{d['id']}/decision", {"json": decision(d, "6021")}),
    ):
        r = await getattr(client, method)(url, headers=bearer(other), **kw)
        assert r.status_code == 403, (url, r.text)


async def test_a_second_account_of_the_same_user_cannot_approve(
    client: AsyncClient, admin_user, fakes, session_factory
):
    """Two Telegram accounts linked to one ERP user: a draft made through the
    first is approvable only from the first. (The binding check and the chat
    check both hold this; in Telegram's private chats chat = account, so the
    two are one line of defence twice, not two separately testable ones.)"""
    h = auth_headers(admin_user)
    pid = await person(client, h, "Fennella", fakes.last)
    first = await paired(client, h, "6022")
    second = await paired(client, h, "6023")
    d = await draft_ready(client, first)
    await shown(client, first, d, "6022")
    for chat in ("6023", "6022"):
        r = await client.post(f"/api/v1/bot/drafts/{d['id']}/decision", headers=bearer(second),
                              json=decision(d, chat))
        assert r.status_code == 403, (chat, r.text)
    assert await notes_for(session_factory, "person", pid) == []


# ── 7. run-through 5b: names as whisper hears them, questions by voice ───

async def test_a_name_whisper_spelled_differently_is_offered_and_respelled(
    client: AsyncClient, admin_user, tenants, fakes, session_factory
):
    """Run-through 5b: the contact is "Ines Kraan", whisper wrote "Kran",
    and the exact search found no one. Now the name that sounds the same is
    the candidate, the card's note and task carry the ERP's spelling (a tap
    saves what the card shows), and "Heard" keeps what whisper wrote. Tenant
    isolation holds for the fuzzy match and the hotwords alike: a user who
    does not hold the company is offered no one and whisper is not told the
    name."""
    umber, fern42 = tenants
    admin = auth_headers(admin_user)
    tag = uuid.uuid4().hex[:8]
    real, heard = f"Kraan{tag}", f"Kran{tag}"
    pid = await person(client, admin, "Florabella", real, tenant_id=fern42.id)
    fakes.transcript = f"Ich habe mich mit Florabella {heard} getroffen. Frau {heard} meldet sich."
    fakes.draft = {"kind": "report", "contact": f"Florabella {heard}",
                   "note": f"Florabella {heard} getroffen. Frau {heard} meldet sich.",
                   "tasks": [{"title": f"Bei Florabella {heard} melden", "due": "nächste Woche"}]}
    token = await paired(client, admin, "6030")
    d = await draft_ready(client, token)
    assert d["status"] == "ready", d
    assert [c["id"] for c in d["candidates"]] == [pid]
    assert d["contact"] == f"Florabella {real}"
    assert d["note"] == f"Florabella {real} getroffen. Frau {real} meldet sich."
    assert d["tasks"][0]["title"] == f"Bei Florabella {real} melden"
    assert heard in d["heard"] and real not in d["heard"]
    assert f"Florabella {real}" in fakes.jobs[-1]["hotwords"]

    h = await create_user_with_modules(client, admin, umber.id, "draft_fuzzy_iso@example.com",
                                       {"contacts": "manage"}, tenant_ids=[umber.id])
    other = await paired(client, h, "6031")
    d = await draft_ready(client, other)
    assert d["status"] == "ready" and d["candidates"] == []
    assert d["contact"] == f"Florabella {heard}"
    assert real not in (fakes.jobs[-1]["hotwords"] or "")


async def test_the_installations_vocabulary_and_erp_go_to_whisper(
    client: AsyncClient, admin_user, fakes, session_factory
):
    """Before the fix a voice message got `settings.meeting_vocabulary`, never
    the installation's own value, and "ERP" was heard as "Zähren"."""
    from app.models.app_setting import AppSetting

    word = "Kestrel Pass" + uuid.uuid4().hex[:4]
    async with session_factory() as s:
        s.add(AppSetting(key="meeting_vocabulary", value=f"{word}, Oakhill"))
        await s.commit()
    try:
        token = await paired(client, auth_headers(admin_user), "6032")
        await draft_ready(client, token)
        words = fakes.jobs[-1]["hotwords"]
        assert "ERP" in words and word in words and "Oakhill" in words
    finally:
        async with session_factory() as s:
            row = await s.get(AppSetting, "meeting_vocabulary")
            await s.delete(row)
            await s.commit()


async def test_a_spoken_question_is_asked_not_drafted(
    client: AsyncClient, admin_user, fakes, session_factory
):
    """Run-through 5b: "Was steht im ERP unter Ines Kraan?" became a note.
    A message that is only a question goes back to the bot as `question` with
    what was heard; no model drafts it, nothing can be saved, and the
    transcript is gone after QUESTION_MINUTES."""
    h = auth_headers(admin_user)
    fakes.transcript = "Was steht im ERP unter Fennella?"
    token = await paired(client, h, "6033")
    d = await draft_ready(client, token)
    assert d["status"] == "question", d
    assert d["heard"] == fakes.transcript and d["nonce"] is None and d["note"] is None
    assert fakes.calls == []  # punctuation decided it, no model ran
    await client.post(f"/api/v1/bot/drafts/{d['id']}/shown", headers=bearer(token),
                      json={"chat_id": "6033", "message_id": "9"})
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/decision", headers=bearer(token),
                          json={**decision(d, "6033"), "nonce": "x" * 16})
    assert r.status_code in (403, 409), r.text
    async with session_factory() as s:
        await voice.expire(s)
        row = await s.get(BotDraft, d["id"])
        await s.refresh(row)
        assert row.transcript == fakes.transcript  # kept for the bot meanwhile
        row.finished_at = datetime.utcnow() - timedelta(minutes=voice.QUESTION_MINUTES + 1)
        s.add(row)
        await s.commit()
        await voice.expire(s)
        await s.refresh(row)
        assert row.transcript is None and row.resolved_action == "question"


async def test_a_question_the_punctuation_missed_is_caught_by_the_model(
    client: AsyncClient, admin_user, fakes
):
    arm_only("ai_local")  # the local schema is what this test reads
    """Whisper does not always write the "?" ("Zeig mir die Rechnungen von
    Fennella."): the model's `kind` decides, and nothing is drafted."""
    fakes.transcript = "Zeig mir die Rechnungen von Fennella."
    fakes.draft = {"kind": "question", "contact": "", "note": "", "tasks": []}
    token = await paired(client, auth_headers(admin_user), "6034")
    d = await draft_ready(client, token)
    assert d["status"] == "question" and d["heard"] == fakes.transcript
    assert len(fakes.calls) == 1
    assert fakes.calls[0]["payload"]["response_format"]["json_schema"]["schema"]["required"][0] == "kind"


def test_fuzzy_matches_hold_every_word_not_the_whole_name():
    people = [{"id": 1, "first_name": "Ines", "last_name": "Kraan"},
              {"id": 2, "first_name": "Ines", "last_name": "Kreen"},
              {"id": 3, "first_name": "Hans", "last_name": "Kran"},
              {"id": 4, "first_name": "Johann", "last_name": "Müller"}]
    assert [p["id"] for p in voice.fuzzy_matches("Ines Kran", people)] == [1]
    assert sorted(p["id"] for p in voice.fuzzy_matches("Kran", people)) == [1, 3]
    assert [p["id"] for p in voice.fuzzy_matches("Johan Mueller", people)] == [4]
    assert voice.fuzzy_matches("Ines Kreen", people[:1]) == []
    assert voice.fuzzy_matches("", people) == []


def test_respell_only_swaps_words_that_sound_alike():
    parsed = {"contact": "Ines Kran", "note": "Ines Kran getroffen, Frau Kran und Hasenfuss.",
              "tasks": [{"title": "Bei Ines Kran melden", "due": None, "said": ""}]}
    out = voice.respell(parsed, "Ines Kran", "Ines Kraan")
    assert out["note"] == "Ines Kraan getroffen, Frau Kraan und Hasenfuss."
    assert out["tasks"][0]["title"] == "Bei Ines Kraan melden"
    # A different person, not a spelling: left alone.
    assert voice.respell(parsed, "Ines Kran", "Ines Kowalski") == parsed
    assert voice.respell(parsed, "Ines Kran", "Ines Kran") == parsed


def test_a_phrase_of_lower_case_words_is_no_name_and_questions_by_punctuation():
    today = date(2026, 11, 26)
    heard = "Wir sind unsere nächsten Gäste."
    assert voice.parse_draft({"contact": "wir sind unsere nächsten Gäste", "note": heard, "tasks": []},
                             today, heard)["contact"] == ""
    assert voice.said_in("Anna von Muster", "Treffen mit Anna von Muster.")
    assert voice.is_question("Wer sind unsere nächsten Gäste?")
    assert voice.is_question("Was steht im ERP unter Ines Kraan?")
    assert not voice.is_question("Habe Anna getroffen. Sie fragt, ob wir liefern?")
    assert not voice.is_question("Habe Anna getroffen.")
    assert voice.parse_draft({"kind": "question", "contact": "", "note": "", "tasks": []}, today) == {
        "kind": "question"}


def test_a_german_task_ending_in_the_verb_as_said_gets_its_base_form():
    """Run-through 5b: "dass ich mich nächste Woche melde" became the task
    "Ines Kran melde". qwen3:4b copies the verb as said (other models and
    a worked example were measured and were worse), so the code fixes it."""
    heard = "Ich habe mich mit Ines Kran getroffen. Wir haben vereinbart, dass ich mich naechste Woche melde."
    assert voice.to_do("Ines Kran melde", heard, "de") == "Ines Kran melden"
    # Not said after "ich" in that sentence, a word in the stop list, English, or already fine: unchanged.
    assert voice.to_do("Ines Kran melde", "Sie melde sich. Ich gehe.", "de") == "Ines Kran melde"
    assert voice.to_do("Anna Muster gerne", "Ich mache das gerne.", "de") == "Anna Muster gerne"
    assert voice.to_do("Call Tom Baker", "I will call Tom Baker. Ich melde", "en") == "Call Tom Baker"
    assert voice.to_do("Anna Muster anrufen", "Ich rufe Anna Muster an.", "de") == "Anna Muster anrufen"
    assert voice.to_do("melde", "Ich melde mich.", "de") == "melde"  # a name is missing: left alone
    out = voice.parse_draft({"kind": "report", "contact": "Ines Kran", "note": "n",
                             "tasks": [{"title": "Ines Kran melde", "due": "nächste Woche"}]},
                            date(2026, 11, 26), heard, "de")
    assert out["tasks"][0]["title"] == "Ines Kran melden"


# ── 8. second run-through: typed notes, companies for whisper ────────────

async def typed_ready(client, token: str, text: str) -> dict:
    r = await client.post("/api/v1/bot/drafts", headers=bearer(token), data={"text": text})
    assert r.status_code == 202, r.text
    task = voice.running_task(r.json()["id"])
    if task is not None:
        await task
    r = await client.get(f"/api/v1/bot/drafts/{r.json()['id']}", headers=bearer(token))
    assert r.status_code == 200, r.text
    return r.json()


async def test_a_typed_note_is_drafted_like_a_voice_message_without_the_transcriber(
    client: AsyncClient, admin_user, fakes, session_factory
):
    """A meeting note typed into the chat went to the question path and read
    leave days. Typed text is a draft now: no transcriber, the language
    guessed from its words (so the German verb form is fixed too), and the
    same tap to save it."""
    h = auth_headers(admin_user)
    pid = await person(client, h, "Fennella", fakes.last)
    text = f"Ich habe mich heute mit Fennella {fakes.last} getroffen, dass ich mich morgen melde."
    fakes.draft = {"kind": "report", "contact": f"Fennella {fakes.last}", "note": "Getroffen.",
                   "tasks": [{"title": f"Fennella {fakes.last} melde", "due": "morgen"}]}
    token = await paired(client, h, "6040")
    d = await typed_ready(client, token, text)
    assert d["status"] == "ready" and d["source"] == "text", d
    assert fakes.jobs == []  # no transcriber
    assert d["heard"] == text and [c["id"] for c in d["candidates"]] == [pid]
    assert d["tasks"][0]["title"] == f"Fennella {fakes.last} melden"
    assert "German" in fakes.calls[0]["payload"]["messages"][0]["content"]
    await shown(client, token, d, "6040")
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/decision", headers=bearer(token),
                          json=decision(d, "6040"))
    assert r.status_code == 200, r.text
    assert len(await notes_for(session_factory, "person", pid)) == 1


async def test_a_typed_question_is_a_question_and_text_or_audio_but_not_both(
    client: AsyncClient, admin_user, fakes
):
    token = await paired(client, auth_headers(admin_user), "6041")
    d = await typed_ready(client, token, "Wer kommt morgen?")
    assert d["status"] == "question" and d["heard"] == "Wer kommt morgen?" and fakes.calls == []
    for kw in ({"data": {}}, {"data": {"text": "x"}, "files": {"audio": ("v.ogg", OGG, "audio/ogg")}},
               {"data": {"text": "   "}}):
        r = await client.post("/api/v1/bot/drafts", headers=bearer(token), **kw)
        assert r.status_code == 400, (kw, r.text)


async def test_a_view_only_user_gets_no_typed_draft_either(client: AsyncClient, admin_user, tenants, fakes):
    umber, _ = tenants
    h = await create_user_with_modules(client, auth_headers(admin_user), umber.id, "draft_typed_view@example.com",
                                       {"contacts": "view"})
    token = await paired(client, h, "6042")
    r = await client.post("/api/v1/bot/drafts", headers=bearer(token), data={"text": "Anna getroffen"})
    assert r.status_code == 403


async def test_company_names_go_to_whisper_too(client: AsyncClient, admin_user, tenants, fakes):
    """A company asked for by voice was heard with a letter missing; whisper
    now knows the companies the user sees (and only those)."""
    umber, fern42 = tenants
    admin = auth_headers(admin_user)
    tag = uuid.uuid4().hex[:6]
    for tenant, name in ((umber.id, f"Qorvenix{tag} AG"), (fern42.id, f"Farmonly{tag} AG")):
        r = await client.post("/api/v1/companies", headers=admin, json={"name": name, "tenant_id": tenant})
        assert r.status_code in (200, 201), r.text
    h = await create_user_with_modules(client, admin, umber.id, "draft_company_words@example.com",
                                       {"contacts": "manage"}, tenant_ids=[umber.id])
    await draft_ready(client, await paired(client, h, "6043"))
    words = fakes.jobs[-1]["hotwords"]
    assert f"Qorvenix{tag} AG" in words and f"Farmonly{tag}" not in words


def test_the_language_of_a_typed_message_is_guessed_from_its_words():
    assert voice.guess_language("Ich habe heute Anna getroffen und schicke ihr die Preise.") == "de"
    assert voice.guess_language("I met Tom today and will send him the order by Friday.") == "en"
    assert voice.guess_language("Anna Muster") is None


# ── BOT-1e run-through: a note about a company, with no person named ──────

async def _company(client, headers, name, tenant_id=None) -> int:
    body = {"name": name}
    if tenant_id:
        body["tenant_id"] = tenant_id
    r = await client.post("/api/v1/companies", headers=headers, json=body)
    assert r.status_code in (200, 201), r.text
    return r.json()["id"]


async def test_a_note_naming_only_a_company_is_saved_on_the_company(
    client: AsyncClient, admin_user, fakes, session_factory
):
    """Run-through BOT-1e: "ich hatte ein meeting mit <firm> ag, …" ended in "I
    heard no contact's name". the operator, 2026-11-30: the note goes on the company
    it names, the tasks too, and the card says so before the tap."""
    h = auth_headers(admin_user)
    firm = f"Brindlemoor{fakes.last[-6:]}"
    cid = await _company(client, h, f"{firm} AG")
    fakes.draft = {"kind": "report", "contact": "", "note": "Meeting mit der Firma, Strategie erarbeiten.",
                   "tasks": [{"title": "Marketingstrategie erarbeiten", "due": "Dienstag nächste Woche"}]}
    token = await paired(client, h, "6050")
    d = await typed_ready(client, token, f"ich hatte ein meeting mit {firm.lower()}, wir erarbeiten eine strategie")
    assert d["status"] == "ready", d
    assert d["candidates"] == [{"id": cid, "name": f"{firm} AG", "company": None, "kind": "company"}]
    assert any("goes on the company" in (s["label"] or "") for s in d["steps"])
    await shown(client, token, d, "6050")
    r = await client.post(f"/api/v1/bot/drafts/{d['id']}/decision", headers=bearer(token), json=decision(d, "6050"))
    assert r.status_code == 200, r.text
    assert r.json()["person_url"].endswith(f"/contacts/companies/{cid}")
    notes = await notes_for(session_factory, "company", cid)
    assert [n.content for n in notes] == ["Meeting mit der Firma, Strategie erarbeiten."]
    async with session_factory() as s:
        tasks = list((await s.exec(select(Task).where(Task.contact_type == "company", Task.contact_id == cid))).all())
    assert [t.title for t in tasks] == ["Marketingstrategie erarbeiten"] and tasks[0].crm_note_id == notes[0].id


async def test_a_company_the_user_does_not_hold_is_never_offered(
    client: AsyncClient, admin_user, tenants, fakes
):
    umber, fern42 = tenants
    admin = auth_headers(admin_user)
    firm = f"Quellhoff{fakes.last[-6:]}"
    await _company(client, admin, f"{firm} GmbH", tenant_id=fern42.id)
    fakes.draft = {"kind": "report", "contact": "", "note": "Meeting.", "tasks": []}
    h = await create_user_with_modules(client, admin, umber.id, "draft_firm_iso@example.com",
                                       {"contacts": "manage", "dashboard": "manage"}, tenant_ids=[umber.id])
    token = await paired(client, h, "6051")
    d = await typed_ready(client, token, f"Meeting mit {firm} heute, alles gut")
    assert d["candidates"] == []


async def test_a_named_person_still_wins_over_the_company(client: AsyncClient, admin_user, fakes):
    h = auth_headers(admin_user)
    cid = await _company(client, h, f"Ostergrund{fakes.last[-6:]} AG")
    pid = await person(client, h, "Fennella", fakes.last, company=cid)
    token = await paired(client, h, "6052")
    d = await typed_ready(client, token, f"Ich habe heute Fennella {fakes.last} von Ostergrund{fakes.last[-6:]} getroffen.")
    assert [(c["id"], c["kind"]) for c in d["candidates"]] == [(pid, "person")]


def test_company_candidates_ignore_the_legal_form_and_need_every_other_word():
    companies = [{"id": 1, "name": "Moorfeld Tec AG"}, {"id": 2, "name": "Moorfeld GmbH"}, {"id": 3, "name": "AG"}]
    assert [c["id"] for c in voice.company_candidates("treffen mit moorfeld tec", companies)] == [1, 2]
    assert [c["id"] for c in voice.company_candidates("treffen mit moorfeld", companies)] == [2]
    assert voice.company_candidates("eine ag ohne namen", companies) == []


def test_a_person_counts_only_when_the_words_match_her_name():
    """BOT-1f eval set: "Meeting mit Quellwerk" found the firm's owner through
    her address (the person search looks at mails too) and offered her."""
    rows = [{"id": 1, "first_name": "Mira", "last_name": "Holloway", "primary_email": "mira@quellwerk.example"},
            {"id": 2, "first_name": "Quentin", "last_name": "Quellwerk"}]
    assert [p["id"] for p in voice._by_name(rows, "Quellwerk")] == [2]
    assert [p["id"] for p in voice._by_name(rows, "Mira Holloway")] == [1]
    assert voice._by_name(rows[:1], "Quellwerk") == []


async def test_with_cloud_armed_the_draft_is_written_in_the_cloud_from_text_only(
    client: AsyncClient, admin_user, fakes, session_factory
):
    """BOT-1f: the draft goes to `bot_draft_cloud` while cloud AI is armed. It
    gets the text (typed, or the transcript), never audio; no schema, the
    shape in words; and its own row in the cost log."""
    h = auth_headers(admin_user)
    pid = await person(client, h, "Fennella", fakes.last)
    fakes.draft = {"kind": "report", "contact": f"Fennella {fakes.last}", "note": "Getroffen.", "tasks": []}
    token = await paired(client, h, "6060")
    d = await typed_ready(client, token, f"Heute Fennella {fakes.last} getroffen, alles gut.")
    assert d["status"] == "ready" and [c["id"] for c in d["candidates"]] == [pid]
    call = fakes.calls[-1]
    assert call["url"].startswith(CLOUD)
    assert "response_format" not in call["payload"] and "reasoning_effort" not in call["payload"]
    assert "Reply with JSON only" in call["payload"]["messages"][0]["content"]
    assert any(s["label"].endswith("(cloud model, text only)") for s in d["steps"])
    async with session_factory() as s:
        rows = (await s.exec(select(AiUsageLog).where(AiUsageLog.task == "bot_draft_cloud"))).all()
    assert rows
    # A voice message: the transcript goes, the audio stays (the transcriber is local).
    d = await draft_ready(client, await paired(client, h, "6061"))
    assert all(b"OggS" not in json.dumps(c["payload"]).encode() for c in fakes.calls)


async def test_find_contacts_drops_people_found_only_through_their_address():
    """The use, not only the helper: the search route matched the owner by
    her mail address at the firm's domain."""
    owner = {"id": 1, "first_name": "Mira", "last_name": "Holloway", "primary_email": "mira@quellwerk.example"}

    async def reader(path):
        return [owner] if "search=" in path else [owner]

    assert await voice.find_contacts(reader, "Quellwerk", [owner]) == []
    assert [c["id"] for c in await voice.find_contacts(reader, "Mira Holloway", [owner])] == [1]
