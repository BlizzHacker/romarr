"""Handheld Sync deploys: the rclone command, its excludes and its safety rails."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from romarr import handheld_deploy as hd

PRESET = {"name": "rg", "user": "root", "remote_path": "/userdata/roms", "use": "lan",
          "endpoints": {"lan": {"host": "192.168.1.50", "port": 22, "bwlimit": "off"},
                        "wan": {"host": "rg35xx.tail1234.ts.net", "port": 2222, "bwlimit": "2M"}},
          "templates": ["media"], "excludes": {"psx": ["*.sbi"]}, "max_delete": 25,
          "known_hosts": "192.168.1.50 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEXAMPLEKEYEXAMPLEKEY\n"
                         "[rg35xx.tail1234.ts.net]:2222 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOTHERKEY"}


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


def test_builtin_nested_device_folders_are_always_excluded():
    """Nested built-ins are mandatory; caller-selected packs stay root-only."""
    rules = hd.exclude_rules({}, ["ports"], kind="rom")
    for name in ("saves", "states", "images"):
        assert f"/{name}/**" in rules
        assert f"**/{name}/**" in rules
    assert "/ports/**" in rules and "**/ports/**" not in rules
    assert "**/saves/**" not in hd.exclude_rules({}, [], kind="bios")


def test_rclone_preserves_device_saves_in_nested_folders_without_templates(tmp_path):
    """Exercise real filter semantics on synthetic local source/device directories."""
    binary = shutil.which("rclone")
    if not binary:
        pytest.skip("rclone is not available")
    source, device = tmp_path / "source", tmp_path / "device"
    protected = {
        "saves/root.dat": b"root save",
        "gba/game/SaVeS/slot.dat": b"nested save",
        "gba/StAtEs/sub/auto.bin": b"nested state",
        "snes/folder/Images/art.png": b"nested art",
        "ports/non-game.txt": b"user's root port",
    }
    obsolete = ("gba/old.gba", "gba/ports/game.rom")
    for name, content in {**protected, **dict.fromkeys(obsolete, b"obsolete")}.items():
        target = device / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    for name, contents in {"gba/current.gba": b"new game",
                           "gba/game/SaVeS/slot.dat": b"do not overwrite"}.items():
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(contents)
    filters = tmp_path / "test-filter"
    filters.write_text("".join(f"- {r}\n" for r in hd.exclude_rules({}, ["ports"], kind="rom")))
    config = tmp_path / "empty-rclone.conf"
    config.write_text("", encoding="utf-8")
    args = [binary, "sync", str(source), str(device), "--config", str(config),
            "--filter-from", str(filters), "--ignore-case", "--delete-after", "--max-delete", "20"]
    env = {k: v for k, v in os.environ.items() if not k.startswith("RCLONE_")}
    subprocess.run([*args, "--dry-run"], check=True, capture_output=True, env=env, timeout=20)
    assert not (device / "gba/current.gba").exists()
    assert all((device / name).is_file() for name in obsolete)
    subprocess.run(args, check=True, capture_output=True, env=env, timeout=20)
    assert (device / "gba/current.gba").read_bytes() == b"new game"
    assert all((device / name).read_bytes() == content for name, content in protected.items())
    assert all(not (device / name).exists() for name in obsolete)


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
            seen["known_hosts"] = Path(env["RCLONE_SFTP_KNOWN_HOSTS_FILE"]).read_text()
            self.stdout = iter(lines)

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(hd.subprocess, "Popen", Proc)
    out = hd.run(PRESET, source=tmp_path, kind="rom", protected=["ports"], password="P",
                 dry_run=True)
    assert out["would_delete"] == 1 and "warning" in out
    assert "- /ports/**" in seen["filter"] and "- /.handheld-tmp/**" in seen["filter"]
    assert "- /.handheld-built" in seen["filter"]
    assert seen["known_hosts"].startswith("192.168.1.50 ssh-ed25519 ")
    assert not Path(seen["argv"][seen["argv"].index("--filter-from") + 1]).exists()
    assert not Path(seen["env"]["RCLONE_SFTP_KNOWN_HOSTS_FILE"]).exists()


class StuckProc:
    """An rclone that prints nothing until it is told to stop."""

    def __init__(self, argv, env, **kw):
        import threading
        self.stopped = threading.Event()
        self.signals = []
        self.stdout = self._lines()

    def _lines(self):
        self.stopped.wait(10)
        return
        yield

    def poll(self):
        return 0 if self.stopped.is_set() else None

    def terminate(self):
        self.signals.append("term")
        self.stopped.set()

    def kill(self):
        self.signals.append("kill")
        self.stopped.set()

    def wait(self, timeout=None):
        if not self.stopped.wait(timeout if timeout is not None else 10):
            raise hd.subprocess.TimeoutExpired("rclone", timeout)
        return -15


def test_a_cancel_stops_rclone_even_when_it_prints_nothing(tmp_path, monkeypatch):
    import threading
    made = []
    monkeypatch.setattr(hd.subprocess, "Popen",
                        lambda *a, **kw: made.append(StuckProc(*a, **kw)) or made[-1])
    (tmp_path / hd.BUILT_MARKER).write_text("complete\n")
    cancel = threading.Event()
    threading.Timer(0.2, cancel.set).start()
    out = hd.run(PRESET, source=tmp_path, kind="rom", protected=[], password="P",
                 dry_run=False, cancel=cancel)
    assert out["cancelled"] and not out["ok"] and made[0].signals[0] == "term"


def test_a_cancel_kills_an_rclone_that_ignores_sigterm(tmp_path, monkeypatch):
    import threading
    made = []

    class Stubborn(StuckProc):
        def terminate(self):  # ignores SIGTERM and keeps stdout open
            self.signals.append("term")

    monkeypatch.setattr(hd, "STOP_GRACE", 0.2)
    monkeypatch.setattr(hd.subprocess, "Popen",
                        lambda *a, **kw: made.append(Stubborn(*a, **kw)) or made[-1])
    (tmp_path / hd.BUILT_MARKER).write_text("complete\n")
    cancel = threading.Event()
    threading.Timer(0.2, cancel.set).start()
    out = hd.run(PRESET, source=tmp_path, kind="rom", protected=[], password="P",
                 dry_run=False, cancel=cancel)
    assert out["cancelled"] and made[0].signals[:2] == ["term", "kill"]


def test_rclone_is_stopped_when_progress_reporting_fails(tmp_path, monkeypatch):
    line = json.dumps({"stats": {"bytes": 1}}) + "\n"
    made = []

    class Talky(StuckProc):
        def _lines(self):
            yield line
            self.stopped.wait(10)

    monkeypatch.setattr(hd.subprocess, "Popen",
                        lambda *a, **kw: made.append(Talky(*a, **kw)) or made[-1])

    def boom(stats):
        raise RuntimeError("UI went away")

    with pytest.raises(RuntimeError):
        hd.run(PRESET, source=tmp_path, kind="rom", protected=[], password="P", dry_run=True,
               progress=boom)
    assert made[0].signals == ["term"] and made[0].poll() == 0


def test_a_real_rom_push_needs_a_complete_build(tmp_path, monkeypatch):
    monkeypatch.setattr(hd.subprocess, "Popen", lambda *a, **kw: pytest.fail("rclone ran"))
    with pytest.raises(hd.DeployError, match="no complete build"):
        hd.run(PRESET, source=tmp_path, kind="rom", protected=[], password="P", dry_run=False)


def test_the_server_key_is_required_and_pinned(tmp_path):
    point = hd.endpoint(PRESET, "lan")
    assert "192.168.1.50 ssh-ed25519" in hd.host_keys(PRESET, point)
    wan = hd.endpoint(PRESET, "wan")
    assert "[rg35xx.tail1234.ts.net]:2222" in hd.host_keys(PRESET, wan)
    with pytest.raises(hd.DeployError, match="host key"):
        hd.host_keys({**PRESET, "known_hosts": ""}, point)
    with pytest.raises(hd.DeployError, match="for 192.168.1.50"):
        hd.host_keys({**PRESET, "known_hosts": "10.0.0.9 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA"},
                     point)
    with pytest.raises(hd.DeployError, match="must look like"):
        hd.host_keys({**PRESET, "known_hosts": "192.168.1.50 hello"}, point)


@pytest.mark.parametrize("value", [-1, "-5", "ten", True, 2.5])
def test_max_delete_must_be_zero_or_more(tmp_path, value):
    with pytest.raises(hd.DeployError, match="0 or more"):
        hd.build_command({**PRESET, "max_delete": value}, source=tmp_path, kind="rom",
                         protected=[], dry_run=True, filter_file=tmp_path / "f")
    argv, _ = hd.build_command({**PRESET, "max_delete": 0}, source=tmp_path, kind="rom",
                               protected=[], dry_run=True, filter_file=tmp_path / "f")
    assert argv[argv.index("--max-delete") + 1] == "0"


def test_a_secret_store_that_cannot_be_read_is_never_overwritten(tmp_path):
    path = tmp_path / "secrets.json"
    path.write_text("{not json")
    store = hd.SecretStore(path)
    with pytest.raises(hd.SecretsUnreadable):
        store.set("deploy-rom:rg", "abc")
    assert path.read_text() == "{not json" and store.problem()
    assert hd.SecretStore(tmp_path / "missing.json").get("x") == ""


def test_a_secret_store_with_bad_utf8_is_reported_not_raised(tmp_path):
    path = tmp_path / "secrets.json"
    path.write_bytes(b"\xff\xfe{}")
    store = hd.SecretStore(path)
    assert store.problem() and not store.has("x")
    with pytest.raises(hd.SecretsUnreadable):
        store.set("deploy-rom:rg", "abc")
    assert path.read_bytes() == b"\xff\xfe{}"


def test_secrets_save_where_os_has_no_fchmod(tmp_path, monkeypatch):
    monkeypatch.delattr(hd.os, "fchmod", raising=False)
    store = hd.SecretStore(tmp_path / "secrets.json")
    store.set("k", "v")
    assert store.get("k") == "v"
    assert [p.name for p in tmp_path.iterdir()] == ["secrets.json"]


def test_romarr_rclone_names_the_program(tmp_path, monkeypatch):
    monkeypatch.undo()
    program = tmp_path / "rclone-custom"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    monkeypatch.setenv("ROMARR_RCLONE", str(program))
    assert hd.rclone_binary() == str(program)
    monkeypatch.setenv("ROMARR_RCLONE", str(tmp_path / "nope"))
    assert hd.rclone_binary() != str(tmp_path / "nope")


def test_secret_store_is_private(tmp_path):
    store = hd.SecretStore(tmp_path / "secrets.json")
    store.set("deploy-rom:rg", "abc")
    assert store.get("deploy-rom:rg") == "abc"
    if os.name == "posix":
        assert (tmp_path / "secrets.json").stat().st_mode & 0o777 == 0o600
    store.rename("deploy-rom:rg", "deploy-rom:rg2")
    assert not store.has("deploy-rom:rg") and store.has("deploy-rom:rg2")
