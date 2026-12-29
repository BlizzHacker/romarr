"""Finished downloads meet RetroAchievements requirements before they are filed."""

import hashlib
import zipfile
from pathlib import Path

import pytest

from romarr import retroachievements as ra
from romarr.app import QueueItem, ROMarr
from romarr.library import import_rom
from romarr.platforms import by_slug

USA = bytes(range(256)) * 32
REV1 = bytes(reversed(range(256))) * 32


def md5(data):
    """RetroAchievements identifies SNES content by MD5 of the headerless ROM."""
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


class _Client:
    """A finished download that the sweep can pair with its queue row."""

    name = romarr_name = display_name = "fake"
    protocol = "torrent"
    romarr_id = config_id = "fake-1"
    enabled = configured = True

    def __init__(self, path: Path):
        self._rows = [{"hash": "abc", "name": "Alien 3", "content_path": str(path)}]

    def completed(self):
        return list(self._rows)


@pytest.fixture
def service(tmp_path):
    lib = tmp_path / "roms"
    lib.mkdir()
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(lib),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    svc.store.put_item("libraries", {"type": "folder", "name": "Local", "path": str(lib),
                                     "is_default": True, "enable": True})
    svc.reload_libraries()
    svc.store.update_settings({"rename_on_import": False, "reconcile_after_import": False})
    return svc, lib, tmp_path


def sweep(svc, tmp_path, data, *, archive=False):
    """Drop `data` as a finished download for the Alien 3 request and import it once."""
    folder = tmp_path / "dl"
    folder.mkdir(exist_ok=True)
    if archive:
        drop = folder / "Alien 3 (USA).zip"
        with zipfile.ZipFile(drop, "w") as bundle:
            bundle.writestr("Alien 3 (USA).sfc", data)
    else:
        drop = folder / "Alien 3 (USA).sfc"
        drop.write_bytes(data)
    item = QueueItem(game="Alien 3", platform="snes", release="Alien 3", indexer="x",
                     seeders=1, state="grabbed", download_id="abc", download_client="fake-1")
    svc.queue = [item]
    svc.clients = [_Client(drop)]
    return item, svc._import_finished()


def filed(lib):
    return sorted(p.name for p in lib.rglob("*.sfc"))


def test_nothing_changes_without_requirements(service):
    svc, lib, tmp = service
    item, _ = sweep(svc, tmp, REV1)
    assert item.state == "imported" and filed(lib) == ["Alien 3 (USA).sfc"]


@pytest.mark.parametrize("archive", [False, True])
def test_required_hashes_admit_only_that_release_loose_or_zipped(service, archive):
    svc, lib, tmp = service
    svc.store.want("Alien 3", "snes")
    assert svc.store.set_required_hashes("Alien 3", "snes", [md5(USA)])
    item, results = sweep(svc, tmp, REV1, archive=archive)
    assert item.state == "import-failed" and item.release_fault is True, results
    assert md5(REV1) in results[0]["reason"] and filed(lib) == []
    item, results = sweep(svc, tmp, USA, archive=archive)
    assert item.state == "imported", results
    assert filed(lib) == ["Alien 3 (USA).sfc"]


def test_the_rule_without_a_key_keeps_the_download_for_a_retry(service):
    svc, lib, tmp = service
    svc.store.update_settings({"import_require_retroachievements": True})
    item, results = sweep(svc, tmp, USA)
    assert item.state == "import-failed" and item.release_fault is False
    assert "not configured" in results[0]["reason"] and filed(lib) == []


def releases(*rows):
    return {"status": "available", "game_id": 273, "title": "Alien 3", "releases": [
        {"name": name, "hash": digest, "labels": [], "patch_url": "", "english": ra.english(name)}
        for name, digest in rows]}


@pytest.fixture
def keyed(service, monkeypatch):
    svc, lib, tmp = service
    svc._ra_key = "ra-key"
    svc.store.update_settings({"import_require_retroachievements": True})
    state = {"check": {"status": "available", "game_id": 273, "achievements": 30},
             "releases": releases(("Alien 3 (USA).sfc", md5(USA)), ("Alien 3 (USA) (Es) (MMM).sfc", md5(REV1)))}
    monkeypatch.setattr(ra.Catalogue, "check", lambda _s, platform, key, digest: dict(state["check"]))
    monkeypatch.setattr(ra.Catalogue, "releases", lambda _s, platform, key, game: dict(state["releases"]))
    return svc, lib, tmp, state


def test_the_rule_admits_a_supported_release_that_meets_the_criteria(keyed):
    svc, lib, tmp, _ = keyed
    item, results = sweep(svc, tmp, USA)
    assert item.state == "imported", results


def test_the_rule_refuses_an_unsupported_or_excluded_release(keyed):
    svc, lib, tmp, state = keyed
    state["check"] = {"status": "no_match"}
    item, results = sweep(svc, tmp, USA)
    assert (item.state, item.release_fault) == ("import-failed", True)
    assert "not a supported release" in results[0]["reason"]
    state["check"] = {"status": "available", "game_id": 273, "achievements": 30}
    svc.store.update_settings({"retroachievements_other_languages": False})
    item, results = sweep(svc, tmp, REV1)
    assert (item.state, item.release_fault) == ("import-failed", True)
    assert "criteria exclude" in results[0]["reason"] and filed(lib) == []


def test_an_unreachable_catalogue_is_not_the_release_fault(keyed):
    svc, lib, tmp, state = keyed
    for status in ("unavailable", "busy"):
        state["check"] = {"status": status}
        item, results = sweep(svc, tmp, USA)
        assert (item.state, item.release_fault) == ("import-failed", False), status
    assert filed(lib) == []


def test_required_hashes_take_precedence_over_the_rule(keyed):
    svc, lib, tmp, state = keyed
    state["check"] = {"status": "no_match"}
    svc.store.want("Alien 3", "snes")
    svc.store.set_required_hashes("Alien 3", "snes", [md5(USA)])
    item, results = sweep(svc, tmp, USA)
    assert item.state == "imported", "a request's exact hashes need no catalogue lookup"


def test_the_staged_check_sees_loose_files(tmp_path):
    source = tmp_path / "Game (USA).sfc"
    source.write_bytes(USA)
    lib = tmp_path / "lib"
    seen = []

    def refuse(path):
        seen.append(path.name)
        raise ValueError("not this one")

    results = import_rom(source, by_slug("snes"), lib, staged_check=refuse)
    assert seen == ["Game (USA).sfc"] and results[0].ok is False
    assert "not this one" in results[0].reason and not list(lib.rglob("*.sfc"))


def test_a_rewriting_check_never_touches_a_hardlinkable_download(tmp_path):
    """Hardlinks are preferred, but a staged check may rewrite the staged bytes."""
    source = tmp_path / "Game (Japan).sfc"
    source.write_bytes(USA)
    lib = tmp_path / "lib"

    def patch(path):
        path.write_bytes(bytes(reversed(USA)))
        return "Game (Japan) [T-En].sfc"

    from xml.sax.saxutils import quoteattr
    from romarr.dat import DatIndex, parse_dat
    dats = DatIndex()
    dats.add(parse_dat("<datafile><header><name>T</name></header><game name=%s><rom name=%s size=%s sha1=%s/>"
                       "</game></datafile>" % (quoteattr("Game (Japan)"), quoteattr("Game (Japan).sfc"),
                                               quoteattr(str(len(USA))), quoteattr(hashlib.sha1(USA).hexdigest()))))
    control = import_rom(source, by_slug("snes"), tmp_path / "control", dats=dats, staged_check=lambda path: None)
    assert control[0].ok and control[0].verification.status == "verified", "the clean base is a verified dump"

    results = import_rom(source, by_slug("snes"), lib, dats=dats, prefer_hardlinks=True, staged_check=patch)
    assert results[0].ok is True, results[0].reason
    assert source.read_bytes() == USA, "the download keeps its own bytes"
    assert results[0].destination.read_bytes() == bytes(reversed(USA))
    assert results[0].verification.status == "unknown", "the clean base's verdict is dropped"


def test_required_hashes_endpoint_and_persistence(service):
    import threading
    from http.server import ThreadingHTTPServer

    import requests

    from romarr.app import make_handler

    svc, lib, tmp = service
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/api/v1/wanted/required-hashes"
    headers = {"X-Api-Key": "k"}
    body = {"game": "Alien 3", "platform": "snes", "hashes": [" " + md5(USA).upper(), md5(USA)]}
    try:
        assert requests.post(url, json=body, timeout=3).status_code == 401
        assert requests.post(url, json=body, headers=headers, timeout=3).status_code == 404, "not on Wanted"
        svc.store.want("Alien 3", "snes")
        got = requests.post(url, json=body, headers=headers, timeout=3)
        assert got.status_code == 200 and got.json()["required_hashes"] == [md5(USA)]
        for bad in ({**body, "hashes": "x"}, {**body, "hashes": ["nope"]}, {**body, "hashes": ["0" * 32] * 65},
                    {**body, "platform": "nowhere"}):
            assert requests.post(url, json=bad, headers=headers, timeout=3).status_code == 400, bad
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    reloaded = ROMarr(env={"ROMARR_DATA": str(tmp / "s.json"), "LIBRARY_PATH": str(lib),
                           "ROMARR_API_KEY": "k"}, defer_dats=True)
    assert reloaded.store.required_hashes("alien 3", "snes") == [md5(USA)]
