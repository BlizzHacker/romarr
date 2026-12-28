"""A matching RetroAchievements hash satisfies DAT verification on import."""

import hashlib
import zlib
from pathlib import Path

import pytest

from romarr.app import QueueItem, ROMarr
from romarr.dat import DatIndex, parse_dat
from romarr.platforms import by_slug

DAT_NAME = "Nintendo - Super Nintendo Entertainment System"
RETAIL = bytes(range(256)) * 32          # in the DAT
PATCHED = bytes(reversed(range(256))) * 32  # a supported patched release the DAT does not list
BAD = b"\x07" * 8192                     # its CRC is in the DAT under a different SHA-1: a "bad dump"


def md5(data):
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


class _Client:
    name = romarr_name = display_name = "fake"
    protocol = "torrent"
    romarr_id = config_id = "fake-1"
    enabled = configured = True

    def __init__(self, path: Path):
        self._rows = [{"hash": "abc", "name": "Clock Tower", "content_path": str(path)}]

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
    index = DatIndex()
    index.add(parse_dat(
        f'<datafile><header><name>{DAT_NAME}</name></header>'
        f'<game name="Clock Tower (Japan)"><rom name="Clock Tower (Japan).sfc" size="{len(RETAIL)}" '
        f'crc="{zlib.crc32(RETAIL):08x}" sha1="{hashlib.sha1(RETAIL).hexdigest()}"/></game>'
        f'<game name="Bad Fixture (Japan)"><rom name="Bad Fixture (Japan).sfc" size="{len(BAD)}" '
        f'crc="{zlib.crc32(BAD):08x}" sha1="{hashlib.sha1(b"another dump").hexdigest()}"/></game></datafile>'))
    svc.dats = index
    assert svc._require_verified_import(by_slug("snes")) is True, "the DAT rule is on for SNES"
    return svc, lib, tmp_path


def sweep(svc, tmp_path, data, name="Clock Tower (Japan) [T-En].sfc"):
    drop = tmp_path / "dl" / name
    drop.parent.mkdir(exist_ok=True)
    drop.write_bytes(data)
    item = QueueItem(game="Clock Tower", platform="snes", release="Clock Tower", indexer="x",
                     seeders=1, state="grabbed", download_id="abc", download_client="fake-1")
    svc.queue = [item]
    svc.clients = [_Client(drop)]
    return item, svc._import_finished()


def filed(lib):
    return sorted(p.name for p in lib.rglob("*.sfc"))


def test_the_dat_rule_still_refuses_an_unlisted_download_without_required_hashes(service):
    svc, lib, tmp = service
    item, results = sweep(svc, tmp, PATCHED)
    assert item.state == "import-failed" and filed(lib) == []
    assert "DAT" in results[0]["reason"]


def test_a_required_hash_admits_a_supported_release_the_dat_does_not_list(service):
    svc, lib, tmp = service
    svc.store.want("Clock Tower", "snes")
    svc.store.set_required_hashes("Clock Tower", "snes", [md5(PATCHED)])
    item, _ = sweep(svc, tmp, PATCHED)
    assert item.state == "imported" and filed(lib) == ["Clock Tower (Japan) [T-En].sfc"]


def test_a_required_hash_still_refuses_a_file_that_does_not_match(service):
    svc, lib, tmp = service
    svc.store.want("Clock Tower", "snes")
    svc.store.set_required_hashes("Clock Tower", "snes", [md5(PATCHED)])
    item, results = sweep(svc, tmp, RETAIL, name="Clock Tower (Japan).sfc")
    assert item.state == "import-failed" and filed(lib) == [], "DAT-verified, but not the required release"
    assert "not one this request requires" in results[0]["reason"]


def stage(tmp_path, name, data):
    folder = tmp_path / "staged"
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_bytes(data)
    return path


def test_manual_import_with_a_matching_expected_hash_satisfies_a_required_dat(service):
    svc, lib, tmp = service
    source = stage(tmp, "Clock Tower (Japan) [T-En].sfc", PATCHED)
    refused = svc.adopt(str(source), "snes", require_verified=True)
    assert not refused.get("ok") and filed(lib) == [], "without the expected hash the DAT rule holds"
    done = svc.adopt(str(source), "snes", require_verified=True, expected_retroachievements_hash=md5(PATCHED))
    assert done.get("ok"), done
    assert filed(lib) == ["Clock Tower (Japan) [T-En].sfc"]


def test_manual_import_with_a_matching_expected_hash_needs_no_force_over_a_bad_dump(service):
    svc, lib, tmp = service
    bad = BAD
    source = stage(tmp, "Bad Fixture (Japan).sfc", bad)
    plain = svc.adopt(str(source), "snes")
    assert not plain.get("ok") and plain["refused"][0].get("needs_force") is True, plain
    done = svc.adopt(str(source), "snes", expected_retroachievements_hash=md5(bad))
    assert done.get("ok"), done
    wrong = svc.adopt(str(stage(tmp, "Other.sfc", bad)), "snes", expected_retroachievements_hash=md5(RETAIL))
    assert not wrong.get("ok"), "a different hash is still refused"
