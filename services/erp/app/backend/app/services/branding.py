"""Logos and the installation's own name (NI-2, 2026-09-25).

Until NI-2 the logos were files in the image (`app/static/logos/`), put there by
hand, and the app logo was the tenant B mark compiled into the frontend. Neither
survives a second installation: `app/static` is not a volume, so a logo copied
into a container is gone on the next rebuild, and a compiled-in mark is some
other company's.

Now there is exactly one place logos live — `/app/data/logos`, which IS the data
volume — and one way in: an upload that is shrunk on arrival. The original is
not kept.

── Why the upload is shrunk (measured in NI-0, WeasyPrint, `max-width: 170px`) ──

    no logo                        11.0 KB invoice PDF
    tenant B JPEG 1947×1080 (108 KB) 119.7 KB
    the same at 600 px, JPEG q85   28.7 KB
    400 px PNG                     25.8 KB

170 CSS px on the invoice are ~45 mm; 600 px there are ~340 dpi, which is more
than print needs. So: longest edge 600 px, PNG where the logo has transparency
(a JPEG would paint the transparent corners black or white), JPEG q85
otherwise, and a 360 px PNG for mail next to it (`newsletter.MAIL_LOGO_SUFFIX`)
— the file a newsletter embeds in front of 92 recipients.

── What is NOT accepted ──

SVG. It is the one image format that can carry script, and these files are
served from our own origin under /media/logos: an SVG opened directly there
would run in the app's origin. A raster logo cannot. The installation's own
logos that migration `e7b2c9d4a1f6` carried over from the image are SVG — they
are ours, not an upload, and nothing writes an SVG here afterwards.
"""
from __future__ import annotations

import io
import logging
import secrets
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Optional

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.app_setting import AppSetting

logger = logging.getLogger(__name__)

APP_DIR = Path(__file__).resolve().parent.parent  # backend/app/
DATA_DIR = Path("/app/data")
#: Everything under here is public (/media/logos): logos are printed on every
#: invoice anyway, and a mail recipient's client has to be able to fetch one.
LOGOS_DIR = DATA_DIR / "logos"
LOGOS_URL_PREFIX = "logos/"
#: The prefix `logo_path` carried before NI-2 (relative to app/). Still resolved
#: so a database restored from before the migration renders its letterhead.
LEGACY_PREFIX = "static/"

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
#: A decompression bomb is a small file with a huge canvas. Pillow warns at
#: ~89 MP; a logo has no business near that.
MAX_SOURCE_PIXELS = 40_000_000
ACCEPTED_FORMATS = {"PNG", "JPEG", "WEBP"}

#: Longest edge of the invoice/app logo and of the mail logo, in pixels.
LOGO_EDGE = 600
MAIL_LOGO_EDGE = 360
#: Above this a transparent PNG is reduced to a 256-colour palette. Logos are
#: flat artwork, so the palette is visually lossless where it matters.
PNG_SOFT_LIMIT = 40 * 1024
JPEG_QUALITY = 85

#: Same convention as `services/newsletter.MAIL_LOGO_SUFFIX`, which reads it.
MAIL_SUFFIX = "-email"

# ── app_settings keys for the installation itself ────────────────────────────
INSTANCE_NAME = "instance_name"
INSTANCE_LOGO = "instance_logo"
INSTANCE_LOGO_DARK = "instance_logo_dark"
INSTANCE_KEYS = (INSTANCE_NAME, INSTANCE_LOGO, INSTANCE_LOGO_DARK)
INSTANCE_NAME_MAX = 60


class LogoError(ValueError):
    """The upload is not a logo we can use. The message is shown to the admin."""


@dataclass(frozen=True)
class ProcessedLogo:
    data: bytes
    ext: str  # "png" | "jpg"
    width: int
    height: int
    mail_png: bytes


# ── resolving ────────────────────────────────────────────────────────────────


def logo_file(logo_path: Optional[str]) -> Optional[Path]:
    """The file behind a stored logo path, or None.

    One resolver for the PDF, the mail logo and the settings screen, so the
    three cannot disagree about where a logo is. A path that leaves its base
    directory (`logos/../../etc/passwd`) resolves to None rather than being
    trusted — the column is only ever written by the upload route, but a
    restored dump is not the upload route.
    """
    if not logo_path:
        return None
    if logo_path.startswith(LEGACY_PREFIX):
        base, rel = APP_DIR / "static", logo_path[len(LEGACY_PREFIX):]
    elif logo_path.startswith(LOGOS_URL_PREFIX):
        base, rel = LOGOS_DIR, logo_path[len(LOGOS_URL_PREFIX):]
    else:
        return None
    candidate = (base / rel).resolve()
    try:
        candidate.relative_to(base.resolve())
    except ValueError:
        return None
    return candidate


def logo_url(logo_path: Optional[str]) -> Optional[str]:
    """The browser URL of a stored logo (relative, /media/...), or None.

    `main.py` mounts /media/logos -> LOGOS_DIR, so /media/ + the stored path is
    the URL. A legacy `static/` path has no URL since NI-2 b: the files left
    the image and `/media/static` is no longer mounted. `logo_file` still
    resolves it, for a restored old dump whose files someone put back by hand.
    """
    if not logo_path or logo_path.startswith(LEGACY_PREFIX) or logo_file(logo_path) is None:
        return None
    return f"/media/{logo_path}"


def mail_sibling(logo_path: str) -> str:
    """`logos/x-abc.jpg` -> `logos/x-abc-email.png` (the mail fassung)."""
    path = PurePosixPath(logo_path)
    return str(path.with_name(path.stem + MAIL_SUFFIX + ".png"))


# ── processing ───────────────────────────────────────────────────────────────


def _has_alpha(img: Image.Image) -> bool:
    if img.mode in ("RGBA", "LA", "PA"):
        lo, _ = img.getchannel("A").getextrema()
        return lo < 255
    if img.mode == "P" and "transparency" in img.info:
        return True
    return False


def _png_bytes(img: Image.Image) -> bytes:
    """PNG, reduced to a palette when the full-colour file is heavy."""
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    full = buf.getvalue()
    if len(full) <= PNG_SOFT_LIMIT:
        return full
    quantized = img.quantize(colors=256, method=Image.Quantize.FASTOCTREE)
    buf = io.BytesIO()
    quantized.save(buf, "PNG", optimize=True)
    small = buf.getvalue()
    return small if len(small) < len(full) else full


def _fit(img: Image.Image, edge: int) -> Image.Image:
    out = img.copy()
    out.thumbnail((edge, edge), Image.Resampling.LANCZOS)  # only ever shrinks
    return out


def process_logo(raw: bytes) -> ProcessedLogo:
    """Validate and shrink an uploaded logo. Raises LogoError with a readable reason."""
    if not raw:
        raise LogoError("The file is empty.")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise LogoError("The file is larger than 5 MB.")
    try:
        probe = Image.open(io.BytesIO(raw))
        fmt = probe.format
        width, height = probe.size
    except (UnidentifiedImageError, OSError):
        raise LogoError("This is not an image we can read. Use PNG, JPEG or WebP.")
    if fmt not in ACCEPTED_FORMATS:
        raise LogoError("Use PNG, JPEG or WebP. SVG and other formats are not accepted.")
    if width * height > MAX_SOURCE_PIXELS:
        raise LogoError("The image is too large (more than 40 megapixels).")
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except (OSError, Image.DecompressionBombError):
        raise LogoError("The image could not be decoded.")
    img = ImageOps.exif_transpose(img)

    alpha = _has_alpha(img)
    img = img.convert("RGBA" if alpha else "RGB")
    main = _fit(img, LOGO_EDGE)
    if alpha:
        data, ext = _png_bytes(main), "png"
    else:
        buf = io.BytesIO()
        main.save(buf, "JPEG", quality=JPEG_QUALITY, optimize=True)
        data, ext = buf.getvalue(), "jpg"
    mail = _png_bytes(_fit(img, MAIL_LOGO_EDGE))
    return ProcessedLogo(data=data, ext=ext, width=main.width, height=main.height, mail_png=mail)


# ── storing ──────────────────────────────────────────────────────────────────


def _write(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def remove_logo_files(logo_path: Optional[str]) -> None:
    """Delete a logo and its mail sibling — only ever under LOGOS_DIR.

    A legacy `static/` path is never deleted: that file is part of the image.
    """
    if not logo_path or not logo_path.startswith(LOGOS_URL_PREFIX):
        return
    for rel in (logo_path, mail_sibling(logo_path)):
        f = logo_file(rel)
        if f is not None and f.is_file():
            try:
                f.unlink()
            except OSError:  # pragma: no cover - a stale file is harmless
                logger.warning("could not remove old logo file %s", f)


def store_logo(stem: str, processed: ProcessedLogo) -> str:
    """Write the logo + its mail fassung; returns the new `logos/...` path.

    The random part of the name is what makes a replaced logo show up at once:
    the browser and every mail client cache /media/ URLs, and the same name
    would keep serving the old picture.
    """
    LOGOS_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{stem}-{secrets.token_hex(4)}.{processed.ext}"
    rel = LOGOS_URL_PREFIX + name
    _write(LOGOS_DIR / name, processed.data)
    _write(LOGOS_DIR / PurePosixPath(mail_sibling(rel)).name, processed.mail_png)
    return rel


# ── the installation's own name and logo ─────────────────────────────────────


async def _get(session: AsyncSession, key: str) -> str:
    row = await session.get(AppSetting, key)
    return (row.value or "").strip() if row is not None else ""


async def instance_branding(session: AsyncSession) -> dict[str, Optional[str]]:
    """What the login page and the app header show.

    A fresh installation has no name and no logo; the frontend then shows the
    product name as text. Empty is returned as empty rather than filled with
    a default here, so the screen can tell "not set" from a chosen name.
    """
    name = await _get(session, INSTANCE_NAME)
    light = await _get(session, INSTANCE_LOGO)
    dark = await _get(session, INSTANCE_LOGO_DARK)
    return {
        "name": name,
        "logo_url": logo_url(light or None),
        "logo_dark_url": logo_url(dark or None),
    }


async def set_instance_value(
    session: AsyncSession, key: str, value: Optional[str], user_id: Optional[int]
) -> Optional[str]:
    """Write one instance key; returns the PREVIOUS value (for file cleanup).

    Does not commit — the caller does, so a failing upload leaves no row behind.
    """
    from datetime import datetime

    if key not in INSTANCE_KEYS:
        raise KeyError(key)  # wiring bug
    row = await session.get(AppSetting, key)
    previous = row.value if row is not None else None
    if row is None:
        row = AppSetting(key=key)
    row.value = value
    row.updated_at = datetime.utcnow()
    row.updated_by_user_id = user_id
    session.add(row)
    return previous
