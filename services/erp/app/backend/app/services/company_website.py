"""The company website: its settings and the three doors to it (tenant B-WEB-1).

The company site is a static site in its own GitHub repository (the bot:
tenant B-site, `docs/content-contract.md` there). The ERP touches it in three
ways, and each has exactly ONE function that leaves this process, so the test
suite can shut each door in one place (`conftest.website_calls_never_leave_the_suite`):

    _http()        GitHub REST (pull requests) and the public /blog/feed.json
    _ftp()         FTPS: upload of a public picture for Instagram/X (D4)

All settings live in `app_settings`, entered in Settings → Instance → Company
website. The two secrets (GitHub token, FTP password) are Fernet-encrypted on the
way in and never leave the server again: the settings screen sees "set / not
set" and nothing else. Nothing here is in `.env` (E7, SAFE-2 direction): an
installation without a company site simply has these rows empty, and every
feature that needs one says so instead of failing.

All outward calls go over the arming channel `website` (instance_arming): a
restored dump on another machine cannot open pull requests or upload files.
"""
from __future__ import annotations

import ftplib
import io
import logging
import posixpath
import re
import ssl
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

import httpx
from fastapi.concurrency import run_in_threadpool
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.secrets import SecretDecryptionError, decrypt_secret, encrypt_secret
from app.models.app_setting import AppSetting
from app.services import instance_arming, outbound_http

logger = logging.getLogger(__name__)

CHANNEL = "website"

KEY_BASE_URL = "website_base_url"
KEY_REPO = "website_repo"
KEY_GITHUB_CREDENTIAL = "website_github_token_enc"
KEY_FTP_HOST = "website_media_ftp_host"
KEY_FTP_USER = "website_media_ftp_user"
KEY_FTP_CREDENTIAL = "website_media_ftp_password_enc"
KEY_FTP_DIR = "website_media_ftp_dir"
KEY_MEDIA_BASE_URL = "website_media_base_url"

PLAIN_KEYS = (KEY_BASE_URL, KEY_REPO, KEY_FTP_HOST, KEY_FTP_USER, KEY_FTP_DIR, KEY_MEDIA_BASE_URL)
SECRET_KEYS = (KEY_GITHUB_CREDENTIAL, KEY_FTP_CREDENTIAL)
ALL_KEYS = PLAIN_KEYS + SECRET_KEYS

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
GITHUB_API = "https://api.github.com"
TIMEOUT_SECONDS = 60


class WebsiteNotConfigured(RuntimeError):
    """A feature needs a setting the installation has not entered."""


class WebsiteError(RuntimeError):
    """The site, GitHub or the FTP server answered with something unusable."""


@dataclass(frozen=True)
class WebsiteConfig:
    base_url: str = ""
    repo: str = ""
    github_token: str = field(default="", repr=False)
    ftp_host: str = ""
    ftp_user: str = ""
    ftp_password: str = field(default="", repr=False)
    ftp_dir: str = ""
    media_base_url: str = ""
    #: A secret row that could not be decrypted (another machine's key, a
    #: restored dump). Reported, never used: rule 4 of docs/mail-safety.md,
    #: applied to the other two secrets this module holds.
    undecryptable: tuple[str, ...] = ()

    @property
    def feed_configured(self) -> bool:
        return bool(self.base_url)

    @property
    def github_configured(self) -> bool:
        return bool(self.repo and self.github_token)

    @property
    def media_configured(self) -> bool:
        return bool(self.ftp_host and self.ftp_user and self.ftp_password and self.media_base_url)

    @property
    def anything_configured(self) -> bool:
        return self.feed_configured or self.github_configured or self.media_configured

    @property
    def feed_url(self) -> str:
        return f"{self.base_url.rstrip('/')}/blog/feed.json"


async def resolve(session: AsyncSession) -> WebsiteConfig:
    values: dict[str, str] = {}
    broken: list[str] = []
    for key in ALL_KEYS:
        row = await session.get(AppSetting, key)
        raw = (row.value or "").strip() if row is not None else ""
        if key in SECRET_KEYS and raw:
            try:
                raw = decrypt_secret(raw)
            except SecretDecryptionError:
                logger.warning("company website: %s cannot be decrypted here, treated as unset", key)
                broken.append(key)
                raw = ""
        values[key] = raw
    return WebsiteConfig(
        base_url=values[KEY_BASE_URL],
        repo=values[KEY_REPO],
        github_token=values[KEY_GITHUB_CREDENTIAL],
        ftp_host=values[KEY_FTP_HOST],
        ftp_user=values[KEY_FTP_USER],
        ftp_password=values[KEY_FTP_CREDENTIAL],
        ftp_dir=values[KEY_FTP_DIR],
        media_base_url=values[KEY_MEDIA_BASE_URL],
        undecryptable=tuple(broken),
    )


def validate(key: str, value: str) -> str:
    """The cleaned value, or ValueError with a sentence for the screen."""
    value = (value or "").strip()
    if not value:
        return ""
    if key in (KEY_BASE_URL, KEY_MEDIA_BASE_URL):
        if not re.match(r"^https://[^\s/]+(/[^\s]*)?$", value):
            raise ValueError("Must be an https:// address.")
        return value.rstrip("/")
    if key == KEY_REPO:
        if not _REPO_RE.match(value):
            raise ValueError("Must be owner/repository, e.g. my-org/my-site.")
        return value
    if key == KEY_FTP_HOST:
        if not re.match(r"^[A-Za-z0-9.-]+$", value):
            raise ValueError("A host name only, without ftp:// or a path.")
        return value.lower()
    if key in SECRET_KEYS:
        # Copy/paste brings a trailing newline more often than not (CLAUDE.md
        # §3); a token with whitespace inside is a paste of the wrong thing.
        if re.search(r"\s", value):
            raise ValueError("Contains whitespace. Paste the value on its own.")
        return value
    if key == KEY_FTP_DIR:
        return value.strip("/")
    return value


async def save(session: AsyncSession, updates: dict[str, Optional[str]], user_id: int) -> None:
    """Write the given keys. None = leave alone, "" = clear. Secrets encrypted."""
    for key, value in updates.items():
        if value is None:
            continue
        if key not in ALL_KEYS:
            raise KeyError(key)
        clean = validate(key, value)
        stored = encrypt_secret(clean) if (key in SECRET_KEYS and clean) else clean
        row = await session.get(AppSetting, key)
        if row is None:
            row = AppSetting(key=key, value=stored, updated_by_user_id=user_id)
        else:
            row.value = stored
            row.updated_at = datetime.utcnow()
            row.updated_by_user_id = user_id
        session.add(row)
    await session.commit()


# ── Door 1: HTTP ─────────────────────────────────────────────────────────────


async def _http(
    method: str,
    url: str,
    *,
    headers: Optional[dict] = None,
    json: Any = None,
    params: Optional[dict] = None,
) -> httpx.Response:
    """EVERY HTTP request of this module and of content_github. Returns the
    response without raising for status; callers decide what is fatal."""
    async with outbound_http.client(
        CHANNEL, context=f"company website {method} {url.split('?')[0]}",
        timeout=TIMEOUT_SECONDS, follow_redirects=True,
    ) as client:
        return await client.request(method, url, headers=headers, json=json, params=params)


async def fetch_feed(config: WebsiteConfig) -> dict:
    """GET <site>/blog/feed.json (contract §3), public, no auth."""
    if not config.feed_configured:
        raise WebsiteNotConfigured("No company website address is set.")
    response = await _http("GET", config.feed_url, headers={"Accept": "application/json"})
    if response.status_code != 200:
        raise WebsiteError(f"feed.json: {response.status_code} {response.text[:160]}")
    try:
        data = response.json()
    except ValueError as exc:
        raise WebsiteError(f"feed.json is not JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("posts"), list):
        raise WebsiteError("feed.json has an unknown shape (expected version 1 with posts).")
    return data


async def github(config: WebsiteConfig, method: str, path: str, *, json: Any = None,
                 params: Optional[dict] = None) -> httpx.Response:
    """One GitHub REST call against the configured repository."""
    if not config.github_configured:
        raise WebsiteNotConfigured(
            "No GitHub repository or token for the company website is set "
            "(Settings → Instance → Company website)."
        )
    url = f"{GITHUB_API}/repos/{config.repo}{path}"
    return await _http(
        method, url, json=json, params=params,
        headers={
            "Authorization": f"Bearer {config.github_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )


# ── Door 2: FTPS (D4, public pictures for Instagram/X) ───────────────────────


def _ftp(config: WebsiteConfig, action) -> None:
    """THE FTPS door: connect, log in, TLS on the data channel, change into the
    upload folder, then `action(ftp)`. Blocking; every FTP use goes through
    here, which is what lets the suite close it in one place."""
    context = ssl.create_default_context()
    with ftplib.FTP_TLS(config.ftp_host, timeout=TIMEOUT_SECONDS, context=context) as ftp:
        ftp.login(config.ftp_user, config.ftp_password)
        ftp.prot_p()
        if config.ftp_dir:
            ftp.cwd(config.ftp_dir)
        action(ftp)


def _ftp_store(config: WebsiteConfig, name: str, data: bytes) -> None:
    _ftp(config, lambda ftp: ftp.storbinary(f"STOR {name}", io.BytesIO(data)))


def ftp_login_check(config: WebsiteConfig) -> None:
    """The arming probe: log in and list the folder, nothing written."""
    _ftp(config, lambda ftp: ftp.nlst())


_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,120}$")


async def publish_media(config: WebsiteConfig, name: str, data: bytes) -> str:
    """Put one public file next to the site; returns its https URL.

    The account is restricted to one folder on the hoster (the bot:
    public_html/tenant-b.example/erp-media/), which the site's deploy never
    deletes. A picture there is public by design: Meta and X fetch it by URL.
    """
    if not config.media_configured:
        raise WebsiteNotConfigured(
            "No upload account for public pictures is set (Settings → Instance → Company website)."
        )
    if not _NAME_RE.match(name):
        raise ValueError(f"Not a safe file name: {name!r}")
    instance_arming.require(CHANNEL, "company website media upload")
    try:
        await run_in_threadpool(_ftp_store, config, name, data)
    except (ftplib.Error, OSError) as exc:
        raise WebsiteError(f"Upload failed: {exc}") from exc
    return posixpath.join(config.media_base_url.rstrip("/") + "/", name)
