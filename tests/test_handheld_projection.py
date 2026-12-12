"""Handheld Sync projections: selection, folder routing, hardlinks and BIOS."""

import hashlib
import json
import os

import pytest

from romarr import handheld_projection as hp
from romarr.handheld_profiles import (DEFAULT_PROTECTED, MappingStore, bundled_tables,
                                      parse_packs, parse_table, validate_table)


def make_symlink(link, target, *, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows runner does not have permission to create symbolic links")
        raise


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
    make_symlink(target / "gba", elsewhere, directory=True)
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
    make_symlink(target / "gba" / ".Advance Wars (USA).gba.hs-tmp", victim)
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


def test_temp_files_live_in_the_projections_own_staging_folder(library, tmp_path):
    hp.apply_roms(plan(library, tmp_path))
    target = tmp_path / "out" / "Dev"
    stage = target / hp.STAGE_DIR
    assert stage.is_dir() and not list(stage.iterdir())
    assert hp.STAGE_DIR not in (tmp_path / "out" / "Dev.tsv").read_text()
    leftover = stage / "deadbeef.hs-tmp"
    leftover.write_text("x")
    users = target / "gba" / ".notes.hs-tmp"
    users.write_text("mine")
    assert list(hp.owned_temp_files(tmp_path / "out")) == [leftover]
    victim = tmp_path / "elsewhere"
    victim.mkdir()
    leftover.unlink()
    stage.rmdir()
    make_symlink(stage, victim, directory=True)
    with pytest.raises(OSError, match="link"):
        hp.apply_roms(plan(library, tmp_path))
    assert list(hp.owned_temp_files(tmp_path / "out")) == []


def test_a_hardlink_failure_stops_pruning_and_keeps_what_was_written(library, tmp_path, monkeypatch):
    import errno
    hp.apply_roms(plan(library, tmp_path))
    target = tmp_path / "out" / "Dev"
    narrowed = plan(library, tmp_path, {"platforms": {"mode": "include", "slugs": ["gba", "psx"]},
                                        "multidisc": "flat"})
    assert narrowed.deletes and narrowed.adds
    real = os.link

    def cross_device(src, dst, *a, **kw):
        if str(src).endswith(".bin"):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real(src, dst, *a, **kw)

    monkeypatch.setattr(hp.os, "link", cross_device)
    result = hp.apply_roms(narrowed)
    assert result["errors"] and result["removed"] == 0 and not result["complete"]
    assert (target / "snes" / "Zelda (USA).sfc").exists()
    owned = json.loads((target / hp.ROM_MANIFEST).read_text())["files"]
    assert all(dest in owned for dest in narrowed.deletes)
    assert result["written"] == sum(1 for d in narrowed.adds if d in owned)
    assert not (target / hp.BUILT_MARKER).exists()


def test_a_regular_hardlink_failure_keeps_prior_files_and_manifest_for_retry(library, tmp_path, monkeypatch):
    """Almost-complete output must not prune old files when a replacement failed."""
    import errno

    initial = plan(library, tmp_path)
    assert hp.apply_roms(initial)["complete"]
    target = initial.target
    request = {"platforms": {"mode": "include", "slugs": ["gba", "psx"]}, "multidisc": "flat"}
    narrowed = plan(library, tmp_path, request)
    prior = {name: (target / name).read_bytes() for name in narrowed.deletes}
    assert prior and narrowed.adds
    real_link = os.link

    def fail_once(src, dst):
        if str(src).endswith(".bin"):
            raise OSError(errno.EIO, "synthetic I/O failure")
        return real_link(src, dst)

    with monkeypatch.context() as failure:
        failure.setattr(hp.os, "link", fail_once)
        result = hp.apply_roms(narrowed)
    assert result["errors"] and result["removed"] == 0 and not result["complete"]
    assert not (target / hp.BUILT_MARKER).exists()
    owned = hp.read_manifest(target / hp.ROM_MANIFEST)["files"]
    assert all(name in owned and (target / name).read_bytes() == data for name, data in prior.items())
    retried = hp.apply_roms(plan(library, tmp_path, request))
    assert retried["complete"] and retried["removed"] == len(prior)


def test_bios_failure_does_not_remove_previous_firmware_before_retry(tmp_path):
    """A replacement BIOS may not prune previously installed firmware on failure."""
    target = tmp_path / "bios"
    table = {"psx": "."}
    old = {"id": 1, "platform_slug": "psx", "file_name": "old.bin"}
    new = {"id": 2, "platform_slug": "psx", "file_name": "new.bin"}
    assert hp.apply_bios(hp.plan_bios([old], target=target, table=table),
                         lambda item: b"prior firmware")["written"] == 1

    def failed_fetch(item):
        raise OSError("synthetic download failure")

    narrowed = hp.plan_bios([new], target=target, table=table)
    assert narrowed.deletes == ["old.bin"]
    failed = hp.apply_bios(narrowed, failed_fetch)
    assert failed["errors"] and failed["removed"] == 0
    assert (target / "old.bin").read_bytes() == b"prior firmware"
    assert "old.bin" in hp.read_manifest(target / hp.BIOS_MANIFEST)["files"]
    retried = hp.apply_bios(hp.plan_bios([new], target=target, table=table),
                           lambda item: b"new firmware")
    assert retried["written"] == retried["removed"] == 1
    assert not (target / "old.bin").exists()


def test_the_build_marker_says_the_last_apply_finished(library, tmp_path):
    import threading
    target = tmp_path / "out" / "Dev"
    assert hp.apply_roms(plan(library, tmp_path))["complete"]
    assert (target / hp.BUILT_MARKER).is_file()
    stop = threading.Event()
    stop.set()
    fresh = plan(library, tmp_path, {"multidisc": "folder-m3u"})
    result = hp.apply_roms(fresh, cancel=stop)
    assert result["cancelled"] and not (target / hp.BUILT_MARKER).exists()


def test_flat_layout_keeps_discs_apart_when_their_files_share_a_name(tmp_path):
    root = tmp_path / "lib"
    for disc in ("Disc 1", "Disc 2"):
        folder = root / "roms" / "psx" / "Game" / disc
        folder.mkdir(parents=True)
        (folder / "Game.cue").write_text(f'FILE "Game.bin" BINARY  ; {disc}')
        (folder / "Game.bin").write_text(disc)
    roms = [rom(1, "psx", "roms/psx", "Game", has_multiple_files=True)]
    p = hp.plan_roms(roms, [], library_root=root, target=tmp_path / "out" / "Dev",
                     mapping={"psx": "psx"}, preset={"multidisc": "flat"}, protected=[])
    assert "psx/Game/Disc 1/Game.cue" in p.links and "psx/Game/Disc 2/Game.cue" in p.links
    assert "psx/Game.cue" not in p.links
    assert any("share a name" in w for w in p.warnings)


@pytest.mark.parametrize("text", ['{"files": []}', '{"files": null}', '["x"]', "{broken",
                                  b"\xff\xfe{}"])
def test_a_malformed_manifest_stops_the_plan(library, tmp_path, text):
    target = tmp_path / "out" / "Dev"
    target.mkdir(parents=True)
    manifest = target / hp.ROM_MANIFEST
    manifest.write_bytes(text) if isinstance(text, bytes) else manifest.write_text(text)
    with pytest.raises(hp.ManifestError):
        plan(library, tmp_path)


def test_saves_and_media_are_protected_inside_a_system_folder(library, tmp_path):
    assert hp.protected_path("gba/saves/x.srm", [])
    assert hp.protected_path("snes/media/box/x.png", [])
    assert hp.protected_path("ports/x.sh", ["ports"])
    assert not hp.protected_path("gba/x.gba", ["ports"])
    target = tmp_path / "out" / "Dev"
    target.mkdir(parents=True)
    (target / "gba" / "saves").mkdir(parents=True)
    save = target / "gba" / "saves" / "x.srm"
    save.write_text("progress")
    (target / hp.ROM_MANIFEST).write_text(json.dumps(
        {"files": {"gba/saves/x.srm": {"kind": "link", "src": "/x"}}}))
    assert "gba/saves/x.srm" not in plan(library, tmp_path).deletes


def test_a_case_only_rename_does_not_delete_the_file(library, tmp_path):
    root, roms = library
    target = tmp_path / "out" / "Dev"
    first = hp.plan_roms(roms, [], library_root=root, target=target, mapping={"gba": "gba"},
                         preset={}, protected=[])
    hp.apply_roms(first)
    # Native case-insensitive volumes already have an alias. On a
    # case-sensitive volume, retain the explicit same-folder simulation.
    upper = target / "GBA"
    lower = target / "gba"
    if not upper.exists():
        make_symlink(upper, lower, directory=True)
    assert upper.samefile(lower)
    second = hp.plan_roms(roms, [], library_root=root, target=target, mapping={"gba": "GBA"},
                          preset={}, protected=[])
    assert "gba/Advance Wars (USA).gba" not in second.deletes
    assert second.renamed == ["gba/Advance Wars (USA).gba"]
    hp.apply_roms(second)
    owned = hp.read_manifest(target / hp.ROM_MANIFEST)["files"]
    assert "GBA/Advance Wars (USA).gba" in owned and "gba/Advance Wars (USA).gba" not in owned


def test_a_layout_fallback_never_writes_into_a_protected_folder(tmp_path):
    root = tmp_path / "lib"
    game = root / "roms" / "psx" / "Game"
    for disc in ("Disc 1", "Disc 2"):
        (game / disc).mkdir(parents=True)
        (game / disc / "Game.cue").write_text(disc)
    (game / "saves").mkdir()
    (game / "saves" / "slot.srm").write_text("save")
    roms = [rom(1, "psx", "roms/psx", "Game", has_multiple_files=True)]
    p = hp.plan_roms(roms, [], library_root=root, target=tmp_path / "out" / "Dev",
                     mapping={"psx": "psx"}, preset={"multidisc": "flat"}, protected=[])
    assert "psx/Game/Disc 1/Game.cue" in p.links
    assert not any("/saves/" in d for d in p.links)
    assert any("protected folder" in w for w in p.warnings)


def test_a_dot_rule_for_one_bios_file_puts_it_at_the_root(tmp_path):
    fw = {"id": 1, "file_name": "dc_boot.bin", "platform_slug": "dc", "md5_hash": ""}
    assert hp.bios_destination(fw, {"dc/dc_boot.bin": "."}) == "dc_boot.bin"
    assert hp.bios_destination(fw, {"dc": "dc", "dc/dc_boot.bin": "."}) == "dc_boot.bin"


def test_a_mapping_with_a_broken_row_is_refused_with_its_line(tmp_path):
    problems = validate_table("roms-custom", "# comment\ngba\tgba\ngba gba\n")
    assert problems and problems[0].startswith("line 3:")
    assert not validate_table("roms-custom", "# only comments\n")
    assert any("only works in a BIOS table" in p for p in validate_table("roms-x", "n64\t.\n"))
    assert not validate_table("bios-x", "psx\t.\nn64\t-\n")
    store = MappingStore(tmp_path)
    assert store.save("roms-custom", "gba gba\n")["ok"] is False


def test_the_mappings_list_survives_a_table_deleted_meanwhile(tmp_path, monkeypatch):
    store = MappingStore(tmp_path)
    store.save("roms-custom", "gba\tgba\n")
    real = store.read

    def gone(name):
        if name == "roms-custom":
            raise FileNotFoundError(name)
        return real(name)

    monkeypatch.setattr(store, "read", gone)
    names = [t["name"] for t in store.list()]
    assert "roms-custom" not in names and names


def test_each_mapping_write_uses_its_own_temp_file(tmp_path, monkeypatch):
    from romarr import handheld_profiles
    seen = []
    real = handheld_profiles.os.replace
    monkeypatch.setattr(handheld_profiles.os, "replace",
                        lambda a, b: seen.append(str(a)) or real(a, b))
    store = MappingStore(tmp_path)
    store.save("roms-a", "gba\tgba\n")
    store.save("roms-a", "gba\tGBA\n")
    assert len(set(seen)) == len(seen) and store.table("roms-a") == {"gba": "GBA"}
    assert not list((tmp_path / "mappings").glob("*.tmp"))


def test_a_playlist_never_names_a_disc_in_a_protected_folder(tmp_path):
    root = tmp_path / "lib"
    game = root / "roms" / "psx" / "Game"
    game.mkdir(parents=True)
    for n in (1, 2):
        (game / f"Game (Disc {n}).chd").write_text(str(n))
    roms = [rom(1, "psx", "roms/psx", "Game", has_multiple_files=True)]
    p = hp.plan_roms(roms, [], library_root=root, target=tmp_path / "out" / "Dev",
                     mapping={"psx": "psx"}, preset={"multidisc": "m3u-root", "disc_dir": "media"},
                     protected=[])
    assert any("cannot hold discs" in w for w in p.warnings)
    assert "psx/Game.m3u" in p.texts and all("/.discs/" in d for d in p.links)


def test_a_cancel_during_the_last_writes_is_not_a_complete_build(library, tmp_path, monkeypatch):
    import threading
    target = tmp_path / "out" / "Dev"
    stop = threading.Event()
    real = hp.write_inventory
    monkeypatch.setattr(hp, "write_inventory", lambda *a: (stop.set(), real(*a))[1])
    result = hp.apply_roms(plan(library, tmp_path), cancel=stop)
    assert result["cancelled"] and not result["complete"]
    assert not (target / hp.BUILT_MARKER).exists()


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
    # The copy fallback is built in the projection's own staging folder and
    # published atomically, exactly like a hardlink: nothing is left behind.
    assert not list((out / hp.STAGE_DIR).iterdir())
    assert (out / hp.BUILT_MARKER).is_file() and result["complete"]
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
