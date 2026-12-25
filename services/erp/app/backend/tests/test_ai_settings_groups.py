"""Settings → AI grouped by module, and the rate form fed by real model names
(AI-SET-1, the operator 2026-11-30).

Two promises, each with its own tests:

1. **A task this installation cannot call is flagged, with the rule that hid
   it.** The screen had grown into one list of every task in the registry, the
   enclave lanes included, on installations that have none. (The X search
   check was the other example until the search itself went, 2026-12-16.) The API keeps listing every task (the census in
   `test_ai_provider_settings.py` reads that list); it adds `group`, `in_use`
   and the reason, and the screen hides what is not in use.

2. **A rate is picked from the models actually used, with the provider's price
   offered.** A rate matches the logged model name exactly, so a typed name
   (`claude-soonet-5` for `anthropic/claude-sonnet-5`) never matched anything
   and nobody could tell. The candidates endpoint lists the names; a stored
   rate that matches no use carries `used: false`.
"""
from decimal import Decimal

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlmodel import delete

from app.core import instance
from app.core.config import settings as app_config
from app.core.permissions import MODULES
from app.models.ai_config import AiModelRate, AiTaskConfig, AiUsageLog
from app.services import ai_client, ai_provider, instance_arming
from app.services.ai_provider import (
    GROUPS,
    TASK_BOT_PLAN,
    TASK_BOT_PLAN_CLOUD,
    TASK_CONTENT_DRAFT,
    TASK_DEFAULT,
    TASK_EMBEDDING,
    TASK_INTERVIEW_ARTICLE_PRIVATE,
    TASK_MAIL_DRAFT,
    TASK_MEETING_MINUTES,
    TASK_MEETING_MINUTES_PRIVATE,
    TASK_OCR,
    TASKS,
)
from tests.conftest import auth_headers

ALL = list(MODULES)


def _task(body: dict, key: str) -> dict:
    return next(t for t in body["tasks"] if t["task"] == key)


async def _provider(client: AsyncClient, admin_user) -> dict:
    r = await client.get("/api/v1/settings/ai-provider", headers=auth_headers(admin_user))
    assert r.status_code == 200, r.text
    return r.json()


@pytest_asyncio.fixture
async def module_list(client: AsyncClient, admin_user):
    """Switch modules through the real admin route; always switch back."""
    headers = auth_headers(admin_user)

    async def switch(enabled: list[str]) -> None:
        r = await client.put("/api/v1/instance/modules", headers=headers, json={"enabled": enabled})
        assert r.status_code == 200, r.text

    yield switch
    await switch(ALL)
    instance.set_enabled_modules(None)
    instance_arming.reset_announcements()


@pytest_asyncio.fixture
async def clean_ai_tables(session_factory):
    """Usage log, rates, task rows and X settings this file writes, removed after."""
    async def wipe() -> None:
        async with session_factory() as s:
            await s.exec(delete(AiUsageLog))
            await s.exec(delete(AiModelRate))
            await s.exec(delete(AiTaskConfig))
            await s.commit()

    await wipe()
    yield
    await wipe()


# ── 1. Groups and what is hidden ─────────────────────────────────────────────

def test_every_task_names_a_known_group():
    """A task with no group or an unknown one would never be drawn."""
    keys = {g.key for g in GROUPS}
    assert {t.group for t in TASKS} <= keys
    # And no group is empty: an empty section on the screen is noise.
    assert keys == {t.group for t in TASKS}


def test_a_task_without_a_group_is_refused_unless_it_is_a_bot_stage():
    """`group` has a default only for `bot_*` keys, so a parallel session can
    add a messenger stage (BOT-1f: `bot_draft_cloud`) without touching the
    same lines. Any other task must say where it belongs."""
    stage = ai_provider.AiTask(
        key="bot_draft_cloud", label="x", description="x", kind="chat", default_max_input_tokens=1,
    )
    assert stage.group == "assistant"
    with pytest.raises(ValueError, match="needs a group"):
        ai_provider.AiTask(key="new_task", label="x", description="x", kind="chat", default_max_input_tokens=1)
    with pytest.raises(ValueError, match="unknown group"):
        ai_provider.AiTask(key="new_task", label="x", description="x", kind="chat",
                           default_max_input_tokens=1, group="nowhere")


def test_groups_follow_the_module_that_makes_the_call():
    by_key = {t.key: t.group for t in TASKS}
    assert by_key[TASK_DEFAULT] == "general"
    assert by_key[TASK_EMBEDDING] == "general"
    assert by_key[TASK_MAIL_DRAFT] == "mail"
    assert by_key[TASK_OCR] == "documents"
    assert by_key[TASK_CONTENT_DRAFT] == "marketing"
    assert by_key[TASK_MEETING_MINUTES] == "meetings"
    assert by_key[TASK_BOT_PLAN_CLOUD] == "assistant"
    modules = {g.key: g.module for g in GROUPS}
    assert modules["mail"] == "mail"
    assert modules["documents"] == "finance"
    assert modules["streams"] == "collaboration"
    assert modules["marketing"] == "marketing"
    assert modules["meetings"] == "contacts"
    # Shown everywhere: the fallback row and the messenger (a channel, not a module).
    assert modules["general"] is None
    assert modules["assistant"] is None


async def test_payload_carries_groups_in_display_order(client: AsyncClient, admin_user, clean_ai_tables):
    body = await _provider(client, admin_user)
    assert [g["key"] for g in body["groups"]] == [g.key for g in GROUPS]
    assert body["groups"][0] == {"key": "general", "label": "General", "module": None}
    for task in body["tasks"]:
        assert task["group"] in {g.key for g in GROUPS}
        assert task["in_use"] is (task["unavailable_reason"] == "")


async def test_a_switched_off_module_hides_its_tasks_and_only_those(
    client: AsyncClient, admin_user, module_list, clean_ai_tables,
):
    await module_list([m for m in ALL if m not in ("marketing", "finance")])
    body = await _provider(client, admin_user)
    content = _task(body, TASK_CONTENT_DRAFT)
    assert content["in_use"] is False
    assert "marketing module is switched off" in content["unavailable_reason"]
    assert _task(body, TASK_OCR)["in_use"] is False
    # Still LISTED: the census and the cost panel need every task.
    assert len(body["tasks"]) == len(TASKS)
    # Untouched groups stay.
    assert _task(body, TASK_MAIL_DRAFT)["in_use"] is True
    assert _task(body, TASK_DEFAULT)["in_use"] is True
    assert _task(body, TASK_EMBEDDING)["in_use"] is True


async def test_switching_back_on_restores_the_stored_row(
    client: AsyncClient, admin_user, module_list, clean_ai_tables,
):
    """Hiding is the screen's business: the row is never touched."""
    headers = auth_headers(admin_user)
    r = await client.put(
        f"/api/v1/settings/ai-provider/{TASK_CONTENT_DRAFT}",
        headers=headers, json={"base_url": "https://api.example", "model": "writer-1"},
    )
    assert r.status_code == 200, r.text
    await module_list([m for m in ALL if m != "marketing"])
    assert _task(await _provider(client, admin_user), TASK_CONTENT_DRAFT)["stored_model"] == "writer-1"
    await module_list(ALL)
    shown = _task(await _provider(client, admin_user), TASK_CONTENT_DRAFT)
    assert shown["in_use"] is True and shown["stored_model"] == "writer-1"


# `test_x_check_only_where_a_company_runs_the_x_search` stood here until
# 2026-12-16. It pinned the fourth rule of promise 1: the X search relevance
# check was hidden where no company had the search switched on. The X search is
# gone, and with it the task, the rule and the fact it read
# (`InstanceFacts.x_search_on`). The other three rules keep their tests.


async def test_private_lanes_only_with_a_private_proxy(
    client: AsyncClient, admin_user, monkeypatch, clean_ai_tables,
):
    monkeypatch.setattr(app_config, "meeting_private_base_url", "")
    body = await _provider(client, admin_user)
    for key in (TASK_MEETING_MINUTES_PRIVATE, TASK_INTERVIEW_ARTICLE_PRIVATE):
        assert _task(body, key)["in_use"] is False
        assert "private" in _task(body, key)["unavailable_reason"]
    # The ordinary minutes are not affected by the private lane.
    assert _task(body, TASK_MEETING_MINUTES)["in_use"] is True

    monkeypatch.setattr(app_config, "meeting_private_base_url", "http://172.17.0.1:8788/v1")
    body = await _provider(client, admin_user)
    assert _task(body, TASK_MEETING_MINUTES_PRIVATE)["in_use"] is True


async def test_messenger_stages_follow_the_messenger_channel(
    client: AsyncClient, admin_user, monkeypatch, clean_ai_tables,
):
    real = instance_arming.in_use
    monkeypatch.setattr(
        instance_arming, "in_use", lambda channel, state=None: False if channel == "messenger" else real(channel, state)
    )
    body = await _provider(client, admin_user)
    assistant = [t for t in body["tasks"] if t["group"] == "assistant"]
    assert assistant and all(t["in_use"] is False for t in assistant)
    assert "messenger" in _task(body, TASK_BOT_PLAN)["unavailable_reason"]
    assert _task(body, TASK_MAIL_DRAFT)["in_use"] is True


def test_rules_in_isolation():
    """The rule without the API: each fact hides exactly its own tasks."""
    everything = ai_provider.InstanceFacts(
        modules=frozenset(ALL), private_lane_on=True, messenger_in_use=True,
    )
    assert all(ai_provider.task_unavailable(t, everything) is None for t in TASKS)
    nothing = ai_provider.InstanceFacts(
        modules=frozenset({"dashboard"}), private_lane_on=False, messenger_in_use=False,
    )
    shown = {t.key for t in TASKS if ai_provider.task_unavailable(t, nothing) is None}
    assert shown == {TASK_DEFAULT, TASK_EMBEDDING}


# ── 2. Rates from real names ─────────────────────────────────────────────────

PPQ_PAYLOAD = [
    {
        "id": "anthropic/claude-sonnet-5.5",
        "aliases": ["claude-sonnet-5.5"],
        "pricing": {
            "type": "per_token", "currency": "USD",
            "input_per_1M_tokens": 2.11, "output_per_1M_tokens": 10.55,
        },
    },
    # Ollama-shaped: no pricing at all.
    {"id": "gemma3:4b"},
    # Damaged: missing a number. Skipped, never guessed.
    {"id": "broken/model", "pricing": {"type": "per_token", "currency": "USD", "input_per_1M_tokens": 1}},
    # Not per token: skipped.
    {"id": "image/model", "pricing": {"type": "per_image", "currency": "USD",
                                      "input_per_1M_tokens": 1, "output_per_1M_tokens": 1}},
]


def test_a_vendorless_name_matches_only_when_it_is_unique():
    """Measured on the dev log: calls went out as `claude-sonnet-5`, PPQ lists
    `anthropic/claude-sonnet-5` without an alias."""
    def priced(model_id: str, inp: float) -> dict:
        return {"id": model_id, "pricing": {"type": "per_token", "currency": "USD",
                                            "input_per_1M_tokens": inp, "output_per_1M_tokens": inp * 5}}

    prices = ai_client.parse_model_prices([
        priced("anthropic/claude-sonnet-5", 2.11),
        priced("vendor-a/large", 1.0),
        priced("vendor-b/large", 9.0),
    ])
    assert prices["claude-sonnet-5"].input_per_million == Decimal("2.11")
    # Two vendors share "large": no guess.
    assert "large" not in prices
    # An exact name always wins over a short one.
    exact = ai_client.parse_model_prices([priced("x/model", 1.0), priced("model", 3.0)])
    assert exact["model"].input_per_million == Decimal("3.0")


async def test_price_list_is_asked_without_a_key_first(monkeypatch):
    """PPQ answers 401 to a revoked key and 200 without one (dev box, 2026-11-30)."""
    asked: list[str] = []

    async def payload(base_url: str, api_key: str, timeout: int):
        asked.append(api_key)
        if api_key:
            raise ai_client.AiProviderError("401: Invalid API key")
        return PPQ_PAYLOAD

    monkeypatch.setattr(ai_client, "_model_list_payload", payload)
    prices = await ai_client.list_provider_prices("https://api.ppq.ai", "sk-revoked")
    assert asked == [""]
    assert "claude-sonnet-5.5" in prices

    async def members_only(base_url: str, api_key: str, timeout: int):
        asked.append(api_key)
        if not api_key:
            raise ai_client.AiProviderError("401: key required")
        return PPQ_PAYLOAD

    asked.clear()
    monkeypatch.setattr(ai_client, "_model_list_payload", members_only)
    assert "claude-sonnet-5.5" in await ai_client.list_provider_prices("https://p.example", "sk-good")
    assert asked == ["", "sk-good"]


def test_prices_are_read_by_id_and_alias_and_nothing_is_guessed():
    prices = ai_client.parse_model_prices(PPQ_PAYLOAD)
    # The short name of the id equals its alias here, so it adds nothing new.
    assert set(prices) == {"anthropic/claude-sonnet-5.5", "claude-sonnet-5.5"}
    price = prices["claude-sonnet-5.5"]
    assert price.input_per_million == Decimal("2.11")
    assert price.output_per_million == Decimal("10.55")
    assert price.currency == "USD"


async def test_candidates_list_used_and_configured_models_with_provider_price(
    client: AsyncClient, admin_user, session_factory, monkeypatch, clean_ai_tables,
):
    headers = auth_headers(admin_user)
    async with session_factory() as s:
        for _ in range(3):
            s.add(AiUsageLog(task="mail_draft", model="anthropic/claude-sonnet-5.5", endpoint_host="api.ppq.ai"))
        s.add(AiUsageLog(task="ocr", model="openai/gpt-vision", endpoint_host="api.ppq.ai"))
        # Local calls are free by construction and never need a rate.
        s.add(AiUsageLog(task="bot_plan", model="gemma3:4b", local=True))
        s.add(AiModelRate(model="openai/gpt-vision", input_per_million=Decimal("1"),
                          output_per_million=Decimal("2")))
        # The typo from production.
        s.add(AiModelRate(model="claude-soonet-5", input_per_million=Decimal("3"),
                          output_per_million=Decimal("15")))
        await s.commit()
    # A cloud task routed to a model that has not been called yet.
    r = await client.put(
        f"/api/v1/settings/ai-provider/{TASK_DEFAULT}", headers=headers,
        json={"base_url": "https://api.ppq.ai", "model": "anthropic/claude-new", "api_key": "sk-test"},
    )
    assert r.status_code == 200, r.text

    seen: list[tuple[str, str]] = []

    async def fake_prices(base_url: str, api_key: str, timeout: int = 8):
        seen.append((base_url, api_key))
        return ai_client.parse_model_prices(PPQ_PAYLOAD)

    monkeypatch.setattr(ai_client, "list_provider_prices", fake_prices)

    r = await client.get("/api/v1/settings/ai-rates/candidates", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    names = [m["model"] for m in body["models"]]
    # Unrated with calls first, rated last.
    assert names[0] == "anthropic/claude-sonnet-5.5"
    assert names[-1] == "openai/gpt-vision"
    assert "anthropic/claude-new" in names
    assert "gemma3:4b" not in names
    assert "claude-soonet-5" not in names
    sonnet = body["models"][0]
    assert sonnet["calls"] == 3 and sonnet["rated"] is False
    assert sonnet["provider_price"] == {
        "input_per_million": "2.11", "output_per_million": "10.55", "currency": "USD", "source": "api.ppq.ai",
    }
    new = next(m for m in body["models"] if m["model"] == "anthropic/claude-new")
    assert new["configured"] is True and new["calls"] == 0 and new["rated"] is False
    assert new["provider_price"] is None
    assert body["price_errors"] == []
    # The stored key was used to read the list; it never reached the browser.
    assert ("https://api.ppq.ai", "sk-test") in seen
    assert "sk-test" not in r.text

    rates = {x["model"]: x for x in (await client.get("/api/v1/settings/ai-rates", headers=headers)).json()}
    assert rates["openai/gpt-vision"]["used"] is True
    assert rates["claude-soonet-5"]["used"] is False


async def test_candidates_degrade_when_the_price_list_cannot_be_read(
    client: AsyncClient, admin_user, session_factory, monkeypatch, clean_ai_tables,
):
    headers = auth_headers(admin_user)
    r = await client.put(
        f"/api/v1/settings/ai-provider/{TASK_DEFAULT}", headers=headers,
        json={"base_url": "https://api.ppq.ai", "model": "anthropic/claude-new", "api_key": "sk-test"},
    )
    assert r.status_code == 200, r.text

    async def down(base_url: str, api_key: str, timeout: int = 8):
        raise ai_client.AiProviderError("503: try later")

    monkeypatch.setattr(ai_client, "list_provider_prices", down)
    r = await client.get("/api/v1/settings/ai-rates/candidates", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert "api.ppq.ai: 503: try later" in body["price_errors"]
    new = next(m for m in body["models"] if m["model"] == "anthropic/claude-new")
    assert new["provider_price"] is None


async def test_candidates_are_admin_only(client: AsyncClient, admin_user, tenants):
    from tests.conftest import create_user_via_api

    umber, _ = tenants
    await create_user_via_api(client, auth_headers(admin_user), umber.id, "ai_rates_plain@example.com")
    r = await client.post(
        "/api/v1/auth/login", data={"username": "ai_rates_plain@example.com", "password": "TestPass123"}
    )
    plain = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert (await client.get("/api/v1/settings/ai-rates/candidates", headers=plain)).status_code == 403
