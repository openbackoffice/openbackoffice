"""A ceiling on request bodies (F4, docs/security-review-2026-12.md).

FastAPI reads the whole body BEFORE it runs a single dependency, so neither the
sign-in check nor a rate limit protects a route from the size of what it is
sent. Without a ceiling anybody could make a public route such as
`/auth/forgot-password` hold an arbitrarily large body in memory.

**Two ceilings, because the cost per byte differs.** Measured on 2026-12-25 in
the dev container, `json.loads` on a body of empty lists:

     1 MB ->  29 MB of RAM, 0.07 s with the event loop blocked
    12 MB -> 302 MB of RAM, 1.39 s
    25 MB -> 628 MB of RAM, 2.74 s

One ceiling has to fit the largest upload (a 60 MB content video) and would
therefore still allow a JSON body worth gigabytes. So file-shaped bodies get the
high one and everything else the low one.

**The content type decides, and unknown means the LOW ceiling.** FastAPI parses
a body as JSON when the content type says so or is missing, and never parses the
types listed below as JSON: claiming to be an upload buys an attacker the size,
not the 25-fold expansion.
"""
import json

from app.core.config import settings

_MB = 1024 * 1024

#: Bodies that are files. `application/octet-stream` is the meeting recorder's
#: 10 MB chunk (frontend/src/lib/meetingUpload.ts); the rest is multipart.
UPLOAD_CONTENT_TYPES = frozenset({"multipart/form-data", "application/octet-stream"})


def limit_for(content_type: str) -> int:
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type in UPLOAD_CONTENT_TYPES:
        return settings.max_upload_body_bytes
    return settings.max_request_body_bytes


class BodyLimitMiddleware:
    """Pure ASGI, not `@app.middleware("http")`: it has to sit between the
    server and whoever reads the body, and it must not buffer uploads itself.

    The limits are read per request, so a changed setting needs no new app.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope["headers"])
        limit = limit_for(headers.get(b"content-type", b"").decode("latin-1"))

        # An honest Content-Length is refused before a single byte is read.
        declared = headers.get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            await _refuse(send, limit)
            return

        # A chunked body declares nothing, so what arrives is counted as well.
        received = 0
        exceeded = False
        started = False

        async def counting_receive():
            nonlocal received, exceeded
            if exceeded:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    exceeded = True
                    # Ends the read in the app; its answer to that is dropped
                    # below and replaced by ours.
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message):
            nonlocal started
            if exceeded and not started:
                return
            started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, guarded_send)
        except Exception:
            # Only the abort caused above is expected here.
            if not exceeded or started:
                raise
        if exceeded and not started:
            await _refuse(send, limit)


async def _refuse(send, limit: int) -> None:
    body = json.dumps(
        {"detail": f"This request is too large (limit {limit / _MB:g} MB)."}
    ).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                # The rest of the body is still in flight; this connection
                # cannot carry another request.
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
