"""External package downloads require HTTPS; local health probes are unchanged."""
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
PROTOCOLS = "curl --proto '=https' --proto-redir '=https' "


@pytest.mark.parametrize(("filename", "marker"), [
    ("scripts/apple/generate.sh", '-o "$tools/xcodegen.zip"'),
    ("scripts/release/fetch_release_asset.sh", '-o "$dest/$asset"'),
    ("proxmox/ct/update.sh", "https://api.github.com/repos/${REPO}/releases/latest"),
    ("proxmox/ct/update.sh", '"$url" -o /tmp/romarr-update.tar.gz'),
    ("Dockerfile", "https://github.com/ip7z/7zip/releases/download/"),
])
def test_external_download_requires_https(filename, marker):
    """Reject non-HTTPS initial requests and redirect targets."""
    lines = [
        line for line in (ROOT / filename).read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#") and marker in line
        and ("curl " in line or "wget " in line)
    ]
    assert len(lines) == 1
    assert PROTOCOLS in lines[0]


def test_lxc_health_probes_remain_local_http():
    """Do not change the updater's deliberate loopback health checks."""
    source = (ROOT / "proxmox/ct/update.sh").read_text(encoding="utf-8")
    probes = [line for line in source.splitlines() if 'http://127.0.0.1:' in line]
    assert len(probes) == 2
    assert all(PROTOCOLS not in line and 'curl -fsS' in line for line in probes)


def test_container_curl_is_build_only():
    """Keep the downloader in the temporary, removed build dependency group."""
    source = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "apk add --no-cache --virtual .sevenzip-fetch xz curl;" in source
    assert "apk del .sevenzip-fetch;" in source
