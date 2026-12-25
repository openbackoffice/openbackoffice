"""ID-2 (identity pass 5b): what the application said about instance A now
comes from the installation (2026-11-18).

Four things moved out of the code, and each has the same two halves to pin:
an installation WITHOUT the value says nothing about anybody, and an
installation WITH it (instance A, through migration e2b7c4d9a1f3) gets exactly
what the code used to say.

    assistant_name     the Streams assistant's name and its `@` summons
    ai_business_about  who the AI works for, in the channel and mail prompts
    place_name         the place in a blog closing line and in translations
    kb folders         see test_kb_structure.py (the visibility half)

Plus the test box-1 ①–③ (document logo and accounting root have their own files).
"""
from __future__ import annotations

import re

import pytest
from httpx import AsyncClient
from sqlmodel import delete

from app.core.config import settings
from app.models.app_setting import AppSetting
from app.services import collaboration_ai, content_ai, instance_values as iv, mail_ai
from tests.conftest import auth_headers

ID2_KEYS = [iv.ASSISTANT_NAME, iv.AI_BUSINESS_ABOUT, iv.PLACE_NAME]


@pytest.fixture
async def no_id2_rows(fixture_session):
    """The suite shares one database: a name left behind would rename the
    assistant in every later collaboration test."""
    async def _clear():
        await fixture_session.exec(delete(AppSetting).where(AppSetting.key.in_(ID2_KEYS)))  # type: ignore[attr-defined]
        await fixture_session.commit()

    await _clear()
    yield
    await _clear()


# ── The name and the summons (pure) ──────────────────────────────────────────

def test_without_a_name_the_assistant_is_called_assistant():
    assert collaboration_ai.DEFAULT_ASSISTANT_NAME == "Assistant"
    assert collaboration_ai.mentions_assistant("@assistant what is open?")
    # Instance A's name summons nothing on an installation that did not choose it.
    assert not collaboration_ai.mentions_assistant("@juniper what is open?")


def test_a_chosen_name_is_the_only_summons():
    assert collaboration_ai.mentions_assistant("@Nova, what is open?", "Nova")
    assert not collaboration_ai.mentions_assistant("@assistant what is open?", "Nova")
    assert not collaboration_ai.mentions_assistant("write to nova@example.com", "Nova")
    assert collaboration_ai.strip_mention("@nova what is open?", "Nova") == "what is open?"


def test_a_name_is_a_literal_not_a_pattern():
    """The name is an admin's input; a regex character in it must not widen
    the summons (the writer refuses it too, this is the second fence)."""
    assert not collaboration_ai.mentions_assistant("@anything", ".*")


@pytest.mark.parametrize("name, ok", [
    ("", True), ("Juniper", True), ("Nova-2", True), ("Ana_B", True), ("Zoë", True),
    ("two words", False), ("@juniper", False), ("2fast", False), ("x" * 33, False), (".*", False),
])
def test_what_counts_as_a_name(name, ok):
    assert iv.valid_assistant_name(name) is ok


# ── The prompts (pure) ───────────────────────────────────────────────────────

def test_without_values_the_prompts_name_nobody():
    channel = collaboration_ai.build_system_prompt()
    assert channel.startswith("You are Assistant, the in-house assistant of ")
    assert "the ERP of" not in channel
    mail = mail_ai.build_system_prompt("Acme", has_style_reference=False)
    assert "The business:" not in mail
    # The words come from the migration that took them out of the code.
    a = _instance_a_values()
    companies = re.findall(r"(\w+)[\w ]* \(Pty\)", a["ai_business_about"])
    assert len(companies) == 2
    for prompt in (channel, mail, content_ai.translate_system()):
        for word in (*companies, a["place_name"], a["assistant_name"], "South Africa"):
            assert word not in prompt, (word, prompt[:120])


#: The sentence migration e2b7c4d9a1f3 writes for instance A, read from the
#: migration itself so the two cannot drift.
def _instance_a_values() -> dict[str, str]:
    import importlib.util
    from pathlib import Path

    path = next((Path(__file__).parents[1] / "alembic" / "versions").glob("e2b7c4d9a1f3_*.py"))
    spec = importlib.util.spec_from_file_location("id2_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.INSTANCE_VALUES


def test_instance_a_gets_back_what_the_code_said():
    """The channel prompt's first sentence, as it read until ID-2, with the
    dash turned into a comma (house rule: the operator reads this value)."""
    a = _instance_a_values()
    prompt = collaboration_ai.build_system_prompt(a["assistant_name"], a["ai_business_about"])
    assert prompt.startswith(
        f"You are {a['assistant_name']}, the in-house assistant of OpenBackoffice, the ERP of "
        f"{a['ai_business_about']}. You are answering inside a team "
        "channel where three colleagues work.\n"
    )
    mail = mail_ai.build_system_prompt("Fern42", False, a["ai_business_about"])
    assert f"in {a['place_name']}, South Africa." in mail
    assert content_ai.closing_lines(a["place_name"])[-1] == (
        f"Enjoyed this? Share it with someone who'd love a piece of {a['place_name']}."
    )
    assert f"(Fern42, Umber Works, {a['place_name']})" in content_ai.translate_system(
        ["Fern42", "Umber Works", a["place_name"]]
    )


def test_the_closing_pool_keeps_its_size_and_rules_either_way():
    for place in ("", "Oakhill"):
        pool = content_ai.closing_lines(place)
        assert len(pool) == 5
        for line in pool:
            assert "—" not in line and line[-1] in ".?!", line
    assert "Oakhill" in content_ai.closing_lines("Oakhill")[-1]
    assert content_ai.closing_line("").strip("*") in content_ai.CLOSING_LINES


def test_the_scanner_shows_a_shape_not_a_registration_number():
    """Until ID-2 the example was instance A's real registration number."""
    import inspect
    import re

    from app.services import document_scanner

    source = inspect.getsource(document_scanner)
    assert "YYYY/NNNNNN/NN" in source
    assert not re.search(r"\d{4}/\d{6}/\d{2}", source)


# ── The values through the app ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_name_is_written_checked_and_published(
    client: AsyncClient, admin_user, no_id2_rows,
):
    headers = auth_headers(admin_user)
    r = await client.get("/api/v1/branding")
    assert r.json()["assistant_name"] == "Assistant"

    bad = await client.put(f"/api/v1/settings/{iv.ASSISTANT_NAME}", headers=headers, json={"value": "two words"})
    assert bad.status_code == 422, bad.text

    ok = await client.put(f"/api/v1/settings/{iv.ASSISTANT_NAME}", headers=headers, json={"value": "Nova"})
    assert ok.status_code == 200, ok.text
    assert (await client.get("/api/v1/branding")).json()["assistant_name"] == "Nova"


@pytest.mark.asyncio
async def test_a_named_assistant_answers_to_its_name_and_signs_with_it(
    client: AsyncClient, admin_user, fixture_session, monkeypatch, no_id2_rows,
):
    """End to end on the post and assistant routes: the summons, the prompt's
    first sentence and the author shown on the answer all follow the row."""
    monkeypatch.setattr(settings, "mail_ai_api_key", "test-key")
    monkeypatch.setattr(settings, "mail_ai_model", "test-model")
    calls = []

    async def fake_call(messages, config, **kwargs):
        calls.append(messages)
        return "Noted."

    monkeypatch.setattr(mail_ai, "_call_llm", fake_call)
    fixture_session.add(AppSetting(key=iv.ASSISTANT_NAME, value="Nova"))
    fixture_session.add(AppSetting(key=iv.AI_BUSINESS_ABOUT, value="Acme Lodge, a guest farm"))
    await fixture_session.commit()

    headers = auth_headers(admin_user)
    channel = (await client.post("/api/v1/channels", headers=headers, json={"name": "ID-2 Nova"})).json()

    async def post(text: str) -> dict:
        r = await client.post(f"/api/v1/channels/{channel['id']}/posts", headers=headers, json={"body_md": text})
        assert r.status_code == 201, r.text
        return r.json()

    assert (await post("@assistant hello"))["assistant_requested"] is False
    summons = await post("@nova what is open?")
    assert summons["assistant_requested"] is True

    answer = await client.post(
        f"/api/v1/channels/{channel['id']}/assistant", headers=headers,
        json={"trigger_post_id": summons["post"]["id"]},
    )
    assert answer.status_code == 201, answer.text
    assert answer.json()["author_name"] == "Nova"
    system = calls[0][0]["content"]
    assert system.startswith("You are Nova, the in-house assistant of ")
    assert "the ERP of Acme Lodge, a guest farm." in system
    # The summons is stripped from the QUESTION; the transcript above it keeps
    # the post as it was written.
    user = calls[0][1]["content"].lower()
    assert user.split("the question directed at you", 1)[1].strip().startswith("what is open?")

    listed = await client.get(f"/api/v1/channels/{channel['id']}/posts", headers=headers)
    assert listed.status_code == 200, listed.text
    ai_posts = [p for p in listed.json() if p["author_kind"] == "ai"]
    assert ai_posts and all(p["author_name"] == "Nova" for p in ai_posts)


@pytest.mark.asyncio
async def test_proper_nouns_are_the_companies_and_the_place(
    fixture_session, tenants, no_id2_rows,
):
    names = await iv.proper_nouns(fixture_session)
    assert names and all(n for n in names)
    fixture_session.add(AppSetting(key=iv.PLACE_NAME, value="Oakhill"))
    await fixture_session.commit()
    assert (await iv.proper_nouns(fixture_session))[-1] == "Oakhill"


def test_the_code_defaults_name_no_assistant_and_no_place():
    from app.core.config import Settings

    for attr in ("assistant_name", "ai_business_about", "place_name"):
        assert Settings.model_fields[attr].default == "", attr
