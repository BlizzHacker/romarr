"""One synthetic device uses both save sync and handheld deployment."""
from __future__ import annotations

import os
import shutil
import subprocess
import time

import pytest

from romarr.handheld_deploy import exclude_rules
from romarr.save_sync import FolderRemote, Ledger, SaveFolders, sync_once


def test_deploy_preserves_the_save_selected_and_backed_up_by_save_sync(tmp_path):
    binary = shutil.which("rclone")
    if not binary:
        pytest.skip("real local rclone is not available")
    share, source, device = (tmp_path / name for name in ("share", "source", "device"))
    actual_saves = device / "gba" / "core" / "SaVeS"
    source_saves = source / "gba" / "core" / "SaVeS"
    remote_saves = share / "saves"
    for folder in (actual_saves, source_saves, remote_saves):
        folder.mkdir(parents=True)
    local = actual_saves / "Game.srm"
    remote = remote_saves / "Game.srm"
    stamp = time.time() - 3600
    local.write_bytes(b"the handheld save")
    os.utime(local, (stamp, stamp))
    (source_saves / local.name).write_bytes(b"stale content from the ROM source")
    (source / "gba" / "current.gba").write_bytes(b"new synthetic ROM")
    stale = device / "gba" / "obsolete.gba"
    stale.write_bytes(b"old synthetic ROM")
    saves = SaveFolders({"saves": actual_saves, "states": device / "states"}, tmp_path / "data")
    ledger = Ledger(tmp_path / "ledger.json")
    assert sync_once(saves, FolderRemote(share), ledger, settle=0).uploaded == ["saves/Game.srm"]
    remote.write_bytes(b"the new save from another device")
    os.utime(remote, (stamp + 60, stamp + 60))
    report = sync_once(saves, FolderRemote(share), ledger, settle=0)
    assert report.downloaded == ["saves/Game.srm"] and not report.conflicts
    [backup] = saves.backups()
    assert (saves.backup_root / backup["id"]).read_bytes() == b"the handheld save"

    rules, config = tmp_path / "filters", tmp_path / "empty.conf"
    rules.write_text("".join(f"- {rule}\n" for rule in exclude_rules({}, [], kind="rom")),
                     encoding="utf-8")
    config.write_text("", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RCLONE_")}
    result = subprocess.run(
        [binary, "sync", str(source), str(device), "--config", str(config),
         "--filter-from", str(rules), "--ignore-case", "--delete-after", "--max-delete", "1"],
        check=True, capture_output=True, timeout=20, env=env,
    )
    assert result.returncode == 0
    assert not stale.exists()
    assert (device / "gba" / "current.gba").read_bytes() == b"new synthetic ROM"
    assert local.read_bytes() == b"the new save from another device"
    assert remote.read_bytes() == b"the new save from another device"
    assert (saves.backup_root / backup["id"]).read_bytes() == b"the handheld save"
