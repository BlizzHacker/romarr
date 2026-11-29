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
