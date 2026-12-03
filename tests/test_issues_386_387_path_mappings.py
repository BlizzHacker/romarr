"""Regression tests for #386, #387, and per-client download path mappings."""

from __future__ import annotations

import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from romarr.app import QueueItem, ROMarr, make_handler
from romarr.downloaders import CLIENT_TYPES, build_client
from romarr.libraries import FolderConfig, FolderLibrary, build_library_from_config
from romarr.library import map_remote_path


def _make_service(tmp: str, lib_root: Path | None = None) -> ROMarr:
    root = Path(tmp)
    data_file = root / "state" / "romarr.json"
    data_file.parent.mkdir(parents=True, exist_ok=True)
    lib_dir = lib_root or (root / "roms")
    lib_dir.mkdir(parents=True, exist_ok=True)
    service = ROMarr(env={
        "ROMARR_DATA": str(data_file),
        "LIBRARY_PATH": str(lib_dir),
        "ROMARR_API_KEY": "test-key",
    }, defer_dats=True)
    for lib_cfg in list(service.store.list_items("libraries")):
        if lib_cfg.get("type") == "folder":
            lib_cfg["path"] = str(lib_dir)
            service.store.put_item("libraries", lib_cfg)
    service.reload_libraries()
    return service


def _start_server(service: ROMarr):
    from http.server import ThreadingHTTPServer

    handler = make_handler(service)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def _req(url: str, method: str = "GET", body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"X-Api-Key": "test-key"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


class TestIssue387FolderPlatformOverrides(unittest.TestCase):
    """Folder library scanning must honor platform_folders overrides (#387)."""

    def test_folder_library_maps_custom_platform_folder_to_canonical_slug(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "roms"
            nes_dir = root / "Nintendo NES"
            snes_dir = root / "Super Nintendo"
            nes_dir.mkdir(parents=True)
            snes_dir.mkdir(parents=True)
            (nes_dir / "Super Mario Bros.nes").write_bytes(b"NES\x1a" + b"\x00" * 32)
            (snes_dir / "Chrono Trigger.sfc").write_bytes(b"\x00" * 64)

            lib = FolderLibrary(FolderConfig(
                root=str(root),
                platform_folders={"nes": "Nintendo NES", "snes": "Super Nintendo"},
            ))
            games = list(lib.iter_games())
            by_name = {g.name: g for g in games}
            self.assertEqual(by_name["Super Mario Bros"].platform, "nes")
            self.assertEqual(by_name["Chrono Trigger"].platform, "snes")

    def test_build_library_from_config_merges_global_and_per_library_overrides(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "roms"
            (root / "NES Custom").mkdir(parents=True)
            (root / "SNES Override").mkdir(parents=True)
            (root / "NES Custom" / "Metroid.nes").write_bytes(b"NES\x1a" + b"\x00" * 16)
            (root / "SNES Override" / "EarthBound.sfc").write_bytes(b"\x00" * 32)

            lib = build_library_from_config(
                {"type": "folder", "path": str(root), "platform_folders": {"snes": "SNES Override"}},
                platform_folders={"nes": "NES Custom", "snes": "SNES Global"},
            )
            self.assertIsInstance(lib, FolderLibrary)
            games = {g.name: g.platform for g in lib.iter_games()}
            self.assertEqual(games["Metroid"], "nes")
            self.assertEqual(games["EarthBound"], "snes")

    def test_slug_of_preserves_unknown_platform_folder_for_game_detail(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "roms"
            custom = root / "Totally Custom Folder"
            custom.mkdir(parents=True)
            (custom / "Homebrew.bin").write_bytes(b"\x01" * 32)

            service = _make_service(tmp, root)
            service.store.put_item("libraries", {
                "type": "folder",
                "name": "Local",
                "path": str(root),
                "is_default": True,
                "enable": True,
            })
            service.reload_libraries()

            from romarr.libraries import Game
            slug = service._slug_of(Game(id="1", name="Homebrew", platform="Totally Custom Folder"))
            self.assertEqual(slug, "Totally Custom Folder")

            import time
            service._library_cache = (list(service.game_libraries[0][1].iter_games()), time.monotonic(), 0.0)
            detail = service.game_detail("Totally Custom Folder", title="Homebrew")
            self.assertEqual(detail["result"], "found")
            self.assertTrue(detail["in_library"])
            self.assertEqual(detail["title"], "Homebrew")

    def test_updating_platform_folders_via_config_reloads_folder_library(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "roms"
            (root / "Nintendo NES").mkdir(parents=True)
            (root / "Nintendo NES" / "Contra.nes").write_bytes(b"NES\x1a" + b"\x00" * 16)

            service = _make_service(tmp, root)
            service.store.put_item("libraries", {
                "type": "folder",
                "name": "Local",
                "path": str(root),
                "is_default": True,
                "enable": True,
            })
            service.reload_libraries()
            server, base = _start_server(service)
            try:
                status, _ = _req(
                    f"{base}/api/v1/config",
                    method="PUT",
                    body={"platform_folders": {"nes": "Nintendo NES"}},
                )
                self.assertEqual(status, 200)
                games = list(service.game_libraries[0][1].iter_games())
                self.assertEqual(len(games), 1)
                self.assertEqual(games[0].platform, "nes")
            finally:
                server.shutdown()
                server.server_close()


class TestIssue386DirectHttpSingleton(unittest.TestCase):
    """Creating a second Direct HTTP client must be rejected with 409 (#386)."""

    def test_duplicate_direct_http_client_returns_409(self):
        with TemporaryDirectory() as tmp:
            service = _make_service(tmp)
            # Remove any auto-seeded Direct HTTP client so we test first-create + duplicate.
            for item in list(service.store.list_items("download_clients")):
                if str(item.get("type") or "").lower() == "direct":
                    service.store.delete_item("download_clients", item["id"])
            service.reload_clients()
            server, base = _start_server(service)
            try:
                s1, r1 = _req(
                    f"{base}/api/v1/downloadclient",
                    method="POST",
                    body={"type": "direct", "name": "Direct HTTP", "enable": True, "save_path": tmp},
                )
                self.assertEqual(s1, 200)
                self.assertIn("id", r1)

                s2, r2 = _req(
                    f"{base}/api/v1/downloadclient",
                    method="POST",
                    body={"type": "direct", "name": "Direct HTTP", "enable": True, "save_path": tmp},
                )
                self.assertEqual(s2, 409)
                self.assertIn("already set up", r2.get("error", "").lower())

                # Editing the existing Direct HTTP client by id still succeeds.
                s3, r3 = _req(
                    f"{base}/api/v1/downloadclient",
                    method="POST",
                    body={"id": r1["id"], "type": "direct", "name": "Direct HTTP Updated", "enable": True, "save_path": tmp},
                )
                self.assertEqual(s3, 200)
                self.assertEqual(r3["name"], "Direct HTTP Updated")
            finally:
                server.shutdown()
                server.server_close()


class _FakeExternalClient:
    """Minimal fake client for multi-client path mapping and import tests."""

    def __init__(self, *, name: str, protocol: str, romarr_id: str,
                 remote_path: str = "", local_path: str = "", rows: list[dict] | None = None):
        self.name = name
        self.romarr_name = name
        self.display_name = name
        self.protocol = protocol
        self.romarr_id = romarr_id
        self.config_id = romarr_id
        self.enabled = True
        if remote_path and local_path:
            self.romarr_path_mapping = {"remote": remote_path, "local": local_path}
        self._rows = rows or []

    def completed(self):
        return list(self._rows)


class TestMultiClientPathMappingsAndDiagnostics(unittest.TestCase):
    """Per-client remote_path -> local_path mappings & missing-path diagnostics."""

    def test_client_schemas_and_build_client_carry_per_client_path_mapping(self):
        for kind in ("qbittorrent", "sabnzbd", "nzbget", "transmission", "deluge", "rtorrent", "aria2"):
            field_names = [f["name"] for f in CLIENT_TYPES[kind]["fields"]]
            self.assertIn("remote_path", field_names, f"{kind} missing remote_path")
            self.assertIn("local_path", field_names, f"{kind} missing local_path")

        qbt = build_client({
            "id": "c-qbt",
            "type": "qbittorrent",
            "name": "qBittorrent",
            "host": "localhost",
            "port": 8080,
            "remote_path": "/downloads",
            "local_path": "/mnt/qbt",
        })
        sab = build_client({
            "id": "c-sab",
            "type": "sabnzbd",
            "name": "SABnzbd",
            "host": "localhost",
            "port": 8081,
            "api_key": "abc",
            "remote_path": "/downloads",
            "local_path": "/mnt/sab",
        })
        self.assertEqual(qbt.romarr_path_mapping, {"remote": "/downloads", "local": "/mnt/qbt"})
        self.assertEqual(sab.romarr_path_mapping, {"remote": "/downloads", "local": "/mnt/sab"})

    def test_two_clients_reporting_same_remote_path_import_independently(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib_root = root / "roms"
            qbt_dir = root / "mnt_qbt"
            sab_dir = root / "mnt_sab"
            lib_root.mkdir()
            qbt_dir.mkdir()
            sab_dir.mkdir()
            (qbt_dir / "Castlevania.nes").write_bytes(b"NES\x1a" + b"\x01" * 64)
            (sab_dir / "MegaMan.nes").write_bytes(b"NES\x1a" + b"\x02" * 64)

            service = _make_service(tmp, lib_root)
            # Global mapping also maps /downloads elsewhere; per-client must win!
            service.store.update_settings({
                "remote_path_mappings": [{"remote": "/downloads", "local": str(root / "wrong")}],
                "rename_on_import": False,
            })
            service.store.put_item("libraries", {
                "type": "folder",
                "name": "Local",
                "path": str(lib_root),
                "is_default": True,
                "enable": True,
            })
            service.reload_libraries()

            qbt = _FakeExternalClient(
                name="qBittorrent",
                protocol="torrent",
                romarr_id="qbt-1",
                remote_path="/downloads",
                local_path=str(qbt_dir),
                rows=[{
                    "hash": "aaa111",
                    "name": "Castlevania",
                    "category": "romarr",
                    "content_path": "/downloads/Castlevania.nes",
                }],
            )
            sab = _FakeExternalClient(
                name="SABnzbd",
                protocol="usenet",
                romarr_id="sab-1",
                remote_path="/downloads",
                local_path=str(sab_dir),
                rows=[{
                    "hash": "bbb222",
                    "name": "MegaMan",
                    "category": "romarr",
                    "content_path": "/downloads/MegaMan.nes",
                }],
            )
            service.clients = [qbt, sab]
            self.assertEqual(
                map_remote_path("/downloads/Castlevania.nes", service._path_mappings_for(qbt)),
                qbt_dir / "Castlevania.nes",
            )
            self.assertEqual(
                map_remote_path("/downloads/MegaMan.nes", service._path_mappings_for(sab)),
                sab_dir / "MegaMan.nes",
            )

            q1 = QueueItem(
                game="Castlevania", platform="nes", release="Castlevania",
                indexer="Prowlarr", seeders=1, state="grabbed",
                download_id="aaa111", download_client="qbt-1",
            )
            q2 = QueueItem(
                game="MegaMan", platform="nes", release="MegaMan",
                indexer="Prowlarr", seeders=1, state="grabbed",
                download_id="bbb222", download_client="sab-1",
            )
            service.queue = [q1, q2]

            outcomes = service._import_finished()
            self.assertEqual(len(outcomes), 2)
            self.assertTrue(all(o["ok"] for o in outcomes), outcomes)
            self.assertEqual(q1.state, "imported")
            self.assertEqual(q2.state, "imported")
            self.assertTrue(any(lib_root.rglob("Castlevania.nes")))
            self.assertTrue(any(lib_root.rglob("MegaMan.nes")))

    def test_missing_download_path_reports_clear_non_blocklisting_diagnostic(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib_root = root / "roms"
            lib_root.mkdir()

            service = _make_service(tmp, lib_root)
            service.store.put_item("libraries", {
                "type": "folder",
                "name": "Local",
                "path": str(lib_root),
                "is_default": True,
                "enable": True,
            })
            service.reload_libraries()
            sab = _FakeExternalClient(
                name="SABnzbd",
                protocol="usenet",
                romarr_id="sab-1",
                rows=[{
                    "hash": "ccc333",
                    "name": "MissingGame",
                    "category": "romarr",
                    "content_path": "/downloads/usenet/MissingGame.nes",
                }],
            )
            service.clients = [sab]
            q = QueueItem(
                game="MissingGame", platform="nes", release="MissingGame",
                indexer="Prowlarr", seeders=1, state="grabbed",
                download_id="ccc333", download_client="sab-1",
            )
            service.queue = [q]

            outcomes = service._import_finished()
            self.assertEqual(len(outcomes), 1)
            self.assertFalse(outcomes[0]["ok"])
            self.assertEqual(q.state, "import-failed")
            self.assertFalse(q.release_fault)
            self.assertIn("Download path not found by ROMarr", q.detail)
            self.assertIn("SABnzbd", q.detail)
            self.assertIn("Remote Path / Local Path", q.detail)


if __name__ == "__main__":
    unittest.main()
