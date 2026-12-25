"""F4 (docs/security-review-2026-12.md): request bodies have a ceiling.

`/auth/forgot-password` stands in for every public route: no account needed, and
the framework reads the body before the route's own rate limit runs.
"""
import json

import pytest
from httpx import AsyncClient

from app.core.config import settings
from app.services import content_assets, meeting_storage

PUBLIC = "/api/v1/auth/forgot-password"
JSON = {"content-type": "application/json"}


def _body(size: int) -> bytes:
    """Valid JSON of exactly `size` bytes, so only the size can be the reason."""
    shell = json.dumps({"email": ""}).encode()
    return json.dumps({"email": "a" * (size - len(shell))}).encode()


async def _chunked(body: bytes, step: int = 64 * 1024):
    for start in range(0, len(body), step):
        yield body[start : start + step]


@pytest.mark.asyncio
async def test_an_oversized_body_is_refused(client: AsyncClient):
    r = await client.post(
        PUBLIC, content=_body(settings.max_request_body_bytes + 1), headers=JSON
    )
    assert r.status_code == 413, r.text
    assert r.json()["detail"] == "This request is too large (limit 2 MB)."
    # The refusal still passes through the outer middlewares.
    assert r.headers["x-content-type-options"] == "nosniff"


@pytest.mark.asyncio
async def test_an_undeclared_length_does_not_get_past_the_limit(client: AsyncClient):
    """A chunked body carries no Content-Length. A check of the header alone
    would pass the test above and stop nobody."""
    body = _body(settings.max_request_body_bytes + 1)
    r = await client.post(PUBLIC, content=_chunked(body), headers=JSON)
    assert "content-length" not in r.request.headers
    assert r.status_code == 413, r.text


@pytest.mark.asyncio
async def test_a_lying_content_length_does_not_help_either(client: AsyncClient):
    body = _body(settings.max_request_body_bytes + 1)
    r = await client.post(
        PUBLIC, content=_chunked(body), headers={**JSON, "content-length": "10"}
    )
    assert r.status_code == 413, r.text


@pytest.mark.asyncio
@pytest.mark.parametrize("chunked", [False, True])
async def test_a_body_at_the_limit_still_arrives_whole(client: AsyncClient, chunked):
    """Answered by the route itself: the JSON was complete and readable."""
    body = _body(settings.max_request_body_bytes)
    assert len(body) == settings.max_request_body_bytes
    r = await client.post(
        PUBLIC, content=_chunked(body) if chunked else body, headers=JSON
    )
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
@pytest.mark.parametrize("content_type", ["", "text/plain", "application/vnd.x+json"])
async def test_an_unknown_type_gets_the_low_limit(client: AsyncClient, content_type):
    """FastAPI parses a body WITHOUT a content type as JSON, so "not declared"
    must never mean the upload limit."""
    headers = {"content-type": content_type} if content_type else {}
    r = await client.post(
        PUBLIC, content=_body(settings.max_request_body_bytes + 1), headers=headers
    )
    assert r.status_code == 413, r.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content_type", ["multipart/form-data; boundary=x", "Application/Octet-Stream"]
)
async def test_uploads_get_the_high_limit(client: AsyncClient, monkeypatch, content_type):
    monkeypatch.setattr(settings, "max_request_body_bytes", 100)
    monkeypatch.setattr(settings, "max_upload_body_bytes", 1000)
    headers = {"content-type": content_type}
    r = await client.post(PUBLIC, content=b"x" * 900, headers=headers)
    assert r.status_code != 413, r.text
    r = await client.post(PUBLIC, content=b"x" * 1001, headers=headers)
    assert r.status_code == 413, r.text


def test_the_limits_leave_room_for_every_real_upload():
    """Whoever raises one of these caps past the ceiling would otherwise get a
    refusal from a layer they are not looking at."""
    room = 1024 * 1024  # multipart framing and the other form fields
    assert content_assets.MAX_VIDEO_BYTES + room <= settings.max_upload_body_bytes
    assert meeting_storage.MAX_CHUNK_BYTES <= settings.max_upload_body_bytes
    # whatsapp.py takes a file as base64 inside JSON, up to 1,000,000 characters.
    assert 1_000_000 + 64 * 1024 <= settings.max_request_body_bytes
