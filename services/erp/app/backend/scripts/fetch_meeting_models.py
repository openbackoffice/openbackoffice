"""Fetch the speaker separation models into the image (MEET-2). Build time only.

    python scripts/fetch_meeting_models.py /opt/bf2-models/diarization

Run by the Dockerfile, so the models are part of the image the box builds on
every deploy: nothing to install on the host, nothing to download while a
meeting is processed, and the build fails loudly if a file changes upstream.
Each download is checked against the sha256 pinned here before it is kept.

The embedding model is pinned by its first EMBEDDING_SIZE bytes. On 2026-12-07
upstream replaced the release file in place: the same bytes plus 39 bytes of
metadata (`feature_normalize_type = global-mean`), and every build stopped on the
checksum. That metadata is not cosmetic: sherpa-onnx then normalises the audio
and returns different voice vectors (cosine 0.21 to the old ones for the same
audio), while `meeting_diarization_threshold` is set for the old ones. So the
image keeps the bytes the threshold belongs to. Moving to the new file means
measuring the threshold again, not changing a checksum.

The models (attribution is a condition of CC-BY-4.0):

  segmentation.onnx  pyannote segmentation-3.0, ONNX export by k2-fsa/sherpa-onnx.
                     MIT, (c) 2022 CNRS. https://huggingface.co/pyannote/segmentation-3.0
  embedding.onnx     WeSpeaker ResNet34-LM trained on VoxCeleb, ONNX by
                     k2-fsa/sherpa-onnx. CC-BY-4.0 (the VoxCeleb licence),
                     https://github.com/wenet-e2e/wespeaker
"""
import hashlib
import io
import os
import sys
import tarfile
import urllib.request
from typing import Optional

RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download/"

SEGMENTATION = (
    RELEASES + "speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
    "24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488",
    "sherpa-onnx-pyannote-segmentation-3-0/model.onnx",
    "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079",
)
EMBEDDING = (
    RELEASES + "speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx",
    "e9848563da86f263117134dfd7ad63c92355b37de492b55e325400c9d9c39012",
)
EMBEDDING_SIZE = 26530550


def fetch(url: str, sha256: str, size: Optional[int] = None) -> bytes:
    """The file at `url`, or its first `size` bytes; the checksum covers what is returned."""
    with urllib.request.urlopen(url, timeout=300) as response:
        data = response.read()[:size]
    got = hashlib.sha256(data).hexdigest()
    if got != sha256:
        raise SystemExit(f"Checksum mismatch for {url}: expected {sha256}, got {got}")
    return data


def write(path: str, data: bytes) -> None:
    tmp = path + ".tmp"
    with open(tmp, "wb") as out:
        out.write(data)
    os.replace(tmp, path)


def main(target: str) -> None:
    os.makedirs(target, exist_ok=True)

    url, sha, member, member_sha = SEGMENTATION
    with tarfile.open(fileobj=io.BytesIO(fetch(url, sha)), mode="r:bz2") as archive:
        model = archive.extractfile(member)
        if model is None:
            raise SystemExit(f"{member} is not in {url}")
        data = model.read()
    if hashlib.sha256(data).hexdigest() != member_sha:
        raise SystemExit(f"Checksum mismatch for {member}")
    write(os.path.join(target, "segmentation.onnx"), data)

    url, sha = EMBEDDING
    write(os.path.join(target, "embedding.onnx"), fetch(url, sha, EMBEDDING_SIZE))
    print(f"Speaker separation models in {target}: segmentation.onnx, embedding.onnx")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/opt/bf2-models/diarization")
