"""The background reader re-reads a library only when it changed or was asked to."""
from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest

from romarr.app import ROMarr
from romarr.clients import Romm
from romarr.libraries import FolderConfig, FolderLibrary, Game, library_fingerprint


class EndRefresh(Exception):
    """Stop the refresh loop after the cycles a test asked for."""


class Server:
    """A library server whose reads and change signal a test controls."""

    BACKGROUND_TIMEOUT = 5
    name = "RomM"

    def __init__(self):
        self.mark = ("a",)
        self.reads = 0

    def fingerprint(self):
        return self.mark

    def count(self):
        return 2

    def games(self, limit=60, offset=0, timeout=None):
        if offset:
            return []
        self.reads += 1
        return [Game(id="1", name="Chrono Trigger", platform="snes"),
                Game(id="2", name="Super Metroid", platform="snes")]


def run(service, cycles, between=lambda n: None):
    """Run the real loop for `cycles` passes, calling `between` after each."""
    done = []

    def wait(seconds):
        done.append(seconds)
        between(len(done))
        if len(done) >= cycles:
            raise EndRefresh()

    service._wait = wait
    with pytest.raises(EndRefresh):
        service._refresh_counts()


def make_service(backend):
    service = ROMarr.__new__(ROMarr)
    service.game_libraries = [({"name": "RomM"}, backend)]
    service._library_cache = (None, 0.0, "")
    service._library_scan = {}

    def publish(shelf, error, *, partial):
        service._library_cache = (list(shelf), time.monotonic(), error)
        service._library_partial = partial

    service._publish_library = publish
    return service


def test_an_unchanged_library_is_not_read_again():
    server = Server()
    service = make_service(server)
    run(service, 3)
    assert server.reads == 1
    scan, message = service._library_scan_status()
    assert scan["stage"] == "unchanged" and not scan["running"]
    assert "No changes since the last full read of 2 games" in message


def test_a_changed_library_is_read_again():
    server = Server()
    service = make_service(server)

    def change(cycle):
        if cycle == 1:
            server.mark = ("b",)

    run(service, 3, change)
    assert server.reads == 2


def test_a_requested_rescan_reads_in_full_even_when_unchanged():
    server = Server()
    service = make_service(server)
    service._refresh_now = None

    def ask(cycle):
        if cycle == 1:
            service.request_library_refresh()

    run(service, 3, ask)
    assert server.reads == 2


def test_the_library_is_read_in_full_after_the_safety_interval():
    server = Server()
    service = make_service(server)
    service.FULL_REFRESH_TTL = 0
    run(service, 3)
    assert server.reads == 3


def test_a_failed_change_check_reads_in_full():
    server = Server()
    service = make_service(server)

    def broken():
        raise TimeoutError("slow")

    server.fingerprint = broken
    run(service, 2)
    assert server.reads == 2


@pytest.fixture
def manual_refresh(tmp_path, monkeypatch):
    """Drive the real refresh loop without racing the background reader."""
    with monkeypatch.context() as setup:
        setup.setattr(ROMarr, "_refresh_counts", lambda self: None)
        service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json")})
        service._count_thread.join()
    yield service
    service.close()


def test_partial_refresh_retains_platform_counts_only_for_failed_sources(manual_refresh):
    """A failed list is different from an empty list, even beside a healthy source."""
    service = manual_refresh
    service.LIBRARY_MAX = 1
    game = Game(id="1", name="Sample", platform="switch")
    first = SimpleNamespace(
        platforms=lambda: [{"platform": "Switch", "count": 7}, {"platform": "Xbox", "count": 3}],
        iter_games=lambda limit: iter([game]))
    second = SimpleNamespace(platforms=lambda: [{"platform": "Nintendo Switch", "count": 2}],
                             iter_games=lambda limit: iter([game]))
    service.game_libraries = [({"id": "first"}, first), ({"id": "second"}, second)]
    run(service, 1)

    def interrupted():
        """Even a partially received listing must not overwrite the last good one."""
        yield {"platform": "Switch", "count": 99}
        raise TimeoutError

    first.platforms = interrupted
    second.platforms = lambda: [{"platform": "Switch", "count": 5}]
    run(service, 1)
    assert service._library_partial
    assert [(p["platform"], p["cached"], p["count"]) for p in service._library_platforms] == [
        ("Nintendo Switch", 2, 12), ("Xbox", 0, 3)]
    first.platforms = lambda: []
    run(service, 1)
    chip, = service._library_platforms
    assert (chip["cached"], chip["count"]) == (2, 6)

    # An exhaustive read supersedes fallback counts, even while the other
    # library is still capped. The empty source no longer contributes five.
    second.platforms = interrupted
    second.iter_games = lambda limit: iter(())
    run(service, 1)
    chip, = service._library_platforms
    assert (chip["cached"], chip["count"]) == (1, 1)


def test_complete_read_updates_fallback_for_the_next_interrupted_refresh(manual_refresh):
    """One capped library must not hide an interrupted read of the other."""
    service = manual_refresh
    service.LIBRARY_MAX = 3
    games = [Game(id=str(i), name=f"Sample {i}", platform="switch") for i in range(2)]
    capped = SimpleNamespace(iter_games=lambda limit: iter(
        Game(id=str(i), name=f"Other {i}", platform="snes") for i in range(limit)))
    server = SimpleNamespace(platforms=lambda: [{"platform": "Switch", "count": 10}],
                             iter_games=lambda limit: iter(games))
    service.game_libraries = [({"id": "capped"}, capped), ({"id": "server"}, server)]
    run(service, 1)

    def unavailable():
        raise TimeoutError

    def partial(limit):
        yield games[0]
        raise TimeoutError

    server.platforms = unavailable
    run(service, 1)
    server.iter_games = partial
    run(service, 1)
    chip = next(p for p in service._library_platforms if p["platform"] == "Nintendo Switch")
    assert (chip["cached"], chip["count"]) == (1, 2)


def test_completed_page_read_replaces_unavailable_counts(manual_refresh):
    """An empty page confirms the last observed platform has disappeared."""
    service = manual_refresh

    def unavailable():
        raise TimeoutError

    server = SimpleNamespace(name="Sample", count=lambda: 0,
                             games=lambda **kwargs: [], BACKGROUND_TIMEOUT=1)
    service.game_libraries = [({"id": "sample"}, server)]
    server.platforms = lambda: [{"platform": "Switch", "count": 10}]
    service._refresh_server_platforms()
    server.platforms = unavailable
    run(service, 1)
    assert not service._library_partial
    assert service._library_platforms == []


def test_reload_during_platform_lookup_cannot_mix_servers(manual_refresh, tmp_path, monkeypatch):
    """Replace a library in place while the previous backend is listing platforms."""
    service = manual_refresh
    old, new = Server(), Server()
    monkeypatch.setattr("romarr.app.build_library_from_config",
                        lambda cfg: old if cfg["name"] == "Old" else new)
    row = service.store.put_item("libraries", {"type": "folder", "name": "Old",
                                               "path": str(tmp_path / "old")})
    service.reload_libraries()
    service.LIBRARY_MAX = 2
    old.platforms = lambda: [{"platform": "snes", "count": 12}]
    run(service, 1)

    def replace_library():
        """Change configuration synchronously for a deterministic in-flight reload."""
        service.store.put_item("libraries", dict(row, name="New", path=str(tmp_path / "new")))
        service.reload_libraries()
        return [{"platform": "snes", "count": 18}]

    def unavailable():
        raise TimeoutError

    old.platforms = replace_library
    new.platforms = unavailable
    run(service, 1)
    assert old.reads == new.reads == 1
    chip, = service.library_view()["platforms"]
    assert (chip["cached"], chip["count"]) == (2, 2)


def test_folder_fingerprint_sees_a_new_rom_in_a_platform_folder(tmp_path):
    snes = tmp_path / "snes"
    snes.mkdir()
    (snes / "A.sfc").write_bytes(b"x")
    library = FolderLibrary(FolderConfig(root=str(tmp_path)))
    before = library.fingerprint()
    assert library.fingerprint() == before
    stamp = os.stat(snes).st_mtime_ns
    (snes / "B.sfc").write_bytes(b"y")
    os.utime(snes, ns=(stamp + 10**9, stamp + 10**9))
    assert library.fingerprint() != before


def test_a_streaming_backend_without_a_signal_is_always_read():
    assert library_fingerprint(SimpleNamespace(iter_games=lambda limit: iter(()))) is None


def test_count_only_servers_fall_back_to_their_counts():
    backend = SimpleNamespace(count=lambda: 7)
    assert library_fingerprint(backend) == (("catalogued", 0), ("on_disk", 7), ("total", 7))


def test_romm_fingerprint_is_two_single_row_queries():
    seen = []

    class Response:
        def __init__(self, order):
            self.order = order

        def raise_for_status(self):
            pass

        def json(self):
            return {"total": 76064, "items": [{"id": 9, "updated_at": self.order}]}

    romm = Romm.__new__(Romm)
    romm._config = SimpleNamespace(base_url="http://romm:8080/")

    def get(url, params, timeout):
        seen.append((url, params["limit"], params["order_by"], params["order_dir"]))
        return Response(params["order_by"])

    romm._get = get
    assert romm.fingerprint() == ((76064, 9, "updated_at"), (76064, 9, "id"))
    assert seen == [("http://romm:8080/api/roms", 1, "updated_at", "desc"),
                    ("http://romm:8080/api/roms", 1, "id", "desc")]
