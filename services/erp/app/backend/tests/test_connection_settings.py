"""BTCPay and social credentials in Settings (CRED-UI-1).

What has to hold: a credential goes in and never comes out, the server's .env
keeps working until a field is entered in Settings, "removed" beats the .env, a
changed BTCPay has to be tested again before it says "paid", and only an admin
gets near any of it.
"""
import logging
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlmodel import delete, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import config
from app.core.secrets import decrypt_secret
from app.models.app_setting import AppSetting
from app.services import (
    arming_probes, boltcard, btcpay, connection_settings as cs, content_import, instance_arming, pos_bitcoin,
)
from tests.conftest import auth_headers
from tests.test_pos_bitcoin import _sell_btc, btcpay_fake  # noqa: F401 (fixture)

SENTINEL = "SENTINEL-MUST-NOT-COME-BACK"
BTC = "/api/v1/settings/btcpay"
SOC = "/api/v1/settings/social"
FULL_BTC = {"url": "https://pay.example.org:50228/", "store_id": "StoreOne", "api_key": SENTINEL}
SOCIAL_SECRETS = ("facebook_token", "x_api_key", "x_api_secret", "x_access_token", "x_access_secret")
FULL_SOCIAL = {
    "facebook_page_id": "100200300", "instagram_account_id": "17841400000000000", "x_user_id": "1234567890",
    **{name: f"{SENTINEL}-{name}" for name in SOCIAL_SECRETS},
}


def make_ca(name: str = "test Local Root CA", days: int = 30) -> str:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
        .public_key(key.public_key()).serial_number(1)
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode()


@pytest_asyncio.fixture(autouse=True)
async def clean_rows(session_factory, fixture_session: AsyncSession):
    yield
    await fixture_session.commit()  # ends the transaction a read left open
    async with session_factory() as session:  # its own: a rollback would expire the shared users
        await session.exec(
            delete(AppSetting).where(AppSetting.key.in_([*cs.ALL_KEYS, instance_arming.SETTING_KEY]))
        )
        await session.commit()


REAL_COUNT = cs.open_bitcoin_payments


@pytest.fixture(autouse=True)
def nothing_open(monkeypatch):
    """Other files leave waiting payments behind in the shared database, and
    each of them would answer a change here with the 409 warning."""
    async def none(session) -> int:
        return 0

    monkeypatch.setattr(cs, "open_bitcoin_payments", none)


@pytest.fixture
def env_btcpay(monkeypatch, tmp_path):
    """Instance A before the move: everything in .env, the CA as a file."""
    ca = tmp_path / "startos-root-ca.pem"
    ca.write_text(make_ca("env CA"))
    monkeypatch.setattr(config.settings, "btcpay_url", "https://env.example.org/")
    monkeypatch.setattr(config.settings, "btcpay_store_id", "EnvStore")
    monkeypatch.setattr(config.settings, "btcpay_api_key", f"{SENTINEL}-env")
    monkeypatch.setattr(config.settings, "btcpay_ca_bundle", str(ca))
    return ca


async def _stored(session: AsyncSession) -> dict[str, str]:
    rows = (await session.exec(select(AppSetting.key, AppSetting.value))).all()
    return {key: value or "" for key, value in rows}


# ── Secrecy ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_secrets_go_in_and_never_come_out(client: AsyncClient, fixture_session, admin_user, caplog):
    headers = auth_headers(admin_user)
    with caplog.at_level(logging.DEBUG):
        answers = [
            await client.put(BTC, headers=headers, json={**FULL_BTC, "ca_pem": make_ca()}),
            await client.put(SOC, headers=headers, json=FULL_SOCIAL),
            await client.get(BTC, headers=headers),
            await client.get(SOC, headers=headers),
            await client.get("/api/v1/settings", headers=headers),
            await client.get("/api/v1/instance", headers=headers),
        ]
    for answer in answers:
        assert answer.status_code == 200, answer.text
        assert SENTINEL not in answer.text
    assert answers[2].json()["api_key_set"] is True and answers[2].json()["configured"] is True
    social = answers[3].json()
    assert all(social[f"{name}_set"] for name in SOCIAL_SECRETS)
    assert social["meta_configured"] and social["x_configured"]
    app_lines = [r.getMessage() for r in caplog.records if r.name.startswith("app.")]
    assert SENTINEL not in "\n".join(app_lines)

    rows = await _stored(fixture_session)
    assert SENTINEL not in "\n".join(rows.values()), "encrypted at rest"
    for group in cs.ITEMS.values():
        for item in group:
            # The suffix is what hides a row from GET /settings and what the
            # sanitiser deletes, so a secret without it is a secret in the open.
            assert item.secret == item.key.endswith("_enc")
    assert decrypt_secret(rows["btcpay_api_key_enc"]) == SENTINEL
    assert SENTINEL not in repr(cs.btcpay()) + repr(cs.social())


def test_the_request_bodies_do_not_print_a_secret():
    from app.api.v1.settings import BtcpaySettingsUpdate, SocialSettingsUpdate

    assert SENTINEL not in repr(BtcpaySettingsUpdate(**FULL_BTC))
    assert SENTINEL not in repr(SocialSettingsUpdate(**FULL_SOCIAL))


@pytest.mark.asyncio
async def test_a_refused_secret_is_not_repeated(client: AsyncClient, admin_user):
    for path, field in ((BTC, "api_key"), (SOC, "facebook_token")):
        r = await client.put(path, headers=auth_headers(admin_user), json={field: f"{SENTINEL} and more"})
        assert r.status_code == 422 and SENTINEL not in r.text and "whitespace" in r.text


# ── Rights ───────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_only_an_admin_of_whatever_company(client: AsyncClient, fern42_user, admin_user, fixture_session):
    """These belong to the installation, not to a company: every admin sees the
    same values whichever company is active, and nobody else sees any."""
    calls = [("GET", BTC, None), ("PUT", BTC, FULL_BTC), ("POST", f"{BTC}/adopt-env", None),
             ("GET", SOC, None), ("PUT", SOC, FULL_SOCIAL), ("POST", f"{SOC}/adopt-env", None)]
    for method, path, body in calls:
        assert (await client.request(method, path, json=body)).status_code == 401
        r = await client.request(method, path, headers=auth_headers(fern42_user), json=body)
        assert r.status_code == 403, f"{method} {path}: {r.text}"
    assert not set(await _stored(fixture_session)) & set(cs.ALL_KEYS)

    assert (await client.put(BTC, headers=auth_headers(admin_user), json=FULL_BTC)).status_code == 200
    listed = await client.get("/api/v1/settings", headers=auth_headers(fern42_user))
    assert "btcpay_" not in listed.text and "pay.example.org" not in listed.text


@pytest.mark.asyncio
async def test_the_generic_writer_is_not_a_way_around(client: AsyncClient, admin_user):
    for key in cs.ALL_KEYS:
        r = await client.put(f"/api/v1/settings/{key}", headers=auth_headers(admin_user), json={"value": "x"})
        assert r.status_code == 400, key


# ── .env as the fallback ─────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_env_keeps_working_until_a_field_is_entered(client: AsyncClient, admin_user, env_btcpay):
    before = cs.btcpay()
    assert before.configured and before.url == "https://env.example.org"
    shown = (await client.get(BTC, headers=auth_headers(admin_user))).json()
    assert shown["from_env"] == ["url", "store_id", "api_key", "ca_pem"]
    assert "env CA" in shown["ca_subject"]

    r = await client.put(BTC, headers=auth_headers(admin_user), json={"url": "https://env.example.org:50229"})
    assert r.json()["from_env"] == ["store_id", "api_key", "ca_pem"]
    now = cs.btcpay()
    assert now.url.endswith(":50229") and now.api_key == f"{SENTINEL}-env" and now.ca_path == str(env_btcpay)


@pytest.mark.asyncio
async def test_removed_beats_the_env(client: AsyncClient, admin_user, env_btcpay):
    r = await client.put(BTC, headers=auth_headers(admin_user), json={"api_key": ""})
    assert r.status_code == 200 and r.json()["api_key_set"] is False
    assert not cs.btcpay().configured
    assert "not set up" in pos_bitcoin.configuration_problem()
    await cs.refresh()  # and it stays removed after the next reload
    assert not cs.btcpay().configured


@pytest.mark.asyncio
async def test_adopting_the_env_changes_nothing_but_where_it_lives(
    client: AsyncClient, admin_user, fixture_session, env_btcpay, monkeypatch
):
    before = cs.btcpay()
    r = await client.post(f"{BTC}/adopt-env", headers=auth_headers(admin_user))
    assert r.status_code == 200, r.text
    assert SENTINEL not in r.text and r.json()["from_env"] == []
    assert instance_arming.armed("btcpay"), "same server, same key: nothing to test again"
    # The lines and the file can go now.
    for item in cs.ITEMS[cs.BTCPAY]:
        monkeypatch.setattr(config.settings, item.env, "")
    env_btcpay.unlink()
    after = cs.btcpay()
    assert (after.url, after.store_id, after.api_key) == (before.url, before.store_id, before.api_key)
    assert "BEGIN CERTIFICATE" in after.ca_pem and btcpay.tls_context()
    assert SENTINEL not in "\n".join((await _stored(fixture_session)).values())
    again = await client.post(f"{BTC}/adopt-env", headers=auth_headers(admin_user))
    assert again.status_code == 409


@pytest.mark.asyncio
async def test_adopting_leaves_what_was_entered_alone(client: AsyncClient, admin_user, monkeypatch):
    monkeypatch.setattr(config.settings, "content_facebook_page_id", "111")
    monkeypatch.setattr(config.settings, "content_facebook_token", f"{SENTINEL}-env")
    monkeypatch.setattr(config.settings, "content_x_user_id", "222")
    headers = auth_headers(admin_user)
    await client.put(SOC, headers=headers, json={"facebook_page_id": "999", "x_user_id": ""})
    r = await client.post(f"{SOC}/adopt-env", headers=headers)
    assert r.status_code == 200 and SENTINEL not in r.text
    assert cs.social().facebook_page_id == "999" and cs.social().facebook_token == f"{SENTINEL}-env"
    assert cs.social().x_user_id == "", "removed stays removed"


@pytest.mark.asyncio
async def test_adopting_a_missing_ca_file_says_so_and_moves_nothing(
    client: AsyncClient, admin_user, fixture_session, env_btcpay
):
    env_btcpay.unlink()
    assert "not found" in pos_bitcoin.configuration_problem(), "a fault, as it always was"
    r = await client.post(f"{BTC}/adopt-env", headers=auth_headers(admin_user))
    assert r.status_code == 422 and "Paste the certificate" in r.text
    assert not set(await _stored(fixture_session)) & set(cs.ALL_KEYS)


@pytest.mark.asyncio
async def test_an_unreadable_secret_is_reported_and_env_does_not_step_in(
    client: AsyncClient, admin_user, env_btcpay
):
    cs.set_rows({"btcpay_api_key_enc": "gAAAA-from-another-machine"})
    shown = (await client.get(BTC, headers=auth_headers(admin_user))).json()
    assert shown["undecryptable"] == ["api_key"] and not shown["api_key_set"] and not shown["configured"]


def test_before_the_first_load_nothing_is_configured(env_btcpay):
    cs.set_rows(None)
    assert not cs.btcpay().configured and not cs.social().configured


def test_startup_and_the_loop_load_the_rows():
    """The suite never runs the lifespan, so its wiring is asserted by name: a
    forgotten line is Bitcoin and social switched off after every restart."""
    import inspect

    from app import main
    from app.core import instance

    assert "await connection_settings.refresh()" in inspect.getsource(main.lifespan)
    assert "await connection_settings.refresh()" in inspect.getsource(instance.modules_refresh_loop)


# ── The certificate ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_pasted_ca_is_the_only_one_trusted(client: AsyncClient, admin_user):
    ca = make_ca("my own CA").replace("\n", "\r\n")  # pasted from Windows
    r = await client.put(BTC, headers=auth_headers(admin_user), json={**FULL_BTC, "ca_pem": ca})
    assert r.status_code == 200, r.text
    assert r.json()["ca_subject"] == "CN=my own CA" and r.json()["ca_expires_at"]
    context = btcpay.tls_context()
    assert context.verify_mode.name == "CERT_REQUIRED" and context.check_hostname
    assert [dict(x[0] for x in c["subject"])["commonName"] for c in context.get_ca_certs()] == ["my own CA"]


@pytest.mark.asyncio
async def test_no_ca_means_the_public_authorities_never_unverified(client: AsyncClient, admin_user, monkeypatch):
    # The compose file names this path on every installation, file or no file.
    monkeypatch.setattr(config.settings, "btcpay_ca_bundle", "/run/bf2/certs/not-there.pem")
    r = await client.put(BTC, headers=auth_headers(admin_user), json=FULL_BTC)
    body = r.json()
    assert body["configured"] and not body["ca_set"] and body["problem"] is None and body["from_env"] == []
    context = btcpay.tls_context()
    assert context.verify_mode.name == "CERT_REQUIRED" and context.check_hostname
    assert len(context.get_ca_certs()) > 20


@pytest.mark.asyncio
async def test_a_key_pasted_as_certificate_is_refused(client: AsyncClient, admin_user):
    kind = "PRIVATE KEY"  # not in one piece: the extract gate refuses anything shaped like a key
    pasted = f"-----BEGIN {kind}-----\n{SENTINEL}\n-----END {kind}-----"
    for bad in (pasted, make_ca() + pasted, "not a certificate"):
        r = await client.put(BTC, headers=auth_headers(admin_user), json={"ca_pem": bad})
        assert r.status_code == 422 and SENTINEL not in r.text


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "http://pay.example.org", "pay.example.org", "https://user:pw@pay.example.org",
    "https://pay.example.org/?a=b", "https://", "ftp://pay.example.org",
])
async def test_only_a_plain_https_address(client: AsyncClient, admin_user, url):
    r = await client.put(BTC, headers=auth_headers(admin_user), json={"url": url})
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_a_refused_field_leaves_every_other_field_alone(client: AsyncClient, admin_user, fixture_session):
    r = await client.put(BTC, headers=auth_headers(admin_user), json={**FULL_BTC, "store_id": "has space"})
    assert r.status_code == 422
    assert not set(await _stored(fixture_session)) & set(cs.ALL_KEYS)
    assert instance_arming.armed("btcpay")


@pytest.mark.asyncio
async def test_an_untouched_installation_shows_nothing(client: AsyncClient, admin_user, monkeypatch):
    """Instance B: compose sets the CA path, there is no file and nothing else."""
    monkeypatch.setattr(config.settings, "btcpay_ca_bundle", "/run/bf2/certs/not-there.pem")
    body = (await client.get(BTC, headers=auth_headers(admin_user))).json()
    assert body == {
        "url": "", "store_id": "", "api_key_set": False, "ca_set": False, "ca_subject": None,
        "ca_expires_at": None, "configured": False, "armed": True, "problem": None,
        "from_env": [], "undecryptable": [], "open_payments": body["open_payments"],
    }


# ── Arming ───────────────────────────────────────────────────────────────────

@pytest_asyncio.fixture
async def armed_in_the_database(fixture_session, admin_user):
    """The suite arms the cache only; `disarm` works from the row."""
    state = instance_arming.get_state()
    await instance_arming._save(fixture_session, state, admin_user.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"url": "https://other.example.org"}, {"store_id": "StoreTwo"}, {"api_key": "another-key"},
    {"ca_pem": make_ca()}, {"api_key": ""},
])
async def test_a_changed_btcpay_has_to_be_tested_again(
    client: AsyncClient, admin_user, change, env_btcpay, armed_in_the_database, monkeypatch
):
    monkeypatch.setattr(config.settings, "arming_enforce", True)
    assert instance_arming.armed("btcpay")
    r = await client.put(BTC, headers=auth_headers(admin_user), json=change)
    assert r.status_code == 200 and r.json()["armed"] is False
    assert not instance_arming.armed("btcpay")
    assert pos_bitcoin.configuration_problem()
    assert instance_arming.armed("social") and instance_arming.armed("mail"), "only this channel"


@pytest.mark.asyncio
async def test_saving_the_same_values_keeps_it_armed(
    client: AsyncClient, admin_user, env_btcpay, armed_in_the_database
):
    r = await client.put(BTC, headers=auth_headers(admin_user), json={
        "url": "https://env.example.org/", "store_id": "EnvStore",
        "api_key": f"{SENTINEL}-env", "ca_pem": env_btcpay.read_text(),
    })
    assert r.status_code == 200 and r.json()["armed"] is True


@pytest.mark.asyncio
async def test_social_keeps_its_arming(client: AsyncClient, admin_user, armed_in_the_database):
    await client.put(SOC, headers=auth_headers(admin_user), json=FULL_SOCIAL)
    assert instance_arming.armed("social")


@pytest.mark.asyncio
async def test_an_unarmed_channel_still_refuses_what_settings_holds(client: AsyncClient, admin_user, monkeypatch):
    await client.put(BTC, headers=auth_headers(admin_user), json=FULL_BTC)
    monkeypatch.setattr(config.settings, "arming_enforce", True)
    instance_arming.set_state(None)
    assert "not armed" in pos_bitcoin.configuration_problem()
    with pytest.raises(instance_arming.InstanceNotArmed):
        await btcpay.get_invoice("INV1")


@pytest.mark.asyncio
async def test_the_channels_read_as_configured_from_settings(client: AsyncClient, admin_user, fixture_session):
    channels = await arming_probes.configured_channels(fixture_session)
    assert not (channels["btcpay"] or channels["boltcard"] or channels["social"])
    await client.put(BTC, headers=auth_headers(admin_user), json=FULL_BTC)
    await client.put(SOC, headers=auth_headers(admin_user), json=FULL_SOCIAL)
    channels = await arming_probes.configured_channels(fixture_session)
    assert channels["btcpay"] and channels["boltcard"] and channels["social"] and boltcard.configured()


# ── What actually leaves the process ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_btcpay_is_called_with_what_settings_holds(client: AsyncClient, admin_user, monkeypatch, env_btcpay):
    import httpx

    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"permissions": []})

    await client.put(BTC, headers=auth_headers(admin_user), json=FULL_BTC)
    monkeypatch.setattr(btcpay, "_transport", httpx.MockTransport(answer))
    monkeypatch.setattr(config.settings, "arming_enforce", False)
    await btcpay.check_key()
    assert str(seen[0].url).startswith("https://pay.example.org:50228/")
    assert seen[0].headers["authorization"] == f"token {SENTINEL}"


@pytest.mark.asyncio
async def test_social_is_called_with_what_settings_holds(client: AsyncClient, admin_user, monkeypatch):
    import httpx

    seen: list[tuple] = []

    async def fake_http(method, url, *, params=None, headers=None, **kwargs):
        seen.append((url, params or {}, headers or {}))
        return httpx.Response(200, json={"access_token": "page-token", "data": []})

    monkeypatch.setattr(content_import, "_http", fake_http)
    await client.put(SOC, headers=auth_headers(admin_user), json=FULL_SOCIAL)
    assert await content_import.fetch_facebook() == [] and await content_import.fetch_instagram() == []
    assert await content_import.fetch_x() == []
    assert seen[0][0].endswith("/100200300") and seen[0][1]["access_token"] == FULL_SOCIAL["facebook_token"]
    assert "/17841400000000000/media" in seen[2][0]
    assert "/1234567890/tweets" in seen[3][0]
    assert f'oauth_consumer_key="{FULL_SOCIAL["x_api_key"]}"' in seen[3][2]["Authorization"]


# ── Open payments ────────────────────────────────────────────────────────────

@pytest_asyncio.fixture
async def one_open_payment(fixture_session: AsyncSession, monkeypatch):
    async def one(session) -> int:
        return 1

    monkeypatch.setattr(cs, "open_bitcoin_payments", one)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"api_key": ""}, {"url": ""}, {"store_id": ""}, {"store_id": "StoreTwo"}])
async def test_losing_sight_of_open_payments_asks_first(
    client: AsyncClient, admin_user, env_btcpay, one_open_payment, change
):
    headers = auth_headers(admin_user)
    r = await client.put(BTC, headers=headers, json=change)
    assert r.status_code == 409 and r.json()["detail"]["open_payments"] == 1
    assert "1 Bitcoin payment is still open" in r.json()["detail"]["message"]
    assert cs.btcpay().store_id == "EnvStore" and cs.btcpay().configured and instance_arming.armed("btcpay")
    r = await client.put(BTC, headers=headers, json={**change, "confirm_open_payments": True})
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"url": "https://env.example.org:50229"}, {"api_key": "renewed"}])
async def test_the_same_store_can_still_be_asked(
    client: AsyncClient, admin_user, env_btcpay, one_open_payment, change
):
    assert (await client.put(BTC, headers=auth_headers(admin_user), json=change)).status_code == 200


@pytest.mark.asyncio
async def test_the_count_reads_real_rows(
    client: AsyncClient, fern42_user, admin_user, btcpay_fake, session_factory, monkeypatch  # noqa: F811
):
    """Measured on a real sale: open while it waits, no longer once it is paid."""
    monkeypatch.setattr(cs, "open_bitcoin_payments", REAL_COUNT)

    async def count() -> int:
        async with session_factory() as session:
            return await cs.open_bitcoin_payments(session)

    base = await count()
    sale = await _sell_btc(client, auth_headers(fern42_user), "Cred count")
    assert await count() == base + 1
    shown = await client.get(BTC, headers=auth_headers(admin_user))
    assert shown.json()["open_payments"] == base + 1
    btcpay_fake.set(sale["payment_reference"], "Settled", payments=("Settled",))
    async with session_factory() as session:
        await pos_bitcoin.refresh(session, sale["id"], force=True)
    assert await count() == base
