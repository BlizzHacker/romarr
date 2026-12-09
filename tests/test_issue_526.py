"""Issue #526: Igir's --cache-path survives runs so file hashes are reused.

Igir re-hashes every file it is pointed at unless it has a warm cache. ROMarr
put that cache inside the run's TemporaryDirectory, so a dry run followed by a
real run, or each chunk of a large incremental import, hashed the whole growing
output again.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from romarr import hub


def _fake_igir(tmp_path, monkeypatch):
    """Stub the Igir binary and record every command line it is given."""
    calls: list[list[str]] = []

    def run(cmd, **kwargs):
        calls.append(list(cmd))
        cache = Path(cmd[cmd.index("--cache-path") + 1])
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text('{"hashed": true}', encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="done", stderr="")

    monkeypatch.setattr(hub, "HOME", tmp_path / "hub-home")
    monkeypatch.setattr(hub, "igir_status", lambda: {"available": True, "binary": "/usr/bin/igir"})
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.delenv("ROMARR_IGIR_CACHE", raising=False)
    return calls


def _cfg(tmp_path):
    inp = tmp_path / "roms"
    inp.mkdir(exist_ok=True)
    return {"input_dirs": [str(inp)], "output_dir": str(tmp_path / "out"),
            "dat_dirs": [str(tmp_path / "dats")], "dry_run": True}


def _arg(cmd, flag):
    return cmd[cmd.index(flag) + 1]


def test_526_the_cache_lives_in_romarr_home_and_survives_the_run(tmp_path, monkeypatch):
    calls = _fake_igir(tmp_path, monkeypatch)
    assert hub.run_igir(_cfg(tmp_path))["ok"]
    cache = Path(_arg(calls[0], "--cache-path"))
    assert cache == (tmp_path / "hub-home").resolve() / "igir-cache.json"
    assert cache.read_text(encoding="utf-8") == '{"hashed": true}'


def test_526_the_temp_dir_stays_ephemeral(tmp_path, monkeypatch):
    calls = _fake_igir(tmp_path, monkeypatch)
    hub.run_igir(_cfg(tmp_path))
    temp_dir = Path(_arg(calls[0], "--temp-dir"))
    assert not temp_dir.exists()
    assert (tmp_path / "hub-home").resolve() not in temp_dir.parents


def test_526_a_dry_run_and_the_real_run_share_one_cache(tmp_path, monkeypatch):
    calls = _fake_igir(tmp_path, monkeypatch)
    hub.run_igir(_cfg(tmp_path))
    hub.run_igir({**_cfg(tmp_path), "dry_run": False})
    assert _arg(calls[0], "--cache-path") == _arg(calls[1], "--cache-path")


def test_526_a_concurrent_run_uses_its_own_cache_instead_of_waiting(tmp_path, monkeypatch):
    """A second ROMarr process falls back while the shared cache is locked."""
    calls = _fake_igir(tmp_path, monkeypatch)
    code = (
        "import sys; from romarr import hub; "
        "from pathlib import Path; hub.HOME = Path(sys.argv[1]); "
        "with_lock = hub._igir_cache_path(sys.argv[2]); "
        "print(with_lock.__enter__(), flush=True); sys.stdin.read(); "
        "with_lock.__exit__(None, None, None)"
    )
    with subprocess.Popen(
        [sys.executable, "-c", code, str(hub.HOME), str(tmp_path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as holder:
        persistent = hub.HOME / "igir-cache.json"
        try:
            assert Path(holder.stdout.readline().strip()) == persistent
            assert hub.run_igir(_cfg(tmp_path))["ok"]
            cache = Path(_arg(calls[0], "--cache-path"))
            assert cache != persistent
            assert not cache.exists()
        finally:
            holder.stdin.close()
        assert holder.wait(timeout=10) == 0
    assert hub.run_igir(_cfg(tmp_path))["ok"]
    assert Path(_arg(calls[-1], "--cache-path")) == persistent


def test_526_the_lock_is_released_when_igir_times_out(tmp_path, monkeypatch):
    _fake_igir(tmp_path, monkeypatch)

    def boom(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(subprocess, "run", boom)
    assert not hub.run_igir(_cfg(tmp_path))["ok"]
    with hub._igir_cache_path(str(tmp_path)) as cache:
        assert cache == hub.HOME / "igir-cache.json"


def test_526_the_operator_can_move_or_disable_the_cache(tmp_path, monkeypatch):
    calls = _fake_igir(tmp_path, monkeypatch)
    custom = tmp_path / "fast-ssd" / "igir.json"
    monkeypatch.setenv("ROMARR_IGIR_CACHE", str(custom))
    hub.run_igir(_cfg(tmp_path))
    assert Path(_arg(calls[-1], "--cache-path")) == custom

    monkeypatch.setenv("ROMARR_IGIR_CACHE", "off")
    hub.run_igir(_cfg(tmp_path))
    assert not Path(_arg(calls[-1], "--cache-path")).exists()
