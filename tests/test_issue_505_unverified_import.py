"""A cartridge download that misses a loaded DAT is refused or marked (#505)."""

import hashlib
import zlib
from pathlib import Path

import pytest

from romarr.app import QueueItem, ROMarr, _verification_note
from romarr.dat import DatIndex, Match, parse_dat
from romarr.platforms import by_slug

DAT_NAME = "Nintendo - Nintendo Entertainment System (Headerless)"
GOOD = b"\x01" * 4096
WRONG = b"\x02" * 6144


class _Client:
    """A finished download that the sweep can pair with its queue row."""

    name = romarr_name = display_name = "fake"
    protocol = "torrent"
    romarr_id = config_id = "fake-1"
    enabled = configured = True

    def __init__(self, path: Path):
        self._rows = [{"hash": "abc", "name": "Galaxian", "content_path": str(path)}]

    def completed(self):
        return list(self._rows)


def _dat(data: bytes):
    """One NES DAT with a single entry for `data`."""
    sha1 = hashlib.sha1(data).hexdigest()
    crc = f"{zlib.crc32(data):08x}"
    return parse_dat(
        f'<datafile><header><name>{DAT_NAME}</name></header>'
        f'<game name="Galaxian (World)"><rom name="Galaxian (World).nes" '
        f'size="{len(data)}" crc="{crc}" sha1="{sha1}"/></game></datafile>')


@pytest.fixture
def service(tmp_path):
    """A service with a folder library, an NES DAT and one finished download."""
    lib = tmp_path / "roms"
    lib.mkdir()
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(lib),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    svc.store.put_item("libraries", {"type": "folder", "name": "Local", "path": str(lib),
                                     "is_default": True, "enable": True})
    svc.reload_libraries()
    svc.store.update_settings({"rename_on_import": False})
    index = DatIndex()
    index.add(_dat(GOOD))
    svc.dats = index
    return svc, lib, tmp_path


def _sweep(svc, tmp_path, data):
    """Drop `data` as a finished download and run the import sweep once."""
    drop = tmp_path / "dl" / "Galaxian (World).nes"
    drop.parent.mkdir(exist_ok=True)
    drop.write_bytes(data)
    item = QueueItem(game="Galaxian", platform="nes", release="Galaxian", indexer="x",
                     seeders=1, state="grabbed", download_id="abc", download_client="fake-1")
    svc.queue = [item]
    svc.clients = [_Client(drop)]
    return item, svc._import_finished()


def test_gate_applies_only_to_cartridges_with_a_loaded_dat(service):
    svc = service[0]
    assert svc._require_verified_import(by_slug("nes")) is True
    assert svc._require_verified_import(by_slug("snes")) is False   # no SNES DAT
    svc.store.update_settings({"import_require_verified": False})
    assert svc._require_verified_import(by_slug("nes")) is False


def test_unverified_cartridge_download_is_refused(service):
    svc, lib, tmp = service
    item, results = _sweep(svc, tmp, WRONG)
    assert item.state == "import-failed"
    assert results[0]["ok"] is False
    assert results[0]["reason"].startswith("refused")
    assert not any(lib.rglob("*.nes"))


def test_verified_download_still_imports(service):
    svc, _lib, tmp = service
    item, results = _sweep(svc, tmp, GOOD)
    assert item.state == "imported", results
    assert results[0]["verification"] == ["verified"]


def test_with_the_gate_off_the_import_says_it_is_unverified(service):
    svc, _lib, tmp = service
    svc.store.update_settings({"import_require_verified": False})
    item, results = _sweep(svc, tmp, WRONG)
    assert item.state == "imported", results
    assert results[0]["verification"] == ["unknown"]
    assert "unverified" in item.detail
    event = next(e for e in svc.store.history() if e["kind"] == "imported")
    assert "unverified: not in any loaded DAT" in event["detail"]


def test_verification_note_wording():
    assert _verification_note(Match("verified")) == ""
    assert "bad dump" in _verification_note(Match("bad-dump"))
    assert "unverified" in _verification_note(Match("unknown"))


def test_mapping_a_dat_to_a_platform_refreshes_the_name_cache(tmp_path):
    """A mapping-only settings change takes effect without a DAT reload."""
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k"},
                 defer_dats=True)
    index = DatIndex()
    index.add(parse_dat('<datafile><header><name>My Custom Pack</name></header>'
                        '<game name="Galaxian (World)"/></datafile>'))
    svc.dats = index
    nes = by_slug("nes")
    assert svc._dat_entry_for(nes) is None
    svc.store.update_settings({"dat_path": str(tmp_path)})
    svc.store.update_settings({"dat_catalog_platforms": {"My Custom Pack": "nes"}})
    lookup = svc._dat_entry_for(nes)
    assert lookup is not None and lookup("Galaxian (World)")
    svc.store.update_settings({"dat_catalog_platforms": {}})
    assert svc._dat_entry_for(nes) is None


def test_the_name_set_uses_the_cached_mapping_snapshot(tmp_path, monkeypatch):
    """A mapping edit during a build cannot mix two mappings into one set."""
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k"},
                 defer_dats=True)
    index = DatIndex()
    index.add(parse_dat('<datafile><header><name>My Custom Pack</name></header>'
                        '<game name="Galaxian (World)"/></datafile>'))
    svc.dats = index
    svc.store.update_settings({"dat_path": str(tmp_path)})
    svc.store.update_settings({"dat_catalog_platforms": {"My Custom Pack": "nes"}})
    # The live per-DAT lookup is never consulted while the set is built.
    monkeypatch.setattr(svc, "_dat_platform", lambda name: "snes")
    lookup = svc._dat_entry_for(by_slug("nes"))
    assert lookup is not None and lookup("Galaxian (World)")
