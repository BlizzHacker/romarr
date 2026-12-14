"""Tests for the standalone + remote ROMarr Companion Chrome extension."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

EXT_DIR = Path(__file__).resolve().parents[1] / "desktop" / "chrome-companion"


def test_companion_manifest_is_valid_mv3_with_least_privilege():
    manifest = json.loads((EXT_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    assert manifest["name"] == "ROMarr"
    assert len(manifest["description"]) <= 132
    assert "host_permissions" not in manifest
    assert set(manifest["optional_host_permissions"]) == {"http://*/*", "https://*/*"}
    assert "storage" in manifest["permissions"]
    assert "downloads" in manifest["permissions"]
    assert (EXT_DIR / manifest["background"]["service_worker"]).is_file()
    assert (EXT_DIR / manifest["action"]["default_popup"]).is_file()


def test_companion_packages_reproducibly(tmp_path: Path):
    pkg = EXT_DIR / "package.py"
    z1 = tmp_path / "a.zip"
    z2 = tmp_path / "b.zip"
    subprocess.check_call([sys.executable, str(pkg), str(z1)])
    subprocess.check_call([sys.executable, str(pkg), str(z2)])
    assert z1.read_bytes() == z2.read_bytes()
    with zipfile.ZipFile(z1) as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert "scanner.js" in names
        assert "background.js" in names
        assert "app.html" in names
        assert "app.js" in names
        assert "popup.html" in names
        assert "package.py" not in names


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_scanner_js_extracts_archives_signed_s3_magnets_forms_and_crawl_links():
    script = f"""
    const s = require({json.dumps(str(EXT_DIR / "scanner.js"))});
    const html = `
      <html><head><title>GBA Vault</title></head><body>
        <a href="/files/Metroid%20Fusion%20(USA).gba">Metroid Fusion</a>
        <a href="https://bucket.s3.example.org/obj123?response-content-disposition=attachment%3B%20filename%3D%22Onimusha%20PPSA27836.pkg%22&amp;X-Amz-Signature=abc">Download</a>
        <a href="magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa&dn=Chrono%20Trigger%20(USA)">Magnet</a>
        <a href="/vault/page2">Next Page</a>
        <a href="javascript:alert(1)">Bad</a>
        <a href="data:text/html,bad">BadData</a>
        <a href="vbscript:msgbox(1)">BadVB</a>
        <form action="https://dl3.example.org/download"><input type="hidden" name="mediaId" value="4242"></form>
        <video src="https://cdn.example.org/trailer.mp4"></video>
      </body></html>
    `;
    const res = s.extractFromHtml(html, "https://archive.example.org/vault/gba", "GBA Vault");
    console.log(JSON.stringify(res));
    """
    out = subprocess.check_output(["node", "-e", script], text=True)
    res = json.loads(out)
    urls = {x["url"]: x for x in res["links"]}
    assert "https://archive.example.org/files/Metroid%20Fusion%20(USA).gba" in urls
    assert urls["https://archive.example.org/files/Metroid%20Fusion%20(USA).gba"]["platform"] == "gba"
    s3_url = "https://bucket.s3.example.org/obj123?response-content-disposition=attachment%3B%20filename%3D%22Onimusha%20PPSA27836.pkg%22&X-Amz-Signature=abc"
    assert s3_url in urls
    assert urls[s3_url]["title"] == "Onimusha PPSA27836.pkg"
    assert urls[s3_url]["protocol"] == "direct"
    assert urls[s3_url]["platform"] == "ps5"
    assert any(x["protocol"] == "torrent" and x["title"] == "Chrono Trigger (USA)" for x in res["links"])
    assert any("mediaId=4242" in x["url"] for x in res["links"])
    assert any(x["category"] == "media" and x["url"].endswith("trailer.mp4") for x in res["links"])
    assert not any(x["url"].startswith(("javascript:", "data:", "vbscript:")) for x in res["links"])
    assert "https://archive.example.org/vault/page2" in res["crawlCandidates"]
