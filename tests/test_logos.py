import base64
import io
import struct

import httpx
import pytest
from PIL import Image

from weekly_reports.logos import embedded_size, image_size, logo_from_url, wheelsys_logo_data_uri


def _jpeg(size):
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, format="JPEG")
    return buf.getvalue()


def _embedded(uri):
    assert uri.startswith("data:image/jpeg;base64,")
    return base64.b64decode(uri.split(",", 1)[1])


def _http(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_image_size_reads_png_and_jpeg():
    png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 600, 100)
    assert image_size(png) == (600, 100)
    # A real (Pillow-written) JPEG has APP segments before the size marker.
    assert image_size(_jpeg((326, 217))) == (326, 217)
    assert image_size(b"not an image") is None


def test_logo_from_url_is_embedded_as_data_uri():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        # S3 may label a logo image/png although it's a JPEG: the bytes decide, not the header.
        return httpx.Response(200, content=_jpeg((60, 20)), headers={"content-type": "image/png"})

    uri = logo_from_url("https://cdn.example/60016/setup/CompanyLogo.png", _http(handler))
    assert seen == ["https://cdn.example/60016/setup/CompanyLogo.png"]
    assert image_size(_embedded(uri)) == (60, 20)  # already fits the box: not enlarged


def test_logo_is_shrunk_to_its_display_size():
    # Its size becomes the email's width/height, and it is what a delayed email attaches:
    # it fits 220x48, aspect kept.
    client = _http(lambda request: httpx.Response(200, content=_jpeg((326, 217))))
    assert embedded_size(logo_from_url("https://cdn.example/logo.jpg", client)) == (72, 48)
    assert embedded_size(None) is None


@pytest.mark.parametrize(
    "url,response",
    [
        (None, None),  # TenantDataTable has no LogoUrl
        ("https://cdn.example/logo.png", httpx.Response(404)),
        ("https://cdn.example/logo.png", httpx.Response(200, content=b"not an image")),
    ],
)
def test_no_logo_without_a_url_or_an_image(url, response):
    assert logo_from_url(url, _http(lambda request: response)) is None


def test_no_logo_when_the_server_is_unreachable():
    def handler(request):
        raise httpx.ConnectError("unreachable", request=request)

    assert logo_from_url("https://cdn.example/logo.png", _http(handler)) is None


def test_wheelsys_logo_is_embedded_exactly_as_given(tmp_path):
    # The file byte for byte: no trimming, no resizing (it's sized by hand).
    Image.new("RGB", (1833, 211), "white").save(tmp_path / "wheelsys.png")
    uri = wheelsys_logo_data_uri(tmp_path)
    assert uri.startswith("data:image/png;base64,")
    assert base64.b64decode(uri.split(",", 1)[1]) == (tmp_path / "wheelsys.png").read_bytes()


def test_logos_found_from_any_working_directory(tmp_path, monkeypatch):
    # The tool (and pytest) may be started outside the project folder: logos must still be found.
    monkeypatch.chdir(tmp_path)
    assert wheelsys_logo_data_uri() is not None


def test_no_wheelsys_logo_without_the_file_or_when_not_an_image(tmp_path):
    assert wheelsys_logo_data_uri(tmp_path) is None
    (tmp_path / "wheelsys.png").write_bytes(b"not an image")
    assert wheelsys_logo_data_uri(tmp_path) is None
