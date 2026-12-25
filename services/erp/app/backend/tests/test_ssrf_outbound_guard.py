"""The SSRF guard on fetchers that GET a URL SOMEBODY ELSE chose (F2).

`outbound_http.get_public` is the one check `ical_import.fetch_feed` and
`content_assets.fetch` now share with the Bolt Card and calendar paths: public
https only, no user name in the URL, every resolved address proven public (so
the local network is refused), the socket pinned to it against a second lookup,
redirects followed by hand and re-checked, and the body capped.

The review (`docs/security-review-2026-12.md`, F2) confirmed these two fetched
a user- or feed-chosen URL with `follow_redirects=True` and no such guard, on a
box that sits on the home LAN next to the router and the the Bitcoin box.
"""
import httpx
import pytest

from app.services import content_assets, ical_import, outbound_http, public_host

pytestmark = pytest.mark.asyncio

#: Captured before the autouse content seam replaces `content_assets.fetch`
#: with a refusal, so the wiring test reaches the real download. The same trick
#: `test_instance_arming` uses for `ORIG_ASSET_FETCH`.
ORIG_ASSET_FETCH = content_assets.fetch


@pytest.fixture
def web(monkeypatch):
    """`web[host] = bytes | int status | callable(request)->Response`. Every
    host resolves to one public address unless `web.ips[host]` overrides it.
    `web.calls` records every request that actually reached the transport."""

    class Web(dict):
        pass

    served = Web()
    served.ips = {}
    served.calls = []

    async def resolve(host, port):
        return served.ips.get(host, ["93.184.216.34"])

    def answer(request: httpx.Request) -> httpx.Response:
        served.calls.append(str(request.url))
        what = served.get(request.headers["host"], 404)
        if callable(what):
            return what(request)
        if isinstance(what, int):
            return httpx.Response(what)
        return httpx.Response(200, content=what)

    monkeypatch.setattr(public_host, "_resolve", resolve)
    monkeypatch.setattr(outbound_http, "_transport", httpx.MockTransport(answer))
    return served


async def _get(url, **kw):
    kw.setdefault("timeout", 5.0)
    kw.setdefault("max_bytes", 1024 * 1024)
    return await outbound_http.get_public("feeds", url, **kw)


# ── the guard itself ─────────────────────────────────────────────────────────

async def test_a_public_host_is_fetched(web):
    web["good.example"] = b"BODY"
    r = await _get("https://good.example/x")
    assert r.status_code == 200
    assert r.content == b"BODY"


async def test_a_private_host_is_refused_before_any_socket(web):
    web.ips["evil.example"] = ["127.0.0.1"]
    with pytest.raises(outbound_http.UnsafeUrl):
        await _get("https://evil.example/x")
    assert web.calls == []


async def test_a_lan_host_is_refused(web):
    web.ips["router.example"] = ["10.0.0.6"]
    with pytest.raises(outbound_http.UnsafeUrl):
        await _get("https://router.example/x")


async def test_one_private_address_among_public_is_refused(web):
    # public_host proves EVERY resolved address, not just the first — a name
    # that answers one public and one private IP must not be a coin toss.
    web.ips["mixed.example"] = ["93.184.216.34", "10.0.0.5"]
    with pytest.raises(outbound_http.UnsafeUrl):
        await _get("https://mixed.example/x")


async def test_a_redirect_into_the_lan_is_refused(web):
    web["pub.example"] = lambda req: httpx.Response(302, headers={"location": "https://lan.example/x"})
    web.ips["lan.example"] = ["10.0.0.9"]
    with pytest.raises(outbound_http.UnsafeUrl):
        await _get("https://pub.example/x")
    # The first hop was made; the LAN hop was refused before connecting.
    assert len(web.calls) == 1


async def test_plain_http_is_refused(web):
    web["good.example"] = b"x"
    with pytest.raises(outbound_http.UnsafeUrl):
        await _get("http://good.example/x")
    assert web.calls == []


async def test_a_user_name_in_the_url_is_refused(web):
    web["good.example"] = b"x"
    with pytest.raises(outbound_http.UnsafeUrl):
        await _get("https://user:pw@good.example/x")


async def test_a_body_over_the_cap_is_refused(web):
    web["big.example"] = b"X" * 5000
    with pytest.raises(outbound_http.UnsafeUrl):
        await _get("https://big.example/x", max_bytes=1000)


async def test_an_endless_redirect_chain_is_refused(web):
    web["loop.example"] = lambda req: httpx.Response(302, headers={"location": "https://loop.example/x"})
    with pytest.raises(outbound_http.UnsafeUrl):
        await _get("https://loop.example/x")


async def test_unsafe_url_is_an_httpx_error(web):
    # So every fetcher's existing `except httpx.HTTPError` catches it and skips
    # the item, instead of the refusal escaping as an unhandled 500.
    assert issubclass(outbound_http.UnsafeUrl, httpx.HTTPError)


# ── the two fetchers are wired through the guard ─────────────────────────────

async def test_ical_fetch_feed_refuses_the_lan(web):
    web.ips["feed.local"] = ["10.0.0.112"]  # the the Bitcoin box, next door
    with pytest.raises(httpx.HTTPError):  # UnsafeUrl is one
        await ical_import.fetch_feed("https://feed.local/x.ics")


async def test_ical_fetch_feed_reads_a_public_feed(web):
    web["airbnb.example"] = b"BEGIN:VCALENDAR\nVERSION:2.0\nEND:VCALENDAR\n"
    text = await ical_import.fetch_feed("https://airbnb.example/x.ics")
    assert "VCALENDAR" in text


async def test_asset_fetch_refuses_the_lan(web):
    web.ips["cdn.local"] = ["10.1.2.3"]
    with pytest.raises(httpx.HTTPError):
        await ORIG_ASSET_FETCH("https://cdn.local/a.png")


async def test_asset_fetch_reads_a_public_asset(web):
    web["cdn.example"] = b"\x89PNG\r\n\x1a\n"
    data, mime = await ORIG_ASSET_FETCH("https://cdn.example/a.png")
    assert data == b"\x89PNG\r\n\x1a\n"
