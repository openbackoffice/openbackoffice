"""Bolt Card at the till: LNURL-withdraw against the open invoice (POS-BTC-2).

A Bolt Card (or ring) carries an NFC link, `lnurlw://issuer/…?p=…&c=…`, that
its issuer signs afresh on every tap. The till reads it in the browser (Web
NFC, measured in Cromite on the Bitcoinize, 2026-10-01) and hands it to the
backend, which does the two LNURL-withdraw steps (LUD-03, LUD-17):

  1. GET the card's link → the issuer answers with a `withdrawRequest`: a
     callback, a one-time `k1`, and the min/max it will pay (millisats).
  2. GET `callback?k1=…&pr=<the sale's BOLT11>` → the issuer pays that invoice.

Nothing else changes. The invoice is the one BTCPay already issued for the QR,
so the money arrives exactly like a scanned payment and the till's poll and
the reconcile job settle the sale as always. This module never decides that
anything was paid; it only asks the card's issuer to pay.

the operator (scope sync): QR and NFC are live at the same time, the guest taps and
nobody at the counter touches anything — which is how his ring paid at a Swiss
merchant. Cap R1000 per tap (`BOLTCARD_MAX_AMOUNT`); cards of ANY public
issuer, no list.

── Why the backend makes the calls, and what that costs ────────────────────

The link is written by whoever made the card, so the ERP fetches a URL a
stranger chose. Three rules keep that from being a way into the LAN:

  * **https only, public addresses only.** The host is resolved here and every
    address must be globally routable — no 192.168.x, no localhost, no
    100.64/10 (Tailscale), no link-local. A card cannot send the box to its
    own router or to the bot's admin ports.
  * **Connect to the address that was checked.** The request goes to the
    vetted IP with the real name as TLS SNI and Host header, so the
    certificate is still verified for the issuer's name. Resolving twice
    (once to check, once to connect) is the DNS-rebinding hole.
  * **No redirects, a short timeout, a small answer.** 64 KB is plenty for
    two small JSON objects.

Its own arming channel (`boltcard`, the ninth): the issuer is not BTCPay, and
a card that misbehaves can be switched off alone (`bf2-arm.sh --disarm
boltcard`) while the QR keeps working.
"""
from __future__ import annotations

import json
import logging
from decimal import Decimal
from typing import Any, Optional

import httpx

from app.core.config import settings
from app.services import connection_settings, outbound_http, public_host

logger = logging.getLogger(__name__)

ARMING_CHANNEL = "boltcard"
TIMEOUT_SECONDS = 6.0
MAX_ANSWER_BYTES = 64 * 1024


class BoltCardError(Exception):
    """Shown at the till as it is, so it says what happened in plain words."""


# ── The card's link ──────────────────────────────────────────────────────────

def card_url(raw: str) -> httpx.URL:
    """The link on the card as the https URL to call.

    LUD-17: `lnurlw://` stands for https (`http` only for .onion, which this
    box cannot reach and does not try). A plain https link is accepted too;
    some issuers write that. Anything else is not a Bolt Card.
    """
    text = (raw or "").strip()
    lower = text.lower()
    if lower.startswith("lnurlw://"):
        text = "https://" + text[len("lnurlw://"):]
    elif not lower.startswith("https://"):
        raise BoltCardError("That card does not carry a Lightning payment link.")
    try:
        url = httpx.URL(text)
    except (httpx.InvalidURL, ValueError) as exc:
        raise BoltCardError("The card's payment link is not readable.") from exc
    _check_url(url)
    return url


def _check_url(url: httpx.URL) -> None:
    if url.scheme != "https" or not url.host:
        raise BoltCardError("The card's issuer must be reached over https.")
    if url.userinfo:
        raise BoltCardError("The card's payment link is not acceptable.")
    if url.host.endswith(".onion"):
        raise BoltCardError("Cards from a Tor-only issuer cannot be used at this till.")


# ── Where it may go ──────────────────────────────────────────────────────────

async def _resolve(host: str, port: int) -> list[str]:
    """Test seam: the suite replaces this with a fixed answer."""
    return await public_host._resolve(host, port)


async def public_address(url: httpx.URL) -> str:
    """One address for `url.host`, proven public (`public_host`)."""
    try:
        return await public_host.public_address(url.host, url.port or 443, _resolve)
    except public_host.HostNotFound as exc:
        raise BoltCardError("The card's issuer could not be found. Use the QR code.") from exc
    except public_host.HostNotPublic as exc:
        raise BoltCardError("This card points to a private network address and cannot be used.") from exc


async def _get_json(url: httpx.URL, step: str) -> dict[str, Any]:
    _check_url(url)
    ip = await public_address(url)
    pinned = url.copy_with(host=ip)
    try:
        async with outbound_http.client(
            ARMING_CHANNEL,
            context=f"Bolt Card {step} at {url.host}",
            timeout=TIMEOUT_SECONDS,
            follow_redirects=False,
            headers={"Accept": "application/json", "Host": url.netloc.decode("ascii")},
        ) as client:
            # The real name goes to TLS as SNI, so the certificate is checked
            # against the issuer's name although the socket opens to `ip`.
            async with client.stream("GET", pinned, extensions={"sni_hostname": url.host}) as response:
                body = b""
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_ANSWER_BYTES:
                        raise BoltCardError("The card's issuer answered with too much data.")
                status = response.status_code
    except httpx.TimeoutException as exc:
        raise BoltCardError("The card's issuer did not answer in time. Try again or use the QR code.") from exc
    except httpx.HTTPError as exc:
        raise BoltCardError("The card's issuer could not be reached. Use the QR code.") from exc

    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise BoltCardError(f"The card's issuer gave no usable answer ({status}).")
    # LNURL reports refusals in the body, often with a 200.
    if str(data.get("status", "")).upper() == "ERROR":
        reason = str(data.get("reason") or "no reason given")[:140]
        raise BoltCardError(f"The card was declined: {reason}")
    if status >= 400:
        raise BoltCardError(f"The card's issuer refused the request ({status}).")
    return data


# ── The two steps ────────────────────────────────────────────────────────────

def max_amount() -> Decimal:
    """The cap per tap, in the till's currency (the operator: R1000)."""
    return Decimal(str(settings.boltcard_max_amount))


def configured() -> bool:
    """A card can only pay a BTCPay invoice, so it needs Bitcoin first."""
    return connection_settings.btcpay().configured and max_amount() > 0


def refusal(total: Decimal) -> Optional[str]:
    """Why a sale of `total` cannot take a card at all, or None."""
    cap = max_amount()
    if cap <= 0:
        return "Bolt Card payments are switched off on this till."
    if total > cap:
        return f"Above the card limit of {cap:.2f}. Use the QR code."
    return None


async def withdraw(raw_link: str, *, bolt11: str, amount_msat: int) -> None:
    """Ask the card's issuer to pay `bolt11`. Returns when the issuer said OK.

    "OK" means the issuer accepted the request, not that the money arrived:
    the payment shows up at BTCPay like any other, and the till's poll moves
    the sale. Raises BoltCardError with words for the counter.
    """
    request = await _get_json(card_url(raw_link), "withdraw request")
    if str(request.get("tag", "")) != "withdrawRequest":
        raise BoltCardError("That card's link is not a payment card.")
    callback_raw = request.get("callback")
    k1 = request.get("k1")
    if not isinstance(callback_raw, str) or not isinstance(k1, str) or not k1:
        raise BoltCardError("The card's issuer sent an incomplete answer.")
    try:
        lo = int(request.get("minWithdrawable") or 0)
        hi = int(request.get("maxWithdrawable") or 0)
    except (TypeError, ValueError) as exc:
        raise BoltCardError("The card's issuer sent an incomplete answer.") from exc
    if hi and amount_msat > hi:
        raise BoltCardError(
            f"The card allows at most {hi // 1000:,} sats per payment. Use the QR code."
        )
    if amount_msat < lo:
        raise BoltCardError("The amount is below the card's minimum. Use the QR code.")
    try:
        callback = httpx.URL(callback_raw)
    except (httpx.InvalidURL, ValueError) as exc:
        raise BoltCardError("The card's issuer sent an unusable callback.") from exc
    callback = callback.copy_merge_params({"k1": k1, "pr": bolt11})
    answer = await _get_json(callback, "payment")
    if str(answer.get("status", "")).upper() != "OK":
        raise BoltCardError("The card's issuer did not confirm the payment. Use the QR code.")
