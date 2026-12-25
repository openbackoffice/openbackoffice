"""The ONLY place that opens an outbound HTTP client (SAFE-1b, E4).

What `mail_transport` is for IMAP/SMTP, this is for HTTP. Before it, six
modules each opened their own `httpx.AsyncClient` — AI, Brevo, the content
importer, asset downloads, the WordPress push, both calendar fetchers — and
none of them carried a guard, so each new path would have been unguarded by
default. `tests/test_instance_arming.py` (T4) fails for any
`httpx.AsyncClient(` outside this file.

Every caller names its channel. The arming check runs BEFORE the client
exists, so a refused call never resolves a hostname.

`_transport` is the test seam: set it to an `httpx.MockTransport` and every
client opened here uses it. Existing per-module seams (`ai_client._post`,
`brevo._request`, `content_import._http`, `content_assets.fetch`) sit ABOVE
this and keep working unchanged.
"""
from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
from typing import Any, AsyncIterator, Iterator, Optional

import httpx

from app.services import instance_arming, public_host

_transport: Optional[httpx.AsyncBaseTransport] = None

#: A guarded fetch follows at most this many redirects, each one re-checked.
MAX_GUARDED_REDIRECTS = 5


class UnsafeUrl(httpx.HTTPError):
    """A URL that SOMEBODY ELSE chose does not lead to a public https address.

    Raised by `get_public` for a non-https address, one that carries a user
    name and password, a host that resolves into the local network or not at
    all, a body over the cap, or a redirect chain that never ends. It is an
    `httpx.HTTPError` ON PURPOSE: every fetcher here already turns that into a
    tidy "could not be reached" and skips the item, so a refused address takes
    the same path as an unreachable one without a new `except` at each caller.
    """


@asynccontextmanager
async def client(channel: str, *, context: str = "", **kwargs: Any) -> AsyncIterator[httpx.AsyncClient]:
    """An `httpx.AsyncClient` for `channel`, or `InstanceNotArmed` (enforce)."""
    instance_arming.require(channel, context or f"an HTTP request on {channel}")
    if _transport is not None:
        kwargs.setdefault("transport", _transport)
    async with httpx.AsyncClient(**kwargs) as http:
        yield http


@contextmanager
def sync_client(channel: str, *, context: str = "", **kwargs: Any) -> Iterator[httpx.Client]:
    """The same door for blocking code that already runs in a worker thread
    (the mail host's filter API, between two IMAP calls)."""
    instance_arming.require(channel, context or f"an HTTP request on {channel}")
    with httpx.Client(**kwargs) as http:
        yield http


async def get_public(
    channel: str,
    raw_url: str,
    *,
    context: str = "",
    timeout: float,
    max_bytes: int,
    headers: Optional[dict] = None,
) -> httpx.Response:
    """GET a URL that SOMEBODY ELSE chose (a pasted iCal feed, an asset named
    in a feed), with the SSRF guard the Bolt Card and calendar paths already
    use — the one check those per-module fetchers must not each reinvent (F2).

    Every hop is held to the same bar: https only, no user name in the URL,
    and EVERY address the host resolves to proven public (`public_host`), so a
    name that points into the LAN — the router, a neighbour container, the box
    itself — is refused. The socket is then pinned to the proven address while
    the real name goes to TLS (SNI), so a second lookup cannot answer
    differently (DNS rebinding). Redirects are followed BY HAND, each one
    re-checked, and the body is capped.

    The arming check runs FIRST, before any lookup: an instance armed for
    another machine must not even resolve the host (`test_instance_arming`).

    Returns an `httpx.Response` whose `.content` is already read, so `.text`
    and `.json()` work; a non-2xx status is returned, not raised, exactly as a
    direct `client.get` would leave it. Raises `UnsafeUrl` for anything the
    guard refuses, and `InstanceNotArmed` before the first lookup.
    """
    instance_arming.require(channel, context or f"a guarded fetch on {channel}")
    url = httpx.URL(raw_url)
    for _ in range(MAX_GUARDED_REDIRECTS + 1):
        if url.scheme != "https" or not url.host:
            raise UnsafeUrl(f"not an https address: {raw_url}")
        if url.userinfo:
            raise UnsafeUrl("the address carries a user name and password")
        try:
            ip = await public_host.public_address(url.host, url.port or 443)
        except public_host.HostNotPublic:
            raise UnsafeUrl(f"{url.host} points into the local network") from None
        except public_host.HostNotFound:
            raise UnsafeUrl(f"{url.host} could not be found") from None
        request_headers = {"Host": url.netloc.decode("ascii")}
        if headers:
            request_headers.update(headers)
        async with client(
            channel, context=context or f"a guarded fetch on {channel}",
            timeout=timeout, follow_redirects=False, headers=request_headers,
        ) as http:
            # Connects to the address just proven public; the real name still
            # goes to TLS, so the certificate is checked against it.
            async with http.stream(
                "GET", url.copy_with(host=ip), extensions={"sni_hostname": url.host}
            ) as response:
                if response.has_redirect_location:
                    url = url.join(response.headers["location"])
                    continue
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > max_bytes:
                        raise UnsafeUrl("the response is larger than the limit")
                # A fresh response carrying the bytes already read. The body
                # has been content-decoded by the stream, so the encoding and
                # length headers of the wire would now be wrong — drop them.
                kept = {
                    k: v for k, v in response.headers.items()
                    if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")
                }
                return httpx.Response(
                    status_code=response.status_code,
                    headers=kept,
                    content=bytes(body),
                    request=response.request,
                )
    raise UnsafeUrl("the address redirects too many times")
