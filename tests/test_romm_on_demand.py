from pathlib import Path

import pytest

from romarr import romm_on_demand as demand


class FakeEngine:
    def __init__(self, directory, platform):
        assert directory.is_dir() and platform == "snes"

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def connect(self, target, username, password):
        assert target == "https://romm.example.test"
        assert username == "fixture" and password == "dummy"

    def files(self):
        return [{"rom_id": 17, "file_id": 19, "filename": "Fixture.sfc",
                 "size_bytes": 7, "platform_slug": "snes"}]

    def open(self, file_id):
        assert file_id == 19
        return 1

    def read(self, handle, offset, size):
        assert handle == 1
        return b"fixture"[offset:offset+min(size, 2)]

    def close(self, handle):
        assert handle == 1


def test_private_download_then_configured_launcher(tmp_path):
    class Runtime:
        data_dir = tmp_path

        def launch_game(self, platform, path, *, on_launch):
            self.path = path
            assert platform == "snes" and path.name == "game.sfc"
            assert path.read_bytes() == b"fixture"
            assert path.parent.parent == self.data_dir

            class Emulator:
                def wait(self):
                    assert path.read_bytes() == b"fixture"
                    return 0

            on_launch(Emulator())

    runtime = Runtime()
    assert demand.play(runtime, FakeEngine, target="https://romm.example.test",
                       username="fixture", password="dummy", rom_id=17, file_id=19,
                       platform="snes") == 0
    assert not runtime.path.exists()


def test_selection_requires_exact_single_owner_and_bounds(tmp_path):
    row = FakeEngine(tmp_path, "snes").files()[0]
    assert demand.select_file([row], 17, 19, "snes") == (".sfc", 7)
    with pytest.raises(demand.OnDemandError, match="does not belong"):
        demand.select_file([row], 18, 19, "snes")
    with pytest.raises(demand.OnDemandError, match="uniquely"):
        demand.select_file([row, row], 17, 19, "snes")
    with pytest.raises(demand.OnDemandError, match="Unsupported"):
        demand.select_file([dict(row, size_bytes=demand.MAX_ROM + 1)], 17, 19, "snes")
