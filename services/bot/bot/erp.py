"""The ERP's API, as the bot uses it. The bot's only way to any data.

Two credentials, never mixed:
  - the shared secret (header X-Messenger-Secret) for the three machine routes:
    heartbeat, pair, unpair. It reads no data.
  - the token of the user the bot is talking to, minted at pairing, for every
    read. The ERP applies that user's modules and companies to it.
"""
from __future__ import annotations

import secrets
from typing import Any, Callable
from urllib.parse import quote

from bot import net


class Unauthorized(Exception):
    """The user's token no longer works: unlinked, revoked or deactivated."""


class Forbidden(Exception):
    """The user does not hold the module behind this route, or the ERP refused
    this request for its own reason (`detail`, its sentence for the user)."""

    def __init__(self, detail: str = ""):
        super().__init__(detail or "HTTP 403")
        self.detail = detail


class ErpError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail or f"HTTP {status}")
        self.status = status
        self.detail = detail


class Unreachable(Exception):
    pass


Transport = Callable[..., Any]


class Erp:
    def __init__(self, base_url: str, secret: str, transport: Transport = net.request):
        self.base = base_url.rstrip("/")
        self.secret = secret
        self.transport = transport

    def _call(self, method: str, path: str, *, headers: dict, body: Any = None, timeout: float = 20.0,
              **extra: Any) -> Any:
        try:
            return self.transport(method, self.base + path, headers=headers, body=body, timeout=timeout, **extra)
        except net.HttpError as exc:
            if exc.status == 401:
                raise Unauthorized() from None
            if exc.status == 403:
                raise Forbidden(exc.detail) from None
            raise ErpError(exc.status, exc.detail) from None
        except net.TransportError as exc:
            raise Unreachable(str(exc)) from None

    def _machine(self, path: str, body: dict) -> Any:
        return self._call("POST", path, headers={"X-Messenger-Secret": self.secret}, body=body)

    # ── machine routes ──
    def heartbeat(self, *, messenger: str, token_present: bool, connected: bool,
                  username: str, last_error: str) -> dict:
        return self._machine("/api/v1/messenger/heartbeat", {
            "messenger": messenger, "token_present": token_present, "connected": connected,
            "username": username, "last_error": last_error[:300],
        })

    def pair(self, *, messenger: str, code: str, account_id: str, chat_id: str, display: str) -> dict:
        return self._machine("/api/v1/messenger/pair", {
            "messenger": messenger, "code": code, "account_id": account_id,
            "chat_id": chat_id, "display": display[:120],
        })

    def unpair(self, *, messenger: str, account_id: str) -> dict:
        return self._machine("/api/v1/messenger/unpair", {"messenger": messenger, "account_id": account_id})

    # ── as the user ──
    def get(self, token: str, path: str) -> Any:
        return self._call("GET", path, headers={"Authorization": f"Bearer {token}"})

    def post(self, token: str, path: str, body: dict) -> Any:
        """The writes the user's token may make: a free question (BOT-1b), and
        a voice draft's card and decision (BOT-1c). The ERP holds the list."""
        return self._call("POST", path, headers={"Authorization": f"Bearer {token}"}, body=body)

    def post_file(self, token: str, path: str, *, field: str, filename: str, data: bytes,
                  content_type: str, fields: dict) -> Any:
        """A file as multipart/form-data: a voice message (BOT-1c). Standard
        library only, so the form is built here."""
        boundary = "bf-" + secrets.token_hex(12)
        parts = []
        crlf = "\r\n"
        for name, value in fields.items():
            parts.append(f"--{boundary}{crlf}Content-Disposition: form-data; name=\"{name}\"{crlf}{crlf}"
                         f"{value}{crlf}".encode())
        parts.append(f"--{boundary}{crlf}Content-Disposition: form-data; name=\"{field}\"; "
                     f"filename=\"{filename}\"{crlf}Content-Type: {content_type}{crlf}{crlf}".encode()
                     + data + crlf.encode())
        parts.append(f"--{boundary}--{crlf}".encode())
        return self._call("POST", path, headers={"Authorization": f"Bearer {token}"}, timeout=60.0,
                          raw=b"".join(parts), content_type=f"multipart/form-data; boundary={boundary}")

    def post_form(self, token: str, path: str, fields: dict) -> Any:
        """Form fields without a file: a typed message for a draft (second
        BOT-1c run-through). The ERP's draft route takes a form either way."""
        boundary = "bf-" + secrets.token_hex(12)
        crlf = "\r\n"
        body = "".join(f"--{boundary}{crlf}Content-Disposition: form-data; name=\"{name}\"{crlf}{crlf}"
                       f"{value}{crlf}" for name, value in fields.items()) + f"--{boundary}--{crlf}"
        return self._call("POST", path, headers={"Authorization": f"Bearer {token}"}, timeout=60.0,
                          raw=body.encode(), content_type=f"multipart/form-data; boundary={boundary}")


def q(value: str) -> str:
    return quote(value, safe="")
