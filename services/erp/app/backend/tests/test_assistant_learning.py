"""LEARN-1 (D201): the team teaches the assistant, end to end through the routes.

What carries the weight, in the order in which it would hurt:

1. **Nobody learns through the assistant what the ERP would not show them**
   (`test_a_taught_sentence_follows_the_module`, `..._the_company`,
   `test_a_place_is_opened_with_the_askers_own_rights`).
2. **No model sees or writes what is taught**
   (`test_remember_is_stored_as_typed_and_calls_no_model`).
3. **Whole documents stay on this machine**
   (`test_a_document_reaches_the_cloud_only_condensed`).
4. **It takes effect, also for another wording** (`test_a_taught_place_...`).
5. **What found nothing is kept as a question** (`test_a_gap_...`).
"""
import json
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlmodel import select

from app.core.config import settings
from app.models.assistant_learning import AssistantLearning
from app.models.bot_ask import BotAsk
from app.models.user import User
from app.services.bot_assistant import capabilities as caps
from app.services.bot_assistant import pipeline, teaching, voice
from tests.conftest import auth_headers, create_user_with_modules
from tests.test_bot_assistant import (  # noqa: F401 - fixtures
    CLOUD, arm_only, ask_and_wait, assistant_installed, bearer, models, paired_token,
)

HOUSE = ("# House rules\n\n" + "General words about the place and its garden, kept by the office. " * 12
         + "\n\n## Quiet hours\n\nIt is quiet from ten in the evening. RAWMARKER\n")


@pytest_asyncio.fixture(autouse=True)
async def nothing_taught(session_factory):
    async def clear():
        async with session_factory() as s:
            for model in (AssistantLearning, BotAsk):
                for r in (await s.exec(select(model))).all():
                    await s.delete(r)
            await s.commit()
    await clear()  # the asks of other test files would be gaps here
    yield
    await clear()


@pytest.fixture
def documents(monkeypatch, tmp_path):
    root = tmp_path / "raw" / "company"
    for sub, name, text in (("", "house-rules.md", HOUSE),
                            ("Umber Works/", "umber-lease.md", "# Umber lease\n\nThe deposit is two months. UMBERONLY"),
                            ("Fern42/", "fern-lease.md", "# Fern lease\n\nThe deposit is five months. FERNONLY")):
        (root / sub).mkdir(parents=True, exist_ok=True)
        (root / sub / name).write_text(text, encoding="utf-8")
    monkeypatch.setattr(settings, "knowledge_base_path", str(tmp_path))
    return tmp_path


async def learned(session_factory) -> list[AssistantLearning]:
    async with session_factory() as s:
        return list((await s.exec(select(AssistantLearning).order_by(AssistantLearning.id))).all())


def answer_prompt(models) -> str:
    return "\n".join(m["content"] for m in models.calls[-1]["payload"]["messages"])


# ── 2. teaching ──────────────────────────────────────────────────────────────

async def test_remember_is_stored_as_typed_and_calls_no_model(
    client: AsyncClient, admin_user, models, session_factory, tenants
):
    token = await paired_token(client, auth_headers(admin_user), account="7101")
    out = await ask_and_wait(client, bearer(token), "Merk dir: der Kehricht wird am Dienstag abgeholt")
    assert out["status"] == "done", out
    assert models.calls == []  # neither to understand it nor to answer
    [row] = await learned(session_factory)
    assert (row.kind, row.text, row.modules, row.personal) == ("fact", "der Kehricht wird am Dienstag abgeholt", [], False)
    assert row.user_id == admin_user.id
    # The reply repeats the sentence, says who gets it, and how to take it back.
    assert row.text in out["answer"] and tenants[0].display_name in out["answer"] and "vergiss das" in out["answer"]
    # The trace says that something was taught, not what.
    async with session_factory() as s:
        trace = await s.get(BotAsk, out["id"])
    assert trace.kind == "teach" and "Kehricht" not in json.dumps([trace.question, trace.plan, trace.steps])


async def test_a_taught_fact_is_in_the_next_answer(client: AsyncClient, admin_user, models, session_factory):
    h = auth_headers(admin_user)
    await ask_and_wait(client, h, "Remember that the recycling truck comes on Tuesday")
    models.plan = {"steps": []}
    models.answer = "On Tuesday [E1]."
    out = await ask_and_wait(client, h, "When does the recycling truck come?")
    assert "On Tuesday [1]" in out["answer"] and "Taught" in out["answer"]
    prompt = answer_prompt(models)
    assert "the recycling truck comes on Tuesday" in prompt and "told to you by the users" in prompt
    [row] = await learned(session_factory)
    assert row.used_count == 1 and row.last_used_at is not None
    async with session_factory() as s:
        assert (await s.get(BotAsk, out["id"])).sources == [f"learning:{row.id}"]


async def test_a_correction_belongs_to_the_last_question(client: AsyncClient, admin_user, models, session_factory):
    h = auth_headers(admin_user)
    out = await ask_and_wait(client, h, "Das stimmt nicht, richtig ist 45 Tage")
    assert "welcher Frage" in out["answer"]  # nothing to correct yet
    assert await learned(session_factory) == []

    models.plan = {"steps": [{"capability": "contacts", "args": {"text": "Probelieferant"}}]}
    models.answer = "30 Tage."
    await ask_and_wait(client, h, "Welche Zahlungsfrist hat der Probelieferant?")
    out = await ask_and_wait(client, h, "Das stimmt nicht, richtig ist 45 Tage")
    [row] = await learned(session_factory)
    assert row.text == "45 Tage" and row.questions == ["Welche Zahlungsfrist hat der Probelieferant?"]
    assert row.modules == ["contacts"]  # as the answer it corrects
    assert "45 Tage" in out["answer"]
    # Corrected once more: the user's own fact is replaced, not contradicted.
    await ask_and_wait(client, h, "Richtig ist: 60 Tage")
    [row] = await learned(session_factory)
    assert row.text == "60 Tage"
    await ask_and_wait(client, h, "Welche Zahlungsfrist hat der Probelieferant?")
    assert "60 Tage" in answer_prompt(models)


async def test_wrong_without_the_right_answer_becomes_a_gap(client: AsyncClient, admin_user, models, session_factory):
    h = auth_headers(admin_user)
    models.answer = "It is green."
    await ask_and_wait(client, h, "Which colour has the probe gate?")
    out = await ask_and_wait(client, h, "That's wrong")
    assert "What is right?" in out["answer"] and await learned(session_factory) == []
    gaps = (await client.get("/api/v1/kb/gaps", headers=h)).json()
    assert [(g["question"], g["reason"]) for g in gaps] == [("Which colour has the probe gate?", "wrong")]
    await ask_and_wait(client, h, "The right answer is: blue")
    assert (await client.get("/api/v1/kb/gaps", headers=h)).json() == []


async def test_forget_takes_back_the_last_thing_taught_by_the_same_user(
    client: AsyncClient, admin_user, tenants, session_factory
):
    h = auth_headers(admin_user)
    other = await create_user_with_modules(client, h, tenants[0].id, "learn_forget@example.com", {"contacts": "view"})
    await ask_and_wait(client, h, "Remember that the first thing is red")
    await ask_and_wait(client, h, "Remember that the second thing is blue")
    out = await ask_and_wait(client, other, "forget that")
    assert "taught me nothing" in out["answer"] and len(await learned(session_factory)) == 2
    out = await ask_and_wait(client, h, "forget that")
    assert "second thing" in out["answer"]
    assert [r.text for r in await learned(session_factory)] == ["the first thing is red"]


async def test_nobody_overwrites_what_a_colleague_taught(client: AsyncClient, admin_user, tenants, session_factory):
    h = auth_headers(admin_user)
    other = await create_user_with_modules(client, h, tenants[0].id, "learn_colleague@example.com", {"contacts": "view"})
    for who in (h, other, h):
        await ask_and_wait(client, who, "Remember that the boiler code is 4711")
    rows = await learned(session_factory)
    assert len(rows) == 2 and len({r.user_id for r in rows}) == 2


async def test_a_service_account_teaches_nothing(client: AsyncClient, admin_user, tenants, session_factory):
    h = await create_user_with_modules(
        client, auth_headers(admin_user), tenants[0].id, "learn_service@example.com", {"contacts": "view"})
    async with session_factory() as s:
        u = (await s.exec(select(User).where(User.email == "learn_service@example.com"))).one()
        u.role = "service"
        s.add(u)
        await s.commit()
    out = await ask_and_wait(client, h, "Remember that the moon is made of cheese")
    assert "only read" in out["answer"] and await learned(session_factory) == []


# ── 1. who gets it ───────────────────────────────────────────────────────────

async def test_a_taught_sentence_follows_the_module(client: AsyncClient, admin_user, tenants, models, session_factory):
    h = auth_headers(admin_user)
    limited = await create_user_with_modules(
        client, h, tenants[0].id, "learn_nostaff@example.com", {"contacts": "view", "knowledge": "view"})
    out = await ask_and_wait(client, h, "Merk dir: Probegärtner Noah verdient 4500 im Monat")
    assert "Staff" in out["answer"]  # the reply says who will see it
    [row] = await learned(session_factory)
    assert row.modules == ["staff"]
    models.answer = "Nothing."
    out = await ask_and_wait(client, limited, "Was verdient der Probegärtner Noah?")
    assert "4500" not in json.dumps([c["payload"] for c in models.calls]) and "4500" not in out["answer"]
    assert (await client.get("/api/v1/kb/learned", headers=limited)).json() == []
    assert (await client.patch(f"/api/v1/kb/learned/{row.id}", headers=limited, json={"text": "x"})).status_code == 403
    await ask_and_wait(client, h, "Was verdient der Probegärtner Noah?")
    assert "4500" in answer_prompt(models)


async def test_a_taught_sentence_follows_the_company(client: AsyncClient, admin_user, tenants, models, session_factory):
    umber, fern42 = tenants
    h = auth_headers(admin_user)
    fern_only = await create_user_with_modules(
        client, h, fern42.id, "learn_fern@example.com", {"contacts": "manage", "knowledge": "manage"},
        tenant_ids=[fern42.id])
    await ask_and_wait(client, h, "Remember that the umbergate code is 7788")
    [row] = await learned(session_factory)
    assert row.tenant_id == umber.id
    models.answer = "Nothing."
    await ask_and_wait(client, fern_only, "What is the umbergate code?")
    assert "7788" not in json.dumps([c["payload"] for c in models.calls])
    assert (await client.get("/api/v1/kb/learned", headers=fern_only)).json() == []
    for r in (await client.patch(f"/api/v1/kb/learned/{row.id}", headers=fern_only, json={"text": "mine"}),
              await client.delete(f"/api/v1/kb/learned/{row.id}", headers=fern_only)):
        assert r.status_code == 404
    assert (await learned(session_factory))[0].text == "the umbergate code is 7788"


async def test_a_personal_entry_is_seen_by_its_author_alone(
    client: AsyncClient, admin_user, tenants, models, session_factory
):
    h = auth_headers(admin_user)
    author = await create_user_with_modules(
        client, h, tenants[0].id, "learn_personal@example.com", {"contacts": "manage", "knowledge": "manage"})
    r = await client.post("/api/v1/kb/learned", headers=author, json={"text": "The surprise is a boat", "personal": True})
    assert r.status_code == 201, r.text
    assert (await client.get("/api/v1/kb/learned", headers=h)).json() == []  # not even an admin
    assert len((await client.get("/api/v1/kb/learned", headers=author)).json()) == 1
    models.answer = "Nothing."
    await ask_and_wait(client, h, "What is the surprise?")
    assert "boat" not in json.dumps([c["payload"] for c in models.calls])


# ── 4. a place ───────────────────────────────────────────────────────────────

async def test_a_taught_place_answers_at_once_and_for_another_wording(
    client: AsyncClient, admin_user, models, session_factory, documents
):
    h = auth_headers(admin_user)
    models.plan = {"steps": [{"capability": "contacts", "args": {"text": "noise"}}]}
    models.answer = "I found nothing."
    out = await ask_and_wait(client, h, "From when must guests be silent at night?")
    assert "it's in the lease" in out["answer"]  # the way to teach is offered

    models.answer = "From ten [E1]."
    out = await ask_and_wait(client, h, "It's in the house rules")
    assert out["status"] == "done", out
    assert "Noted" in out["answer"] and "From ten [1]" in out["answer"] and "House rules" in out["answer"]
    [row] = await learned(session_factory)
    assert row.kind == "source" and row.target_ref == "kb:raw/company/house-rules.md"
    assert "knowledge" in row.modules
    # Its place in the trace is that of the question, so a follow-up works.
    async with session_factory() as s:
        trace = await s.get(BotAsk, out["id"])
    assert trace.kind == "question" and trace.question == "From when must guests be silent at night?"

    # Other words, and a planner that again chooses the wrong module.
    models.calls.clear()
    out = await ask_and_wait(client, h, "Must guests be silent at night from some hour?")
    assert "From ten [1]" in out["answer"]
    assert any("quiet from ten" in json.dumps(c["payload"]) for c in models.calls)
    assert (await learned(session_factory))[0].used_count >= 1


async def test_several_places_are_chosen_by_number(
    client: AsyncClient, admin_user, models, session_factory, documents
):
    h = auth_headers(admin_user)
    models.answer = "I found nothing."
    await ask_and_wait(client, h, "How high is the deposit?")
    out = await ask_and_wait(client, h, "It's in the lease")
    assert "1. " in out["answer"] and "2. " in out["answer"], out
    assert await learned(session_factory) == []
    out = await ask_and_wait(client, h, "9")
    assert "1 to 2" in out["answer"]  # and the list is still open
    models.answer = "Five months [E1]."
    pick = 1
    async with session_factory() as s:
        places = (await s.exec(select(BotAsk).where(BotAsk.pending.isnot(None)).order_by(BotAsk.id.desc()))).first().pending["places"]
        pick = [p["label"] for p in places].index("Fern lease") + 1
    out = await ask_and_wait(client, h, str(pick))
    assert "Five months" in out["answer"], out
    [row] = await learned(session_factory)
    assert row.target_ref.endswith("fern-lease.md")
    assert row.tenant_id != admin_user.default_tenant_id  # filed under the document's own company


async def test_a_place_nobody_has_says_so_and_stores_nothing(
    client: AsyncClient, admin_user, models, session_factory, documents
):
    h = auth_headers(admin_user)
    models.answer = "I found nothing."
    await ask_and_wait(client, h, "How high is the deposit?")
    out = await ask_and_wait(client, h, "It's in the Zyxwvut scroll")
    assert "find nothing called" in out["answer"] and await learned(session_factory) == []


async def test_a_place_is_opened_with_the_askers_own_rights(
    client: AsyncClient, admin_user, tenants, models, session_factory, documents
):
    """The learning itself is readable here (its module and company are held);
    the document behind it is another company's, so only the READ protects it."""
    umber, fern42 = tenants
    h = auth_headers(admin_user)
    reader = await create_user_with_modules(
        client, h, umber.id, "learn_reader@example.com", {"knowledge": "view", "contacts": "view"}, tenant_ids=[umber.id])
    async with session_factory() as s:
        s.add(AssistantLearning(tenant_id=umber.id, user_id=admin_user.id, kind="source", text="Fern lease",
                                questions=["How high is the deposit?"], modules=["knowledge"],
                                target_ref="kb:raw/company/Fern42/fern-lease.md"))
        await s.commit()
    models.answer = "Nothing."
    out = await ask_and_wait(client, reader, "How high is the deposit?")
    assert out["status"] == "done", out  # a closed door does not fail the answer
    assert "FERNONLY" not in json.dumps([c["payload"] for c in models.calls])
    await ask_and_wait(client, h, "How high is the deposit?")
    assert "FERNONLY" in json.dumps([c["payload"] for c in models.calls])


async def test_a_mail_from_a_personal_mailbox_stays_with_its_owner():
    async def reader(path):
        if path.startswith("/api/v1/mail/inbox"):
            return {"items": [{"id": 1, "from_name": "A", "from_addr": "a@example.com", "received_at": "2026-12-01T00:00:00",
                               "subject": "s", "account_key": key, "tenant_id": 1} for key in ("own", "team", "unknown")]}
        return [{"account_key": "own", "scope": "personal"}, {"account_key": "team", "scope": "company"}]
    found = await teaching.find_place(caps.Ctx(get=reader, today=datetime.utcnow().date()), "offer", "mail", {})
    assert [f.personal for f in found] == [True, False, True]  # unknown: the closed side


async def test_another_name_is_looked_up_too(client: AsyncClient, admin_user, models, session_factory):
    h = auth_headers(admin_user)
    r = await client.post("/api/v1/companies", headers=h, json={"name": "Talbach Probeholz"})
    assert r.status_code == 201, r.text
    await ask_and_wait(client, h, "Merk dir: Die Holzbude heisst auch Talbach Probeholz")
    models.plan = {"steps": [{"capability": "contacts", "args": {"text": "Holzbude"}}]}
    models.answer = "Eine Firma [E1]."
    await ask_and_wait(client, h, "Was weisst du über die Holzbude?")
    assert "Company Talbach Probeholz" in answer_prompt(models)
    assert "replan" not in models.stages()


# ── 3. documents ─────────────────────────────────────────────────────────────

async def test_a_document_reaches_the_cloud_only_condensed(
    client: AsyncClient, admin_user, models, session_factory, documents
):
    h = auth_headers(admin_user)
    models.plan = {"steps": [{"capability": "knowledge", "args": {"text": "house rules"}},
                             {"capability": "tasks", "args": {"days": 7}}]}
    await client.put("/api/v1/settings/bot_answer_route", headers=h, json={"value": "cloud"})
    try:
        out = await ask_and_wait(client, h, "When are the quiet hours in the house rules?")
    finally:
        await client.put("/api/v1/settings/bot_answer_route", headers=h, json={"value": "auto"})
    assert out["status"] == "done", out
    assert models.stages()[-1] == "cloud_answer"
    local = json.dumps([c["payload"] for c in models.calls if not c["url"].startswith(CLOUD)])
    cloud = json.dumps([c["payload"] for c in models.calls if c["url"].startswith(CLOUD)])
    assert "quiet from ten in the evening" in local  # far below the first 180 characters
    assert "RAWMARKER" in local and "RAWMARKER" not in cloud


async def test_a_misread_amount_is_replaced_by_the_records_own_words(
    client: AsyncClient, admin_user, models, session_factory, documents
):
    (documents / "raw" / "company" / "policy.md").write_text(
        "# Policy\n\nThe excess is 2'500 per claim.", encoding="utf-8")
    h = auth_headers(admin_user)
    models.plan = {"steps": [{"capability": "knowledge", "args": {"text": "policy excess"}}]}
    models.facts = lambda user: [{"source": "E1", "fact": "The excess is 2'50.000"}]
    await ask_and_wait(client, h, "How high is the excess in the policy?")
    assert "2'500 per claim" in answer_prompt(models) and "50.000" not in answer_prompt(models)


async def test_a_taught_place_is_never_condensed_to_nothing(
    client: AsyncClient, admin_user, tenants, models, session_factory, documents
):
    async with session_factory() as s:
        s.add(AssistantLearning(tenant_id=tenants[0].id, user_id=admin_user.id, kind="source", text="House rules",
                                questions=["When must it be quiet at night?"], modules=["knowledge"],
                                target_ref="kb:raw/company/house-rules.md"))
        await s.commit()
    models.facts = lambda user: []
    await ask_and_wait(client, auth_headers(admin_user), "When must it be quiet at night?")
    assert "quiet from ten in the evening" in answer_prompt(models)


async def test_a_reply_that_is_no_plan_is_asked_for_once_more(client: AsyncClient, admin_user, models):
    h = auth_headers(admin_user)
    models.plan = "nonsense"
    out = await ask_and_wait(client, h, "What is due?")
    assert out["status"] != "done" and models.stages() == ["plan", "plan"]


async def test_a_contact_search_with_a_firms_name_finds_the_firm(
    client: AsyncClient, admin_user, models, session_factory
):
    h = auth_headers(admin_user)
    r = await client.post("/api/v1/companies", headers=h, json={"name": "Quellprobe Timber"})
    assert r.status_code == 201, r.text
    models.plan = {"steps": [{"capability": "contacts", "args": {"text": "Quellprobe Timber"}}]}
    await ask_and_wait(client, h, "Who is our contact at Quellprobe Timber?")
    assert "Company Quellprobe Timber" in answer_prompt(models) and "replan" not in models.stages()


async def test_passages_follow_company_and_module(client: AsyncClient, admin_user, tenants, documents):
    h = auth_headers(admin_user)
    umber_only = await create_user_with_modules(
        client, h, tenants[0].id, "learn_passages@example.com", {"knowledge": "view"}, tenant_ids=[tenants[0].id])
    no_module = await create_user_with_modules(
        client, h, tenants[0].id, "learn_nopassages@example.com", {"contacts": "view"})
    def texts(r):
        assert r.status_code == 200, r.text
        return " ".join(p["text"] for p in r.json())
    both = texts(await client.get("/api/v1/kb/passages?q=deposit", headers=h))
    assert "UMBERONLY" in both and "FERNONLY" in both
    mine = texts(await client.get("/api/v1/kb/passages?q=deposit", headers=umber_only))
    assert "UMBERONLY" in mine and "FERNONLY" not in mine
    path = "raw/company/Fern42/fern-lease.md"
    assert (await client.get(f"/api/v1/kb/passages?q=deposit&path={path}", headers=umber_only)).status_code == 404
    assert (await client.get("/api/v1/kb/passages?q=x&path=topics/private.md", headers=h)).status_code == 404
    assert (await client.get("/api/v1/kb/passages?q=deposit", headers=no_module)).status_code == 403
    # The right file with none of the words: its beginning, not nothing.
    assert "deposit" in texts(await client.get(f"/api/v1/kb/passages?q=unrelated&path={path}", headers=h))


# ── 5. gaps ──────────────────────────────────────────────────────────────────

async def test_a_gap_is_kept_listed_answered_and_seen_by_the_right_people(
    client: AsyncClient, admin_user, tenants, models, session_factory, documents
):
    h = auth_headers(admin_user)
    asker = await create_user_with_modules(
        client, h, tenants[0].id, "learn_asker@example.com", {"contacts": "view", "knowledge": "manage"})
    third = await create_user_with_modules(
        client, h, tenants[0].id, "learn_third@example.com", {"contacts": "view", "knowledge": "manage"})
    models.plan = {"steps": [{"capability": "contacts", "args": {"text": "chimney"}}]}
    models.answer = "I found nothing."
    for q in ("Who sweeps the chimney?", "who sweeps the chimney?"):
        out = await ask_and_wait(client, asker, q)
        assert "Next time I will know" in out["answer"]
    [gap] = (await client.get("/api/v1/kb/gaps", headers=asker)).json()
    assert gap["times"] == 2 and gap["reason"] == "not_found"
    assert len((await client.get("/api/v1/kb/gaps", headers=h)).json()) == 1  # admins see all
    assert (await client.get("/api/v1/kb/gaps", headers=third)).json() == []
    assert (await client.post(f"/api/v1/kb/gaps/{gap['ask_id']}/dismiss", headers=third)).status_code == 404
    assert (await client.post("/api/v1/kb/learned", headers=third,
                              json={"text": "x y z", "ask_id": gap["ask_id"]})).status_code == 404
    r = await client.post("/api/v1/kb/learned", headers=h,
                          json={"document": "raw/company/house-rules.md", "ask_id": gap["ask_id"]})
    assert r.status_code == 201, r.text
    assert r.json()["questions"] and r.json()["modules"] == ["knowledge"]
    assert (await client.get("/api/v1/kb/gaps", headers=asker)).json() == []  # both times it was asked


async def test_an_answered_question_and_an_empty_list_are_no_gaps(
    client: AsyncClient, admin_user, tenants, models, session_factory
):
    h = await create_user_with_modules(
        client, auth_headers(admin_user), tenants[0].id, "learn_nogap@example.com", {"dashboard": "view", "contacts": "view"})
    models.plan = {"steps": [{"capability": "tasks", "args": {"days": 1}}]}
    models.answer = "Nothing is due."
    out = await ask_and_wait(client, h, "What is due today?")
    assert "Next time" not in out["answer"]
    models.plan = {"steps": []}
    models.answer = "You are welcome."
    await ask_and_wait(client, h, "Thanks!")
    async with session_factory() as s:
        assert all(a.gap is None for a in (await s.exec(select(BotAsk))).all())


async def test_dismissing_a_gap(client: AsyncClient, admin_user, models, session_factory):
    h = auth_headers(admin_user)
    models.plan = {"steps": [{"capability": "contacts", "args": {"text": "nonsense"}}]}
    models.answer = "I found nothing."
    out = await ask_and_wait(client, h, "Where is the nonsense?")
    assert (await client.post(f"/api/v1/kb/gaps/{out['id']}/dismiss", headers=h)).status_code == 204
    assert (await client.get("/api/v1/kb/gaps", headers=h)).json() == []


# ── the page's API ───────────────────────────────────────────────────────────

async def test_the_page_edits_and_deletes_within_the_rights(client: AsyncClient, admin_user, tenants, session_factory):
    h = auth_headers(admin_user)
    viewer = await create_user_with_modules(
        client, h, tenants[0].id, "learn_viewer@example.com", {"knowledge": "view"})
    editor = await create_user_with_modules(
        client, h, tenants[0].id, "learn_editor@example.com", {"knowledge": "manage"})
    r = await client.post("/api/v1/kb/learned", headers=h, json={"text": "The spare key hangs on hook 7"})
    assert r.status_code == 201, r.text
    row = r.json()
    assert row["mine"] and row["modules"] == [] and row["taught_by"]
    url = f"/api/v1/kb/learned/{row['id']}"
    assert len((await client.get("/api/v1/kb/learned?search=hook", headers=viewer)).json()) == 1
    assert (await client.get("/api/v1/kb/learned?search=nowhere", headers=viewer)).json() == []
    assert (await client.patch(url, headers=viewer, json={"text": "x"})).status_code == 403
    assert (await client.post("/api/v1/kb/learned", headers=viewer, json={"text": "a b c"})).status_code == 403
    assert (await client.patch(url, headers=editor, json={"text": "It hangs on hook 8"})).json()["text"] == "It hangs on hook 8"
    # Not into a module the editor lacks, not to a made-up one, not made private by someone else.
    assert (await client.patch(url, headers=editor, json={"modules": ["staff"]})).status_code == 400
    assert (await client.patch(url, headers=h, json={"modules": ["nope"]})).status_code == 422
    assert (await client.patch(url, headers=editor, json={"personal": True})).status_code == 400
    assert (await client.patch(url, headers=h, json={"unknown": 1})).status_code == 422
    assert (await client.patch(url, headers=h, json={"modules": ["staff"]})).json()["modules"] == ["staff"]
    assert (await client.delete(url, headers=editor)).status_code == 404  # out of sight now
    assert (await client.delete(url, headers=h)).status_code == 204
    assert await learned(session_factory) == []


async def test_a_messenger_token_teaches_by_message_only(client: AsyncClient, admin_user, session_factory):
    token = await paired_token(client, auth_headers(admin_user), account="7102")
    r = await client.post("/api/v1/kb/learned", headers=bearer(token), json={"text": "from the bot"})
    assert r.status_code == 403 and await learned(session_factory) == []


# ── typed in the messenger ───────────────────────────────────────────────────

async def _typed(client, token, text) -> dict:
    r = await client.post("/api/v1/bot/drafts", headers=bearer(token), data={"text": text})
    assert r.status_code == 202, r.text
    task = voice.running_task(r.json()["id"])
    if task is not None:
        await task
    return (await client.get(f"/api/v1/bot/drafts/{r.json()['id']}", headers=bearer(token))).json()


async def test_a_typed_teaching_message_is_no_crm_draft(client: AsyncClient, admin_user, models, session_factory):
    """The bot sends typed text to the draft route first and asks it as a
    question when told to, so no bot release is needed for LEARN-1."""
    token = await paired_token(client, auth_headers(admin_user), account="7103")
    d = await _typed(client, token, "Merk dir: der Probeschlüssel hängt am Haken")
    assert d["status"] == "question" and d["heard"].startswith("Merk dir") and models.calls == []
    # Without a question before it, the same words are a report as ever.
    d = await _typed(client, token, "Richtig ist: Probe kommt am Montag")
    assert d["status"] != "question" and models.calls
    models.plan = {"steps": [{"capability": "contacts", "args": {"text": "Probe"}}]}
    models.answer = "Am Freitag."
    await ask_and_wait(client, bearer(token), "Wann kommt die Probe?")
    models.calls.clear()
    d = await _typed(client, token, "Richtig ist: Probe kommt am Montag")
    assert d["status"] == "question" and models.calls == []


# ── housekeeping ─────────────────────────────────────────────────────────────

async def test_purge_blanks_a_choice_and_drops_an_orphaned_personal_entry(
    admin_user, tenants, session_factory
):
    async with session_factory() as s:
        old = datetime.utcnow() - timedelta(hours=1)
        s.add(BotAsk(user_id=admin_user.id, question="q", status="done", answer="a", finished_at=old, kind="teach",
                     pending={"ask_id": 1, "places": [{"ref": "mail:1", "label": "Mail from X: secret"}]}))
        s.add(AssistantLearning(tenant_id=tenants[0].id, user_id=None, kind="fact", text="orphan", personal=True))
        s.add(AssistantLearning(tenant_id=tenants[0].id, user_id=None, kind="fact", text="the team's"))
        await s.commit()
        await pipeline.purge(s)
    async with session_factory() as s:
        assert [a.pending for a in (await s.exec(select(BotAsk))).all()] == [None]
    assert [r.text for r in await learned(session_factory)] == ["the team's"]


async def test_a_deleted_account_leaves_the_teams_knowledge(session_factory, tenants):
    async with session_factory() as s:
        u = User(email="learn_gone@example.com", name="Gone", password_hash="x", default_tenant_id=tenants[0].id)
        s.add(u)
        await s.commit()
        await s.refresh(u)
        s.add(AssistantLearning(tenant_id=tenants[0].id, user_id=u.id, kind="fact", text="stays"))
        await s.commit()
        await s.delete(u)
        await s.commit()
    [row] = await learned(session_factory)
    assert row.text == "stays" and row.user_id is None
