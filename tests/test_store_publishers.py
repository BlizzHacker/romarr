"""Tests for automated Chrome Web Store v2, Edge Add-ons, and store-publish workflow."""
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


def test_cws_v2_oauth_async_upload_poll_and_publish(tmp_path: Path):
    zip_path = tmp_path / "pkg.zip"
    zip_path.write_bytes(b"PK\x03\x04fake")
    seen = []
    poll_count = {"n": 0}

    def fake_urlopen(req, timeout=30):
        seen.append((req.method, req.full_url))
        parsed = urllib.parse.urlparse(req.full_url)
        if parsed.hostname == "oauth2.googleapis.com":
            return _FakeResp(json.dumps({"access_token": "tok-123"}).encode())
        if parsed.path.endswith(":upload"):
            return _FakeResp(json.dumps({"uploadState": "IN_PROGRESS"}).encode())
        if parsed.path.endswith(":fetchStatus"):
            poll_count["n"] += 1
            state = "IN_PROGRESS" if poll_count["n"] == 1 else "SUCCEEDED"
            return _FakeResp(json.dumps({"lastAsyncUploadState": state}).encode())
        if parsed.path.endswith(":publish"):
            return _FakeResp(json.dumps({"state": "PENDING_REVIEW"}).encode())
        raise AssertionError(f"Unexpected URL: {req.full_url}")

    tok = cws.fetch_access_token("cid", "csec", "rtok", urlopen=fake_urlopen)
    assert tok == "tok-123"
    up = cws.upload_package(
        cws.DEFAULT_PUBLISHER_ID,
        cws.DEFAULT_ITEM_ID,
        zip_path,
        tok,
        poll_interval=0.0,
        urlopen=fake_urlopen,
        sleep=lambda _: None,
    )
    assert up["uploadState"] == "SUCCEEDED"
    assert poll_count["n"] == 2
    pub = cws.publish_item(cws.DEFAULT_PUBLISHER_ID, cws.DEFAULT_ITEM_ID, tok, urlopen=fake_urlopen)
    assert pub["state"] == "PENDING_REVIEW"
    assert any(m == "POST" and u.endswith(":upload") for m, u in seen)


def test_cws_v2_publish_rejects_failed_state():
    def fake_urlopen(req, timeout=30):
        return _FakeResp(json.dumps({"state": "REJECTED", "statusDetail": ["NOT_AUTHORIZED"]}).encode())

    with pytest.raises(RuntimeError, match="NOT_AUTHORIZED"):
        cws.publish_item(cws.DEFAULT_PUBLISHER_ID, cws.DEFAULT_ITEM_ID, "tok", urlopen=fake_urlopen)


def test_edge_addons_upload_poll_and_submit(tmp_path: Path):
    zip_path = tmp_path / "pkg.zip"
    zip_path.write_bytes(b"PK\x03\x04fake")
    polls = {"n": 0}

    def fake_urlopen(req, timeout=30):
        if req.method == "POST":
            return _FakeResp(b"{}", headers={"Location": "https://api.addons.microsoftedge.microsoft.com/op/1"})
        polls["n"] += 1
        status = "InProgress" if polls["n"] == 1 else "Succeeded"
        return _FakeResp(json.dumps({"status": status}).encode())

    op1 = edge.upload_draft("prod-1", "cid-1", "key-1", zip_path, urlopen=fake_urlopen)
    res1 = edge.poll_operation(op1, "cid-1", "key-1", poll_interval=0.0, urlopen=fake_urlopen, sleep=lambda _: None)
    assert res1["status"] == "Succeeded"
    op2 = edge.publish_submission("prod-1", "cid-1", "key-1", urlopen=fake_urlopen)
    res2 = edge.poll_operation(op2, "cid-1", "key-1", poll_interval=0.0, urlopen=fake_urlopen, sleep=lambda _: None)
    assert res2["status"] == "Succeeded"

    # Relative operation IDs must map to upload vs publish status endpoints
    op_upload_id = edge.upload_draft(
        "prod-1", "cid-1", "key-1", zip_path,
        urlopen=lambda req, timeout=30: _FakeResp(b"{}", headers={"Location": "op-up-99"}),
    )
    assert op_upload_id.endswith("/v1/products/prod-1/submissions/draft/package/operations/op-up-99")
    op_pub_id = edge.publish_submission(
        "prod-1", "cid-1", "key-1",
        urlopen=lambda req, timeout=30: _FakeResp(b"{}", headers={"Location": "op-pub-77"}),
    )
    assert op_pub_id.endswith("/v1/products/prod-1/submissions/operations/op-pub-77")


def test_edge_addons_poll_raises_on_failed_operation():
    def fake_urlopen(req, timeout=30):
        return _FakeResp(json.dumps({"status": "Failed", "errorCode": "NoModulesUpdated", "message": "Same version"}).encode())

    with pytest.raises(RuntimeError, match="NoModulesUpdated"):
        edge.poll_operation(
            "https://api.addons.microsoftedge.microsoft.com/op/2",
            "cid-1",
            "key-1",
            poll_interval=0.0,
            urlopen=fake_urlopen,
            sleep=lambda _: None,
        )


def test_store_publish_workflow_guards_prereleases_and_uses_pinned_shas():
    wf = (ROOT / ".github" / "workflows" / "store-publish.yml").read_text(encoding="utf-8")
    assert "permissions:\n  contents: read" in wf
    assert "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1" in wf
    assert "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0" in wf
    assert "!github.event.release.prerelease" in wf
    assert "ssh://aur@aur.archlinux.org/romarr.git" in wf
    assert "git diff --cached --quiet" in wf
    assert "release_cli.py release-info" in wf
    assert "njocldebnlelmbaolckbcagpjmlmeemg" in wf
