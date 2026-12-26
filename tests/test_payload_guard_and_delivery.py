"""Tests for v1.31.0 Payload Safety Guard, Downloader Plugin Decoupling, and ROM Hub Delivery."""
from __future__ import annotations

import json
import tarfile
from types import SimpleNamespace
import urllib.error
import urllib.request
import threading
from http.server import ThreadingHTTPServer
import zipfile

import pytest

from romarr import (
    downloaders,
    downloader_plugins,
    hub,
    payload_guard as pg,
    plugin_dashboard as pd,
    ui,
)
from romarr.app import ROMarr, make_handler


# ---- Strict Payload & Executable Malware Guard ----

def test_disguised_double_extensions_blocked_even_on_pc_repacks():
    for bad in ("Super Mario.gba.exe", "Zelda.zip.scr", "Disc.iso.lnk", "Setup.7z.bat"):
        reason = pg.check_filename(bad, "win", allows_installers=True, source="test")
        assert "disguised executable" in reason.lower(), bad


def test_console_executables_blocked_and_pc_requires_explicit_installer_flag():
    assert "unexpected executable" in pg.check_filename("Setup.exe", "gba", source="test").lower()
    assert "unexpected executable" in pg.check_filename("Installer.msi", "nds", source="test").lower()
    assert "unexpected executable" in pg.check_filename("run.ps1", "snes", source="test").lower()
    # Even on Windows/PC, executables are refused unless allows_installers=True!
    assert "unexpected executable" in pg.check_filename("Setup.exe", "win", allows_installers=False, source="test").lower()
    assert pg.check_filename("Setup.exe", "win", allows_installers=True, source="test") == ""
    assert pg.allows_installers_for("repacks", "win") is True
    assert pg.allows_installers_for("vimm-net", "win") is False
    assert pg.allows_installers_for("repacks", "gba") is False


def test_magic_byte_guard_blocks_renamed_pe_exe_and_zip_member_exe(tmp_path):
    # A real PE header disguised as a .gba ROM must be detected and deleted!
    fake_rom = tmp_path / "Zelda.gba"
    mz_payload = b"MZ" + b"\x90" * 58 + (0x80).to_bytes(4, "little") + b"This program cannot be run in DOS mode."
    fake_rom.write_bytes(mz_payload)
    with pytest.raises(RuntimeError, match="MZ header"):
        pg.inspect_downloaded_file(fake_rom, "gba", allows_installers=False, source="hub:test")
    assert not fake_rom.exists()

    # A ZIP containing a renamed PE executable inside must also be caught and deleted!
    sneaky_zip = tmp_path / "Metroid.zip"
    with zipfile.ZipFile(sneaky_zip, "w") as zf:
        zf.writestr("Metroid.gba", mz_payload)
    with pytest.raises(RuntimeError, match="MZ header"):
        pg.inspect_downloaded_file(sneaky_zip, "gba", allows_installers=False, source="hub:test")
    assert not sneaky_zip.exists()

    # A TAR archive containing an .exe must be caught and deleted!
    bad_tar = tmp_path / "Game.tar.gz"
    exe_src = tmp_path / "setup.exe"
    exe_src.write_bytes(b"not even mz")
    with tarfile.open(bad_tar, "w:gz") as tf:
        tf.add(exe_src, arcname="setup.exe")
    with pytest.raises(RuntimeError, match="unexpected executable"):
        pg.inspect_downloaded_file(bad_tar, "psx", allows_installers=False, source="hub:test")
    assert not bad_tar.exists()

    # A clean ROM archive passes untouched.
    clean_zip = tmp_path / "Clean.zip"
    with zipfile.ZipFile(clean_zip, "w") as zf:
        zf.writestr("Super Metroid (USA).sfc", b"\x00" * 128)
    pg.inspect_downloaded_file(clean_zip, "snes", allows_installers=False, source="hub:test")
    assert clean_zip.exists()


def test_delivery_target_blocks_executable_urls_and_bad_schemes():
    assert "unsupported URL scheme" in pg.check_delivery_target("javascript:alert(1)", "Game", "gba")
    assert "unexpected executable" in pg.check_delivery_target("https://example.org/files/Setup.exe", "Game", "gba")
    assert pg.check_delivery_target("https://example.org/files/Game.zip", "Game.zip", "gba") == ""


def test_plugin_safety_profile_distinguishes_rom_only_installer_and_metadata():
    assert pg.plugin_safety_profile("vimm-net", ["search", "importer"], ["gba", "3ds"])["mode"] == "rom_only"
    assert pg.plugin_safety_profile("repacks", ["search", "torrent"], ["win"])["mode"] == "installer_verified"
    assert pg.plugin_safety_profile("hasheous", ["metadata"], ["snes"])["mode"] == "metadata_only"


# ---- Downloader Plugin Decoupling (Apple / Store / Plugin-Only Mode) ----

def test_plugin_only_mode_gates_all_core_and_modular_download_clients(monkeypatch):
    monkeypatch.setattr(downloader_plugins, "_enabled_downloader_plugins", lambda: set())
    env_store = {"ROMARR_APP_STORE_MODE": "1"}
    try:
        downloaders.refresh_client_modules(env=env_store)
        assert dict(downloaders.CLIENT_TYPES) == {}
        st = downloader_plugins.status(env=env_store)
        assert st["app_store_mode"] is True
        assert st["plugin_only_mode"] is True
        assert st["plugin_backed"] is False
        assert len(st["packs"]) >= 5

        # Enabling the 'downloaders' plugin unlocks download clients dynamically.
        monkeypatch.setattr(downloader_plugins, "_enabled_downloader_plugins", lambda: {"downloaders"})
        downloaders.refresh_client_modules(env=env_store)
        assert "qbittorrent" in downloaders.CLIENT_TYPES
        assert "jdownloader" in downloaders.CLIENT_TYPES
        assert "nzbget" not in downloaders.CLIENT_TYPES  # requires 'usenet' plugin
    finally:
        # Always restore default unrestricted client types for subsequent tests.
        downloaders.refresh_client_modules(env={})
    assert "qbittorrent" in downloaders.CLIENT_TYPES
    assert "nzbget" in downloaders.CLIENT_TYPES


# ---- Delivery API, Safety API, and Plugin Self-Test ----

@pytest.fixture()
def api_server(tmp_path):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", service
    httpd.shutdown()
    httpd.server_close()


def _req(base, path, body=None, key="k"):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method="POST" if data else "GET")
    if key:
        req.add_header("X-Api-Key", key)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def test_hub_safety_delivery_preference_and_jdownloader_browser_handoff(api_server, monkeypatch):
    base, service = api_server
    code, out = _req(base, "/api/v1/hub/safety")
    assert code == 200
    assert out["guard_active"] is True
    assert out["executables_only_for_repacks"] is True
    assert out["blocked_extensions_count"] >= 30

    # Save preferred delivery mode per plugin.
    code, out = _req(base, "/api/v1/hub/plugin/delivery", {"slug": "homebrew", "mode": "jdownloader"})
    assert code == 200 and out["mode"] == "jdownloader"
    assert service.store.settings["hub_plugin_delivery"]["homebrew"] == "jdownloader"
    code, _ = _req(base, "/api/v1/hub/plugin/delivery", {"slug": "homebrew", "mode": "bad"})
    assert code == 400

    # Mock URL resolution & production-shaped JDownloader client object for safe delivery tests.
    monkeypatch.setattr(hub, "resolve_delivery_urls", lambda row: {
        "ok": True,
        "urls": [{"url": "https://hh3.gbdev.io/entries/demo/demo.gb", "filename": "demo.gb"}],
        "browser_url": "https://hh.gbdev.io/game/demo",
    })
    sent_urls = []
    class _FakeJDownloader:
        romarr_name = "My JD2"
        def add(self, url, **kw):
            sent_urls.append((url, kw))
            return True
    service.clients = [_FakeJDownloader()]

    code, out = _req(base, "/api/v1/hub/plugin/deliver", {
        "slug": "homebrew", "mode": "jdownloader",
        "item": {"source_id": "demo-1", "title": "Demo GB", "platform": "gb", "url": "https://hh.gbdev.io/game/demo"},
    })
    assert code == 200 and out["ok"] is True and out["client"] == "My JD2"
    assert sent_urls == [("https://hh3.gbdev.io/entries/demo/demo.gb", {"name": "Demo GB"})]

    # Exercise direct import delivery branch (Release from .selection with seeders/categories).
    grabbed = []
    monkeypatch.setattr(service, "grab", lambda pick, title, plat, manual=False: (
        grabbed.append((pick.title, pick.seeders, pick.categories, plat, manual)) or {"ok": True, "id": 1}
    ))
    code, out = _req(base, "/api/v1/hub/plugin/deliver", {
        "slug": "homebrew", "mode": "import",
        "item": {"source_id": "demo-1", "title": "Demo GB", "platform": "gb", "url": "https://hh.gbdev.io/game/demo"},
    })
    assert code == 200 and out["ok"] is True and out["mode"] == "import"
    assert grabbed == [("Demo GB", 0, [], "gb", True)]

    code, out = _req(base, "/api/v1/hub/plugin/deliver", {
        "slug": "homebrew", "mode": "browser",
        "item": {"source_id": "demo-1", "title": "Demo GB", "platform": "gb", "url": "https://hh.gbdev.io/game/demo"},
    })
    assert code == 200 and out["ok"] is True and out["url"] == "https://hh.gbdev.io/game/demo"

    # Console executable delivery MUST be blocked before reaching JDownloader!
    code, out = _req(base, "/api/v1/hub/plugin/deliver", {
        "slug": "vimm-net", "mode": "jdownloader",
        "item": {"source_id": "bad-1", "title": "Setup.exe", "platform": "gba", "url": "https://vimm.net/Setup.exe"},
    })
    assert code == 400 and out.get("blocked") is True


def test_hub_ui_exposes_safety_shield_update_all_and_delivery_controls():
    assert 'id="pd-safety-delivery"' in ui.JS
    assert 'id="pd-delivery-mode"' in ui.JS
    assert 'id="pd-test"' in ui.JS
    assert 'id="hub-update-all"' in ui.JS
    assert 'data-hub-jd=' in ui.JS
    assert '/api/v1/hub/plugin/deliver' in ui.JS
    assert '/api/v1/hub/plugin/delivery' in ui.JS
    assert '/api/v1/hub/plugin/update-all' in ui.JS
    assert "Strict ROM Guard Active" in ui.JS


def test_payload_guard_blocks_tar_gz_executable_magic_and_corrupt_zip(tmp_path):
    import io

    pe_hdr = b"MZ\x90\x00" + b"\x00" * 56 + (0x40).to_bytes(4, "little") + b"PE\x00\x00" + b"\x00" * 32
    targz = tmp_path / "hack.tar.gz"
    with tarfile.open(targz, "w:gz") as tf:
        info = tarfile.TarInfo("game.sfc")
        info.size = len(pe_hdr)
        tf.addfile(info, io.BytesIO(pe_hdr))
    with pytest.raises(RuntimeError, match="Blocked disguised binary payload"):
        pg.inspect_downloaded_file(targz, "snes", source="smwcentral")
    assert not targz.exists()

    corrupt = tmp_path / "broken.zip"
    corrupt.write_bytes(b"PK\x03\x04corrupted-zip-data")
    with pytest.raises(RuntimeError, match="corrupted ZIP"):
        pg.inspect_downloaded_file(corrupt, "snes", source="smwcentral")
    assert not corrupt.exists()

    # Non-PK invalid bytes in a .zip must also fail closed!
    plain_corrupt = tmp_path / "plain_broken.zip"
    plain_corrupt.write_bytes(b"not-even-a-zip-header")
    with pytest.raises(RuntimeError, match="corrupted ZIP"):
        pg.inspect_downloaded_file(plain_corrupt, "snes", source="smwcentral")
    assert not plain_corrupt.exists()


def test_native_console_formats_and_long_executable_extensions_and_secret_redaction():
    from romarr import release_guards

    # Native PS3/Vita .pkg and Virtual Boy .vb are allowed on their matching platforms,
    # while blocked on unrelated platforms.
    assert pg.check_filename("Game.pkg", "ps3") == ""
    assert pg.check_filename("Game.vb", "virtualboy") == ""
    assert pg.check_filename("Game.pkg", "gba") != ""
    assert pg.check_filename("Game.vb", "snes") != ""

    # Long executable suffixes (.appxbundle, .application, .gadget) are caught by release_guards.
    assert release_guards.executable_refusal("Game.gba.appxbundle", "gba") != ""
    assert release_guards.executable_refusal("Game.gba.application", "gba") != ""

    # CWE-200: secret redaction still masks passwords/API keys even in plugin-only mode
    # when core clients are hidden from CLIENT_TYPES.
    try:
        downloaders.refresh_client_modules(env={"ROMARR_PLUGIN_DOWNLOADERS_ONLY": "1"})
        redacted = downloaders.redact({"type": "qbittorrent", "password": "super-secret-value"})
        assert redacted["password"] == downloaders.SECRET_PLACEHOLDER
        merged = downloaders.merge_secrets(
            {"type": "qbittorrent", "password": downloaders.SECRET_PLACEHOLDER},
            {"type": "qbittorrent", "password": "super-secret-value"},
        )
        assert merged["password"] == "super-secret-value"
    finally:
        downloaders.refresh_client_modules(env={})


def test_review_hardening_slug_validation_batch_delivery_and_bsdtar_fail_closed(api_server, tmp_path, monkeypatch):
    from romarr.store import StateWriteUncertain

    base, service = api_server

    # 1. Malformed non-string / empty slugs on /api/v1/hub/plugin/update-all return 400 (never fall back to update-all).
    for bad_payload in ({"slug": False}, {"slug": 0}, {"slug": []}, {"slug": ""}):
        code, out = _req(base, "/api/v1/hub/plugin/update-all", bad_payload)
        assert code == 400 and "invalid" in out.get("error", "").lower(), bad_payload

    # 2. StateWriteUncertain keeps the written in-memory delivery preference rather than rolling it back.
    monkeypatch.setattr(service.store, "save", lambda **_kw: (_ for _ in ()).throw(StateWriteUncertain("fsync dir failed")))
    code, out = _req(base, "/api/v1/hub/plugin/delivery", {"slug": "homebrew", "mode": "browser"})
    assert code == 500 and out.get("uncertain") is True
    assert service.store.settings["hub_plugin_delivery"]["homebrew"] == "browser"

    # 3. JDownloader batch pre-validates every URL before calling add() on any of them.
    monkeypatch.setattr(hub, "resolve_delivery_urls", lambda row: {
        "ok": True,
        "urls": [
            {"url": "https://example.org/game.gb", "filename": "game.gb"},
            {"url": "https://example.org/Setup.exe", "filename": "Setup.exe"},
        ],
        "browser_url": "https://example.org/game",
    })
    added = []
    class _SpyJDownloader:
        romarr_name = "Spy JD2"
        def add(self, url, **kw):
            added.append(url)
            return True
    service.clients = [_SpyJDownloader()]
    code, out = _req(base, "/api/v1/hub/plugin/deliver", {
        "slug": "homebrew", "mode": "jdownloader",
        "item": {"source_id": "mix-1", "title": "Mixed Batch", "platform": "gb"},
    })
    assert code == 400 and out.get("blocked") is True
    assert added == []

    # 4. Full inspect_downloaded_file path fails closed on .7z when bsdtar is unavailable,
    #    as well as member count limits and Popen failures.
    dummy_7z = tmp_path / "pack.7z"
    dummy_7z.write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 32)
    monkeypatch.setattr(pg, "_resolve_bsdtar", lambda: None)
    with pytest.raises(RuntimeError, match="bsdtar is unavailable"):
        pg.inspect_downloaded_file(dummy_7z, "gba", allows_installers=False, source="hub:test")
    assert not dummy_7z.exists()

    # Partial JDownloader batch failure reports already-queued URLs without losing progress.
    monkeypatch.setattr(hub, "resolve_delivery_urls", lambda row: {
        "ok": True,
        "urls": [
            {"url": "https://example.org/disc1.zip", "filename": "disc1.zip"},
            {"url": "https://example.org/disc2.zip", "filename": "disc2.zip"},
        ],
        "browser_url": "https://example.org/game",
    })
    class _PartialJDownloader:
        romarr_name = "Partial JD2"
        def __init__(self):
            self.calls = 0
        def add(self, url, **kw):
            self.calls += 1
            return self.calls == 1
    service.clients = [_PartialJDownloader()]
    code, out = _req(base, "/api/v1/hub/plugin/deliver", {
        "slug": "homebrew", "mode": "jdownloader",
        "item": {"source_id": "part-1", "title": "Two Discs", "platform": "psx"},
    })
    assert code == 400 and out.get("partial") is True and out.get("sent") == 1
    assert out.get("accepted_urls") == ["https://example.org/disc1.zip"]
    assert out.get("failed_url") == "https://example.org/disc2.zip"

    dummy_7z.write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 32)
    monkeypatch.setattr(pg, "_resolve_bsdtar", lambda: "/usr/bin/bsdtar")
    too_many = [f"f{i}.gba" for i in range(pg._BSDTAR_MAX_MEMBERS + 1)]
    err, _ = pg._inspect_bsdtar_member_magic(dummy_7z, too_many, "gba", allows_installers=False)
    assert "inspection limit" in err

    monkeypatch.setattr(pg.subprocess, "Popen", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("boom")))
    err, _ = pg._inspect_bsdtar_member_magic(dummy_7z, ["game.gba"], "gba", allows_installers=False)
    assert "failed to inspect member" in err


def test_dos_archives_allow_native_dos_executables_while_keeping_guard_strict(tmp_path):
    """Issue #826: DOS games from dosgames / freedos-games contain .EXE/.COM/.BAT inside archives."""
    import io

    dos_mz = b"MZ\x90\x00" + b"\x00" * 56 + (0x40).to_bytes(4, "little") + b"This program runs in DOS mode."

    # 1. Classic DOSGame zip (dosgames: Chex Quest) with .EXE, .BAT, and SETUP.EXE passes on platform 'dos'.
    chex_zip = tmp_path / "DOSBOX_CHEX.ZIP"
    with zipfile.ZipFile(chex_zip, "w") as zf:
        zf.writestr("CHEX.EXE", dos_mz)
        zf.writestr("CHEX1.BAT", b"@echo off\r\nchex.exe\r\n")
        zf.writestr("MZRUN.BAT", b"MZGAME.EXE\r\nECHO \x1b[0m\r\n\x1a")
        zf.writestr("SETUP.EXE", dos_mz)
        zf.writestr("TETRIS.COM", dos_mz)
        zf.writestr("README.TXT", b"Chex Quest")
    pg.inspect_downloaded_file(chex_zip, "dos", allows_installers=False, source="hub:dosgames")
    assert chex_zip.exists()

    # 2. FreeDOS games zip with nested paths (freedos-games: vitetris) passes on 'dos' and 'msdos'.
    vitetris_zip = tmp_path / "vitetris.zip"
    with zipfile.ZipFile(vitetris_zip, "w") as zf:
        zf.writestr("GAMES/VITETRIS/CWSDPMI.EXE", dos_mz)
        zf.writestr("GAMES/VITETRIS/TETRIS.EXE", dos_mz)
        zf.writestr("GAMES/VITETRIS/PLAY.BAT", b"tetris.exe\r\n")
    pg.inspect_downloaded_file(vitetris_zip, "dos", allows_installers=False, source="hub:freedos-games")
    pg.inspect_downloaded_file(vitetris_zip, "msdos", allows_installers=False, source="hub:freedos-games")
    assert vitetris_zip.exists()

    # 3. DOS TAR.GZ archive also passes with native DOS .EXE/.BAT members.
    dos_tar = tmp_path / "classic.tar.gz"
    with tarfile.open(dos_tar, "w:gz") as tf:
        info = tarfile.TarInfo("GAME.EXE")
        info.size = len(dos_mz)
        tf.addfile(info, io.BytesIO(dos_mz))
    pg.inspect_downloaded_file(dos_tar, "dos", allows_installers=False, source="hub:dosgames")
    assert dos_tar.exists()

    # 4. Security invariants that MUST remain blocked even on platform 'dos':
    # 4a. allows_installers_for stays False for dosgames/freedos-games (no full Windows installer bypass).
    assert pg.allows_installers_for("dosgames", "dos") is False
    assert pg.allows_installers_for("freedos-games", "dos") is False

    # 4b. Disguised double-extensions inside a DOS archive are still blocked and deleted.
    disguised_dos = tmp_path / "disguised.zip"
    with zipfile.ZipFile(disguised_dos, "w") as zf:
        zf.writestr("Chex.zip.exe", dos_mz)
    with pytest.raises(RuntimeError, match="unexpected executable|disguised"):
        pg.inspect_downloaded_file(disguised_dos, "dos", allows_installers=False, source="hub:dosgames")
    assert not disguised_dos.exists()

    # 4c. Non-DOS scripts/installers/ELF binaries inside a DOS archive are still blocked and deleted.
    for bad_name, payload in (
        ("payload.ps1", b"Invoke-WebRequest evil"),
        ("installer.msi", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 32),
        ("setup.sh", b"#!/bin/sh\nrm -rf /"),
        ("dropper.vbs", b"CreateObject(\"WScript.Shell\")"),
        ("game.bin", b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 32),
        # MZ binary disguised as a non-binary file (.txt / .bat) inside a DOS archive is still blocked,
        # including short (<64-byte) and stubless MZ headers inside .bat members.
        ("README.TXT", dos_mz),
        ("PLAY.BAT", dos_mz),
        ("SHORT.BAT", b"MZ\x90\x00" + b"\x00" * 16),
        ("STUBLESS.BAT", b"MZ" + b"\x00" * 126),
    ):
        bad_dos = tmp_path / f"bad_{bad_name}.zip"
        with zipfile.ZipFile(bad_dos, "w") as zf:
            zf.writestr(bad_name, payload)
        with pytest.raises(RuntimeError):
            pg.inspect_downloaded_file(bad_dos, "dos", allows_installers=False, source="hub:dosgames")
        assert not bad_dos.exists(), f"{bad_name} should have been blocked and deleted"

    # 4d. Outer MZ executable disguised as doom.zip (not an actual archive) is still blocked on 'dos'.
    fake_dos_zip = tmp_path / "doom.zip"
    fake_dos_zip.write_bytes(dos_mz)
    with pytest.raises(RuntimeError, match="MZ header"):
        pg.inspect_downloaded_file(fake_dos_zip, "dos", allows_installers=False, source="hub:dosgames")
    assert not fake_dos_zip.exists()

    # 4e. Outer bare Setup.exe without allows_installers is still blocked on 'dos'.
    assert "unexpected executable" in pg.check_filename("Setup.exe", "dos", allows_installers=False).lower()

    # 4f. Console and non-installer Windows archives containing .EXE remain blocked.
    gba_bad = tmp_path / "gba_bad.zip"
    with zipfile.ZipFile(gba_bad, "w") as zf:
        zf.writestr("CHEX.EXE", dos_mz)
    with pytest.raises(RuntimeError, match="unexpected executable"):
        pg.inspect_downloaded_file(gba_bad, "gba", allows_installers=False, source="hub:vimm-net")
    assert not gba_bad.exists()

    win_bad = tmp_path / "win_bad.zip"
    with zipfile.ZipFile(win_bad, "w") as zf:
        zf.writestr("SETUP.EXE", dos_mz)
    with pytest.raises(RuntimeError, match="unexpected executable"):
        pg.inspect_downloaded_file(win_bad, "win", allows_installers=False, source="hub:vimm-net")
    assert not win_bad.exists()

