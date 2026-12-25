"""Session MK-1, Teil A — the marketing module: subscribers, channels, consent.

The gates this file holds, in the prompt's numbering:

  A-1b  `ensure_default_channel` is a get-or-create, not an insert
  A-2   the duplicate protection `persons` does not have, including case
  A-3   tenant isolation (Pflicht, CLAUDE.md) — list AND by-id
  A-4   an unknown filter value is a 422, never the full list
  A-4b  the person edge, all three of its cases
  A-5   403 without the module, and neither broad preset hands it out

Session MK-2, Teil A added three more, and they exist because that session broke
NOT ONE existing test in this file. A change nothing can fail against is not
covered by anything:

  T-A1  each of the three language values is produced by a producer that is
        CALLED here, rather than compared against the tuple that defines them
  T-A2  the filter knows 'both' and still refuses 'fr'
  T-A3  POST and PATCH write the value AND its source — both 422 paths had no
        test at all before, and the ('both','manual') case is the one that
        separates "chose both" from "never asked"

The one worth reading twice is A-2: it goes through the API rather than
`session.add`, because that is where `normalize_email()` lives, and the handler
deliberately has NO pre-flight SELECT — so the constraint is what fails, and
removing the constraint makes this test red. A guard nobody can see fail is a
guard nobody knows is still there.
"""
import pytest
from httpx import AsyncClient
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.marketing import SubscriberIn
from app.core.permissions import PRESET_EXCLUDED, PRESETS
from app.models.marketing import (
    NewsletterChannel,
    NewsletterSubscriber,
    NewsletterSubscription,
)
from app.models.person import Person
from app.services.marketing import (
    CHANNEL_DEFINITIONS,
    LANGUAGES,
    ensure_default_channel,
)
from app.services.marketing_import import map_language
from tests.conftest import auth_headers, create_user_via_api


@pytest.fixture
async def db(session_factory):
    """Fresh AsyncSession in the test's own event loop (test_collaboration pattern)."""
    async with session_factory() as s:
        yield s


async def _login_headers(client: AsyncClient, email: str, password: str) -> dict:
    r = await client.post(
        "/api/v1/auth/login", data={"username": email, "password": password}
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _restricted(
    client: AsyncClient,
    admin_headers: dict,
    tenant_id: int,
    email: str,
    modules: dict[str, str],
    tenant_ids: list[int] | None = None,
) -> tuple[dict, dict]:
    """A user with exactly these rights. Returns (user_json, headers)."""
    created = await create_user_via_api(
        client, admin_headers, tenant_id, email, full_access=False
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions",
        headers=admin_headers,
        json={
            "role_preset": None,
            "modules": modules,
            "tenant_ids": tenant_ids if tenant_ids is not None else [tenant_id],
        },
    )
    assert r.status_code == 200, r.text
    return created, await _login_headers(client, email, "TestPass123")


async def _create(client: AsyncClient, headers: dict, email: str, **extra):
    body = {"email": email}
    body.update(extra)
    return await client.post("/api/v1/marketing/subscribers", headers=headers, json=body)


# ── TOR A-1b ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ensure_default_channel_is_get_or_create(db: AsyncSession, tenants):
    """One channel on the first call, still one on the second.

    This is the path EVERY Teil-B import test will take. The migration creates
    the real database's channel; the test database never runs migrations, so
    without this function every import test would run into the NULL foreign key
    it exists to prevent.
    """
    umber, _ = tenants
    first = await ensure_default_channel(db, umber.id)
    await db.commit()
    second = await ensure_default_channel(db, umber.id)
    await db.commit()

    assert first.id == second.id
    # ⚠️ Filtered to the DEFAULT key, which is what this test is actually about.
    # It used to count EVERY channel of the company and assert exactly one —
    # true only until something created the second one, so from MK-4 on it
    # depended on running before `test_marketing_preferences.py` (alphabetical
    # file order, nothing more). It passed for a reason unrelated to
    # get-or-create, and would have failed for one too.
    rows = (
        await db.exec(
            select(NewsletterChannel).where(
                NewsletterChannel.tenant_id == umber.id,
                NewsletterChannel.key == "default",
            )
        )
    ).all()
    assert len(rows) == 1, "a second call must not create a second row"
    assert rows[0].key == "default"


# ── TOR A-2 ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_duplicate_email_in_the_same_company_is_refused(
    client: AsyncClient, admin_user
):
    """The duplicate protection `persons` does not have.

    ⚠️ THE GUARD TEST. Remove `UNIQUE(tenant_id, email)` from
    `NewsletterSubscriber.__table_args__` and this goes red: the test DB builds
    its schema from the models, the handler has no pre-flight SELECT, so nothing
    else would stop the second row.
    """
    headers = auth_headers(admin_user)
    first = await _create(client, headers, "a2-dup@example.com")
    assert first.status_code == 201, first.text

    again = await _create(client, headers, "a2-dup@example.com")
    assert again.status_code == 409, again.text


@pytest.mark.asyncio
async def test_duplicate_differs_only_in_case(client: AsyncClient, admin_user):
    """`A@b.example` and `a@b.example` are one person.

    The constraint alone could not see that — `normalize_email()` is what makes
    the plain UNIQUE sufficient, which is why a functional index on
    `lower(email)` is deliberately NOT part of this session.
    """
    headers = auth_headers(admin_user)
    first = await _create(client, headers, "A2-Case@Example.com")
    assert first.status_code == 201, first.text
    assert first.json()["email"] == "a2-case@example.com"

    again = await _create(client, headers, "a2-case@example.com")
    assert again.status_code == 409, again.text


# ── TOR A-3 ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_tenant_isolation(client: AsyncClient, admin_user, fern42_user, tenants):
    """A user with only company X sees nothing of company Y.

    Pflicht for every new module (CLAUDE.md). Marketing is strictly bound, not
    cross-tenant like the CRM: consent given to one company is not consent given
    to the other.
    """
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)

    # A subscriber in Fern42, written by the Fern42 user.
    farm_headers = auth_headers(fern42_user)
    made = await _create(client, farm_headers, "a3-farm@example.com")
    assert made.status_code == 201, made.text
    farm_id = made.json()["id"]
    assert made.json()["tenant_id"] == fern42.id

    _, umber_only = await _restricted(
        client, admin_headers, umber.id, "a3-umber-only@example.com",
        modules={"marketing": "manage"}, tenant_ids=[umber.id],
    )

    listed = await client.get("/api/v1/marketing/subscribers", headers=umber_only)
    assert listed.status_code == 200, listed.text
    assert farm_id not in [row["id"] for row in listed.json()]

    # 404, not 403: `assert_tenant_allowed` keeps this indistinguishable from
    # "does not exist" so the id space cannot be probed.
    single = await client.get(
        f"/api/v1/marketing/subscribers/{farm_id}", headers=umber_only
    )
    assert single.status_code == 404, single.text


# ── TOR A-4 ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_unknown_filter_value_is_422_not_the_full_list(
    client: AsyncClient, admin_user
):
    """The explicit counter-design to `GET /persons?tag=X`.

    That one drops an unknown tag and hands back everything, so the caller reads
    an unfiltered list as filtered. Here an unknown value is refused.
    """
    headers = auth_headers(admin_user)
    made = await _create(client, headers, "a4-filter@example.com")
    assert made.status_code == 201, made.text

    for query in ("language=fr", "status=maybe", "channel=nosuchchannel"):
        r = await client.get(
            f"/api/v1/marketing/subscribers?{query}", headers=headers
        )
        assert r.status_code == 422, f"{query}: {r.status_code} {r.text}"

    # ⚠️ `language=both`, and the id is asserted — both changed in MK-2 Teil A.
    # This used to ask for `language=en` and check the status code alone. The row
    # above is created WITHOUT a language, so after that session it carries
    # 'both' and `?language=en` matches nothing: the test would have stayed green
    # while measuring strictly less than before. A green test that stopped
    # touching its subject is the failure mode this file exists against.
    ok = await client.get(
        "/api/v1/marketing/subscribers?language=both&status=active", headers=headers
    )
    assert ok.status_code == 200, ok.text
    assert made.json()["id"] in [row["id"] for row in ok.json()]


# ── TOR A-4b ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_deleting_a_person_keeps_the_subscriber(
    client: AsyncClient, admin_user, db: AsyncSession, tenants
):
    """Case 1 of the person edge: the subscriber survives, the link goes.

    Also proves `DELETE /persons/{id}` does not fall into its own 409: the
    foreign key is real, so without the explicit NULLing the delete would be
    refused instead of succeeding.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)
    person = await client.post(
        "/api/v1/persons", headers=headers,
        json={"first_name": "Edge", "last_name": "Case", "tenant_id": umber.id},
    )
    assert person.status_code == 201, person.text
    person_id = person.json()["id"]

    made = await _create(
        client, headers, "a4b-link@example.com", person_id=person_id
    )
    assert made.status_code == 201, made.text
    sub_id = made.json()["id"]

    gone = await client.delete(f"/api/v1/persons/{person_id}", headers=headers)
    assert gone.status_code == 204, gone.text

    after = await client.get(
        f"/api/v1/marketing/subscribers/{sub_id}", headers=headers
    )
    assert after.status_code == 200, after.text
    assert after.json()["person_id"] is None
    assert (await db.get(Person, person_id)) is None


@pytest.mark.asyncio
async def test_person_of_another_company_is_refused(
    client: AsyncClient, admin_user, tenants
):
    """Case 2: `persons` is cross-tenant, the subscribers are not."""
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    other = await client.post(
        "/api/v1/persons", headers=headers,
        json={"first_name": "Wrong", "last_name": "Company", "tenant_id": fern42.id},
    )
    assert other.status_code == 201, other.text

    # admin_user's active company is Umber, so the subscriber lands in Umber
    # while the person sits in Fern42.
    made = await _create(
        client, headers, "a4b-cross@example.com", person_id=other.json()["id"]
    )
    assert made.status_code == 422, made.text


@pytest.mark.asyncio
async def test_deleting_a_subscriber_takes_its_subscriptions(
    client: AsyncClient, admin_user, db: AsyncSession
):
    """Case 3: no IntegrityError, and no orphan row left behind.

    The database cascades nowhere in this repo, so the handler clears the edge
    by hand, exactly like `DELETE /persons/{id}` does for five other tables.
    """
    headers = auth_headers(admin_user)
    made = await _create(client, headers, "a4b-delete@example.com")
    assert made.status_code == 201, made.text
    sub_id = made.json()["id"]

    before = (
        await db.exec(
            select(NewsletterSubscription).where(
                NewsletterSubscription.subscriber_id == sub_id
            )
        )
    ).all()
    # One row per CHANNEL since MK-4 (was "a subscription row", singular, while
    # there was one channel). The A.3 promise is unchanged: no channel may be
    # left without a row, because "no row" means "never asked".
    assert len(before) == len(CHANNEL_DEFINITIONS), (
        "every subscriber gets a subscription row on every channel (A.3)"
    )

    gone = await client.delete(
        f"/api/v1/marketing/subscribers/{sub_id}", headers=headers
    )
    assert gone.status_code == 204, gone.text

    after = (
        await db.exec(
            select(NewsletterSubscription).where(
                NewsletterSubscription.subscriber_id == sub_id
            )
        )
    ).all()
    assert after == []
    assert (await db.get(NewsletterSubscriber, sub_id)) is None


# ── The two status axes ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_unsubscribing_moves_both_axes(
    client: AsyncClient, admin_user, db: AsyncSession
):
    """A PATCH on `status` carries the subscription with it.

    Without this the global state would say "leave them alone" while the channel
    row still said "subscribed", and nobody would notice: the import gates only
    ever look at the import.
    """
    headers = auth_headers(admin_user)
    made = await _create(client, headers, "axes@example.com")
    assert made.status_code == 201, made.text
    sub_id = made.json()["id"]

    patched = await client.patch(
        f"/api/v1/marketing/subscribers/{sub_id}",
        headers=headers,
        json={"status": "unsubscribed"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["status"] == "unsubscribed"
    assert patched.json()["status_source"] == "manual"
    assert patched.json()["status_at"] is not None

    rows = (
        await db.exec(
            select(NewsletterSubscription).where(
                NewsletterSubscription.subscriber_id == sub_id
            )
        )
    ).all()
    # EVERY channel row moves, not just the first: `apply_status_to_subscriptions`
    # is what keeps the global axis and the per-channel axis together, and a
    # second channel is exactly where a partial implementation would show.
    assert [r.status for r in rows] == ["unsubscribed"] * len(CHANNEL_DEFINITIONS)
    assert rows[0].unsubscribed_at is not None


# ── MK-2 Teil A: the third language ──────────────────────────────────────────


def test_a1_each_language_value_has_a_producer_that_is_called():
    """⚠️ THE GATE against a value nobody makes.

    Deliberately NOT `assert LANGUAGES == ("de", "en", "both")`. That would be a
    tautology: it restates the line it is meant to guard and falls only when
    somebody edits that exact line, which is the one moment they do not need
    telling. This calls the PRODUCERS instead, so it also falls when the tuple
    grew a value nothing writes or lost one something still writes.

    Where each value comes from:
      'de' / 'en'  from `map_language()` with a filled SPRACHE cell, or from a
                   stated language on POST/PATCH
      'both'       from `map_language()` with an EMPTY cell, from the model
                   default, and from the one-off backfill in e4a1c8f37b26
    """
    assert map_language("") == ("both", "unknown")
    assert map_language("['Deutsch']") == ("de", "imported")
    assert map_language("English") == ("en", "imported")

    # The seam between the producer and the value set. `marketing_import.py`
    # imports nothing from `app.*` on purpose, so nothing but a test connects
    # these two modules until `_apply_plan` refuses a run (see T-A5).
    produced = {map_language(raw)[0] for raw in ("", "['Deutsch']", "English", "xx")}
    assert produced <= set(LANGUAGES), produced - set(LANGUAGES)

    # The model default. Called rather than read: it is the value a row gets when
    # nobody says otherwise, even though no write path in the repo relies on it.
    assert NewsletterSubscriber(tenant_id=1, email="x@example.com").language == "both"

    # And the request schema no longer HAS a default. 'en' here used to invent a
    # language for every client that omitted the field.
    assert SubscriberIn(email="x@example.com").language is None


@pytest.mark.asyncio
async def test_a2_the_filter_knows_both(client: AsyncClient, admin_user):
    """`?language=both` returns exactly the 'both' rows, and 'fr' is still a 422.

    The second half is not decoration: a filter test that only checks the happy
    path passes just as well against a filter that lets everything through.

    ⚠️ What this does NOT cover is the `<option value="both">` in
    MarketingPage.tsx — the only way a person reaches this filter. Nothing in
    either suite does; that is the visual check in the PR.
    """
    headers = auth_headers(admin_user)
    unstated = await _create(client, headers, "a2-both@example.com")
    assert unstated.status_code == 201, unstated.text
    stated = await _create(client, headers, "a2-english@example.com", language="en")
    assert stated.status_code == 201, stated.text

    r = await client.get(
        "/api/v1/marketing/subscribers?language=both", headers=headers
    )
    assert r.status_code == 200, r.text
    ids = [row["id"] for row in r.json()]
    assert unstated.json()["id"] in ids
    assert stated.json()["id"] not in ids
    assert all(row["language"] == "both" for row in r.json())

    bad = await client.get(
        "/api/v1/marketing/subscribers?language=fr", headers=headers
    )
    assert bad.status_code == 422, bad.text


@pytest.mark.asyncio
async def test_a3_post_and_patch_write_the_value_and_its_source(
    client: AsyncClient, admin_user
):
    """Both write paths, both fields, and both 422 branches — none had a test.

    The second case is the load-bearing one. ('both','unknown') and
    ('both','manual') get the same mail and look identical in the language
    column, but only the first is somebody nobody has asked yet. This falls the
    moment `language_source="manual"` goes back to being written
    unconditionally, which is exactly the fault MK-2 Teil A removed.
    """
    headers = auth_headers(admin_user)

    plain = await _create(client, headers, "a3-plain@example.com")
    assert plain.status_code == 201, plain.text
    assert plain.json()["language"] == "both"
    assert plain.json()["language_source"] == "unknown", "nothing entered is not a choice"

    chose = await _create(client, headers, "a3-chose@example.com", language="both")
    assert chose.status_code == 201, chose.text
    assert chose.json()["language"] == "both"
    assert chose.json()["language_source"] == "manual", "'both' typed in IS a choice"

    refused = await _create(client, headers, "a3-refused@example.com", language="fr")
    assert refused.status_code == 422, refused.text

    patched = await client.patch(
        f"/api/v1/marketing/subscribers/{plain.json()['id']}",
        headers=headers,
        json={"language": "de"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["language"] == "de"
    assert patched.json()["language_source"] == "manual"

    bad_patch = await client.patch(
        f"/api/v1/marketing/subscribers/{plain.json()['id']}",
        headers=headers,
        json={"language": "fr"},
    )
    assert bad_patch.status_code == 422, bad_patch.text


# ── TOR A-5 ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_every_marketing_route_refuses_a_user_without_the_module(
    client: AsyncClient, admin_user, tenants
):
    """403 on every route, not just a missing sidebar entry.

    The user below holds `contacts` so it is not simply an account with no
    modules at all, which fails earlier and for a different reason.
    """
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    _, headers = await _restricted(
        client, admin_headers, umber.id, "a5-nomarketing@example.com",
        modules={"contacts": "manage"},
    )

    probes = [
        ("get", "/api/v1/marketing/subscribers"),
        ("get", "/api/v1/marketing/channels"),
        ("get", "/api/v1/marketing/subscribers/1"),
        ("delete", "/api/v1/marketing/subscribers/1"),
    ]
    for method, path in probes:
        r = await getattr(client, method)(path, headers=headers)
        assert r.status_code == 403, f"{method} {path}: {r.status_code}"

    posted = await client.post(
        "/api/v1/marketing/subscribers",
        headers=headers,
        json={"email": "a5-blocked@example.com"},
    )
    assert posted.status_code == 403, posted.text


def test_neither_broad_preset_hands_out_marketing():
    """`full_access` and `service_readonly` are checked BY NAME, both of them.

    Not through the fixtures: `grant_full_access` in conftest.py derives its
    grants straight from MODULES, so every fixture user gets `marketing`
    regardless of what the presets say. That is right for the tests and useless
    as evidence here.

    WHEN THIS TEST CHANGES: with MK-2, the session that builds the sending path.
    Its row in docs/ROADMAP.md names removing `PRESET_EXCLUDED` as part of its
    acceptance. Until then, applying either preset must not hand a colleague the
    module or give the the bot service account a read on 96 addresses and their
    consent state (the operator’s decision 6, 2026-08-15).
    """
    assert "marketing" in PRESET_EXCLUDED
    assert "marketing" not in PRESETS["full_access"]
    assert "marketing" not in PRESETS["service_readonly"]
    # The narrow presets never named it in the first place; asserted so that a
    # later edit adding it there is a red test rather than a quiet grant.
    for preset in ("accountant", "crm_only", "pos_operator", "employee"):
        assert "marketing" not in PRESETS[preset]
