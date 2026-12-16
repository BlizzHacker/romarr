from pathlib import Path
from types import SimpleNamespace

from romarr import romm_on_demand as demand, romm_on_demand_host as host
from romarr.runtime_setup import RuntimeSetupManager
from test_romm_on_demand import FakeEngine


def test_exact_romm_game_hands_off_only_to_configured_core(tmp_path, monkeypatch):
    monkeypatch.setenv("ROMARR_ON_DEMAND_TEST_FIXTURE", "dummy-test-secret")
    settings = {"LIBRARY_ID": "primary", "SERVER": "https://romm.example.test"}
    source = {"id": "primary", "type": "romm", "url": "https://romm.example.test"}
    unrelated = {"id": "mirror", "type": "romm", "url": "https://mirror.example.test"}
    row = SimpleNamespace(id="17", library_id="primary", origin="local")
    mirror = SimpleNamespace(id="17", library_id="mirror", origin="local")
    libraries = [(source, None), (unrelated, None)]
    assert host.select_game(settings, libraries, [mirror, row], "17", "primary") is row
    assert host.select_game(settings, libraries, [mirror, row], "17", "mirror") is None

    runtime = RuntimeSetupManager(tmp_path)
    executable, core = tmp_path / "retroarch", tmp_path / "core"
    executable.touch()
    core.touch()
    monkeypatch.setattr(runtime, "find_emulator_binary",
                        lambda name: executable if name == "retroarch" else None)
    monkeypatch.setattr(runtime, "find_core_binary", lambda name: core if name else None)
    launched = []

    def spawn(argv, *, cwd, shell, env):
        assert shell is False and Path(cwd) == tmp_path
        assert argv[:3] == [str(executable), "-L", str(core)] and len(argv) == 4
        cached = Path(argv[3])
        assert cached.name == "game.sfc" and cached.read_bytes() == b"fixture"
        assert "ROMARR_ON_DEMAND_TEST_FIXTURE" not in env
        assert "dummy-test-secret" not in repr(argv)
        launched.append(cached)
        return SimpleNamespace(pid=1234, wait=lambda: 0)

    monkeypatch.setattr("romarr.runtime_setup.subprocess.Popen", spawn)
    assert demand.play(runtime, FakeEngine, target=settings["SERVER"],
                       username="fixture", password="dummy", platform="snes",
                       rom_id=int(row.id), file_id=19) == 0
    assert len(launched) == 1 and not launched[0].exists()
