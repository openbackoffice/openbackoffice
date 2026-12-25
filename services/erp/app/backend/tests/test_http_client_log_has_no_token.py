"""httpx must not write request URLs into the application log.

httpx logs every request at INFO with the full URL, query string included, and
the backend configures the root logger at INFO (`app.main`). The Graph API
calls in `services/content_import.py` pass their access token as a query
parameter, so at INFO the token reached the log of every content import.
`app.main` raises the httpx and httpcore loggers to WARNING; this test is red
without that.
"""
import logging

import httpx

import app.main  # noqa: F401  (configures logging the way the running backend does)

PROBE = "probe-token-value-1234567890"


def test_a_request_with_a_token_in_the_query_leaves_no_trace_in_the_log(caplog):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True}))
    with caplog.at_level(logging.DEBUG, logger="app"):
        with httpx.Client(transport=transport) as client:
            response = client.get("https://graph.example.com/v1/me", params={"access_token": PROBE})
    assert response.status_code == 200
    assert PROBE not in caplog.text


def test_the_http_client_loggers_stay_at_warning():
    for name in ("httpx", "httpcore"):
        assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING, name
