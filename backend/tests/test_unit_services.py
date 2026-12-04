"""Unit tests for pure helpers: device/location summaries, upload sniffing/cleaning,
and secret masking. No database or network required."""
import io
from pathlib import Path

import pytest
from fastapi import HTTPException, UploadFile

from app.core.config import get_settings
from app.core.uploads import _sniff, clean_image, public_dir, save_public_image
from app.services import client_info
from tests.images import jpeg_bytes, png_bytes

IPHONE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
             "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
CHROME_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


# ---------------------------------------------------------------- device_summary
def test_device_summary_parses_phone_and_desktop():
    assert "iPhone" in client_info.device_summary(IPHONE_UA)
    assert "iOS" in client_info.device_summary(IPHONE_UA)
    win = client_info.device_summary(CHROME_UA)
    assert "Windows" in win and "Chrome" in win


def test_device_summary_handles_missing_and_garbage():
    assert client_info.device_summary(None) is None
    assert client_info.device_summary("   ") is None
    out = client_info.device_summary("curl/8.0")
    assert out is None or isinstance(out, str)


# ---------------------------------------------------------------- location_summary
def test_location_prefers_cdn_geo_headers():
    headers = {"cf-ipcountry": "GH", "cf-ipcity": "Accra"}
    assert client_info.location_summary("8.8.8.8", headers) == "Accra, GH"
    assert client_info.location_summary("8.8.8.8", {"x-vercel-ip-country": "NG"}) == "NG"
    # Cloudflare's "XX"/"T1" mean unknown/Tor — treated as no country, and a private IP never hits the network
    assert client_info.location_summary("192.168.1.1", {"cf-ipcountry": "XX"}) is None


def test_location_ignores_private_and_bad_ips():
    assert client_info.location_summary("192.168.1.10") is None      # LAN — never looked up
    assert client_info.location_summary("127.0.0.1") is None
    assert client_info.location_summary("testclient") is None
    assert client_info.location_summary(None) is None


def test_location_uses_cached_lookup(monkeypatch):
    calls = []

    class Resp:
        ok = True

        def json(self):
            return {"success": True, "city": "Kumasi", "country": "Ghana"}

    def fake_get(url, timeout):
        calls.append(url)
        return Resp()

    monkeypatch.setattr(client_info.requests, "get", fake_get)
    client_info._cache.clear()
    assert client_info.location_summary("41.66.1.1") == "Kumasi, Ghana"
    assert client_info.location_summary("41.66.1.1") == "Kumasi, Ghana"
    assert len(calls) == 1                                             # second call served from cache


# ---------------------------------------------------------------- upload sniffing
def test_sniff_recognises_images_pdf_and_rejects_executables():
    assert _sniff(png_bytes()[:16]) == "png"
    assert _sniff(jpeg_bytes()[:16]) == "jpg"
    assert _sniff(b"%PDF-1.7 rest") == "pdf"
    assert _sniff(b"MZ" + b"\x90" * 14) is None                       # Windows executable
    assert _sniff(b"#!/bin/sh\nevil") is None                        # script
    assert _sniff(b"") is None


# ---------------------------------------------------------------- image cleaning
def test_clean_image_strips_metadata_and_reencodes():
    out, kind = clean_image(jpeg_bytes(with_gps=True))
    assert kind == "jpg" and out.startswith(b"\xff\xd8\xff")
    assert b"SecretPhoneBrand" not in out and b"Exif" not in out[:200]


def test_clean_image_rejects_non_images():
    with pytest.raises(HTTPException) as e:
        clean_image(b"MZ" + b"\x00" * 100)
    assert e.value.status_code == 415


def test_clean_image_rejects_decompression_bomb():
    from PIL import Image
    im = Image.new("RGB", (1, 1))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    # a PNG header claiming absurd dimensions is refused by Pillow's pixel guard
    huge = buf.getvalue()[:33] + (200_000).to_bytes(4, "big") * 2 + buf.getvalue()[41:]
    with pytest.raises(HTTPException):
        clean_image(huge)


# ---------------------------------------------------------------- save_public_image
def test_save_public_image_stores_clean_random_file(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "upload_dir", str(tmp_path))
    up = UploadFile(filename="photo.png", file=io.BytesIO(png_bytes()))
    url = save_public_image(up)
    assert url.startswith("/uploads/") and url.endswith(".png")
    stored = public_dir() / url.rsplit("/", 1)[1]
    assert stored.is_file() and stored.read_bytes() != png_bytes()   # re-encoded, not the raw upload
    # a second upload gets a different random name (no path/filename tricks)
    up2 = UploadFile(filename="../../etc/passwd.png", file=io.BytesIO(png_bytes()))
    assert save_public_image(up2).rsplit("/", 1)[1] != url.rsplit("/", 1)[1]


def test_save_public_image_rejects_executable(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "upload_dir", str(tmp_path))
    up = UploadFile(filename="evil.exe", file=io.BytesIO(b"MZ" + b"\x00" * 100))
    with pytest.raises(HTTPException) as e:
        save_public_image(up)
    assert e.value.status_code == 415
    assert list(Path(tmp_path).rglob("*")) == [] or not any(public_dir().iterdir())
