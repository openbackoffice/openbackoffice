import pytest
from httpx import AsyncClient, ASGITransport
from app.main import app


@pytest.mark.asyncio
async def test_health():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_health_does_not_leak_the_application_version():
    """SEC-E-08: this endpoint is unauthenticated and reachable from the internet
    through the Cloudflare tunnel, so its body is public. It answered
    {"status":"ok","version":"2.0.0"} until 2026-08-10.

    `status` is asserted as well, because two host mechanisms in deploy/ hang off
    it: the tunnel probe in bf2-host-audit.sh greps the body for '"ok"', and
    deploy.sh uses this endpoint as its go/no-go gate. Dropping a field from this
    response is therefore never only a backend change.
    """
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.get("/health")
    body = r.json()
    assert body == {"status": "ok"}, f"public /health grew a field: {body}"
