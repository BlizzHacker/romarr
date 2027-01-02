"""A cue/bin repair for a CHD is converted to CHD, checked again, and filed as one file.

The conversion service is the usual stand-in (`format_support.FakeService`),
except that its createcd writes a real CHD: `fixtures/psx_disc.chd`, chdman's
image of the same disc `test_retroachievements._cue` lays out as cue/bin. Its
restore hands back the original tracks, so ROMarr's round trip passes exactly
when the stand-in behaves, and the CHD's own RetroAchievements hash is real.
"""

import shutil
from pathlib import Path

import pytest

from format_support import FakeService
from romarr import disc_convert, library
from romarr import retroachievements as ra
from romarr.platforms import by_slug
from romarr.repairs import progress
from test_chd_reader import _uncompressed
from test_retroachievements import _cue, _iso
from test_retroachievements_discs import CHD, DISC_HASH, _download, _sweep, service  # noqa: F401

class Chdman(FakeService):
    """The stand-in, with createcd writing a real CHD of the disc."""

    def __init__(self, chd=CHD, **kwargs):
        super().__init__(**kwargs)
        self.chd = chd
        self.made: dict[str, tuple[str, bytes]] = {}

    def _create(self, source, mode, out_dir):
        out_dir.mkdir(parents=True, exist_ok=True)
        data, _ = self._source_bytes(source)
        out = out_dir / (source.stem + ".chd")
        shutil.copy(self.chd, out)
        self.made[str(out)] = (source.stem, data)
        return out

    def _restore(self, container, out_dir):
        out_dir.mkdir(parents=True, exist_ok=True)
        stem, data = self.made[str(container)]
        if self.corrupt_restore:
            data = data[:-1] + bytes([data[-1] ^ 0xFF])
        (out_dir / f"{stem}.bin").write_bytes(data)
        (out_dir / f"{stem}.cue").write_text(
            f'FILE "{stem}.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n')
        return out_dir


def _staged(tmp_path):
    folder = tmp_path / ".romarr-import-x"
    folder.mkdir()
    cue, _ = _cue(folder)
    return folder, cue


# ------------------------------------------------------------ the module --

def test_only_a_disc_replacing_a_chd_is_converted():
    assert disc_convert.wants_chd("psx", "/roms/psx/Game (USA).chd", ra.DISCS)
    assert disc_convert.wants_chd("psx", "/roms/psx/Game (USA).CHD", ra.DISCS)
    assert not disc_convert.wants_chd("psx", "/roms/psx/Game (USA).cue", ra.DISCS)
    assert not disc_convert.wants_chd("psx", "", ra.DISCS), "a plain download keeps its format"
    assert not disc_convert.wants_chd("snes", "/roms/snes/Game.chd", ra.DISCS)


def test_a_staged_set_becomes_a_verified_chd_inside_its_folder(tmp_path):
    folder, cue = _staged(tmp_path)
    chdman = Chdman()
    done = disc_convert.convert_set(folder, "psx", chdman, tmp_path / "manifests", romarr_version="t")
    assert done.path is not None and done.path.is_file(), done
    assert done.path.is_relative_to(folder) and done.path.suffix == ".chd"
    assert ra.rom_hash(done.path, "psx", done.path.parent) == DISC_HASH
    assert [c["mode"] for c in chdman.calls] == ["createcd", "extractcd"]
    assert not any(c["delete_on_verify"] for c in chdman.calls)
    assert "byte for byte" in done.detail and Path(done.manifest).is_file()
    assert cue.is_file(), "the cue/bin is left for the import to discard with its staging"


@pytest.mark.parametrize("client, why", [
    (None, "no Compressatorium is configured"),
    (Chdman(tools={"dolphin"}), "chdman is unavailable"),
    (Chdman(corrupt_restore=True), "the conversion failed"),
    (Chdman(fail_modes={"createcd"}), "the conversion failed"),
])
def test_without_a_working_converter_nothing_is_converted(tmp_path, client, why):
    folder, _ = _staged(tmp_path)
    done = disc_convert.convert_set(folder, "psx", client, tmp_path / "manifests")
    assert done.path is None and why in done.detail, done
    assert not list(folder.rglob("*.chd")), "nothing unverified is left to publish"


def test_a_service_that_does_not_list_its_tools_still_converts(tmp_path):
    folder, _ = _staged(tmp_path)
    done = disc_convert.convert_set(folder, "psx", Chdman(list_tools=False), tmp_path / "manifests")
    assert done.path is not None and "byte for byte" in done.detail, done


def test_a_conversion_whose_manifest_cannot_be_saved_files_the_set_as_delivered(tmp_path):
    folder, _ = _staged(tmp_path)
    blocked = tmp_path / "manifests"
    blocked.write_text("a file where the manifests folder goes")
    done = disc_convert.convert_set(folder, "psx", Chdman(), blocked)
    assert done.path is None and "the conversion failed" in done.detail, done


def test_a_conversion_is_described_only_on_the_attempt_that_made_it():
    from romarr import repairs

    # Newest first: a converted release failed its check, and the next one was filed as it came.
    events = [
        {"kind": "imported", "detail": "/roms/psx/Game (Europe).chd", "at": "2027-01-01T00:05:00Z"},
        {"kind": "grabbed", "release": "Game (Europe)", "at": "2027-01-01T00:04:00Z"},
        {"kind": "failed", "detail": "RetroAchievements hash " + "f" * 32 + " is not one this request requires.",
         "at": "2027-01-01T00:03:00Z"},
        {"kind": "convert", "detail": "Game (USA).cue converted to CHD by chdman (createcd); restored, "
                                      "it matches the cue/bin byte for byte", "at": "2027-01-01T00:02:00Z"},
        {"kind": "grabbed", "release": "Game (USA)", "at": "2027-01-01T00:01:00Z"},
        {"kind": "wanted", "detail": "replacement for /roms/psx/Game (USA) (Rev 1).chd; required "
                                     "RetroAchievements hashes: " + "a" * 32, "at": "2027-01-01T00:00:00Z"},
    ]
    verify = next(s for s in repairs.progress(events, state="requested")["stages"] if s["id"] == "verify")
    assert "converted" not in verify["detail"].lower(), verify


def test_two_discs_in_one_folder_are_not_converted(tmp_path):
    folder, cue = _staged(tmp_path)
    second = folder / "two"
    second.mkdir()
    _cue(second)
    done = disc_convert.convert_set(folder, "psx", Chdman(), tmp_path / "manifests")
    assert done.path is None and "found 2 image(s)" in done.detail


# ---------------------------------------------------------- the import --

def test_import_publishes_the_converted_file_alone_after_checking_it(tmp_path):
    download = tmp_path / "dl"
    download.mkdir()
    cue, _ = _cue(download)
    cue.rename(download / "Dino Crisis (USA).cue")
    root = tmp_path / "lib"
    checked = []

    def check(path):
        checked.append(path.suffix or "set")

    def convert(folder, destination):
        return disc_convert.convert_set(folder, "psx", Chdman(), tmp_path / "m").path

    results = library.import_rom(download, by_slug("psx"), root,
                                 staged_check=check, staged_convert=convert)
    assert [r.ok for r in results] == [True], results
    filed = [p for p in root.rglob("*") if p.is_file()]
    assert filed == [results[0].destination] and filed[0].suffix == ".chd", filed
    assert checked == ["set", ".chd"], "the set, then the bytes actually published"
    assert not [p for p in root.rglob(".romarr-*")], "no staging is left"


def _convert_into(tmp_path):
    def convert(folder, destination):
        return disc_convert.convert_set(folder, "psx", Chdman(), tmp_path / "m").path
    return convert


def _indexed_chd(tmp_path, root):
    import hashlib

    from romarr.hashes import HashIndex

    existing = root / "psx" / "Existing.chd"
    existing.parent.mkdir(parents=True)
    shutil.copy(CHD, existing)
    index = HashIndex(tmp_path / "hashes.json")
    sha1 = hashlib.sha1(CHD.read_bytes(), usedforsecurity=False).hexdigest()
    index.add(sha1, "Existing", "psx", path="psx/Existing.chd")
    return existing, index, sha1


def test_a_converted_chd_the_library_already_holds_is_refused_as_a_duplicate(tmp_path):
    """The set skipped the one-file duplicate check; the CHD it became gets it."""
    download = tmp_path / "dl"
    download.mkdir()
    cue, _ = _cue(download)
    cue.rename(download / "Dino Crisis (USA).cue")
    root = tmp_path / "lib"
    existing, index, _ = _indexed_chd(tmp_path, root)
    results = library.import_rom(download, by_slug("psx"), root, hash_index=index,
                                 staged_convert=_convert_into(tmp_path))
    assert [r.ok for r in results] == [False] and "already in the library" in results[0].reason, results
    assert sorted(p.name for p in (root / "psx").iterdir()) == ["Existing.chd"]


def test_a_converted_chd_is_indexed_by_its_own_sha1(tmp_path):
    import hashlib

    from romarr.hashes import HashIndex

    download = tmp_path / "dl"
    download.mkdir()
    cue, _ = _cue(download)
    cue.rename(download / "Dino Crisis (USA).cue")
    root = tmp_path / "lib"
    index = HashIndex(tmp_path / "hashes.json")
    index.add("0" * 40, "Unrelated", "psx", path="psx/Unrelated.chd")  # an index with rows checks duplicates
    results = library.import_rom(download, by_slug("psx"), root, hash_index=index,
                                 staged_convert=_convert_into(tmp_path))
    [result] = results
    assert result.ok, results
    assert result.sha1 == hashlib.sha1(result.destination.read_bytes(), usedforsecurity=False).hexdigest()


def test_a_converted_file_from_outside_the_staging_folder_is_refused(tmp_path):
    download = tmp_path / "dl"
    download.mkdir()
    _cue(download)
    elsewhere = tmp_path / "elsewhere.chd"
    shutil.copy(CHD, elsewhere)
    root = tmp_path / "lib"
    results = library.import_rom(download, by_slug("psx"), root,
                                 staged_convert=lambda folder, destination: elsewhere)
    assert [r.ok for r in results] == [False] and "outside the staging folder" in results[0].reason
    assert not [p for p in root.rglob("*") if p.is_file()]



def test_a_converted_file_that_overwrote_one_is_not_rolled_back_as_new(tmp_path):
    """A multi-disc rollback deletes only what the import created; an overwritten CHD was there before."""
    staged = tmp_path / "staged"
    staged.mkdir()
    made = staged / "made.chd"
    shutil.copy(CHD, made)
    existing = tmp_path / "lib" / "Dino Crisis (USA).chd"
    existing.parent.mkdir()
    existing.write_bytes(b"old disc")
    final, published, replaced = library._publish_converted_set(
        made, staged, tmp_path / "lib" / "Dino Crisis (USA)", True, None)
    assert (final, published, replaced) == (existing, True, True)
    shutil.copy(CHD, made)
    fresh = library._publish_converted_set(made, staged, tmp_path / "lib" / "Other (USA)", False, None)
    assert fresh[1:] == (True, False)


# ---------------------------------------------------------- the repair --

def _repair(svc, lib):
    (lib / "psx").mkdir()
    old = lib / "psx" / "Dino Crisis (USA) (Rev 1).chd"
    old.write_bytes(b"MComprHD" + b"\0" * 4096)  # any other disc
    svc._rescan_library = lambda *a, **k: None
    code, out = svc.request_replacement("Dino Crisis", "psx", str(old), [DISC_HASH])
    assert code == 200, out
    return old


def _events(svc):
    return [(e["kind"], e["detail"]) for e in svc.store.history(50) if e["game"] == "Dino Crisis"]


def test_a_cue_bin_repair_of_a_chd_is_filed_as_a_chd(service):
    svc, lib, tmp = service
    old = _repair(svc, lib)
    chdman = Chdman()
    svc._compressatorium_client = lambda: chdman
    item, results = _sweep(svc, _download(tmp, "cue"))
    assert item.state == "imported", results
    filed = sorted(p.name for p in (lib / "psx").rglob("*") if p.is_file())
    assert filed == ["Dino Crisis (USA).chd"], filed
    assert ra.rom_hash(lib / "psx" / filed[0], "psx", lib / "psx") == DISC_HASH
    assert not old.exists(), "the old CHD was retired"
    events = _events(svc)
    assert any(k == "convert" and "converted to CHD" in d for k, d in events), events
    assert any(k == "replaced" for k, _ in events), events
    steps = {s["id"]: s for s in progress(svc.store.history(50), state="confirmed")["stages"]}
    assert "converted to CHD" in steps["verify"]["detail"], steps["verify"]


def test_without_compressatorium_the_cue_bin_is_filed_as_delivered_and_history_says_so(service):
    svc, lib, tmp = service
    old = _repair(svc, lib)
    svc._compressatorium_client = lambda: None
    item, results = _sweep(svc, _download(tmp, "cue"))
    assert item.state == "imported", results
    filed = sorted(p.suffix for p in (lib / "psx").rglob("*") if p.is_file())
    assert filed == [".bin", ".cue"], filed
    assert not old.exists()
    assert any(k == "convert" and "kept as cue/bin" in d and "no Compressatorium" in d
               for k, d in _events(svc)), _events(svc)


def test_a_chd_that_does_not_hash_as_the_release_is_never_filed(service):
    """The CHD is checked again: a converter that made another disc is caught."""
    svc, lib, tmp = service
    old = _repair(svc, lib)
    svc._compressatorium_client = lambda: Chdman(chd=_other_disc(tmp))
    item, results = _sweep(svc, _download(tmp, "cue"))
    assert item.state == "import-failed", results
    assert "not one this request requires" in results[0]["reason"], results
    assert old.exists() and [p for p in (lib / "psx").rglob("*") if p.is_file()] == [old]


def _other_disc(tmp):
    """A CHD the reader accepts of another disc: the same layout, another executable."""
    blocks, _ = _iso()
    blocks[23][:] = b"Y" * 2048  # the executable's text
    path = tmp / "other-disc.chd"
    path.write_bytes(_uncompressed([bytes(24) + bytes(b) + bytes(280) for b in blocks]))
    assert ra.rom_hash(path, "psx", tmp) not in (None, DISC_HASH)
    return path


def test_a_cue_bin_replacing_a_cue_bin_is_not_converted(service):
    svc, lib, tmp = service
    (lib / "psx" / "Old").mkdir(parents=True)
    old = lib / "psx" / "Old" / "Dino Crisis (USA) (Rev 1).cue"
    old.write_text('FILE "x.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n')
    svc._rescan_library = lambda *a, **k: None
    assert svc.request_replacement("Dino Crisis", "psx", str(old), [DISC_HASH])[0] == 200
    chdman = Chdman()
    svc._compressatorium_client = lambda: chdman
    item, results = _sweep(svc, _download(tmp, "cue"))
    assert item.state == "imported", results
    assert chdman.calls == [] and not [k for k, _ in _events(svc) if k == "convert"]



def test_a_cue_bin_whose_chd_would_take_the_replaced_files_name_is_filed_as_delivered(service):
    """`Game.chd` replaced by the `Game` cue/bin: its CHD cannot be filed beside the old one."""
    svc, lib, tmp = service
    (lib / "psx").mkdir()
    old = lib / "psx" / "Dino Crisis (USA).chd"
    old.write_bytes(b"MComprHD" + b"\0" * 4096)
    svc._rescan_library = lambda *a, **k: None
    assert svc.request_replacement("Dino Crisis", "psx", str(old), [DISC_HASH])[0] == 200
    chdman = Chdman()
    svc._compressatorium_client = lambda: chdman
    item, results = _sweep(svc, _download(tmp, "cue"))
    assert item.state == "imported", results
    assert chdman.calls == [], "nothing was converted"
    filed = sorted(p.suffix for p in (lib / "psx").rglob("*") if p.is_file())
    assert filed == [".bin", ".cue"], filed
    assert not old.exists(), "the old CHD was retired"
    assert any(k == "convert" and "kept as cue/bin" in d and "already in the library" in d
               for k, d in _events(svc)), _events(svc)


def test_a_release_says_it_is_a_chd_by_a_word_in_its_name_or_file():
    from romarr.replacement import is_chd_release
    for title in ("Dino Crisis (USA) [CHD]", "Dino Crisis (USA) (CHD).zip", "Dino Crisis (USA).chd",
                  "Dino Crisis (USA) CHD"):
        assert is_chd_release(title), title
    assert is_chd_release("Redump PSX pack", "Dino Crisis (USA)/Dino Crisis (USA).chd")
    for title in ("Dino Crisis (USA).7z", "Dino Crisis (USA) [CUE+BIN]", "Archd Rivals (USA).zip"):
        assert not is_chd_release(title), title
