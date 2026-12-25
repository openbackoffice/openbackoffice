"""The build-time download of the speaker separation models (no network here)."""
import hashlib
import importlib.util
import io
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "fetch_meeting_models.py"
spec = importlib.util.spec_from_file_location("fetch_meeting_models", SCRIPT)
models = importlib.util.module_from_spec(spec)
spec.loader.exec_module(models)

MODEL = b"the model the threshold was measured with"
PIN = hashlib.sha256(MODEL).hexdigest()


def serve(monkeypatch: pytest.MonkeyPatch, data: bytes) -> None:
    monkeypatch.setattr(models.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(data))


@pytest.mark.parametrize("served", [MODEL, MODEL + b"metadata added upstream"])
def test_the_pinned_bytes_are_kept_and_nothing_after_them(monkeypatch, served):
    serve(monkeypatch, served)
    assert models.fetch("https://example.com/m", PIN, len(MODEL)) == MODEL


@pytest.mark.parametrize("served", [b"X" + MODEL[1:], MODEL[:-1], b""])
def test_a_changed_model_stops_the_build(monkeypatch, served):
    serve(monkeypatch, served)
    with pytest.raises(SystemExit, match="Checksum mismatch"):
        models.fetch("https://example.com/m", PIN, len(MODEL))


def test_without_a_size_the_whole_file_is_checked(monkeypatch):
    serve(monkeypatch, MODEL + b"more")
    with pytest.raises(SystemExit, match="Checksum mismatch"):
        models.fetch("https://example.com/m", PIN)
