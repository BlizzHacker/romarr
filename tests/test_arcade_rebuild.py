"""Real Igir MAME-layout integration plus preview and confinement regressions."""
import hashlib
import os
import shutil
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from xml.etree.ElementTree import Element, SubElement, ElementTree
from zipfile import ZipFile
import zlib

import pytest
import requests

from romarr import arcade_rebuild as ar
from romarr.app import ROMarr, make_handler


def fixture(root):
    source=root/'Arcade'
    source.mkdir(parents=True)
    dat=root/'MAME Test.dat'
    parent=b"synthetic common chipset "*19
    clone=b"synthetic clone chipset "*17
    header=Element('datafile')
    meta=SubElement(header,'header')
    SubElement(meta,'name').text='MAME Test'
    SubElement(meta,'description').text='MAME Test'
    SubElement(meta,'version').text='0.01'
    for game, data, attrs in [('parent', {'common.bin':parent}, {}),
                              ('clone', {'clone.bin':clone,'common.bin':parent}, {'cloneof':'parent','romof':'parent'})]:
        machine=SubElement(header,'game',name=game,**attrs)
        SubElement(machine,'description').text=game
        for filename, contents in data.items():
            extra={'merge':filename} if game=='clone' and filename=='common.bin' else {}
            SubElement(machine,'rom',name=filename,size=str(len(contents)),
                       crc=f'{zlib.crc32(contents):08x}',sha1=hashlib.sha1(contents).hexdigest(),**extra)
        with ZipFile(source/(game+'.zip'),'w') as archive:
            for filename, contents in data.items():
                if game=='parent' or filename=='clone.bin':
                    archive.writestr(filename,contents)
    ElementTree(header).write(dat,encoding='utf-8',xml_declaration=True)
    return dat, source



@pytest.fixture
def setup(tmp_path):
    library = tmp_path / "library"
    dat, source = fixture(library)
    state = tmp_path / "state"
    state.mkdir()
    args = {"platform": "arcade", "layout": "nonmerged", "source": str(source),
            "dat": str(dat)}
    return library, dat, source, state, args


def invoke(setup, args):
    library, dat, _, state, _ = setup
    return ar.run(args, [str(library)], str(dat.parent), state)


@pytest.fixture
def fake_igir(monkeypatch):
    calls = []
    monkeypatch.setattr(ar, "_binary", lambda: "/test/igir")
    def run(command, *args, **kwargs):
        calls.append(command)
        report = Path(command[command.index("--report-output") + 1])
        report.write_text("Game Name,Status,ROM Files\nclone,FOUND,source.zip\n"
                          "parent,MISSING,\nunused,UNUSED,unused.zip\n", encoding="utf-8")
        if "copy" in command:
            out = Path(command[command.index("--output") + 1])
            (out / "tested.zip").write_bytes(b"fixture")
        return subprocess.CompletedProcess(command, 0, "", "")
    monkeypatch.setattr(ar.subprocess, "run", run)
    return calls


@pytest.mark.parametrize("layout", tuple(ar.LAYOUTS))
def test_preview_is_read_only_and_uses_official_layout_flags(setup, fake_igir, layout):
    _, _, _, state, args = setup
    result = invoke(setup, {**args, "layout": layout})
    assert result["ok"] and result["phase"] == "preview"
    assert result["counts"] == {"FOUND": 1, "MISSING": 1, "UNUSED": 1}
    assert result["preview_token"]
    assert not (state / "arcade-rebuilds").exists()
    assert fake_igir[0][1] == "report"
    for forbidden in ("copy", "move", "clean", "link", "--dry-run", "--single", "--allow-incomplete-sets"):
        assert forbidden not in fake_igir[0]
    assert fake_igir[0][fake_igir[0].index("--merge-roms") + 1] == layout


def test_preview_token_binds_source_layout_dat_and_source_stat(setup, fake_igir):
    _, _, source, _, args = setup
    assert not invoke(setup, {**args, "apply": True})["ok"]
    preview = invoke(setup, args)
    apply = {**args, "apply": True, "preview_token": preview["preview_token"]}
    assert not invoke(setup, {**apply, "layout": "split"})["ok"]
    assert len(fake_igir) == 1
    first = invoke(setup, apply)
    second = invoke(setup, apply)
    assert first["ok"] and second["ok"] and first["output"] != second["output"]
    assert fake_igir[1][1:5] == ["copy", "zip", "test", "report"]
    (source / "changed.zip").write_bytes(b"change")
    assert "inputs changed" in invoke(setup, apply)["error"]
    assert len(fake_igir) == 3


def test_unsafe_source_dat_and_unsupported_modes_do_not_run(setup, fake_igir, tmp_path):
    _, dat, source, _, args = setup
    for change in ({"layout": "unknown"}, {"platform": "snes"}, {"source": str(tmp_path)},
                   {"dat": "/etc/no.dat"}, {"source": str(source / "*")}):
        assert not invoke(setup, {**args, **change})["ok"]
    try:
        (source / "bad").symlink_to(dat)
    except OSError:
        pytest.skip("host cannot create symlinks")
    assert "symlink" in invoke(setup, args)["error"]
    assert not fake_igir


def test_collections_http_preview_is_authenticated(setup, fake_igir):
    library, dat, _, state, args = setup
    service = ROMarr({"ROMARR_DATA": str(state / "romarr.json"),
                      "ROMARR_API_KEY": "arcade-test-key", "LIBRARY_PATH": str(library)})
    service.store.settings["dat_path"] = str(dat.parent)
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service)) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        endpoint = f"http://127.0.0.1:{server.server_address[1]}/api/v1/collection/arcade-rebuild"
        try:
            assert requests.post(endpoint, json=args, timeout=5).status_code == 401
            response = requests.post(endpoint, json=args,
                                     headers={"X-Api-Key": "arcade-test-key"}, timeout=5)
            assert response.status_code == 200, response.text
            assert response.json()["preview_token"]
        finally:
            server.shutdown()


def test_real_igir_split_to_nonmerged_and_back(setup):
    try:
        ar._binary()
    except (ar.RebuildError, OSError, subprocess.TimeoutExpired) as err:
        message = f"Requires Igir {ar.IGIR_VERSION}: {err}"
        if os.environ.get("ROMARR_REQUIRE_REAL_IGIR_FIXTURE") == "1":
            pytest.fail(message, pytrace=False)
        pytest.skip(message)
    library, _, source, state, args = setup
    original = {p.name: p.read_bytes() for p in source.iterdir()}
    preview = invoke(setup, args)
    assert preview["ok"], preview
    assert preview["counts"]["FOUND"] == 2
    clone_sources = next(row["files"] for row in preview["rows"] if row["set"] == "clone")
    assert "parent.zip" in clone_sources and "clone.zip" in clone_sources
    assert not (state / "arcade-rebuilds").exists()
    nonmerged = invoke(setup, {**args, "apply": True, "preview_token": preview["preview_token"]})
    assert nonmerged["ok"], nonmerged
    with ZipFile(Path(nonmerged["output"]) / "clone.zip") as archive:
        assert archive.read("common.bin") == b"synthetic common chipset " * 19
        assert archive.read("clone.bin") == b"synthetic clone chipset " * 17
    assert {p.name: p.read_bytes() for p in source.iterdir()} == original

    copied = library / "fixture_nonmerged"
    shutil.copytree(nonmerged["output"], copied)
    reverse = {**args, "layout": "split", "source": str(copied)}
    split_preview = invoke(setup, reverse)
    assert split_preview["ok"], split_preview
    split = invoke(setup, {**reverse, "apply": True,
                          "preview_token": split_preview["preview_token"]})
    assert split["ok"], split
    with ZipFile(Path(split["output"]) / "clone.zip") as archive:
        assert archive.namelist() == ["clone.bin"]
        assert archive.read("clone.bin") == b"synthetic clone chipset " * 17
    with ZipFile(Path(split["output"]) / "parent.zip") as archive:
        assert archive.read("common.bin") == b"synthetic common chipset " * 19
