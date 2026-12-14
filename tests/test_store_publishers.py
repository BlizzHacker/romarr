"""Tests for automated Chrome Web Store, Edge Add-ons, and store-publish workflow."""
from __future__ import annotations

import io
import json
import sys
import urllib.parse
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "stores"))

import publish_chrome_store as cws  # type: ignore[import-not-found]
import publish_edge_addons as edge  # type: ignore[import-not-found]


class _FakeResp(io.BytesIO):
    def __init__(self, payload: bytes, headers: dict[str, str] | None = None):
        super().__init__(payload)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def test_cws_version_normalization_and_dry_run_build(tmp_path: Path):
    assert cws.normalize_cws_version("v1.30.0") == "1.30.0"
    assert cws.normalize_cws_version("1.30.1-beta.1") == "1.30.1"
    with pytest.raises(ValueError):
        cws.normalize_cws_version("not-a-version")

    out = tmp_path / "cws.zip"
    built = cws.build_zip("v1.30.0", out)
    assert built.is_file()
    with zipfile.ZipFile(built) as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["version"] == "1.30.0"
        assert "app.html" in zf.namelist()


def test_cws_oauth_upload_and_publish_flow(tmp_path: Path):
    zip_path = tmp_path / "pkg.zip"
    zip_path.write_bytes(b"PK\x03\x04fake")
    seen = []

    def fake_urlopen(req, timeout=30):
        seen.append((req.method, req.full_url, dict(req.header_items())))
        parsed = urllib.parse.urlparse(req.full_url)
        if parsed.hostname == "oauth2.googleapis.com":
            return _FakeResp(json.dumps({"access_token": "tok-123"}).encode())
        if parsed.path.startswith("/upload/chromewebstore/"):
            return _FakeResp(json.dumps({"uploadState": "SUCCESS"}).encode())
        return _FakeResp(json.dumps({"status": ["OK"]}).encode())

    tok = cws.fetch_access_token("cid", "csec", "rtok", urlopen=fake_urlopen)
    assert tok == "tok-123"
    up = cws.upload_package("njocldebnlelmbaolckbcagpjmlmeemg", zip_path, tok, urlopen=fake_urlopen)
    assert up["uploadState"] == "SUCCESS"
    pub = cws.publish_item("njocldebnlelmbaolckbcagpjmlmeemg", tok, urlopen=fake_urlopen)
    assert pub["status"] == ["OK"]
    assert len(seen) == 3


def test_edge_addons_upload_and_submit(tmp_path: Path):
    zip_path = tmp_path / "pkg.zip"
    zip_path.write_bytes(b"PK\x03\x04fake")

    def fake_urlopen(req, timeout=30):
        return _FakeResp(b"{}", headers={"Location": "https://api.addons.microsoftedge.microsoft.com/op/1"})

    op1 = edge.upload_draft("prod-1", "cid-1", "key-1", zip_path, urlopen=fake_urlopen)
    op2 = edge.publish_submission("prod-1", "cid-1", "key-1", urlopen=fake_urlopen)
    assert op1.endswith("/op/1") and op2.endswith("/op/1")


def test_store_publish_workflow_uses_pinned_shas_and_read_permissions():
    wf = (ROOT / ".github" / "workflows" / "store-publish.yml").read_text(encoding="utf-8")
    assert "permissions:\n  contents: read" in wf
    assert "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1" in wf
    assert "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0" in wf
    assert "njocldebnlelmbaolckbcagpjmlmeemg" in wf
