"""HTTP with JSON, IPv4 first.

Measured on a site machine: Python's default connect tries IPv6 first and waits
its whole timeout there when the IPv6 route is broken, while curl falls back at
once. So every address gets its own short connect timeout, IPv4 addresses
first, and the read timeout applies only after the connection stands.
"""
from __future__ import annotations

import http.client
import json
import socket
import ssl
from typing import Any, Optional
from urllib.parse import urlsplit

CONNECT_TIMEOUT = 5.0


class TransportError(Exception):
    """The other side could not be reached, or answered something that is not JSON."""


class HttpError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status
        self.detail = detail


def _addresses(host: str, port: int) -> list:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted(infos, key=lambda i: 0 if i[0] == socket.AF_INET else 1)


def ipv4_first_connection(address, timeout=None, source_address=None, *_, **__):
    host, port = address
    last: Optional[OSError] = None
    for family, kind, proto, _canon, sockaddr in _addresses(host, port):
        sock = socket.socket(family, kind, proto)
        sock.settimeout(CONNECT_TIMEOUT)
        try:
            sock.connect(sockaddr)
        except OSError as exc:
            last = exc
            sock.close()
            continue
        sock.settimeout(timeout)
        return sock
    raise last or OSError(f"no address for {host}")


def request(method: str, url: str, *, headers: Optional[dict] = None,
            body: Any = None, timeout: float = 30.0, raw: Optional[bytes] = None,
            content_type: str = "", binary: bool = False) -> Any:
    """One request; the parsed JSON body on 2xx, HttpError otherwise.

    `raw` sends bytes as they are (a voice message, BOT-1c) with
    `content_type`; `binary` returns the body as bytes instead of parsing it
    (a file the messenger serves).

    Error texts never carry the URL: a messenger's URL holds its bot token.
    """
    parts = urlsplit(url)
    if parts.scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            parts.hostname, parts.port or 443, timeout=timeout, context=ssl.create_default_context()
        )
    elif parts.scheme == "http":
        conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
    else:
        raise TransportError(f"unsupported scheme {parts.scheme!r}")
    conn._create_connection = ipv4_first_connection  # type: ignore[attr-defined]
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    data = None
    hdrs = {"Accept": "application/json", **(headers or {})}
    if raw is not None:
        data = raw
        hdrs["Content-Type"] = content_type or "application/octet-stream"
    elif body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    try:
        conn.request(method, path or "/", body=data, headers=hdrs)
        resp = conn.getresponse()
        got = resp.read()
    except (OSError, http.client.HTTPException) as exc:
        raise TransportError(type(exc).__name__) from None
    finally:
        conn.close()
    if binary and 200 <= resp.status < 300:
        return got
    try:
        parsed = json.loads(got) if got else None
    except ValueError:
        parsed = None
    if 200 <= resp.status < 300:
        return parsed
    detail = ""
    if isinstance(parsed, dict):
        d = parsed.get("detail") or parsed.get("description") or ""
        detail = d if isinstance(d, str) else ""
    raise HttpError(resp.status, detail)
