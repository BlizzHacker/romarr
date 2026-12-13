"""Round-trip the frontend formats and verify actual server path isolation."""
from __future__ import annotations

import configparser
import io
import json
import shutil
import subprocess
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import PurePosixPath
from zipfile import ZipFile

import pytest
import requests

from romarr import portable_exports as ex
from romarr.app import ROMarr, make_handler
from romarr.dat import Dat, DatIndex, Game as DATGame, Rom
from romarr.libraries import FolderConfig, FolderLibrary, Game


CORE = "/home/deck/.var/app/org.libretro.RetroArch/config/retroarch/cores/snes9x_libretro.so"
ROWS = [
    {"title": "Wrong display title", "dat_title": "Library Game (USA)", "dat_crc": "8badf00d",
     "path": "/library/snes/Library Game (USA).sfc", "desc": "Description.\nfile: /etc/shadow",
     "releasedate": "19950311T000000"},
    {"title": "Another & Game", "path": "/library/snes/Another & Game.sfc"},
]


def test_lpl_json_round_trip_preferred_core_and_verified_dat_labels():
    result = ex.render(ROWS, "retroarch", "snes", source="/library", target=r"N:\ROMs",
                       core_path=r"C:\RA\cores\snes9x_libretro.dll")
    payload = json.loads(result.data)
    assert payload["version"] == "1.5"
    assert payload["default_core_path"] == r"C:\RA\cores\snes9x_libretro.dll"
    assert "Snes9x" in payload["default_core_name"]
    [other, game] = payload["items"]
    assert game["label"] == "Library Game (USA)" and game["crc32"] == "8BADF00D|crc"
    assert game["path"] == r"N:\ROMs\snes\Library Game (USA).sfc"
    assert other["core_path"] == "DETECT" and game["db_name"] == result.filename
    assert result.filename.startswith("ROMarr - ") and result.filename.endswith(".lpl")
    assert ex.render(list(reversed(ROWS)), "retroarch", "snes", source="/library",
                     target=r"N:\ROMs", core_path=r"C:\RA\cores\snes9x_libretro.dll").data == result.data


def parse_stanzas(content):
    out, fields = [], {}
    for line in content.decode().splitlines():
        if not line:
            if fields:
                out.append(fields)
                fields = {}
            continue
        key, val = line.split(": ", 1)
        assert key not in fields
        fields[key] = val
    return [*out, fields] if fields else out


def test_pegasus_stanza_round_trip_does_not_inject_fields():
    out = ex.render(ROWS, "pegasus", "snes", source="/library", target="/deck/roms", core_path=CORE)
    collection, other, game = parse_stanzas(out.data)
    assert out.filename == "metadata.pegasus.txt"
    assert collection["shortname"] == "romarr-snes"
    assert collection["launch"] == f'retroarch -L "{CORE}" "{{file.path}}"'
    assert other["file"] == "/deck/roms/snes/Another & Game.sfc"
    assert game["game"] == "Library Game (USA)" and game["release"] == "1995-03-11"
    assert game["file"] == "/deck/roms/snes/Library Game (USA).sfc"
    assert "file: /etc/shadow" in game["description"]    # text, never a metadata key


def test_steam_zip_is_deterministic_extends_no_steam_files_and_validates(tmp_path):
    rows = [*ROWS, {"title": "An awkward title\nExec=not a key",
                    "path": '/library/snes/awkward $ coins "quoted".sfc'},
            {"title": "Field code", "path": "/library/snes/%u.sfc"}]
    result = ex.render(rows, "steam-deck", "snes", source="/library",
                       target="/home/deck/roms", core_path=CORE)
    assert result.count == 3 and result.excluded == 1
    assert ex.render(rows[::-1], "steam-deck", "snes", source="/library",
                     target="/home/deck/roms", core_path=CORE).data == result.data
    with ZipFile(io.BytesIO(result.data)) as archive:
        assert archive.testzip() is None
        docs = archive.namelist()
        assert len(docs) == 5 and "README.txt" in docs
        manifest = json.loads(archive.read("romarr-steam-shortcuts.json"))
        assert manifest["version"] == 1 and manifest["core"] == CORE
        assert len(manifest["entries"]) == 3
        assert not any(name.endswith((".vdf", ".sh")) for name in docs)
        for name in (path for path in docs if path.startswith("applications/")):
            assert PurePosixPath(name).parts[0] == "applications" and ".." not in name
            payload = archive.read(name).decode()
            entry = configparser.ConfigParser(interpolation=None)
            entry.read_string(payload)
            assert entry["Desktop Entry"]["Exec"].startswith("/usr/bin/flatpak run org.libretro.RetroArch -L ")
            if "awkward" in payload:
                assert '\\\\$' in payload and '\\\\"quoted' in payload
            validator = shutil.which("desktop-file-validate")
            if validator:
                file = tmp_path / PurePosixPath(name).name
                file.write_text(payload)
                check = subprocess.run([validator, str(file)], capture_output=True, text=True, timeout=5)
                assert check.returncode == 0, check.stdout + check.stderr


@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="GIO desktop-entry launch requires a Linux desktop backend")
def test_real_desktop_parser_round_trips_literal_filename_arguments(tmp_path):
    gio = shutil.which("gio")
    if not gio:
        pytest.skip("GIO is not installed")
    sink, script = tmp_path / "sink.json", tmp_path / "receive.py"
    script.write_text("import sys,json,pathlib\npathlib.Path(sys.argv[1]).write_text(json.dumps(sys.argv[2:]))\n")
    literal = '/roms/A "quote", a $dollar, a `tick` and a space.sfc'
    file = tmp_path / "capture.desktop"
    cmd = " ".join(ex._desktop_arg(x) for x in (sys.executable, str(script), str(sink), literal))
    file.write_text(f"[Desktop Entry]\nType=Application\nName=Capture test\nExec={cmd}\n")
    check = subprocess.run([gio, "launch", str(file)], capture_output=True, text=True, timeout=8)
    assert check.returncode == 0, check.stderr
    deadline = time.monotonic() + 3
    while not sink.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert json.loads(sink.read_text()) == [literal]


def test_path_traversal_mapping_unknown_platform_and_wrong_cores_are_refused():
    with pytest.raises(ValueError, match="eligible"):
        ex.render([{"title": "Escape", "path": "/library/../outside.sfc"}],
                  "retroarch", "snes")
    with pytest.raises(ValueError, match="absolute"):
        ex.render(ROWS, "retroarch", "snes", source="/library", target="relative")
    with pytest.raises(ValueError, match="Emulator Hub core"):
        ex.render(ROWS, "steam-deck", "snes", core_path="/core/unknown_libretro.so")
    with pytest.raises(ValueError, match="Linux core"):
        ex.render(ROWS, "steam-deck", "snes")
    with pytest.raises(ValueError, match="known ROMarr"):
        ex.render(ROWS, "retroarch", "../snes")


def test_portable_api_uses_exact_local_folder_paths_and_verified_dat_names(tmp_path):
    root = tmp_path / "library"
    root.mkdir()
    good = root / "game.sfc"
    good.write_bytes(b"source ROM in a fixture")
    outside = tmp_path / "outside.sfc"
    outside.write_bytes(b"not in the library")
    link = root / "escape.sfc"
    try:
        link.symlink_to(outside)
    except OSError:
        link = outside
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_API_KEY": "exports-test-key"})
    service.game_libraries = [({"id": "folder", "name": "Folder"},
                               FolderLibrary(FolderConfig(root=str(root))))]
    games = [Game(str(path), name, platform="snes", source="Folder", library_id="folder",
                  file_name=path.name, local_path=str(path))
             for name, path in [("Scout title", good), ("Outside", outside), ("Link", link)]]
    service._library_cache = (games, 0, "")
    sha = "1" * 40
    dat = Dat("Nintendo - Super Nintendo Entertainment System", games={
        "Exact DAT name (USA)": DATGame("Exact DAT name (USA)", roms=[Rom("Game.sfc", crc="aabbccdd", sha1=sha)])})
    service.dats = DatIndex()
    service.dats.add(dat)
    service.hashes.add(sha, "cached name", "snes", verified=True, path=str(good))
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service)) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}/api/v1/frontend/portable"
        query = {"platform":"snes", "format":"retroarch", "path_from":str(root), "path_to":"/deck"}
        try:
            assert requests.get(url, params=query, timeout=4).status_code == 401
            with requests.Session() as client:
                client.headers["X-Api-Key"] = "exports-test-key"
                preview = client.get(url, params={**query, "preview":1}, timeout=4).json()
                assert preview["games"] == 1
                export = client.get(url, params=query, timeout=4)
                assert export.status_code == 200
                assert "attachment;" in export.headers["Content-Disposition"]
                [row] = export.json()["items"]
                assert row["label"] == "Exact DAT name (USA)" and row["path"] == "/deck/game.sfc"
                assert row["crc32"] == "AABBCCDD|crc"
        finally:
            server.shutdown()
    assert good.read_bytes() == b"source ROM in a fixture"
