"""Handheld Sync projections: selection, folder routing, hardlinks and BIOS."""

import hashlib
import json
import os

import pytest

from romarr import handheld_projection as hp
from romarr.handheld_profiles import (DEFAULT_PROTECTED, MappingStore, bundled_tables,
                                      parse_packs, parse_table, validate_table)


def rom(rid, platform, fs_path, name, **extra):
    return {"id": rid, "platform_slug": platform, "platform_fs_slug": platform,
            "fs_path": fs_path, "fs_name": name, "name": name.rsplit(".", 1)[0], **extra}


@pytest.fixture()
def library(tmp_path):
    root = tmp_path / "lib"
    for rel, data in {
        "roms/gba/Advance Wars (USA).gba": b"gba",
        "roms/snes/Zelda (USA).sfc": b"snes",
        "roms/fbneo/cps1/sf2.zip": b"PK\x03\x04fbneo",
        "roms/mame/sf2.zip": b"PK\x03\x04mame",
        "roms/psx/Final Fantasy VII (USA)/Final Fantasy VII (USA) (Disc 1).cue": b'FILE "d1.bin" BINARY',
        "roms/psx/Final Fantasy VII (USA)/Final Fantasy VII (USA) (Disc 2).cue": b'FILE "d2.bin" BINARY',
        "roms/psx/Final Fantasy VII (USA)/d1.bin": b"1",
        "roms/psx/Final Fantasy VII (USA)/d2.bin": b"2",
    }.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    roms = [
        rom(1, "gba", "roms/gba", "Advance Wars (USA).gba"),
        rom(2, "snes", "roms/snes", "Zelda (USA).sfc"),
        rom(3, "fbneo", "roms/fbneo/cps1", "sf2.zip"),
        rom(4, "mame", "roms/mame", "sf2.zip"),
        rom(5, "psx", "roms/psx", "Final Fantasy VII (USA)", has_multiple_files=True),
    ]
    return root, roms


MAPPING = {"gba": "gba", "snes": "snes", "psx": "psx", "fbneo": "fbneo", "mame": "mame2003plus",
           "fbneo/cps1": "cps1"}


def plan(library, tmp_path, preset=None, collections=(), protected=()):
    root, roms = library
    return hp.plan_roms(roms, list(collections), library_root=root, target=tmp_path / "out" / "Dev",
                        mapping=MAPPING, preset=preset or {}, protected=list(protected))


def test_hardlinks_the_library_into_device_folders(library, tmp_path):
    p = plan(library, tmp_path)
    assert "gba/Advance Wars (USA).gba" in p.adds
    assert "cps1/sf2.zip" in p.adds  # fbneo/cps1 routed to its own folder
    assert "mame2003plus/sf2.zip" in p.adds
    result = hp.apply_roms(p)
    assert not result["errors"]
    dest = tmp_path / "out" / "Dev" / "gba" / "Advance Wars (USA).gba"
    assert os.path.samefile(dest, library[0] / "roms/gba/Advance Wars (USA).gba")
    inventory = (tmp_path / "out" / "Dev.tsv").read_text()
    assert "gba\tAdvance Wars (USA).gba" in inventory
    again = plan(library, tmp_path)
    assert not again.adds and not again.updates and not again.deletes and again.unchanged


def test_only_files_it_made_are_ever_removed(library, tmp_path):
    hp.apply_roms(plan(library, tmp_path))
    foreign = tmp_path / "out" / "Dev" / "snes" / "gamelist.xml"
    foreign.write_text("<gameList/>")
    narrowed = plan(library, tmp_path, {"platforms": {"mode": "include", "slugs": ["gba"]}})
    assert "snes/Zelda (USA).sfc" in narrowed.deletes
    assert all("gamelist" not in d for d in narrowed.deletes)
    hp.apply_roms(narrowed)
    assert foreign.exists()
    assert not (tmp_path / "out" / "Dev" / "snes" / "Zelda (USA).sfc").exists()


def test_a_file_someone_else_put_there_is_left_alone(library, tmp_path):
    stray = tmp_path / "out" / "Dev" / "gba" / "Advance Wars (USA).gba"
    stray.parent.mkdir(parents=True)
    stray.write_bytes(b"mine")
    p = plan(library, tmp_path)
    assert "gba/Advance Wars (USA).gba" not in p.adds + p.updates
    assert any("not made by Handheld Sync" in w for w in p.warnings)
    hp.apply_roms(p)
    owned = json.loads((tmp_path / "out" / "Dev" / hp.ROM_MANIFEST).read_text())["files"]
    assert "gba/Advance Wars (USA).gba" not in owned
    later = plan(library, tmp_path, {"platforms": {"mode": "exclude", "slugs": ["gba"]}})
    hp.apply_roms(later)
    assert stray.read_bytes() == b"mine"


def test_platform_and_collection_selection(library, tmp_path):
    cols = [{"key": "manual:1", "id": 1, "name": "Favourites", "rom_ids": [1, 2]},
            {"key": "manual:2", "id": 2, "name": "Hacks", "rom_ids": [2]}]
    only = plan(library, tmp_path, {"collections": {"blocks": [{"all": ["Favourites"], "none": ["Hacks"]}]}},
                collections=cols)
    assert only.selected == 1 and only.adds == ["gba/Advance Wars (USA).gba"]
    excluded = plan(library, tmp_path, {"platforms": {"mode": "exclude", "slugs": ["gba", "psx"]}})
    assert not any(a.startswith(("gba/", "psx/")) for a in excluded.adds)


def test_arcade_sources_can_be_switched_off_or_rerouted(library, tmp_path):
    preset = {"arcade": {"sources": {"mame": {"enabled": False}, "fbneo/cps1": {"target": "fbneo"}}}}
    p = plan(library, tmp_path, preset)
    assert "fbneo/sf2.zip" in p.adds
    assert not any(a.startswith("mame2003plus/") for a in p.adds)


def test_homonyms_follow_priority_or_a_per_file_choice(library, tmp_path):
    preset = {"arcade": {"sources": {"fbneo/cps1": {"target": "arcade"}, "mame": {"target": "arcade"}},
                         "priority": ["mame", "fbneo/cps1"]}}
    p = plan(library, tmp_path, preset)
    assert p.homonyms and p.homonyms[0]["kept"] == "mame"
    assert p.links["arcade/sf2.zip"].endswith(os.path.join("mame", "sf2.zip"))
    preset["arcade"]["overrides"] = {"sf2.zip": "fbneo/cps1"}
    p = plan(library, tmp_path, preset)
    assert p.links["arcade/sf2.zip"].endswith(os.path.join("cps1", "sf2.zip"))


@pytest.mark.parametrize("layout,playlist,disc", [
    ("folder", None, "psx/Final Fantasy VII (USA)/d1.bin"),
    ("folder-m3u", "psx/Final Fantasy VII (USA).m3u/Final Fantasy VII (USA).m3u",
     "psx/Final Fantasy VII (USA).m3u/d1.bin"),
    ("m3u-root", "psx/Final Fantasy VII (USA).m3u", "psx/.discs/Final Fantasy VII (USA)/d1.bin"),
    ("flat", "psx/Final Fantasy VII (USA).m3u", "psx/d1.bin"),
])
def test_multi_disc_layouts(library, tmp_path, layout, playlist, disc):
    p = plan(library, tmp_path, {"multidisc": layout})
    assert disc in p.links
    if playlist:
        lines = p.texts[playlist].splitlines()
        assert len(lines) == 2 and lines[0].endswith("(Disc 1).cue")
    else:
        assert not p.texts
    hp.apply_roms(p)
    if playlist:
        assert (tmp_path / "out" / "Dev" / playlist).read_text().count(".cue") == 2


def test_protected_folders_are_never_written(library, tmp_path):
    p = plan(library, tmp_path, protected=["gb*"])
    assert not any(a.startswith("gba/") for a in p.adds)
    assert any("protected" in w for w in p.warnings)


def test_unsafe_targets_and_missing_files_are_reported(library, tmp_path):
    root, roms = library
    roms = roms + [rom(9, "gba", "roms/gba", "Gone.gba"), rom(10, "nes", "roms/nes", "x.nes")]
    p = hp.plan_roms(roms, [], library_root=root, target=tmp_path / "o",
                     mapping={**MAPPING, "snes": "../escape"}, preset={}, protected=[])
    assert "roms/gba/Gone.gba" in p.missing_on_disk
    assert any("escape" in w for w in p.warnings)
    assert any("nes" in w for w in p.warnings if w.startswith("No device folder"))


def test_arcade_source_reads_both_romm_layouts():
    assert hp.arcade_source(rom(1, "fbneo", "roms/fbneo/cps1", "a.zip")) == "fbneo/cps1"
    assert hp.arcade_source(rom(1, "fbneo", "fbneo/roms/cps2", "a.zip")) == "fbneo/cps2"
    assert hp.arcade_source(rom(1, "mame", "roms/mame", "a.zip")) == "mame"
    generic = {**rom(1, "arcade", "roms/fbneo/cps1", "a.zip"), "platform_fs_slug": "fbneo"}
    assert hp.arcade_source(generic) == "fbneo/cps1"
    assert hp.target_folder(generic, {"arcade": "arcade", "fbneo": "fbneo", "fbneo/cps1": "cps1"}, {}) == "cps1"
    assert hp.target_folder({**generic, "fs_path": "roms/fbneo"}, {"arcade": "arcade", "fbneo": "fba"}, {}) == "fba"


def test_bios_projection_downloads_checks_and_renames(tmp_path):
    good, bad = b"scph", b"wrong"
    firmware = [
        {"id": 1, "file_name": "scph5501.bin", "platform_slug": "psx", "md5_hash": hashlib.md5(good).hexdigest()},
        {"id": 2, "file_name": "gba_bios.bin", "platform_slug": "gba", "md5_hash": hashlib.md5(b"x").hexdigest()},
        {"id": 3, "file_name": "neogeo.zip", "platform_slug": "neogeoaes", "md5_hash": ""},
        {"id": 4, "file_name": "skip.bin", "platform_slug": "n64", "md5_hash": ""},
    ]
    table = {"psx": ".", "gba": "gba", "neogeoaes/neogeo.zip": "arcade/neogeo.zip", "n64": "-"}
    target = tmp_path / "Bios"
    p = hp.plan_bios(firmware, target=target, table=table)
    assert sorted(p.adds) == ["arcade/neogeo.zip", "gba/gba_bios.bin", "scph5501.bin"]
    data = {1: good, 2: bad, 3: b"ng"}
    result = hp.apply_bios(p, lambda fw: data[fw["id"]])
    assert (target / "scph5501.bin").read_bytes() == good
    assert not (target / "gba" / "gba_bios.bin").exists()
    assert any("does not match" in e for e in result["errors"])
    assert (target / "arcade" / "neogeo.zip").exists()
    again = hp.plan_bios(firmware, target=target, table=table)
    assert "scph5501.bin" not in again.adds + again.updates
    manifest = json.loads((target / hp.BIOS_MANIFEST).read_text())
    assert manifest["files"]["scph5501.bin"]["md5"] == hashlib.md5(good).hexdigest()


def test_bundled_tables_are_valid_and_seeded_once(tmp_path):
    tables = bundled_tables()
    assert {"roms-batocera", "roms-onion", "roms-minui", "bios-esde"} <= set(tables)
    for name, text in tables.items():
        assert validate_table(name, text) == [], name
    assert parse_table(tables["roms-esde"])["genesis"] == "megadrive"
    store = MappingStore(tmp_path)
    assert "roms-onion" in store.seed()
    store.delete("roms-onion")
    assert store.seed() == [] and "roms-onion" not in store.names()
    assert store.restore("roms-onion")["ok"] and "roms-onion" in store.names()
    assert store.save("roms-x", "gba\t../../etc")["ok"] is False
    assert "ports" in parse_packs(DEFAULT_PROTECTED)["frontends"]


def test_a_tampered_manifest_cannot_reach_outside_the_projection(library, tmp_path):
    outside = tmp_path / "precious.txt"
    outside.write_text("keep")
    target = tmp_path / "out" / "Dev"
    target.mkdir(parents=True)
    (target / hp.ROM_MANIFEST).write_text(json.dumps(
        {"files": {"../../precious.txt": {}, str(outside): {}, "gba/old.gba": {}}}))
    p = plan(library, tmp_path)
    assert p.deletes == []
    hp.apply_roms(p)
    assert outside.read_text() == "keep"


def test_a_symlinked_folder_cannot_carry_writes_or_deletes_outside(library, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "old.gba").write_text("keep")
    target = tmp_path / "out" / "Dev"
    target.mkdir(parents=True)
    (target / "gba").symlink_to(elsewhere, target_is_directory=True)
    (target / hp.ROM_MANIFEST).write_text(json.dumps({"files": {"gba/old.gba": {}}}))
    p = plan(library, tmp_path)
    result = hp.apply_roms(p)
    assert (elsewhere / "old.gba").read_text() == "keep"
    assert sorted(x.name for x in elsewhere.iterdir()) == ["old.gba"]
    assert any(e.startswith("gba/") and "linked folder" in e for e in result["errors"])
    assert (target / "snes").is_dir()  # the rest of the projection still went through


def test_temp_files_never_follow_a_symlink(library, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    target = tmp_path / "out" / "Dev"
    (target / "gba").mkdir(parents=True)
    (target / "gba" / ".Advance Wars (USA).gba.hs-tmp").symlink_to(victim)
    (target / f".{hp.ROM_MANIFEST}.hs-tmp").symlink_to(victim)
    result = hp.apply_roms(plan(library, tmp_path))
    assert not result["errors"]
    assert victim.read_text() == "keep"
    fw = [{"id": 1, "file_name": "scph5501.bin", "platform_slug": "psx", "md5_hash": ""}]
    bios = tmp_path / "out" / "Bios"
    (bios / "psx").mkdir(parents=True)
    (bios / "psx" / ".scph5501.bin.hs-tmp").symlink_to(victim)
    bp = hp.plan_bios(fw, target=bios, table={"psx": "psx"})
    assert bp.adds == ["psx/scph5501.bin"]
    assert not hp.apply_bios(bp, lambda f: b"data")["errors"]
    assert (bios / "psx" / "scph5501.bin").read_bytes() == b"data"
    assert victim.read_text() == "keep"



def test_a_bios_file_someone_else_put_there_is_not_adopted(tmp_path):
    target = tmp_path / "Bios"
    target.mkdir()
    (target / "scph5501.bin").write_bytes(b"theirs")
    fw = [{"id": 1, "file_name": "scph5501.bin", "platform_slug": "psx", "md5_hash": "0" * 32}]
    p = hp.plan_bios(fw, target=target, table={"psx": "."})
    assert not p.adds and not p.updates
    hp.apply_bios(p, lambda f: b"data")
    owned = json.loads((target / hp.BIOS_MANIFEST).read_text())["files"]
    assert "scph5501.bin" not in owned
    again = hp.plan_bios(fw, target=target, table={"psx": "."})
    assert not again.updates and not again.deletes
    hp.apply_bios(hp.plan_bios([], target=target, table={"psx": "."}), lambda f: b"")
    assert (target / "scph5501.bin").read_bytes() == b"theirs"


@pytest.mark.parametrize("failure", [
    PermissionError(1, "Operation not permitted"),          # exFAT/FAT32 on Linux and macOS
    OSError(getattr(__import__("errno"), "EOPNOTSUPP", 95), "Operation not supported"),
])
def test_a_drive_without_hardlinks_gets_copies_that_stay_current(library, tmp_path, monkeypatch, failure):
    """exFAT and FAT32 (SD cards, most USB drives on Windows and macOS) have no
    hardlinks. The projection still works there, as copies, and says so."""
    def no_links(src, dst, *a, **k):
        raise failure
    monkeypatch.setattr(hp.os, "link", no_links)
    p = plan(library, tmp_path)
    result = hp.apply_roms(p)
    assert result["errors"] == []
    assert result["copied"] == len(p.links)
    assert "copied" in result["warning"]
    out = tmp_path / "out" / "Dev"
    assert (out / "gba" / "Advance Wars (USA).gba").read_bytes() == b"gba"
    manifest = json.loads((out / hp.ROM_MANIFEST).read_text(encoding="utf-8"))
    assert manifest["files"]["gba/Advance Wars (USA).gba"]["kind"] == "copy"
    # A second run finds every copy current and writes nothing.
    again = plan(library, tmp_path)
    assert again.adds == [] and again.updates == []
    # A changed source is copied again.
    src = library[0] / "roms" / "gba" / "Advance Wars (USA).gba"
    src.write_bytes(b"gba v2")
    os.utime(src, (src.stat().st_atime, src.stat().st_mtime + 10))
    changed = plan(library, tmp_path)
    assert changed.updates == ["gba/Advance Wars (USA).gba"]
    hp.apply_roms(changed)
    assert (out / "gba" / "Advance Wars (USA).gba").read_bytes() == b"gba v2"


def test_another_drive_is_still_refused_not_copied(library, tmp_path, monkeypatch):
    import errno as _errno

    def cross_device(src, dst, *a, **k):
        raise OSError(_errno.EXDEV, "Invalid cross-device link")
    monkeypatch.setattr(hp.os, "link", cross_device)
    result = hp.apply_roms(plan(library, tmp_path))
    assert result["copied"] == 0
    assert result["errors"] and "same filesystem" in result["errors"][0]
