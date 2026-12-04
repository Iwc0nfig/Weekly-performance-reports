"""The email's logos. Both are linked (Gmail doesn't show embedded ones): the client's from its URL
(TenantDataTable.LogoUrl), ours from config.toml. The downloaded client logo and the logos/ file are also
the attachment of delayed emails."""

from __future__ import annotations

import base64
import io
import struct
from pathlib import Path

import httpx
from PIL import Image, UnidentifiedImageError

from .config import SETTINGS, path

_CFG = SETTINGS["logos"]
LOGO_DIR = path(_CFG["dir"])  # resolved against the project folder, whatever the working directory
LOGO_BOX = tuple(_CFG["box"])  # max width, max height in px
# Our own logo, at the end of every email.
FOOTER_LOGO_URL = _CFG["footer_url"]
FOOTER_LOGO_SIZE = tuple(_CFG["footer_size"])  # width/height attributes: the linked image is larger
WHEELSYS_LOGO = _CFG["footer_file"]


def logo_from_url(url: str | None, client: httpx.Client | None = None) -> str | None:
    """The client logo at url, shrunk to its display size, as a data: URI.

    None (the email goes without a logo) when there's no URL, it can't be downloaded, or it isn't an image.
    The email links url itself; this copy gives its display size and is the delayed emails' attachment.
    """
    if not url:
        return None
    try:
        response = (client or httpx).get(url, timeout=_CFG["url_timeout_s"], follow_redirects=True)
        response.raise_for_status()
    except (httpx.HTTPError, httpx.InvalidURL):
        return None
    return _embed(response.content, LOGO_BOX)


def embedded_size(uri: str | None) -> tuple[int, int] | None:
    """(width, height) of the image in a data: URI, or None without one."""
    return image_size(base64.b64decode(uri.split(",", 1)[1])) if uri else None


def wheelsys_logo_data_uri(folder: Path = LOGO_DIR) -> str | None:
    """Our logo file as a data: URI, bytes unchanged, or None if missing or not a PNG/JPEG."""
    path = folder / WHEELSYS_LOGO
    if not path.is_file():
        return None
    data = path.read_bytes()
    if not image_size(data):
        return None
    mime = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


def _embed(data: bytes, box: tuple[int, int]) -> str | None:
    """The image shrunk to its display size (fits box) as a data: URI, or None if it isn't an image."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            fmt = img.format
            img.thumbnail(box, Image.Resampling.LANCZOS)  # shrinks only, keeps the aspect ratio
            buf = io.BytesIO()
            img.save(buf, format=fmt, **({"quality": 95} if fmt == "JPEG" else {}))
    except (UnidentifiedImageError, OSError):
        return None
    mime = Image.MIME.get(fmt, "application/octet-stream")
    return f"data:{mime};base64,{base64.b64encode(buf.getvalue()).decode()}"


# JPEG start-of-frame markers (they hold the size); C4/C8/CC are other segment types.
_JPEG_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def image_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) of a PNG or JPEG, or None if it isn't one."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 <= len(data) and data[i] == 0xFF:
            if data[i + 1] in _JPEG_SOF:
                height, width = struct.unpack(">HH", data[i + 5 : i + 9])
                return width, height
            i += 2 + struct.unpack(">H", data[i + 2 : i + 4])[0]
    return None
