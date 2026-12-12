"""Local Linux fixtures only; never use a Steam account or library."""
from pathlib import Path
import json
import struct
import sys
from zipfile import ZipFile
from io import BytesIO

import pytest

from scripts import steam_deck_plan as plan
from scripts import steam_shortcuts as vdf

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux Steam Deck path rules")
ORIGINAL = b"\0shortcuts\0\x08\x08"
MANIFEST = {"version": 1, "profile": "native", "core": "/fixture/test_libretro.so",
            "entries": [{"name": "Fixture", "rom": "/fixture/test.sfc"}]}
# Only test header/limit checks here; Steam rendering is not part of this fixture.
PNG = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", 16, 16) + b"\0" * 32


def account(root, id_):
    config = root / "userdata" / id_ / "config"
    config.mkdir(parents=True)
    (config / "shortcuts.vdf").write_bytes(ORIGINAL)
    return config


def test_exact_account_art_idempotence_and_unrelated_preservation(tmp_path):
    root = tmp_path / "steam"
    one, other = account(root, "101"), account(root, "202")
    (one / "grid").mkdir()
    art = tmp_path / "art"
    art.mkdir()
    first = plan.build_plan(root, "101", MANIFEST)
    appid, = first[0]["new_shortcut_ids"]
    for suffix in plan.ART_SUFFIXES:
        (art / f"{appid}{suffix}.png").write_bytes(PNG)
    occupied = one / "grid" / f"{appid}_hero.jpg"
    occupied.write_bytes(b"operator-art")
    proposed = plan.build_plan(root, "101", MANIFEST, art)
    receipt, original, updated, assets = proposed
    assert receipt["steam_userdata_account"] == "101"
    assert receipt["config_directory_identity"] != plan.build_plan(root, "202", MANIFEST)[0]["config_directory_identity"]
    assert receipt["art_already_occupied"] == [f"{appid}_hero"]
    assert set(assets) == {f"grid/{appid}{suffix}.png" for suffix in ("p", "_logo", "_icon")}
    assert (one / "shortcuts.vdf").read_bytes() == (other / "shortcuts.vdf").read_bytes() == ORIGINAL
    assert occupied.read_bytes() == b"operator-art"
    assert plan.archive(proposed) == plan.archive(plan.build_plan(root, "101", MANIFEST, art))
    with ZipFile(BytesIO(plan.archive(proposed))) as package:
        assert package.read("original.shortcuts.vdf") == original
        assert package.read("proposed.shortcuts.vdf") == updated
        assert json.loads(package.read("plan.json")) == receipt
    # Install only into this synthetic fixture, then re-plan; nothing proposed again.
    (one / "shortcuts.vdf").write_bytes(updated)
    for name, data in assets.items():
        (one / name).write_bytes(data)
    rerun = plan.build_plan(root, "101", MANIFEST, art)
    assert not rerun[0]["new_shortcut_ids"] and not rerun[3] and rerun[1] == rerun[2]
    assert (other / "shortcuts.vdf").read_bytes() == ORIGINAL
    assert occupied.read_bytes() == b"operator-art"


def test_target_requires_explicit_numeric_account_and_no_link_alias(tmp_path):
    root = tmp_path / "steam"
    config = account(root, "101")
    (root / "userdata" / "202").symlink_to(config.parent)
    with pytest.raises(ValueError, match="numeric"):
        plan.build_plan(root, "../101", MANIFEST)
    with pytest.raises(OSError):
        plan.build_plan(root, "202", MANIFEST)
    alias = tmp_path / "alias"
    alias.symlink_to(root)
    with pytest.raises(OSError):
        plan.build_plan(alias, "101", MANIFEST)


def test_candidate_keeps_other_valid_vdf_entries_and_does_not_replace_live_target(tmp_path):
    root = tmp_path / "steam"
    config = account(root, "101")
    existing = dict(MANIFEST, entries=[{"name": "Existing", "rom": "/fixture/other.sfc"}])
    snapshot, _ = vdf.merge(ORIGINAL, existing)
    (config / "shortcuts.vdf").write_bytes(snapshot)
    _, original, updated, _ = plan.build_plan(root, "101", MANIFEST)
    assert original == snapshot == (config / "shortcuts.vdf").read_bytes()
    prev, _, ids, _ = vdf.inspect_vdf(snapshot)
    merged, _, merged_ids, _ = vdf.inspect_vdf(updated)
    assert ids < merged_ids
    assert updated[:prev.end] == snapshot[:prev.end]
    assert updated[merged.end:] == snapshot[prev.end:]


def test_standalone_archive_is_created_exclusively_and_not_in_steam(tmp_path):
    root = tmp_path / "steam"
    config = account(root, "101")
    data = plan.archive(plan.build_plan(root, "101", MANIFEST))
    output = tmp_path / "handoff.zip"
    plan.write_handoff(output, root, data)
    assert output.read_bytes() == data
    assert output.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        plan.write_handoff(output, root, b"replacement")
    with pytest.raises(ValueError):
        plan.write_handoff(config / "handoff.zip", root, data)
    assert output.read_bytes() == data
    assert not list(tmp_path.glob(".romarr-deck-*"))
    assert (config / "shortcuts.vdf").read_bytes() == ORIGINAL


def test_approved_handoff_never_verifies_for_other_or_changed_account(tmp_path):
    root = tmp_path / "steam"
    one, other = account(root, "101"), account(root, "202")
    proposed = plan.build_plan(root, "101", MANIFEST)
    raw = plan.archive(proposed)
    package = tmp_path / "handoff.zip"
    plan.write_handoff(package, root, raw)
    digest = plan._dig(raw)
    assert plan.verify_handoff(package, digest, proposed)["steam_userdata_account"] == "101"
    with pytest.raises(ValueError, match="digest mismatch"):
        plan.verify_handoff(package, "0" * 64, proposed)
    with pytest.raises(ValueError, match="current Steam plan"):
        plan.verify_handoff(package, digest, plan.build_plan(root, "202", MANIFEST))
    one.joinpath("shortcuts.vdf").write_bytes(proposed[2])
    with pytest.raises(ValueError, match="current Steam plan"):
        plan.verify_handoff(package, digest, plan.build_plan(root, "101", MANIFEST))
    assert other.joinpath("shortcuts.vdf").read_bytes() == ORIGINAL
    assert package.read_bytes() == raw


def test_approved_handoff_declines_art_that_became_occupied(tmp_path):
    root = tmp_path / "steam"
    cfg = account(root, "101")
    art = tmp_path / "art"
    art.mkdir()
    candidate = plan.build_plan(root, "101", MANIFEST)
    appid, = candidate[0]["new_shortcut_ids"]
    (art / f"{appid}_hero.png").write_bytes(PNG)
    proposed = plan.build_plan(root, "101", MANIFEST, art)
    data = plan.archive(proposed)
    package = tmp_path / "handoff.zip"
    plan.write_handoff(package, root, data)
    (cfg / "grid").mkdir()
    existing = cfg / "grid" / f"{appid}_hero.png"
    existing.write_bytes(b"operator artwork")
    with pytest.raises(ValueError, match="current Steam plan"):
        plan.verify_handoff(package, plan._dig(data), plan.build_plan(root, "101", MANIFEST, art))
    assert existing.read_bytes() == b"operator artwork"


def test_verify_handoff_cli_checks_exact_export_and_writes_no_steam_files(tmp_path):
    import subprocess
    root = tmp_path / "steam"
    before = account(root, "101") / "shortcuts.vdf"
    export = tmp_path / "export.zip"
    with ZipFile(export, "w") as bundle:
        bundle.writestr(vdf.MANIFEST, json.dumps(MANIFEST))
    package = tmp_path / "approved.zip"
    cli = [sys.executable, str(Path(plan.__file__)), str(export),
           "--steam-root", str(root), "--account", "101"]
    create = subprocess.run(cli + ["--handoff", str(package)], check=True,
                            capture_output=True, text=True, timeout=10)
    digest = json.loads(create.stdout)["handoff_sha256"]
    command = cli + ["--verify-handoff", str(package), "--handoff-sha256", digest]
    verified = subprocess.run(command, check=True, capture_output=True, text=True, timeout=10)
    assert json.loads(verified.stdout)["verified_handoff_sha256"] == digest
    assert before.read_bytes() == ORIGINAL
    assert set(before.parent.iterdir()) == {before}
    package.write_bytes(package.read_bytes() + b"not approved")
    assert subprocess.run(command, capture_output=True, timeout=10).returncode == 1
    assert before.read_bytes() == ORIGINAL
