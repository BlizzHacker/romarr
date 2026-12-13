"""LanCache prefill: SteamPrefill is run only as configured, never a shell."""

import io
import json
import os
import shutil
import subprocess
import time

import pytest

from romarr import lancache
from romarr.ui import JS


def _program(tmp_path, name="SteamPrefill"):
    path = tmp_path / name
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_command_per_mode(tmp_path):
    p = _program(tmp_path)
    assert lancache.command(p, "selected") == [str(p), "prefill", "--no-ansi", "--os", "windows"]
    assert lancache.command(p, "recent", "linux")[-2:] == ["--recent", "--recently-purchased"]
    assert "--os" in lancache.command(p, "recent", "linux")
    assert lancache.command(p, "all")[-1] == "--all"
    assert lancache.command(p, "all", "amiga")[4] == "windows"
    with pytest.raises(ValueError):
        lancache.command(p, "everything")


@pytest.mark.parametrize("make,error", [
    (lambda d: "", "Set the path"),
    (lambda d: "SteamPrefill", "absolute"),
    (lambda d: str(_program(d, "rm")), "named SteamPrefill"),
    (lambda d: str(d / "SteamPrefill"), "No file"),
])
def test_only_a_real_steamprefill_runs(tmp_path, make, error):
    with pytest.raises(ValueError, match=error):
        lancache.validate_program(make(tmp_path))


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_a_file_that_cannot_run_is_refused(tmp_path):
    p = tmp_path / "SteamPrefill"
    p.write_text("x", encoding="utf-8")
    p.chmod(0o644)
    with pytest.raises(ValueError, match="not executable"):
        lancache.validate_program(str(p))


class _Proc:
    def __init__(self, lines, code=0):
        self.stdout = io.StringIO("".join(f"{line}\n" for line in lines))
        self._code = code

    def wait(self):
        return self._code

    def kill(self):
        pass


def test_runner_keeps_the_end_of_the_output_and_one_run_at_a_time(tmp_path):
    seen = []

    def popen(argv, **kw):
        seen.append((argv, kw))
        time.sleep(0.2)
        return _Proc([f"line {i}" for i in range(100)], code=0)

    runner = lancache.PrefillRunner(popen=popen)
    first = runner.start(str(_program(tmp_path)), "recent")
    assert first["started"]
    with pytest.raises(RuntimeError):
        runner.start(str(_program(tmp_path)), "recent")
    runner.join(5)
    st = runner.status()
    assert st["running"] is False and st["exit_code"] == 0
    assert len(st["output"]) == lancache.TAIL_LINES and st["output"][-1] == "line 99"
    argv, kw = seen[0]
    assert "shell" not in kw and isinstance(argv, list)
    assert kw["stdin"] is subprocess.DEVNULL


def test_dry_run_starts_nothing(tmp_path):
    runner = lancache.PrefillRunner(popen=lambda *a, **k: pytest.fail("ran"))
    out = runner.start(str(_program(tmp_path)), "all", dry_run=True)
    assert out["dry_run"] and out["command"][-1] == "--all"
    assert runner.status()["running"] is False


def test_a_program_that_will_not_start_is_reported(tmp_path):
    def popen(*a, **k):
        raise PermissionError("denied")
    runner = lancache.PrefillRunner(popen=popen)
    runner.start(str(_program(tmp_path)), "selected")
    runner.join(5)
    st = runner.status()
    assert st["exit_code"] is None and "Could not start" in st["output"][-1]


def test_471_epic_and_battlenet_prefill_and_reconcile(tmp_path):
    epic = _program(tmp_path, "EpicPrefill")
    bnet = _program(tmp_path, "BattleNetPrefill")
    assert lancache.command(epic, "all", provider="epic") == [str(epic), "prefill", "--no-ansi", "--all"]
    assert lancache.command(bnet, "selected", provider="battlenet") == [str(bnet), "prefill", "--no-ansi"]
    with pytest.raises(ValueError, match="named EpicPrefill"):
        lancache.validate_program(str(bnet), provider="epic")

    rec = lancache.reconcile_cached_games(
        ["Hollow Knight", "Cyberpunk 2077", "Celeste"],
        ["[INFO] Hollow Knight - Already up to date", "[INFO] Celeste - Downloaded"],
    )
    assert rec["total"] == 3
    assert rec["cached_count"] == 2
    assert rec["pending_count"] == 1
    assert rec["pending"] == ["Cyberpunk 2077"]


def test_settings_validate(tmp_path):
    from romarr.store import Store
    store = Store(str(tmp_path / "romarr.json"))
    assert store.settings["lancache_steam_prefill"] == ""
    store.update_settings({"lancache_prefill_mode": "ALL", "lancache_prefill_os": "Linux"})
    assert store.settings["lancache_prefill_mode"] == "all"
    assert store.settings["lancache_prefill_os"] == "linux"
    with pytest.raises(ValueError):
        store.update_settings({"lancache_prefill_mode": "some"})
    with pytest.raises(ValueError):
        store.update_settings({"lancache_steam_prefill": "/bin/sh"})
    store.update_settings({"lancache_steam_prefill": str(_program(tmp_path))})
    assert store.settings["lancache_steam_prefill"].endswith("SteamPrefill")


def test_status_text():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    start = JS.index("function lancacheRunText(")
    end = JS.index("function wireLancachePrefill(", start)
    cases = [None, {"configured": True, "running": True}, {"configured": True, "exit_code": 0},
             {"configured": True, "exit_code": 3}, {"configured": True, "output": ["x"]},
             {"configured": True}]
    src = JS[start:end] + f"process.stdout.write(JSON.stringify({json.dumps(cases)}.map(lancacheRunText)));"
    out = json.loads(subprocess.run([node, "-"], input=src, encoding="utf-8", capture_output=True, text=True, check=True).stdout)
    assert out == ["Set the path to a prefill program and save first.", "Prefilling…",
                   "Last prefill finished.", "Last prefill stopped with exit code 3.",
                   "Last prefill could not finish.", "Not run yet."]


def test_start_many_runs_every_tool_in_turn(tmp_path):
    seen = []

    def popen(argv, **kw):
        seen.append(argv[0])
        return _Proc([f"{os.path.basename(argv[0])} done"], code=0 if "Epic" not in argv[0] else 2)

    steam, epic = _program(tmp_path), _program(tmp_path, "EpicPrefill")
    runner = lancache.PrefillRunner(popen=popen)
    out = runner.start_many([("steam", str(steam)), ("epic", str(epic))], "all")
    assert out["providers"] == ["steam", "epic"]
    runner.join(5)
    st = runner.status()
    assert seen == [str(steam), str(epic)]
    assert [r["exit_code"] for r in st["results"]] == [0, 2]
    assert st["exit_code"] == 2, "one failed tool fails the run"
    assert "== EpicPrefill ==" in st["output"]


def test_start_many_checks_every_path_first(tmp_path):
    runner = lancache.PrefillRunner(popen=lambda *a, **k: pytest.fail("ran"))
    with pytest.raises(ValueError, match="named EpicPrefill"):
        runner.start_many([("steam", str(_program(tmp_path))),
                           ("epic", str(_program(tmp_path, "rm")))], "all")
    with pytest.raises(ValueError, match="first"):
        runner.start_many([], "all")
    dry = runner.start_many([("battlenet", str(_program(tmp_path, "BattleNetPrefill")))],
                            "selected", dry_run=True)
    assert dry["dry_run"] and dry["commands"][0][1:] == ["prefill", "--no-ansi"]


@pytest.mark.parametrize("address,found,ok", [
    ("10.0.0.5", ["10.0.0.5"], True),
    ("10.0.0.5", ["10.0.0.9"], False),
    ("", ["192.168.1.20"], True),
    ("", ["23.40.1.2"], False),
])
def test_dns_check(address, found, ok):
    out = lancache.check_dns(address, resolve=lambda host: found)
    assert out["host"] == "lancache.steamcontent.com"
    assert out["ok"] is ok and out["addresses"] == found


def test_dns_check_when_the_name_does_not_resolve():
    def resolve(host):
        raise OSError("no such host")
    out = lancache.check_dns("", resolve=resolve)
    assert out["ok"] is False and "does not resolve" in out["message"]


def test_address_setting_must_be_an_ip(tmp_path):
    from romarr.store import Store
    store = Store(str(tmp_path / "romarr.json"))
    store.update_settings({"lancache_address": " 192.168.1.20 "})
    assert store.settings["lancache_address"] == "192.168.1.20"
    with pytest.raises(ValueError):
        store.update_settings({"lancache_address": "lancache.local"})
