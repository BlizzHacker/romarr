"""Regression tests for TorBox API throttling, NNTP archive bundles, and MiNERVA Hub paths."""

from __future__ import annotations

import hashlib
import io
import json
import struct
import threading
import zipfile
from pathlib import Path

import pytest
import requests

from romarr.downloaders import TorBox, TorBoxConfig
from romarr.library import import_rom, split_archive_sets
from romarr.nntp import (
    BuiltinNzbClient,
    BuiltinNzbConfig,
    parse_nzb,
)
from romarr.platforms import resolve
from tests.test_standalone_nntp import _MockNntpServer, _encode_yenc_segment, _wait_until


class _Reply:
    def __init__(self, body=None, *, status=200, content: bytes = b"", headers=None):
        self._body = body
        self.status_code = status
        self.content = content
        self.headers = dict(headers or {})
        self.text = json.dumps(body) if body is not None else ""

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=1 << 20):
        yield self.content

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _Session:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[tuple[str, str, dict | None]] = []

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs.get("params")))
        return self._handler("GET", url, kwargs)

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs.get("data")))
        return self._handler("POST", url, kwargs)


def _par2_file_desc_packet(filename: str, payload: bytes) -> bytes:
    """Build a minimal valid PAR 2.0 FileDesc packet for `filename` and `payload`."""
    md5_full = hashlib.md5(payload, usedforsecurity=False).digest()  # NOSONAR - PAR2 spec mandates MD5
    md5_16k = hashlib.md5(payload[:16384], usedforsecurity=False).digest()  # NOSONAR - PAR2 spec mandates MD5
    name_bytes = filename.encode("utf-8")
    pad = (-len(name_bytes)) % 4
    body = b"\x00" * 16 + md5_full + md5_16k + struct.pack("<Q", len(payload)) + name_bytes + (b"\x00" * pad)
    pkt_len = 64 + len(body)
    header = b"PAR2\x00PKT" + struct.pack("<Q", pkt_len) + b"\x00" * 32 + b"PAR 2.0\x00FileDesc"
    return header + body


# ---------------------------------------------------------------------------
# TorBox API usage / throttling / retirement
# ---------------------------------------------------------------------------


def test_torbox_never_remints_requestdl_or_repolls_for_staged_files(tmp_path):
    rom = b"SNES-ROM" * 128

    def handler(method, url, kw):
        if url.endswith("/torrents/createtorrent"):
            return _Reply({"success": True, "data": {"torrent_id": 42}})
        if url.endswith("/torrents/mylist"):
            return _Reply({"success": True, "data": [{
                "id": 42, "name": "Chrono Trigger (USA)", "download_finished": True,
                "download_present": True,
                "files": [
                    {"id": 0, "short_name": "a.sfc", "name": "Chrono/a.sfc"},
                    {"id": 1, "short_name": "b.sfc", "name": "Chrono/b.sfc"},
                ],
            }]})
        if url.endswith("/torrents/requestdl"):
            fid = (kw.get("params") or {}).get("file_id")
            return _Reply({"success": True, "data": f"https://cdn.torbox/{fid}.sfc"})
        return _Reply(content=rom)

    session = _Session(handler)
    client = TorBox(TorBoxConfig(api_token="tok", save_path=str(tmp_path)), session=session)
    assert client.add("magnet:?xt=urn:btih:" + "a" * 40)

    first = client.completed()
    assert len(first) == 1
    assert (tmp_path / "torbox-42" / "a.sfc").read_bytes() == rom
    assert (tmp_path / "torbox-42" / "b.sfc").read_bytes() == rom

    # Repeated 1-minute sweeps must make ZERO additional mylist or requestdl calls.
    for _ in range(5):
        assert client.completed() == first

    mylist_calls = [c for c in session.calls if c[1].endswith("/torrents/mylist")]
    reqdl_calls = [c for c in session.calls if c[1].endswith("/torrents/requestdl")]
    assert len(mylist_calls) == 1
    assert len(reqdl_calls) == 2


def test_torbox_mark_imported_stops_polling_and_prevents_redownload_after_cleanup(tmp_path, monkeypatch):
    from romarr.app import ROMarr
    from romarr.selection import Release

    rom = b"SUPER-METROID" * 100

    def handler(method, url, kw):
        if url.endswith("/torrents/createtorrent"):
            return _Reply({"success": True, "data": {"torrent_id": 5}})
        if url.endswith("/torrents/mylist"):
            return _Reply({"success": True, "data": [{
                "id": 5, "name": "Super Metroid (USA)", "download_finished": True,
                "download_present": True,
                "files": [{"id": 0, "short_name": "rom.smc", "name": "Super Metroid/rom.smc"}],
            }]})
        if url.endswith("/torrents/requestdl"):
            return _Reply({"success": True, "data": "https://cdn.torbox/rom.smc"})
        return _Reply(content=rom)

    lib_root = tmp_path / "library"
    lib_root.mkdir()
    staging = tmp_path / "staging"
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"),
                      "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(lib_root)})
    monkeypatch.setattr(service, "notify", lambda *_: [])
    session = _Session(handler)
    client = TorBox(TorBoxConfig(api_token="tok", save_path=str(staging)), session=session)
    client.romarr_id = "torbox-1"
    service.clients = [client]

    rel = Release("Super Metroid.SNES.USA", 8, 15, (1000,),
                  "magnet:?xt=urn:btih:" + "b" * 40, "torrent", indexer="Fixture")
    assert service.grab(rel, "Super Metroid", "snes")["ok"]
    assert service.import_finished()[0]["ok"] is True
    assert service.queue[-1].state == "imported"

    # Simulate user cleaning up /downloads/torbox after import.
    for p in (staging / "torbox-5").iterdir():
        p.unlink()
    (staging / "torbox-5").rmdir()

    calls_before = len(session.calls)
    assert service.import_finished() == []
    assert client.completed() == []
    assert client.active_downloads() == []
    # Zero API calls and no re-download of already-imported staging dir.
    assert len(session.calls) == calls_before
    assert not (staging / "torbox-5").exists()

    # Re-grabbing the exact same torrent later reactivates the ledger entry.
    assert client.add("magnet:?xt=urn:btih:" + "b" * 40)
    assert len(client.completed()) == 1
    assert (staging / "torbox-5" / "rom.smc").read_bytes() == rom


def test_torbox_mylist_ttl_cache_and_http_429_backoff(tmp_path):
    responses = [
        _Reply({"success": True, "data": [
            {"id": 9, "name": "Active Game", "download_state": "downloading",
             "download_finished": False, "download_present": False, "download_speed": 1000},
        ]}),
        _Reply({"success": False, "error": "RATE_LIMIT"}, status=429, headers={"Retry-After": "120"}),
    ]

    def handler(method, url, kw):
        return responses.pop(0) if responses else _Reply({"success": True, "data": []})

    session = _Session(handler)
    client = TorBox(TorBoxConfig(api_token="tok", save_path=str(tmp_path)), session=session)
    client._remember(9, staged_by_id=True)

    # Multiple active_downloads() calls within the TTL window share one /torrents/mylist call.
    for _ in range(5):
        active = client.active_downloads()
        assert len(active) == 1 and active[0]["id"] == "torbox:9"
    assert len([c for c in session.calls if c[1].endswith("/torrents/mylist")]) == 1

    # Expire cache and trigger HTTP 429 -> subsequent calls must pause without hitting network.
    client._invalidate_poll_cache()
    assert client.active_downloads() == []
    assert client._last_api_error is True
    calls_at_429 = len(session.calls)
    assert client.active_downloads() == []
    assert client.completed() == []
    assert not client.add("magnet:?xt=urn:btih:" + "c" * 40)
    assert "rate-limited" in client.last_error.lower()
    assert len(session.calls) == calls_at_429


def test_torbox_remove_download_stops_polling_dead_job(tmp_path):
    session = _Session(lambda *_: _Reply({"success": True, "data": []}))
    client = TorBox(TorBoxConfig(api_token="tok", save_path=str(tmp_path)), session=session)
    client._remember(11, staged_by_id=True)
    assert client.remove_download("torbox:11") is True
    assert client.completed() == []
    assert client.active_downloads() == []
    assert session.calls == []


# ---------------------------------------------------------------------------
# Standalone NNTP archive bundles, PAR2 deobfuscation, split .zip.001/.7z.001
# ---------------------------------------------------------------------------


def test_parse_nzb_matches_unquoted_scene_rar_and_split_volumes():
    xml = """<nzb xmlns="http://www.newzbin.com/DTD/2003/nzb">
      <file subject="Release.Group game.rar yEnc (1/2)"><segments><segment bytes="4" number="1">a@t</segment></segments></file>
      <file subject="Release.Group game.r00 yEnc (1/2)"><segments><segment bytes="4" number="1">b@t</segment></segments></file>
      <file subject="Release.Group game.r01 yEnc (1/2)"><segments><segment bytes="4" number="1">c@t</segment></segments></file>
      <file subject="Release.Group game.7z.001 yEnc (1/2)"><segments><segment bytes="4" number="1">d@t</segment></segments></file>
      <file subject="Release.Group game.001 yEnc (1/2)"><segments><segment bytes="4" number="1">e@t</segment></segments></file>
      <file subject="Release.Group Title.nsp yEnc (1/1)"><segments><segment bytes="4" number="1">f@t</segment></segments></file>
    </nzb>"""
    names = [f.filename for f in parse_nzb(xml)]
    assert names == ["game.rar", "game.r00", "game.r01", "game.7z.001", "game.001", "Title.nsp"]


def test_nntp_deobfuscates_par2_and_unpacks_split_zip_bundle_end_to_end(tmp_path):
    rom_bytes = b"CHRONO-TRIGGER-ROM!" * 2048
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("Chrono Trigger (USA).sfc", rom_bytes)
    zip_bytes = buf.getvalue()
    mid = len(zip_bytes) // 2
    part1, part2 = zip_bytes[:mid], zip_bytes[mid:]

    par2_bytes = (
        _par2_file_desc_packet("bundle.zip.001", part1)
        + _par2_file_desc_packet("bundle.zip.002", part2)
    )

    # Completely obfuscated subjects AND obfuscated yEnc names; only PAR2 knows real names.
    articles = {
        "<obf1@t>": _encode_yenc_segment(part1, "9a7c2b1e001"),
        "<obf2@t>": _encode_yenc_segment(part2, "9a7c2b1e002"),
        "<par2@t>": _encode_yenc_segment(par2_bytes, "9a7c2b1e.par2"),
    }
    nzb = f"""<nzb xmlns="http://www.newzbin.com/DTD/2003/nzb">
      <file subject="9a7c2b1e001 [1/3] yEnc"><segments><segment bytes="{len(part1)}" number="1">obf1@t</segment></segments></file>
      <file subject="9a7c2b1e002 [2/3] yEnc"><segments><segment bytes="{len(part2)}" number="1">obf2@t</segment></segments></file>
      <file subject='"9a7c2b1e.par2" yEnc'><segments><segment bytes="{len(par2_bytes)}" number="1">par2@t</segment></segments></file>
    </nzb>"""

    srv = _MockNntpServer(articles, username="", password="")
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        client = BuiltinNzbClient(BuiltinNzbConfig(
            host="127.0.0.1", port=srv.server_address[1], use_ssl=False,
            connections=2, save_path=str(tmp_path / "dl"),
        ))
        assert client.add(nzb, name="Chrono Trigger (USA)") is True
        _wait_until(lambda: len(client.completed()) == 1, timeout=6.0)
        done = client.completed()[0]
        job_dir = Path(done["content_path"])
        # Split volumes and .par2 are unpacked and cleaned; ROM is directly importable.
        assert (job_dir / "Chrono Trigger (USA).sfc").read_bytes() == rom_bytes
        assert not list(job_dir.glob("*.001"))
        assert not list(job_dir.glob("*.par2"))

        outcomes = import_rom(job_dir, resolve("snes"), tmp_path / "library")
        assert len(outcomes) == 1 and outcomes[0].ok, outcomes
        assert outcomes[0].destination.read_bytes() == rom_bytes
    finally:
        srv.shutdown()
        srv.server_close()


def test_nntp_uses_yenc_filename_and_flags_incomplete_split_bundle(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Game.sfc", b"DATA" * 100)
    raw = buf.getvalue()
    # Missing .002 volume (only .001 and .003 present) with obfuscated subjects.
    articles = {
        "<v1@t>": _encode_yenc_segment(raw[: len(raw) // 2], "release.zip.001"),
        "<v3@t>": _encode_yenc_segment(raw[len(raw) // 2 :], "release.zip.003"),
    }
    nzb = """<nzb>
      <file subject="aabbccdd11 [1/2] yEnc"><segments><segment bytes="10" number="1">v1@t</segment></segments></file>
      <file subject="aabbccdd33 [2/2] yEnc"><segments><segment bytes="10" number="1">v3@t</segment></segments></file>
    </nzb>"""
    srv = _MockNntpServer(articles, username="", password="")
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        client = BuiltinNzbClient(BuiltinNzbConfig(
            host="127.0.0.1", port=srv.server_address[1], use_ssl=False,
            connections=2, save_path=str(tmp_path / "dl"),
        ))
        assert client.add(nzb, name="Broken Split") is True
        _wait_until(lambda: len(client.failed_jobs()) == 1, timeout=6.0)
        fault = client.failed_jobs()[0]
        assert fault["release_fault"] is True
        assert "incomplete split archive" in fault["detail"].lower()
    finally:
        srv.shutdown()
        srv.server_close()


def test_library_imports_split_zip_bundle_for_console_and_digital_pc(tmp_path):
    # Console (SNES) split .zip.001 + .zip.002 + .par2 directory
    snes_dir = tmp_path / "snes_dl"
    snes_dir.mkdir()
    rom_data = b"FZERO!" * 1024
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("F-Zero (USA).sfc", rom_data)
    raw = buf.getvalue()
    (snes_dir / "fzero.zip.001").write_bytes(raw[: len(raw) // 2])
    (snes_dir / "fzero.zip.002").write_bytes(raw[len(raw) // 2 :])
    (snes_dir / "fzero.par2").write_bytes(b"PAR2")

    sets, later = split_archive_sets(sorted(snes_dir.iterdir()))
    assert list(sets) == [snes_dir / "fzero.zip.001"]
    assert later == {snes_dir / "fzero.zip.002"}

    snes_res = import_rom(snes_dir, resolve("snes"), tmp_path / "lib_snes")
    assert len(snes_res) == 1 and snes_res[0].ok, snes_res
    assert snes_res[0].destination.read_bytes() == rom_data

    # Digital PC (win) directory containing a split .zip.001 + .zip.002 + .par2
    pc_dir = tmp_path / "pc_dl"
    pc_dir.mkdir()
    exe_data = b"MZ" + b"P" * 4096
    pc_buf = io.BytesIO()
    with zipfile.ZipFile(pc_buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("Game/setup.exe", exe_data)
    pc_raw = pc_buf.getvalue()
    (pc_dir / "game.zip.001").write_bytes(pc_raw[: len(pc_raw) // 2])
    (pc_dir / "game.zip.002").write_bytes(pc_raw[len(pc_raw) // 2 :])
    (pc_dir / "game.par2").write_bytes(b"PAR2")

    pc_res = import_rom(pc_dir, resolve("win"), tmp_path / "lib_pc")
    assert pc_res and all(r.ok for r in pc_res), pc_res
    assert any(p.name == "setup.exe" for p in (tmp_path / "lib_pc").rglob("*"))


# ---------------------------------------------------------------------------
# MiNERVA / ROM Hub collection path platform filtering
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("platform,good_path,good_title,bad_path", [
    ("3ds", "./No-Intro/Nintendo - Nintendo 3DS (Decrypted)/Mario Kart 7 (USA).zip",
     "Mario Kart 7 (USA).zip", "./Redump/Sony - PlayStation 2/God of War.zip"),
    ("n64", "./TOSEC/Nintendo/64/Games/Super Mario 64 (1996)(Nintendo)(US).zip",
     "Super Mario 64 (1996)(Nintendo)(US).zip", "./TOSEC/Texas Instruments/TI-82/calc.zip"),
    ("snes", "./TOSEC/Nintendo/Super Famicom & Super Entertainment System/Games/Super Metroid.zip",
     "Super Metroid.zip", "./No-Intro/Nintendo - Game Boy Advance/Minish Cap.zip"),
    ("snes", "./RetroAchievements/RA - Super Nintendo Entertainment System/Super Metroid.zip",
     "Super Metroid.zip", "./Redump/Sony - PlayStation/FF7.zip"),
    ("gamecube", "./Redump/Nintendo - GameCube - NKit RVZ [zstd-19-128k]/Melee (USA).rvz",
     "Melee (USA).rvz", "./Redump/Sony - PlayStation 2/Jak.zip"),
    ("gba", "./No-Intro/Nintendo - Game Boy Advance/Pokemon - Emerald Version (USA, Europe).zip",
     "Pokemon - Emerald Version (USA, Europe).zip", "./TOSEC/Sega/Mega Drive & Genesis/Sonic.zip"),
])
def test_hub_search_keeps_nointro_tosec_minerva_paths_and_drops_foreign_machines(
    monkeypatch, platform, good_path, good_title, bad_path,
):
    import subprocess
    import sys
    import types
    import romarr.hub as hub

    class DummyResult:
        def __init__(self, title, path, plat=None):
            self._d = {"title": title, "platform": plat, "extra": {"path": path}, "plugin": "minerva-archive"}

        def model_dump(self):
            return self._d

    class DummyOutcome:
        results = [
            DummyResult(good_title, good_path, None),
            DummyResult("Wrong Machine.zip", bad_path, None),
        ]

    class FakePlugin:
        enabled = True
        manifest = type("M", (), {"capabilities": ("search",)})()
        slug = "minerva-archive"

    class FakeRegistry:
        def __init__(self, *a, **kw):
            pass

        def installed(self):
            return [FakePlugin()]

    fake_root = types.ModuleType("rom_hub")
    fake_root.__file__ = __file__
    fake_sdk = types.ModuleType("rom_hub_sdk")
    fake_sdk.__file__ = __file__
    fake_registry = types.ModuleType("rom_hub.registry")
    fake_registry.Registry = FakeRegistry
    fake_broker = types.ModuleType("rom_hub.broker")
    fake_broker.__path__ = []
    fake_host_mod = types.ModuleType("rom_hub.broker.host")
    fake_host_mod.subprocess = subprocess
    fake_host_mod.PluginHost = type("PluginHost", (), {})
    fake_fetcher_mod = types.ModuleType("rom_hub.broker.fetcher")
    fake_fetcher_mod.HttpxFetcher = type("FakeFetcher", (), {
        "__init__": lambda self, *a, **kw: None,
        "close": lambda self: None,
    })
    fake_disp = types.ModuleType("rom_hub.dispatcher")
    fake_disp.search_all = lambda *a, **kw: DummyOutcome()

    fake_root.registry = fake_registry
    fake_root.broker = fake_broker
    fake_broker.fetcher = fake_fetcher_mod
    fake_root.dispatcher = fake_disp

    for mod_name, mod in [
        ("rom_hub", fake_root),
        ("rom_hub_sdk", fake_sdk),
        ("rom_hub.registry", fake_registry),
        ("rom_hub.broker", fake_broker),
        ("rom_hub.broker.host", fake_host_mod),
        ("rom_hub.broker.fetcher", fake_fetcher_mod),
        ("rom_hub.dispatcher", fake_disp),
    ]:
        monkeypatch.setitem(sys.modules, mod_name, mod)
    monkeypatch.setenv("ROMARR_ALLOW_UNSANDBOXED_PLUGINS", "1")

    rows, err = hub.search("game", platform=platform, limit=25)
    assert err == ""
    assert [r["title"] for r in rows] == [good_title]
