"""Regressionsnetz für die Fix-Runde B/1 der Security-Kette.

Ein Test je Finding aus `docs/security-review-a.md`, das in B/1 geschlossen
wurde. Sie stehen bewusst in EINER Datei statt verstreut in den Modul-Suiten:
wer in Schritt C oder D wissen will, was die Härtung eigentlich zusagt, liest
diese Datei, und wer einen davon kippt, sieht am Namen sofort welchen.

Nicht hier: SEC-A-01/02/03 (Assistent + ICS-URL) — die sind B/2.
"""
import time

import pytest
from httpx import AsyncClient

from app.core.rate_limit import FailureThrottle
from app.core.security import (
    hash_password,
    hash_refresh_token,
    verify_refresh_token,
)


# ── SEC-B-17: Autoescape in beiden Jinja-Umgebungen ──────────────────────────


def test_pdf_templates_escape_user_text():
    """`select_autoescape(["html"])` traf `*.html.jinja` nicht — die Endung ist
    `.jinja`. Freitext einer Rechnung landete dadurch als MARKUP im Dokument."""
    from app.services.pdf import _env

    for name in ("invoice.html.jinja", "employment_contract.html.jinja"):
        assert _env.autoescape(name) is True, f"{name} rendert unescaped"


def test_email_templates_escape_user_text():
    """Dieselbe Umgebung, dieselbe Falle — nur verlässt das Ergebnis hier das Haus."""
    from app.services.email import _env

    assert _env.autoescape("password_reset_email.html.jinja") is True


def test_autoescape_covers_templates_without_a_filename():
    """`from_string` hat keinen Namen und damit keine Endung. Ohne
    `default_for_string` wäre das die Hintertür zurück in den alten Zustand."""
    from app.services.pdf import _env

    out = _env.from_string("X{{ v }}X").render(v="<img src=x>")
    assert "<img" not in out
    assert "&lt;img" in out


# ── SEC-B-17, zweite Schicht: weasyprint holt nichts mehr ────────────────────


def test_pdf_renderer_refuses_remote_and_local_urls():
    """Escaping verhindert, dass Nutzertext ein Tag WIRD; das hier verhindert,
    dass ein Tag das Netz erreicht. Getrennt getestet, weil die erste Schicht
    die zweite sonst verdeckt — genau daran ist die erste Fassung dieser
    Messung gescheitert."""
    from app.services.pdf import BlockedResourceError, _data_uri_only_fetcher

    for url in (
        "http://127.0.0.1:11434/api/tags",
        "https://example.invalid/pixel.png",
        "file:///etc/passwd",
    ):
        with pytest.raises(BlockedResourceError):
            _data_uri_only_fetcher(url)


def test_pdf_renderer_still_allows_data_uris():
    """Die Firmenlogos kommen als data: URI — der Riegel darf sie nicht treffen."""
    from app.services.pdf import _data_uri_only_fetcher

    tiny = (
        "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
        "AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )
    assert "file_obj" in _data_uri_only_fetcher(tiny)


# ── SEC-A-08: der Refresh-Abgleich prüft den GANZEN Token ────────────────────


def test_refresh_hash_compares_beyond_72_bytes():
    """bcrypt schneidet bei 72 Bytes ab, ein Refresh-JWT ist ~203 Bytes lang.
    Zwei Tokens, die sich erst nach Byte 72 unterscheiden, galten als gleich."""
    prefix = "A" * 80
    a, b = prefix + "-erster", prefix + "-zweiter"
    assert hash_refresh_token(a) != hash_refresh_token(b)
    assert verify_refresh_token(a, hash_refresh_token(a)) is True
    assert verify_refresh_token(b, hash_refresh_token(a)) is False


def test_refresh_verify_rejects_leftover_bcrypt_hashes():
    """Wer beim Umstieg noch einen bcrypt-Hash stehen hat, meldet sich einmal neu
    an. Ihn zu akzeptieren hiesse, die 72-Byte-Prüfung am Leben zu halten."""
    assert verify_refresh_token("irgendein-token", hash_password("irgendein-token")) is False


# ── SEC-A-13: die Sperre überlebt den Neustart ───────────────────────────────


def test_throttle_counters_survive_a_restart(tmp_path):
    """Die Box startet täglich neu. Ein Zähler im Speicher schenkt einem
    Angreifer jeden Morgen ein frisches Kontingent — in Teil A reproduziert."""
    store = tmp_path / "throttle.json"
    first = FailureThrottle(max_failures=3, window_seconds=900, store_path=store)
    for _ in range(3):
        first.record_failure("ip:10.0.0.9")
    assert first.blocked("ip:10.0.0.9") is True

    # Ein neuer Prozess, wie nach `docker restart`.
    second = FailureThrottle(max_failures=3, window_seconds=900, store_path=store)
    assert second.blocked("ip:10.0.0.9") is True, "Neustart hat die Sperre gelöscht"


def test_throttle_entries_still_expire_on_their_own(tmp_path):
    """Gespeichert werden ZÄHLER, kein Sperr-Flag: niemand bleibt länger
    ausgesperrt als das Fenster. Das war der Einwand aus 24-PRE-2, und er gilt."""
    store = tmp_path / "throttle.json"
    t = FailureThrottle(max_failures=2, window_seconds=1, store_path=store)
    t.record_failure("ip:10.0.0.9")
    t.record_failure("ip:10.0.0.9")
    assert t.blocked("ip:10.0.0.9") is True
    time.sleep(1.1)
    assert t.blocked("ip:10.0.0.9") is False


def test_throttle_without_a_store_still_works():
    """Unter pytest läuft sie ohne Datei — das darf sie nicht anders machen."""
    t = FailureThrottle(max_failures=2, window_seconds=900, store_path=None)
    t.record_failure("k")
    t.record_failure("k")
    assert t.blocked("k") is True
    t.clear("k")
    assert t.blocked("k") is False


# ── SEC-A-07 / SEC-A-12: Konfiguration ───────────────────────────────────────


def test_cors_origins_env_var_is_actually_read(monkeypatch):
    """Das Feld heisst `cors_origins_raw`, compose setzt `CORS_ORIGINS`.
    `extra="ignore"` hat die Abweichung wortlos geschluckt."""
    from app.core.config import Settings

    monkeypatch.setenv("CORS_ORIGINS", "https://erp.example.test")
    assert Settings().cors_origins == ["https://erp.example.test"]


def test_cors_origins_takes_two_origins_with_or_without_spaces(monkeypatch):
    """T-3b: das Deployment hat seit dem Tunnel ZWEI gültige Origins (LAN-IP
    und externe Domain). Die compose-Zeile trennt mit Komma ohne Leerzeichen,
    ein von Hand gepflegtes .env gern mit — beides muss dieselbe Liste ergeben,
    sonst hängt die Erreichbarkeit eines Pfads an einem unsichtbaren Zeichen."""
    from app.core.config import Settings

    monkeypatch.setenv(
        "CORS_ORIGINS",
        "https://10.0.0.6:9443, https://erp.product.example",
    )
    assert Settings().cors_origins == [
        "https://10.0.0.6:9443",
        "https://erp.product.example",
    ]


def test_settings_has_exactly_one_model_config():
    """Es waren zwei, und die zweite gewann still."""
    import ast
    import inspect

    from app.core import config as config_module

    tree = ast.parse(inspect.getsource(config_module))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Settings")
    assigns = [
        t.id
        for stmt in cls.body
        if isinstance(stmt, ast.Assign)
        for t in stmt.targets
        if isinstance(t, ast.Name) and t.id == "model_config"
    ]
    assert len(assigns) == 1, f"{len(assigns)} model_config-Zuweisungen"


# ── SEC-A-06: die Header sind da ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_security_headers_on_every_response(client: AsyncClient):
    r = await client.get("/health")
    assert r.status_code == 200
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert "permissions-policy" in r.headers
