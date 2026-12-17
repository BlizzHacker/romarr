"""The native Apple apps and their workflow: pinned, gated, secret-free for pull requests, and store-ready."""
from __future__ import annotations

import os
import plistlib
import re
import stat
import struct
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/apple.yml"
APPLE = ROOT / "desktop/apple"
SCRIPTS = ROOT / "scripts/apple"


def jobs() -> dict[str, str]:
    """Each job's text, split on the two-space-indented job names."""
    body = WORKFLOW.read_text(encoding="utf-8").split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z][a-z0-9-]*):\n", body, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def run_blocks(text: str):
    """Every `run:` script body in a workflow fragment."""
    lines = text.splitlines()
    for number, line in enumerate(lines):
        match = re.match(r"^(\s*)(?:- )?run:\s*(.*)$", line)
        if not match:
            continue
        indent = len(match.group(1)) + (2 if line.lstrip().startswith("- ") else 0)
        block = [match.group(2)]
        for follow in lines[number + 1:]:
            if follow.strip() and len(follow) - len(follow.lstrip()) <= indent:
                break
            block.append(follow)
        yield "\n".join(block)


def test_every_action_is_pinned_to_a_commit():
    uses = re.findall(r"^\s*(?:- )?uses:\s*(\S+)", WORKFLOW.read_text(encoding="utf-8"), flags=re.M)
    assert uses
    assert not [u for u in uses if not re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", u)]


def test_the_workflow_is_read_only_and_never_runs_untrusted_code_with_secrets():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert re.search(r"^permissions:\n  contents: read\n", text, flags=re.M)
    assert "pull_request_target" not in text


def test_only_the_upload_job_sees_secrets_and_it_waits_for_the_release_environment():
    found = jobs()
    assert set(found) == {"build", "app-store"}
    assert not re.findall(r"secrets\.", found["build"])
    upload = found["app-store"]
    assert re.search(r"^    environment: release$", upload, flags=re.M)
    assert "github.event_name != 'pull_request'" in upload
    assert "require_secrets.sh" in upload and "steps.cfg.outputs.configured == 'true'" in upload
    assert set(re.findall(r"secrets\.([A-Z0-9_]+)", upload)) == {
        "APP_STORE_CONNECT_KEY_ID", "APP_STORE_CONNECT_ISSUER_ID", "APP_STORE_CONNECT_KEY_P8", "APPLE_TEAM_ID"}


def test_untrusted_values_reach_scripts_only_through_the_environment():
    for name, job in jobs().items():
        for block in run_blocks(job):
            assert "${{" not in block, f"{name}: a workflow expression is interpolated into a script"


def test_the_runner_has_a_submission_capable_xcode():
    """App Store Connect has required Xcode 26 builds since 2026-04-28; macos-26 ships it."""
    assert set(re.findall(r"runs-on:\s*(\S+)", WORKFLOW.read_text(encoding="utf-8"))) == {"macos-26"}


@pytest.mark.parametrize("script", sorted(p.name for p in SCRIPTS.glob("*.sh")))
def test_shell_scripts_are_strict_executable_and_lf(script):
    path = SCRIPTS / script
    data = path.read_bytes()
    assert b"\r\n" not in data
    assert b"set -euo pipefail" in data
    if os.name != "nt":
        assert path.stat().st_mode & stat.S_IXUSR


def test_python_support_downloads_allow_only_https():
    """Keep the initial and redirected URLs HTTPS-only for pinned support archives."""
    text = (SCRIPTS / "prepare_python.sh").read_text(encoding="utf-8")
    commands = re.findall(r"^\s*curl .+$", text, flags=re.M)
    assert len(commands) == 2
    for command in commands:
        assert "--proto '=https' --proto-redir '=https'" in command


def test_xcodegen_is_pinned_by_checksum():
    text = (SCRIPTS / "generate.sh").read_text(encoding="utf-8")
    assert re.search(r"^XCODEGEN_VERSION=\d+\.\d+\.\d+$", text, flags=re.M)
    assert re.search(r"^XCODEGEN_SHA256=[0-9a-f]{64}$", text, flags=re.M)
    assert "shasum -a 256 -c" in text


def test_upload_key_never_outlives_the_job_or_reaches_the_log():
    text = (SCRIPTS / "upload.sh").read_text(encoding="utf-8")
    assert "trap 'rm -rf \"$work/keys\"' EXIT" in text
    assert "chmod 600" in text and "chmod 700" in text
    assert "set -x" not in text and "echo \"$APP_STORE_CONNECT_KEY_P8" not in text


def test_both_apps_share_one_bundle_id_for_universal_purchase():
    spec = (APPLE / "project.yml").read_text(encoding="utf-8")
    assert spec.count("PRODUCT_BUNDLE_IDENTIFIER: org.romarr.app\n") == 2
    assert "ITSAppUsesNonExemptEncryption: false" in spec
    assert "com.apple.security.app-sandbox: true" in spec
    assert "com.apple.security.network.client: true" in spec
    # Standalone mode binds a loopback server on 127.0.0.1 inside the sandbox.
    assert "com.apple.security.network.server: true" in spec
    # Save and open panels need it inside the sandbox; nothing broader is granted.
    assert "com.apple.security.files.user-selected.read-write: true" in spec
    assert spec.count("com.apple.security.") == 4


def test_privacy_manifest_declares_the_user_defaults_reason():
    manifest = plistlib.loads((APPLE / "Resources/PrivacyInfo.xcprivacy").read_bytes())
    assert manifest["NSPrivacyTracking"] is False
    assert manifest["NSPrivacyCollectedDataTypes"] == []
    reasons = {e["NSPrivacyAccessedAPIType"]: e["NSPrivacyAccessedAPITypeReasons"] for e in manifest["NSPrivacyAccessedAPITypes"]}
    assert reasons == {"NSPrivacyAccessedAPICategoryUserDefaults": ["CA92.1"]}


def _png_header(path: Path) -> tuple[int, int, int]:
    data = path.read_bytes()[:26]
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    return width, height, data[25]


def test_store_icon_is_1024_square_without_transparency():
    """App Store Connect rejects a marketing icon with an alpha channel."""
    assert _png_header(APPLE / "Resources/Assets.xcassets/AppIcon.appiconset/AppIcon-1024.png") == (1024, 1024, 2)


def test_every_icon_slot_points_at_a_file_of_the_right_size():
    import json
    folder = APPLE / "Resources/Assets.xcassets/AppIcon.appiconset"
    images = json.loads((folder / "Contents.json").read_text(encoding="utf-8"))["images"]
    assert {i.get("platform", i["idiom"]) for i in images} >= {"ios", "mac"}
    for image in images:
        points = float(image["size"].split("x")[0])
        scale = int(image.get("scale", "1x").rstrip("x"))
        width, height, colour = _png_header(folder / image["filename"])
        assert (width, height) == (int(points * scale),) * 2, image
        assert colour == 2, image["filename"]
