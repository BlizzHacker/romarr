"""Handheld Sync deploys: the rclone command, its excludes and its safety rails."""

import json
import os
from pathlib import Path

import pytest

from romarr import handheld_deploy as hd

PRESET = {"name": "rg", "user": "root", "remote_path": "/userdata/roms", "use": "lan",
          "endpoints": {"lan": {"host": "192.168.1.50", "port": 22, "bwlimit": "off"},
                        "wan": {"host": "rg35xx.tail1234.ts.net", "port": 2222, "bwlimit": "2M"}},
          "templates": ["media"], "excludes": {"psx": ["*.sbi"]}, "max_delete": 25}


@pytest.fixture(autouse=True)
def fake_rclone(monkeypatch):
    monkeypatch.setattr(hd, "rclone_binary", lambda: "/usr/bin/rclone")


def test_rom_push_syncs_with_delete_after_and_max_delete(tmp_path):
    argv, point = hd.build_command(PRESET, source=tmp_path, kind="rom", protected=["ports"],
                                   dry_run=False, filter_file=tmp_path / "f")
    assert argv[1] == "sync" and "--delete-after" in argv
    assert argv[argv.index("--max-delete") + 1] == "25"
    assert "--delete-excluded" not in argv and "--ignore-case" in argv
    assert argv[3] == ":sftp:/userdata/roms" and point["host"] == "192.168.1.50"


def test_bios_push_only_copies(tmp_path):
    argv, _ = hd.build_command(PRESET, source=tmp_path, kind="bios", protected=[], dry_run=True,
                               filter_file=tmp_path / "f", which="wan")
    assert argv[1] == "copy" and "--delete-after" not in argv and "--max-delete" not in argv
    assert "--dry-run" in argv and argv[argv.index("--bwlimit") + 1] == "2M"


def test_excludes_cover_system_files_protected_packs_and_presets():
    rules = hd.exclude_rules(PRESET, ["ports", "android*"], kind="rom")
    assert ".DS_Store" in rules and "/ports/**" in rules and "/android*/**" in rules
    assert "**/images/**" in rules and "/psx/*.sbi" in rules
    bios = hd.exclude_rules(PRESET, ["ports"], kind="bios")
    assert "/ports/**" not in bios  # a BIOS push goes to the BIOS folder, not the root


@pytest.mark.parametrize("host", ["-oProxyCommand=sh", "a b", "", "x;rm"])
def test_bad_hosts_are_refused(host):
    with pytest.raises(hd.DeployError):
        hd.endpoint({"endpoints": {"lan": {"host": host}}}, "lan")


@pytest.mark.parametrize("path", ["roms", "/a/../b", ""])
def test_device_folder_must_be_absolute(path):
    with pytest.raises(hd.DeployError):
        hd.remote_path({"remote_path": path})


def test_password_goes_in_the_environment_never_argv(tmp_path):
    env = hd._env(PRESET, hd.endpoint(PRESET), "OBSCURED")
    assert env["RCLONE_SFTP_PASS"] == "OBSCURED" and env["RCLONE_SFTP_USER"] == "root"
    argv, _ = hd.build_command(PRESET, source=tmp_path, kind="rom", protected=[], dry_run=True,
                               filter_file=tmp_path / "f")
    assert not any("OBSCURED" in a for a in argv)


def test_dry_run_lines_are_parsed():
    copy = json.dumps({"level": "notice", "msg": "Skipped copy as --dry-run is set (size 4k)",
                       "object": "gba/a.gba"})
    delete = json.dumps({"level": "notice", "msg": "Skipped delete as --dry-run is set (size 4k)",
                         "object": "gba/old.gba"})
    stats = json.dumps({"level": "notice", "msg": "", "stats": {"bytes": 5, "totalBytes": 10}})
    assert hd.parse_line(copy) == {"skipped": "copy", "object": "gba/a.gba"}
    assert hd.parse_line(delete)["skipped"] == "delete"
    assert hd.parse_line(stats)["stats"]["totalBytes"] == 10
    text = "2026/12/10 10:00:00 NOTICE: gba/b.gba: Skipped delete as --dry-run is set (size 1k)"
    assert hd.parse_line(text) == {"skipped": "delete", "object": "gba/b.gba"}


def test_run_reports_what_a_dry_run_would_delete(tmp_path, monkeypatch):
    lines = [json.dumps({"level": "notice", "msg": "Skipped delete as --dry-run is set",
                         "object": "snes/x.sfc"}) + "\n"]
    seen = {}

    class Proc:
        def __init__(self, argv, env, **kw):
            seen["argv"], seen["env"] = argv, env
            seen["filter"] = Path(argv[argv.index("--filter-from") + 1]).read_text()
            self.stdout = iter(lines)

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(hd.subprocess, "Popen", Proc)
    out = hd.run(PRESET, source=tmp_path, kind="rom", protected=["ports"], password="P",
                 dry_run=True)
    assert out["would_delete"] == 1 and "warning" in out
    assert "- /ports/**" in seen["filter"]
    assert not Path(seen["argv"][seen["argv"].index("--filter-from") + 1]).exists()


def test_secret_store_is_private(tmp_path):
    store = hd.SecretStore(tmp_path / "secrets.json")
    store.set("deploy-rom:rg", "abc")
    assert store.get("deploy-rom:rg") == "abc"
    if os.name != "nt":  # Windows has no POSIX modes; the profile folder's ACL guards it
        assert oct((tmp_path / "secrets.json").stat().st_mode & 0o777) == "0o600"
    store.rename("deploy-rom:rg", "deploy-rom:rg2")
    assert not store.has("deploy-rom:rg") and store.has("deploy-rom:rg2")
