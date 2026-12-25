"""SAFE-1b — outward action only where THIS machine was armed.

T1–T9 from the SAFE-1a test plan (docs/SESSION-OUTCOMES.md → "Session
SAFE-1a"), plus observe mode vs. enforce mode, the fixture that arms the suite
(E5), and the generic settings writer that must not become a back door.

The suite as a whole runs ARMED (`conftest.test_instance_is_armed`). Every test
here that is about the gate takes that away again: `elsewhere` arms every
channel for ANOTHER machine — which is exactly what a snapshot restored on a
drill box looks like.

⚠️ The per-module seams (`ai_client._post`, `company_website._http`,
`content_import._http`, `content_assets.fetch`) are replaced by conftest for
every test, so a gate inside them would be invisible here. The ORIGINALS are
captured at import time — module import happens before any fixture — and
called with `outbound_http._transport` set to a counting MockTransport. No
request leaves the process either way.
"""
from __future__ import annotations

import ast
import json
import logging
import os
import re
import shutil
import smtplib
import subprocess
from pathlib import Path

import httpx
import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from httpx import AsyncClient
from sqlmodel import delete

from app.core import config
from app.core.instance import current_instance_hash, instance_hash_of
from app.models.app_setting import AppSetting
from app.services import (
    ai_client,
    company_website,
    content_assets,
    content_import,
    external_calendars,
    ical_import,
    instance_arming,
    mail_transport,
    outbound_http,
    public_host,
)
from tests.conftest import TEST_MACHINE_ID, auth_headers
from tests.repo_root import find_repo_root

# Captured before conftest's autouse fixtures replace them (see docstring).
ORIG_AI_POST = ai_client._post
ORIG_WEBSITE_HTTP = company_website._http
ORIG_CONTENT_HTTP = content_import._http
ORIG_ASSET_FETCH = content_assets.fetch

REPO = find_repo_root()   # also in the dev container, see tests/repo_root.py
BACKEND = REPO / "backend"
OTHER_MACHINE_ID = "fedcba9876543210fedcba9876543210"


# ── Fixtures ─────────────────────────────────────────────────────────────────

def _armed_for(machine_id: str, channels=None) -> dict:
    h = instance_hash_of(machine_id)
    return {
        "channels_in_use": None,
        "channels": {
            key: {"instance_hash": h, "armed_at": "2026-09-01T00:00:00+00:00",
                  "armed_by": "tobias@umberworks.example", "tested_at": "2026-09-01T00:00:00+00:00"}
            for key in (channels or instance_arming.CHANNEL_KEYS)
        },
    }


@pytest.fixture
def elsewhere():
    """Instance A's arming (every channel), running on instance B."""
    instance_arming.set_state(_armed_for(OTHER_MACHINE_ID))
    instance_arming.reset_announcements()


@pytest.fixture
def enforce(monkeypatch):
    monkeypatch.setattr(config.settings, "arming_enforce", True)


@pytest.fixture
def observe(monkeypatch):
    """Explicit, so these tests say the same thing when the suite itself runs
    with ARMING_ENFORCE=true (which it must survive — E5)."""
    monkeypatch.setattr(config.settings, "arming_enforce", False)


@pytest.fixture
def http_calls(monkeypatch):
    """Every client opened through `outbound_http` answers from here."""
    calls: list[str] = []
    lookups: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        if request.url.path.endswith(".ics"):
            return httpx.Response(200, text="BEGIN:VCALENDAR\nVERSION:2.0\nEND:VCALENDAR\n")
        if "chat/completions" in request.url.path:
            return httpx.Response(200, json={"choices": [{"message": {"content": "hi"}}]})
        return httpx.Response(200, json={}, content=b"{}")

    async def resolve(host, port):
        lookups.append(host)
        return ["93.184.216.34"]

    monkeypatch.setattr(outbound_http, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(public_host, "_resolve", resolve)
    yield calls
    # An unarmed channel must not even look the host up.
    assert bool(lookups) <= bool(calls), f"looked up {lookups} without a call"


class _CountingSocket:
    """Stands in for imaplib.IMAP4_SSL / smtplib.SMTP(_SSL). Counts
    constructions; login fails with a 535-style refusal when `refuse` is set."""

    made: list[tuple] = []
    refuse = False

    def __init__(self, host, port, *args, **kwargs):
        type(self).made.append((type(self).__name__, host, port))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, user, password):
        if type(self).refuse:
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 authentication failed")
        return ("OK", [b"logged in"])

    def select(self, *args, **kwargs):
        return ("OK", [b"1"])

    def starttls(self, **kwargs):
        return None


@pytest.fixture
def fake_sockets(monkeypatch):
    _CountingSocket.made = []
    _CountingSocket.refuse = False
    monkeypatch.setattr(mail_transport.imaplib, "IMAP4_SSL", _CountingSocket)
    monkeypatch.setattr(mail_transport.smtplib, "SMTP_SSL", _CountingSocket)
    monkeypatch.setattr(mail_transport.smtplib, "SMTP", _CountingSocket)
    return _CountingSocket


@pytest.fixture
async def no_arming_row(session_factory):
    async with session_factory() as s:
        await s.exec(delete(AppSetting).where(AppSetting.key == instance_arming.SETTING_KEY))
        await s.commit()
    yield
    async with session_factory() as s:
        await s.exec(delete(AppSetting).where(AppSetting.key == instance_arming.SETTING_KEY))
        await s.commit()


# ── The outward paths, one per bottleneck and HTTP site ──────────────────────

async def _ai_cloud():
    await ORIG_AI_POST("https://api.ppq.ai/v1/chat/completions", {"x": 1}, {}, 5)


async def _ai_local():
    await ORIG_AI_POST("http://10.0.0.6:11434/v1/chat/completions", {"x": 1}, {}, 5)


async def _ai_models():
    await ai_client.list_provider_models("https://api.ppq.ai/v1", "k")


async def _social():
    await ORIG_CONTENT_HTTP("GET", "https://graph.facebook.com/v19.0/me")


async def _website():
    await ORIG_WEBSITE_HTTP("GET", "https://site.bf2-suite.invalid/blog/feed.json")


async def _asset():
    await ORIG_ASSET_FETCH("https://cdn.bf2-suite.invalid/a.png")


async def _calendar():
    await external_calendars.fetch("https://calendar.bf2-suite.invalid/basic.ics")


async def _ical():
    await ical_import.fetch_feed("https://airbnb.bf2-suite.invalid/x.ics")


HTTP_PATHS = {
    "ai_cloud": _ai_cloud,
    "ai_local": _ai_local,
    "ai_models": _ai_models,
    "social": _social,
    "website": _website,
    "asset": _asset,
    "calendar": _calendar,
    "ical": _ical,
}


async def _run(name, monkeypatch):
    fn = HTTP_PATHS[name]
    await fn()


# ── T1 — armed elsewhere → null calls ────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(HTTP_PATHS))
async def test_t1_http_path_makes_no_call_when_armed_for_another_machine(
    name, elsewhere, enforce, http_calls, monkeypatch
):
    with pytest.raises(instance_arming.InstanceNotArmed):
        await _run(name, monkeypatch)
    assert http_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["IMAP", "SMTP", "SMTP_SSL"])
async def test_t1_mail_socket_is_never_opened_when_armed_for_another_machine(
    protocol, elsewhere, enforce, fake_sockets, allow_mail_outbound
):
    with pytest.raises(mail_transport.MailInstanceNotArmed):
        if protocol == "IMAP":
            with mail_transport.imap_connection("imap.bf2-suite.invalid", 993, timeout=5):
                pass
        else:
            port = 465 if protocol == "SMTP_SSL" else 587
            with mail_transport.smtp_connection("smtp.bf2-suite.invalid", port, timeout=5):
                pass
    assert fake_sockets.made == []


def test_t1_mail_refusal_is_both_families():
    """The poll loop's `except MailOutboundDisabled` and the 409 handler both
    have to recognise it — one class, two parents."""
    exc = mail_transport.MailInstanceNotArmed("ctx")
    assert isinstance(exc, mail_transport.MailOutboundDisabled)
    assert isinstance(exc, instance_arming.InstanceNotArmed)
    assert not isinstance(exc, (OSError, smtplib.SMTPException, httpx.HTTPError))


@pytest.mark.asyncio
@pytest.mark.parametrize("job_id", sorted(instance_arming.JOB_CHANNELS))
async def test_t1_every_scheduled_job_is_skipped_when_unarmed(job_id, elsewhere, enforce):
    ran = []

    async def job():
        ran.append(job_id)
        return "ran"

    result = await instance_arming.gated_job(job_id, job)()
    assert result == {"skipped": "instance not armed"}
    assert ran == []


# ── T2 — armed here → exactly as before ──────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(HTTP_PATHS))
async def test_t2_http_path_calls_exactly_once_when_armed_here(
    name, enforce, http_calls, monkeypatch
):
    await _run(name, monkeypatch)
    assert len(http_calls) == 1


@pytest.mark.asyncio
async def test_t2_mail_socket_opens_when_armed_here(enforce, fake_sockets, allow_mail_outbound):
    with mail_transport.imap_connection("imap.bf2-suite.invalid", 993, timeout=5):
        pass
    with mail_transport.smtp_connection("smtp.bf2-suite.invalid", 465, timeout=5):
        pass
    assert [m[2] for m in fake_sockets.made] == [993, 465]


@pytest.mark.asyncio
async def test_t2_channel_follows_destination_not_task(http_calls, enforce):
    """Armed for ai_local only: Ollama goes through, PPQ does not."""
    instance_arming.set_state(_armed_for(TEST_MACHINE_ID, ["ai_local"]))
    await _ai_local()
    with pytest.raises(instance_arming.InstanceNotArmed):
        await _ai_cloud()
    assert len(http_calls) == 1


@pytest.mark.asyncio
async def test_t2_env_gate_still_applies_when_armed(fake_sockets):
    """AND, not OR (E5): armed does not open a closed env gate."""
    assert not mail_transport.mail_outbound_allowed()
    with pytest.raises(mail_transport.MailOutboundDisabled) as exc:
        with mail_transport.imap_connection("imap.bf2-suite.invalid", 993, timeout=5):
            pass
    assert not isinstance(exc.value, instance_arming.InstanceNotArmed)
    assert fake_sockets.made == []


# ── T3 — a dump from before SAFE-1b: no row at all ───────────────────────────

@pytest.mark.asyncio
async def test_t3_dump_without_arming_row_is_inert_even_in_production(
    no_arming_row, enforce, monkeypatch, http_calls, client: AsyncClient, admin_user
):
    monkeypatch.setattr(config.settings, "environment", "production")
    await instance_arming.refresh()
    assert instance_arming.get_state() == {"channels_in_use": None, "channels": {}}
    assert not any(instance_arming.armed(c) for c in instance_arming.CHANNEL_KEYS)
    with pytest.raises(instance_arming.InstanceNotArmed):
        await _ai_cloud()
    assert http_calls == []

    r = await client.get("/api/v1/instance/banner", headers=auth_headers(admin_user))
    assert r.status_code == 200, r.text
    # The suite's system mail is configured (conftest), so `mail` is the one
    # configured channel and it reads unarmed.
    assert "mail" in r.json()["unarmed_channels"]


# ── T4 — structural: one bottleneck per protocol ─────────────────────────────

ALLOWED_CONSTRUCTORS = {
    # BOT-1b (D199): the assistant reads the ERP's own routes in-process
    # (`httpx.ASGITransport`), with the asking user's token. No socket is opened,
    # so no channel applies; `test_the_assistant_client_never_leaves_the_process`
    # holds that it stays in-process.
    ("httpx", "AsyncClient"): {"app/services/outbound_http.py", "app/services/bot_assistant/pipeline.py"},
    ("httpx", "Client"): {"app/services/outbound_http.py"},
    ("smtplib", "SMTP"): {"app/services/mail_transport.py"},
    ("smtplib", "SMTP_SSL"): {"app/services/mail_transport.py"},
    ("imaplib", "IMAP4"): {"app/services/mail_transport.py"},
    ("imaplib", "IMAP4_SSL"): {"app/services/mail_transport.py"},
}


def test_t4_no_outbound_client_is_constructed_outside_the_bottlenecks():
    """AST, not grep: a docstring that MENTIONS `httpx.AsyncClient(` (brevo.py
    has one) is not a client."""
    offenders = []
    for path in sorted((BACKEND / "app").rglob("*.py")):
        rel = path.relative_to(BACKEND).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                key = (func.value.id, func.attr)
                if key in ALLOWED_CONSTRUCTORS and rel not in ALLOWED_CONSTRUCTORS[key]:
                    offenders.append(f"{rel}:{node.lineno} {key[0]}.{key[1]}(")
            # `from httpx import AsyncClient` would walk straight past the check
            if isinstance(func, ast.Name) and func.id in {"AsyncClient", "IMAP4_SSL", "SMTP_SSL"}:
                offenders.append(f"{rel}:{node.lineno} bare {func.id}(")
    assert offenders == []


# ── T5 — every job has a channel entry ───────────────────────────────────────

def test_t5_every_registered_job_is_in_the_channel_registry():
    from app.main import register_jobs

    scheduler = AsyncIOScheduler()
    register_jobs(scheduler)
    jobs = {job.id: job for job in scheduler.get_jobs()}
    assert set(jobs) == set(instance_arming.JOB_CHANNELS)
    for job in jobs.values():
        assert hasattr(job.func, "__wrapped__"), f"{job.id} is not wrapped by gated_job"
    for channels in instance_arming.JOB_CHANNELS.values():
        assert set(channels) <= set(instance_arming.CHANNEL_KEYS)


def test_t5_an_unknown_job_id_is_refused():
    async def job():
        return None

    with pytest.raises(KeyError):
        instance_arming.gated_job("not_a_job", job)


# ── T6 — H19: .env.prod.example ↔ compose ────────────────────────────────────

#: In `.env.prod.example` but deliberately NOT passed through to the container.
#: SMTP_* and MAIL_AI_* are the FALLBACK of the database configuration (H25):
#: passed through, a sanitised copy would make them live precisely because the
#: sanitiser emptied the database side. SAFE-2 removes them from the example.
NOT_PASSED_DEV_FALLBACK = {
    "SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM_EMAIL",
    "SMTP_FROM_NAME", "SMTP_USE_TLS", "MAIL_AI_BASE_URL", "MAIL_AI_MODEL", "MAIL_AI_API_KEY",
}
#: Dead or legacy lines SAFE-2 deletes. Listed so the test says so, not so they stay.
#: (The nine Session 7 per-company mailbox keys left the example in ID-1, 5a.)
NOT_PASSED_LEGACY = {
    "MAIL_POLL_INTERVAL_MINUTES",
}
#: Set by Compose itself, never by .env: `<project>_backend` etc. (ID-1, 5c).
COMPOSE_BUILTINS = {"COMPOSE_PROJECT_NAME"}


def _example_keys() -> set[str]:
    text = (REPO / ".env.prod.example").read_text(encoding="utf-8")
    return {m.group(1) for m in re.finditer(r"^([A-Z][A-Z0-9_]*)=", text, re.M)}


def _compose_refs() -> dict[str, bool]:
    """Every `${VAR}` in the prod compose file → whether it carries a default."""
    text = (REPO / "docker-compose.prod.yml").read_text(encoding="utf-8")
    refs: dict[str, bool] = {}
    for m in re.finditer(r"\$\{([A-Z][A-Z0-9_]*)(:?[-?+][^}]*)?\}", text):
        has_default = bool(m.group(2)) and m.group(2).lstrip(":").startswith("-")
        refs[m.group(1)] = refs.get(m.group(1), False) or has_default
    return refs


def test_t6_every_example_key_is_passed_through_or_named():
    refs = _compose_refs()
    unaccounted = _example_keys() - set(refs) - NOT_PASSED_DEV_FALLBACK - NOT_PASSED_LEGACY
    assert unaccounted == set()


def test_t6_the_dev_fallback_keys_are_never_passed_through():
    """H25: the day somebody 'fixes' a dead SMTP_HOST by passing it through,
    this goes red."""
    assert NOT_PASSED_DEV_FALLBACK & set(_compose_refs()) == set()


def test_t6_every_compose_reference_is_documented_or_defaulted():
    missing = {k for k, has_default in _compose_refs().items()
               if not has_default and k not in _example_keys()
               and k not in COMPOSE_BUILTINS}
    assert missing == set()


def test_t6_arming_enforce_and_environment_reach_the_container():
    """H16 + H19: both are `${…:-default}`, not a literal and not absent."""
    text = (REPO / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert re.search(r"^\s+ENVIRONMENT: \$\{ENVIRONMENT:-production\}\s*$", text, re.M)
    assert re.search(r"^\s+ARMING_ENFORCE: \$\{ARMING_ENFORCE:-false\}\s*$", text, re.M)
    assert re.search(r"/etc/machine-id:/run/bf2/machine-id:ro", text)
    dev = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    assert re.search(r"/etc/machine-id:/run/bf2/machine-id:ro", dev)
    assert re.search(r"ARMING_ENFORCE: \$\{ARMING_ENFORCE:-false\}", dev)


# ── T7 — no identity → unarmed ───────────────────────────────────────────────

@pytest.mark.parametrize("case", ["missing", "empty", "directory", "whitespace"])
def test_t7_no_machine_id_means_unarmed_everywhere(case, tmp_path, monkeypatch):
    (tmp_path / "t7").mkdir()
    path = tmp_path / "t7" / "machine-id"
    if case == "empty":
        path.write_text("")
    elif case == "directory":
        path.mkdir()  # what Docker makes of a missing bind source
    elif case == "whitespace":
        path.write_text(" \n\t\n")
    monkeypatch.setattr(config.settings, "instance_machine_id_path", str(path))
    # A state armed for "None" must not match a missing identity either.
    instance_arming.set_state({"channels_in_use": None, "channels": {
        c: {"instance_hash": None} for c in instance_arming.CHANNEL_KEYS}})
    assert current_instance_hash() is None
    assert not any(instance_arming.armed(c) for c in instance_arming.CHANNEL_KEYS)


def test_t7_the_hash_is_the_documented_formula_and_bash_agrees(tmp_path):
    """instance.py, sanitize-nonprod-db.sh and bf2-arm.sh compute the same
    thing, and only one of them is Python."""
    import hashlib

    expected = hashlib.sha256(f"bf2-instance:{TEST_MACHINE_ID}".encode()).hexdigest()
    assert instance_hash_of(TEST_MACHINE_ID + "\n") == expected
    if shutil.which("sha256sum") is None:
        pytest.skip("sha256sum not available")
    f = tmp_path / "mid"
    f.write_text(TEST_MACHINE_ID + "\n")
    out = subprocess.run(
        ["bash", "-c", f"source {REPO}/deploy/bf2-instance-hash.sh; bf2_instance_hash {f}"],
        capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == expected


# ── T8 — sanitize gate: DB-only, refuses on the armed machine ────────────────

SANITIZE_DB = "brightfuture_sanitize_t8"


def _db_url():
    from sqlalchemy.engine import make_url

    return make_url(os.getenv(
        "TEST_DATABASE_URL",
        "postgresql+asyncpg://bf2:changeme_local@postgres:5432/brightfuture_test",
    ))


@pytest.fixture
async def sanitize_db():
    """A throw-away database with the full schema — the sanitiser really
    deletes, and the suite's own database is shared by every other test."""
    if shutil.which("psql") is None:
        pytest.skip("psql not available")
    import asyncpg
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlmodel import SQLModel

    import app.models  # noqa: F401 - registers every table on the metadata

    url = _db_url()
    try:
        admin = await asyncpg.connect(
            host=url.host, port=url.port or 5432, user=url.username,
            password=url.password, database=url.database,
        )
    except Exception as exc:  # pragma: no cover - environment
        pytest.skip(f"cannot connect for CREATE DATABASE: {exc}")
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{SANITIZE_DB}"')
        await admin.execute(f'CREATE DATABASE "{SANITIZE_DB}"')
    except Exception as exc:  # pragma: no cover - environment
        await admin.close()
        pytest.skip(f"no CREATE DATABASE right: {exc}")
    engine = create_async_engine(url.set(database=SANITIZE_DB))
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    try:
        yield engine
    finally:
        await engine.dispose()
        await admin.execute(f'DROP DATABASE IF EXISTS "{SANITIZE_DB}"')
        await admin.close()


@pytest.fixture
def sanitize_script() -> str:
    """The operator's sanitiser; the shipped extract does not contain it."""
    script = REPO / "scripts/sanitize-nonprod-db.sh"
    if not script.is_file():
        pytest.skip("scripts/sanitize-nonprod-db.sh is not in this tree")
    return str(script)


@pytest.fixture
def sanitize_env(tmp_path):
    """A fake `docker` that routes `docker exec -i bf2_postgres psql …` to the
    local server and refuses every other container — in particular
    `bf2_backend`, which the new gate must not need."""
    url = _db_url()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "docker.log"
    (bindir / "docker").write_text(
        "#!/usr/bin/env bash\n"
        f"echo \"$*\" >> {log}\n"
        "[ \"$1\" = exec ] || exit 1; shift; [ \"$1\" = -i ] && shift\n"
        "c=\"$1\"; shift\n"
        "[ \"$c\" = bf2_postgres ] || { echo \"no such container: $c\" >&2; exit 1; }\n"
        "[ \"$1\" = psql ] || exit 1; shift\n"
        f"PGPASSWORD='{url.password or ''}' exec psql -h {url.host} -p {url.port or 5432} \"$@\"\n"
    )
    (bindir / "docker").chmod(0o755)
    mid = tmp_path / "machine-id"
    mid.write_text(TEST_MACHINE_ID + "\n")
    env = dict(
        os.environ, PATH=f"{bindir}:{os.environ['PATH']}", BF2_MACHINE_ID_PATH=str(mid),
        BF2_DB_NAME=SANITIZE_DB, BF2_DB_USER=url.username,
    )
    return env, mid, log


def _sanitize(env, script: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", script],
        capture_output=True, text=True, env=env,
    )


async def _write_row(session_factory, state: dict | None):
    async with session_factory() as s:
        await s.exec(delete(AppSetting).where(AppSetting.key == instance_arming.SETTING_KEY))
        if state is not None:
            s.add(AppSetting(key=instance_arming.SETTING_KEY, value=json.dumps(state)))
        await s.commit()


async def _seed(engine, arming: dict | None) -> None:
    from sqlalchemy import text

    async with engine.begin() as conn:
        if arming is not None:
            await conn.execute(
                text("INSERT INTO app_settings (key, value, updated_at) VALUES (:k, :v, now())"),
                {"k": instance_arming.SETTING_KEY, "v": json.dumps(arming)},
            )
        await conn.execute(text(
            "INSERT INTO app_settings (key, value, updated_at) "
            "VALUES ('google_cal_ics_url', 'https://calendar.bf2-suite.invalid/private/x.ics', now())"
        ))
        await conn.execute(text(
            "INSERT INTO external_calendars (name, color, active, url_enc, created_at, updated_at) "
            "VALUES ('Team', 'violet', true, 'cipher', now(), now())"
        ))


async def _count(engine, sql: str) -> int:
    from sqlalchemy import text

    async with engine.connect() as conn:
        return (await conn.execute(text(sql))).scalar_one()


@pytest.mark.asyncio
async def test_t8_sanitize_refuses_on_the_machine_it_is_armed_for(sanitize_script, sanitize_db, sanitize_env):
    env, _, log = sanitize_env
    await _seed(sanitize_db, _armed_for(TEST_MACHINE_ID, ["feeds"]))
    r = _sanitize(env, sanitize_script)
    assert r.returncode != 0
    assert "armed for THIS machine" in r.stderr
    assert await _count(sanitize_db, "SELECT count(*) FROM app_settings WHERE key='google_cal_ics_url'") == 1
    assert "bf2_backend" not in log.read_text()


@pytest.mark.asyncio
async def test_t8_sanitize_runs_on_a_copy_armed_elsewhere_without_a_backend(
    sanitize_script, sanitize_db, sanitize_env
):
    env, _, log = sanitize_env
    await _seed(sanitize_db, _armed_for(OTHER_MACHINE_ID))
    r = _sanitize(env, sanitize_script)
    assert r.returncode == 0, r.stderr
    assert "not armed for this machine" in r.stdout
    # H27 swept too, and its successor.
    assert await _count(sanitize_db, "SELECT count(*) FROM app_settings WHERE key='google_cal_ics_url'") == 0
    assert await _count(sanitize_db, "SELECT count(*) FROM external_calendars WHERE active OR url_enc <> ''") == 0
    assert "calendars with an address: 0" in r.stdout
    assert "bf2_backend" not in log.read_text()


@pytest.mark.asyncio
async def test_t8_sanitize_runs_on_a_dump_from_before_the_calendar_table(sanitize_script, sanitize_db, sanitize_env):
    from sqlalchemy import text

    env, _, _ = sanitize_env
    await _seed(sanitize_db, _armed_for(OTHER_MACHINE_ID))
    async with sanitize_db.begin() as conn:
        await conn.execute(text("DROP TABLE external_calendars"))
    r = _sanitize(env, sanitize_script)
    assert r.returncode == 0, r.stderr
    assert await _count(sanitize_db, "SELECT count(*) FROM app_settings WHERE key='google_cal_ics_url'") == 0


@pytest.mark.asyncio
async def test_t8_a_never_armed_database_needs_it_said_out_loud(sanitize_script, sanitize_db, sanitize_env):
    """Until SAFE-1c the LIVE box is unarmed too, so "not armed for this
    machine" alone would let the sanitiser wipe production. A database with no
    arming at all needs BF2_SANITIZE_NEVER_ARMED=yes."""
    env, _, _ = sanitize_env
    await _seed(sanitize_db, None)
    r = _sanitize(env, sanitize_script)
    assert r.returncode != 0
    assert "never armed" in r.stderr
    assert await _count(sanitize_db, "SELECT count(*) FROM app_settings WHERE key='google_cal_ics_url'") == 1

    r = _sanitize(dict(env, BF2_SANITIZE_NEVER_ARMED="yes"), sanitize_script)
    assert r.returncode == 0, r.stderr
    assert await _count(sanitize_db, "SELECT count(*) FROM app_settings WHERE key='google_cal_ics_url'") == 0


@pytest.mark.asyncio
async def test_t8_sanitize_refuses_without_a_readable_machine_id(sanitize_script, sanitize_db, sanitize_env):
    env, mid, _ = sanitize_env
    await _seed(sanitize_db, None)
    mid.unlink()
    r = _sanitize(env, sanitize_script)
    assert r.returncode != 0
    assert "machine-id" in r.stderr
    assert await _count(sanitize_db, "SELECT count(*) FROM app_settings WHERE key='google_cal_ics_url'") == 1


@pytest.mark.asyncio
async def test_t8_sanitize_refuses_on_a_damaged_arming_row(sanitize_script, sanitize_db, sanitize_env):
    from sqlalchemy import text

    env, _, _ = sanitize_env
    async with sanitize_db.begin() as conn:
        await conn.execute(text(
            "INSERT INTO app_settings (key, value, updated_at) VALUES ('instance_arming', '{', now())"
        ))
    r = _sanitize(env, sanitize_script)
    assert r.returncode != 0
    assert "instance_arming" in r.stderr


def _arm_script(env, *args) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(REPO / "deploy/bf2-arm.sh"), *args], capture_output=True, text=True, env=env,
    )


@pytest.mark.asyncio
async def test_bf2_arm_reads_and_disarms_without_a_backend(sanitize_db, sanitize_env):
    env, _, log = sanitize_env
    await _seed(sanitize_db, _armed_for(TEST_MACHINE_ID, ["mail", "feeds"]))
    r = _arm_script(env, "--status")
    assert r.returncode == 0, r.stderr
    assert re.search(r"^\s+mail\s+armed$", r.stdout, re.M)
    assert re.search(r"^\s+social\s+unarmed$", r.stdout, re.M)

    assert _arm_script(env, "--disarm", "mail").returncode == 0
    r = _arm_script(env, "--status")
    assert re.search(r"^\s+mail\s+unarmed$", r.stdout, re.M)
    assert re.search(r"^\s+feeds\s+armed$", r.stdout, re.M)

    assert _arm_script(env, "--disarm", "all").returncode == 0
    assert "armed" not in _arm_script(env, "--status").stdout.replace("unarmed", "")
    assert "bf2_backend" not in log.read_text()


@pytest.mark.asyncio
async def test_bf2_arm_has_no_way_to_arm(sanitize_db, sanitize_env):
    """E3: a script that arms ends up in a how-to that gets followed on the
    drill box."""
    env, _, _ = sanitize_env
    await _seed(sanitize_db, None)
    for args in (["--arm", "mail"], ["--disarm", "mial"], []):
        assert _arm_script(env, *args).returncode == 1
    assert await _count(sanitize_db, "SELECT count(*) FROM app_settings WHERE key='instance_arming'") == 0
    assert not re.search(r"^\s*--arm\)", (REPO / "deploy/bf2-arm.sh").read_text(), re.M)


# ── T9 — Test & arm: one attempt, no retry, stays unarmed ────────────────────

@pytest.mark.asyncio
async def test_t9_test_and_arm_with_a_wrong_password_stays_unarmed_after_one_attempt(
    client: AsyncClient, admin_user, sending_account, fake_sockets, allow_mail_outbound,
    no_arming_row, monkeypatch,
):
    from app.services import system_email

    monkeypatch.setattr(system_email, "_auth_breaker", system_email._AuthBreaker())
    fake_sockets.refuse = True
    instance_arming.set_state(None)
    confirm = current_instance_hash()[:8]

    r = await client.post("/api/v1/instance/mail/arm", json={"confirm": confirm},
                          headers=auth_headers(admin_user))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["armed"] is False
    targets = [a["target"] for a in body["attempts"]]
    # Exactly one connection per stored credential set, and each failed.
    assert len(fake_sockets.made) == len(targets) == len(set(targets))
    assert all(not a["ok"] for a in body["attempts"])
    assert not instance_arming.armed("mail")


@pytest.mark.asyncio
async def test_t9_test_and_arm_that_succeeds_writes_this_machine(
    client: AsyncClient, admin_user, sending_account, fake_sockets, allow_mail_outbound,
    no_arming_row, monkeypatch,
):
    from app.services import system_email

    monkeypatch.setattr(system_email, "_auth_breaker", system_email._AuthBreaker())
    instance_arming.set_state(None)
    current = current_instance_hash()
    r = await client.post("/api/v1/instance/mail/arm", json={"confirm": current[:8].upper()},
                          headers=auth_headers(admin_user))
    assert r.status_code == 200, r.text
    assert r.json()["armed"] is True
    mail = next(c for c in r.json()["instance"]["channels"] if c["key"] == "mail")
    assert mail["status"] == "armed"
    assert mail["armed_for_hash"] == current
    assert mail["armed_by"] == admin_user.email
    assert instance_arming.armed("mail")


@pytest.mark.asyncio
async def test_t9_wrong_confirmation_does_not_even_test(
    client: AsyncClient, admin_user, fake_sockets, allow_mail_outbound, no_arming_row,
):
    r = await client.post("/api/v1/instance/mail/arm", json={"confirm": "00000000"},
                          headers=auth_headers(admin_user))
    assert r.status_code == 422
    assert fake_sockets.made == []


@pytest.mark.asyncio
async def test_t9_no_identity_cannot_arm(
    client: AsyncClient, admin_user, fake_sockets, monkeypatch, tmp_path, no_arming_row,
):
    monkeypatch.setattr(config.settings, "instance_machine_id_path", str(tmp_path / "nope"))
    r = await client.post("/api/v1/instance/mail/arm", json={"confirm": "anything"},
                          headers=auth_headers(admin_user))
    assert r.status_code == 409
    assert fake_sockets.made == []


@pytest.mark.asyncio
async def test_t9_a_channel_with_nothing_configured_has_nothing_to_arm(
    client: AsyncClient, admin_user, http_calls, no_arming_row,
):
    r = await client.post("/api/v1/instance/website/arm",
                          json={"confirm": current_instance_hash()[:8]},
                          headers=auth_headers(admin_user))
    assert r.status_code == 409
    assert http_calls == []


# ── Modes ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_observe_mode_lets_everything_through_and_logs_once_per_channel(observe, 
    elsewhere, http_calls, caplog
):
    with caplog.at_level(logging.WARNING, logger="app.services.instance_arming"):
        await _ai_cloud()
        await _ai_cloud()
        await _calendar()
    assert len(http_calls) == 3
    lines = [r.getMessage() for r in caplog.records]
    assert sum(line.startswith("WOULD BLOCK ai_cloud") for line in lines) == 1
    assert sum(line.startswith("WOULD BLOCK feeds") for line in lines) == 1


@pytest.mark.asyncio
async def test_observe_mode_jobs_run_and_do_not_log_for_their_channel(observe, elsewhere, caplog):
    """A job ticks whether or not its channel is configured. Logging at the job
    level gave `WOULD BLOCK brevo` on a box with no Brevo key — a channel that
    can never be armed — so the SAFE-1c tor "zero WOULD BLOCK" was unreachable.
    Only the real connection attempt may log."""
    ran = []

    async def job():
        ran.append(1)

    with caplog.at_level(logging.WARNING, logger="app.services.instance_arming"):
        await instance_arming.gated_job("content_pull", job)()
    assert ran == [1]
    assert not any("WOULD BLOCK" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_enforce_mode_blocks_and_says_so(elsewhere, enforce, http_calls, caplog):
    with caplog.at_level(logging.WARNING, logger="app.services.instance_arming"):
        with pytest.raises(instance_arming.InstanceNotArmed):
            await _ai_cloud()
    assert http_calls == []
    assert any(r.getMessage().startswith("BLOCKED ai_cloud") for r in caplog.records)


@pytest.mark.asyncio
async def test_enforce_mode_answers_requests_with_409(
    elsewhere, enforce, client: AsyncClient, admin_user
):
    r = await client.post("/api/v1/settings/system-email/test", json={},
                          headers=auth_headers(admin_user))
    assert r.status_code == 409
    assert "not armed for mail" in r.json()["detail"]


@pytest.mark.asyncio
async def test_observe_mode_does_not_409(observe, elsewhere, client: AsyncClient, admin_user):
    # The request goes through the dependency and reaches the patched sender.
    r = await client.post("/api/v1/settings/system-email/test", json={},
                          headers=auth_headers(admin_user))
    assert r.status_code != 409


def test_startup_announces_every_configured_unarmed_channel(observe, elsewhere, caplog):
    configured = {c: True for c in instance_arming.CHANNEL_KEYS}
    configured["website"] = False
    with caplog.at_level(logging.WARNING, logger="app.services.instance_arming"):
        instance_arming.announce_startup(configured)
    lines = [r.getMessage() for r in caplog.records]
    for channel in instance_arming.CHANNEL_KEYS:
        hit = any(line.startswith(f"WOULD BLOCK {channel} ") for line in lines)
        assert hit is (channel != "website"), channel


def test_the_suite_itself_runs_armed():
    """E5: conftest arms the test instance. If this goes red, SAFE-1c's switch
    would turn the whole suite red for a reason none of it is about."""
    assert all(instance_arming.armed(c) for c in instance_arming.CHANNEL_KEYS)


def test_channels_in_use_excludes_a_channel_even_when_its_hash_matches():
    state = _armed_for(TEST_MACHINE_ID)
    state["channels_in_use"] = ["mail"]
    instance_arming.set_state(state)
    assert instance_arming.armed("mail")
    assert not instance_arming.armed("website")


def test_a_damaged_row_arms_nothing():
    for value in ("{", "[]", '"x"', json.dumps({"channels": ["mail"]})):
        assert instance_arming.parse(value) == {"channels_in_use": None, "channels": {}}


def test_a_typo_in_a_channel_name_is_an_error_not_a_bypass():
    with pytest.raises(ValueError):
        instance_arming.allow("mial", "x")


def test_probe_lifts_only_its_own_channel(elsewhere, enforce):
    with instance_arming.probe("mail"):
        assert instance_arming.allow("mail", "x")
        assert not instance_arming.allow("website", "x")
    assert not instance_arming.allow("mail", "x")


# ── Routes ───────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_instance_status_shows_this_machine_and_every_channel(observe, 
    client: AsyncClient, admin_user, no_arming_row
):
    r = await client.get("/api/v1/instance", headers=auth_headers(admin_user))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["instance_hash"] == instance_hash_of(TEST_MACHINE_ID)
    assert body["enforce"] is False
    assert [c["key"] for c in body["channels"]] == list(instance_arming.CHANNEL_KEYS)


@pytest.mark.asyncio
async def test_instance_routes_are_admin_only_except_the_banner(
    client: AsyncClient, fern42_user
):
    h = auth_headers(fern42_user)
    assert (await client.get("/api/v1/instance", headers=h)).status_code == 403
    assert (await client.post("/api/v1/instance/mail/arm", json={"confirm": "x"},
                              headers=h)).status_code == 403
    assert (await client.post("/api/v1/instance/all/disarm", headers=h)).status_code == 403
    banner = await client.get("/api/v1/instance/banner", headers=h)
    assert banner.status_code == 200
    assert "instance_hash" not in banner.json()


@pytest.mark.asyncio
async def test_disarm_removes_the_arming(
    client: AsyncClient, admin_user, session_factory, no_arming_row
):
    await _write_row(session_factory, _armed_for(TEST_MACHINE_ID))
    r = await client.post("/api/v1/instance/feeds/disarm", headers=auth_headers(admin_user))
    assert r.status_code == 200, r.text
    assert not instance_arming.armed("feeds")
    assert instance_arming.armed("mail")
    r = await client.post("/api/v1/instance/all/disarm", headers=auth_headers(admin_user))
    assert not any(instance_arming.armed(c) for c in instance_arming.CHANNEL_KEYS)


@pytest.mark.asyncio
async def test_unknown_channel_is_404(client: AsyncClient, admin_user):
    r = await client.post("/api/v1/instance/telegram/disarm", headers=auth_headers(admin_user))
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_the_generic_settings_writer_cannot_arm(
    client: AsyncClient, admin_user, no_arming_row
):
    """Without this refusal, any admin could paste the hash the Instance screen
    shows into PUT /settings/instance_arming — arming without test and without
    confirmation."""
    value = json.dumps(_armed_for(TEST_MACHINE_ID))
    r = await client.put("/api/v1/settings/instance_arming", json={"value": value},
                         headers=auth_headers(admin_user))
    assert r.status_code == 400
    listed = await client.get("/api/v1/settings", headers=auth_headers(admin_user))
    assert all(s["key"] != "instance_arming" for s in listed.json())


def test_the_assistant_client_never_leaves_the_process():
    """The one AsyncClient outside the bottleneck (BOT-1b) must be in-process:
    every construction in that file carries an ASGITransport, and nothing there
    builds a network transport."""
    tree = ast.parse((BACKEND / "app/services/bot_assistant/pipeline.py").read_text(encoding="utf-8"))
    clients = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
               and n.func.attr == "AsyncClient"]
    assert clients, "the check is empty"
    for call in clients:
        transport = next((k.value for k in call.keywords if k.arg == "transport"), None)
        assert isinstance(transport, ast.Call) and isinstance(transport.func, ast.Attribute)
        assert transport.func.attr == "ASGITransport"
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not names & {"AsyncHTTPTransport", "HTTPTransport"}
