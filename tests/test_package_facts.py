"""What packages say about themselves, and what a library holds of a game."""
from __future__ import annotations

import os
import struct
import tarfile
import tracemalloc
import zipfile

import pytest

from tests._packages import nsp, ps4_pkg, write
from romarr import package_facts as pf
from romarr import switch_attach, update_retention
from romarr.game_packages import BASE, DLC, UPDATE, real_name
from romarr.import_intent import preview_import
from romarr.library import _source_for, import_rom
from romarr.platforms import by_slug
from romarr.romm_bundle import route_selection
from romarr.selection import pick_rom_set
from romarr.store import title_key

BASE_ID, UPDATE_ID, DLC_ID = "0100abcd12340000", "0100abcd12340800", "0100abcd12341001"
OTHER_UPDATE = "0100ffff00000800"


def facts(path, slug="switch"):
    found = pf.of_file(path, slug)
    return found.family, found.role, found.version.key if found.version else ""


def test_nsp_facts_come_from_the_ticket_and_the_metadata(tmp_path):
    full = write(tmp_path / "a.nsp", nsp(UPDATE_ID, 131072))
    assert facts(full) == (BASE_ID, UPDATE, "title:131072")
    assert facts(write(tmp_path / "b.nsp", nsp(UPDATE_ID))) == (BASE_ID, UPDATE, "")
    assert facts(write(tmp_path / "c.nsz", nsp(DLC_ID, 0, ticket=False))) == (BASE_ID, DLC, "title:0")
    assert facts(write(tmp_path / "d.nsp", nsp(BASE_ID, 0))) == (BASE_ID, BASE, "title:0")
    assert facts(write(tmp_path / "e.nsp.hdf", nsp(UPDATE_ID, 131072)))[1] == UPDATE


@pytest.mark.parametrize("data", [
    b"", b"PFS0", b"RDSK" + b"\0" * 200, nsp(UPDATE_ID, 131072)[:60],
    nsp(UPDATE_ID, 131072)[:-20],                                   # an incomplete copy
    nsp(UPDATE_ID, 65536, extra=[(f"{BASE_ID}{'0' * 16}.tik", b"t")]),   # two titles in one
    nsp(UPDATE_ID, 65536, extra=[("b.cnmt.nca", b""), ("c.cnmt.nca", b"")]),   # with one ticket
])
def test_a_damaged_or_mixed_package_states_nothing(tmp_path, data):
    assert pf.of_file(write(tmp_path / "x.nsp", data), "switch") == pf.NOTHING


def test_ps4_facts_come_from_the_header_and_param_sfo(tmp_path):
    assert facts(write(tmp_path / "a.pkg", ps4_pkg("CUSA00001", "01.05")), "ps4") == (
        "CUSA00001", UPDATE, "dotted:01.05")
    assert facts(write(tmp_path / "b.pkg", ps4_pkg("CUSA00001", "junk")), "ps4") == (
        "CUSA00001", UPDATE, "")
    cut = write(tmp_path / "c.pkg", ps4_pkg("CUSA00001", "01.05")[:0x110])
    assert facts(cut, "ps4") == ("CUSA00001", UPDATE, "")
    assert pf.of_file(cut, "switch") == pf.NOTHING


def test_links_are_not_followed(tmp_path):
    target = write(tmp_path / "a.nsp", nsp(UPDATE_ID, 131072))
    try:
        os.symlink(target, tmp_path / "link.nsp")
    except OSError:
        pytest.skip("no symlinks here")
    assert pf.of_file(tmp_path / "link.nsp", "switch") == pf.NOTHING


def test_only_a_file_of_its_own_is_opened(tmp_path):
    """Reading a member of an archive would mean unpacking it."""
    write(tmp_path / "dl" / "a.nsp", nsp(UPDATE_ID, 131072))
    with zipfile.ZipFile(tmp_path / "dl" / "b.zip", "w") as out:
        out.writestr("b.nsp", nsp(UPDATE_ID, 131072))
    with tarfile.open(tmp_path / "dl" / "c.tar", "w") as out:
        out.add(tmp_path / "dl" / "a.nsp", "c.nsp")
    source = _source_for(tmp_path / "dl", by_slug("switch"))
    try:
        stated = {name: pf.of_member(source, name, "switch").role for name in source.names()}
    finally:
        source.close()
    assert stated == {"a.nsp": UPDATE, "b.zip/b.nsp": "", "c.tar/c.nsp": ""}


@pytest.mark.parametrize("name", ["G.tar", "G.zip"])
def test_a_package_in_an_archive_still_gets_its_preview(tmp_path, name):
    """A reader without `loose_path` used to stop every import behind it."""
    write(tmp_path / "G.nsp", nsp(UPDATE_ID, 131072))
    if name.endswith("tar"):
        with tarfile.open(tmp_path / name, "w") as out:
            out.add(tmp_path / "G.nsp", "G.nsp")
    else:
        with zipfile.ZipFile(tmp_path / name, "w") as out:
            out.write(tmp_path / "G.nsp", "G.nsp")
    preview = preview_import(tmp_path / name, by_slug("switch"), tmp_path / "lib")
    assert preview["requires_review"] and preview["items"][0]["version"] == ""


def test_a_table_no_package_has_is_not_read(tmp_path):
    """65,536 entries sharing one 1 MB name took 64 GB to list."""
    names = b"x" * (1024 * 1024 - 1) + b"\0"
    rows = struct.pack("<QQII", 0, 0, 0, 0) * 20_000
    bomb = write(tmp_path / "x.nsp", b"PFS0" + struct.pack("<III", 20_000, len(names), 0) + rows + names)
    tracemalloc.start()
    try:
        assert pf.of_file(bomb, "switch") == pf.NOTHING
        assert tracemalloc.get_traced_memory()[1] < 1_000_000
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("field,value", [(0, 2 ** 64 - 1), (8, 2 ** 40)])
def test_a_record_outside_the_file_is_not_read(tmp_path, field, value):
    data = bytearray(nsp(UPDATE_ID, 131072))
    at = 16 + 2 * 24 + field                  # the .cnmt.xml's offset or size
    data[at:at + 8] = value.to_bytes(8, "little")
    assert pf.of_file(write(tmp_path / "x.nsp", bytes(data)), "switch") == pf.NOTHING


def test_a_name_fills_in_only_what_the_package_left_out():
    inside = pf.PackageFacts(BASE_ID, UPDATE, None, UPDATE_ID)
    assert pf.with_name(inside, "sub/x_v131072.nsp.hdf", "switch").version.key == "title:131072"
    # The name is about another title, so its version is too.
    assert pf.with_name(inside, f"x [{OTHER_UPDATE}][v131072].nsp", "switch") == inside


# -- the library -----------------------------------------------------------

def holdings(root, game="Space Hunter", slug="switch", family=""):
    found = pf.library_holdings(root, by_slug(slug), lambda n: title_key(n) == title_key(game),
                                game, family)
    return found.bases, {f: sorted(v.key for v in vs) for f, vs in found.updates.items()}


def test_a_game_folder_is_read_whatever_its_updates_are_called(tmp_path):
    game = tmp_path / f"Space Hunter [{BASE_ID}]"
    write(game / f"Space Hunter [{BASE_ID}][v0].nsp", b"x")
    write(game / "update" / "Space Hunter Update v131072.nsp", nsp(UPDATE_ID))
    write(game / "update" / "x_v65536.nsp", b"unreadable, but filed with one base")
    write(game / "update" / "Space Hunter Update v2.0.2.nsp", nsp(UPDATE_ID, 196608))
    write(game / "dlc" / f"DLC [{DLC_ID}][v262144].nsp", b"x")
    write(tmp_path / "Space Hunter 2" / "update" / "x_v999.nsp", nsp(OTHER_UPDATE, 655360))
    assert holdings(tmp_path) == (
        {BASE_ID}, {BASE_ID: ["title:131072", "title:196608", "title:65536"]})


def test_a_flat_folder_is_read_by_name(tmp_path):
    write(tmp_path / f"Space Hunter [{BASE_ID}][v0].nsp", b"x")
    write(tmp_path / f"Space Hunter Update [{UPDATE_ID}][v65536].nsp", b"x")
    write(tmp_path / f"Mega Man X [{OTHER_UPDATE}][v655360].nsp", b"x")
    assert holdings(tmp_path) == ({BASE_ID}, {BASE_ID: ["title:65536"]})


def test_a_game_filed_under_another_name_is_found_by_its_title_id(tmp_path):
    game = tmp_path / "Space Hunter Plus"
    write(game / f"Space Hunter Plus [{BASE_ID}][v0].nsp", b"x")
    write(game / "update" / f"u [{UPDATE_ID}][v65536].nsp", b"x")
    assert holdings(tmp_path) == (set(), {})
    assert holdings(tmp_path, family=BASE_ID) == ({BASE_ID}, {BASE_ID: ["title:65536"]})


def test_another_copy_is_found_beside_the_one_of_that_name(tmp_path):
    write(tmp_path / f"Space Hunter [{BASE_ID}]" / f"a [{BASE_ID}][v0].nsp", b"x")
    write(tmp_path / "Uchuu Hunter" / "a [0100ffff00000000][v0].nsp", b"x")
    assert holdings(tmp_path)[0] == {BASE_ID}
    assert holdings(tmp_path, family="0100ffff00000000")[0] == {BASE_ID, "0100ffff00000000"}


def test_a_copy_that_names_no_id_is_kept_apart(tmp_path):
    game = tmp_path / "Space Hunter"
    write(game / "Space Hunter.xci", b"x")
    write(game / "update" / f"u [{UPDATE_ID}][v65536].nsp", b"x")
    assert holdings(tmp_path) == ({""}, {BASE_ID: ["title:65536"]})


def test_a_missing_platform_folder_holds_nothing(tmp_path):
    assert holdings(tmp_path / "none") == (set(), {})


# -- keeping only the newest -----------------------------------------------

def test_retention_sees_the_title_id_that_a_name_leaves_out(tmp_path):
    """Two copies used to stay: only one of the names states its title ID."""
    folder = tmp_path / "update"
    old = write(folder / f"Space Hunter [{UPDATE_ID}][v65536].nsp", nsp(UPDATE_ID))
    write(folder / "x_v131072.nsp", nsp(UPDATE_ID))
    assert update_retention.superseded(folder, 1, "switch") == [old]


def test_retention_never_compares_different_numberings(tmp_path):
    """A title version's 131072 used to make "1.0.3" look older and go."""
    folder = tmp_path / "update"
    write(folder / "Space Hunter Update 1.0.3.nsp", b"x")
    write(folder / "x_v131072.nsp", b"x")
    assert update_retention.superseded(folder, 1, "switch") == []


def test_retention_skips_a_file_whose_name_is_about_another_title(tmp_path):
    folder = tmp_path / "update"
    write(folder / f"Space Hunter [{UPDATE_ID}][v131072].nsp", b"x")
    write(folder / f"Space Hunter [{UPDATE_ID}].nsp", nsp(OTHER_UPDATE, 262144))
    assert update_retention.superseded(folder, 1, "switch") == []


def test_retention_does_not_mix_games_in_a_shared_folder(tmp_path):
    write(tmp_path / "Mega Man X Update v1.0.1.xci", b"x")
    write(tmp_path / "Space Hunter Update v1.0.3.xci", b"x")
    assert update_retention.superseded(tmp_path, 1, "switch") == []


def test_retention_tells_ps4_games_apart_by_their_packages(tmp_path):
    folder = tmp_path / "update"
    write(folder / "Mega Man X Patch v1.02.pkg", ps4_pkg("CUSA00002", "01.02"))
    old = write(folder / "Space Hunter Patch v1.08.pkg", ps4_pkg("CUSA00001", "01.08"))
    write(folder / "Space Hunter Patch v1.09.pkg", ps4_pkg("CUSA00001", "01.09"))
    assert update_retention.superseded(folder, 1, "ps4") == [old]


def test_retention_believes_the_package_over_a_name_it_had_to_open(tmp_path):
    """"v1.5" is 01.50 inside, which is newer than 01.49."""
    folder = tmp_path / "update"
    write(folder / "Space Hunter Patch v1.5.pkg", ps4_pkg("CUSA00001", "01.50"))
    old = write(folder / "sh-149.pkg", ps4_pkg("CUSA00001", "01.49"))
    write(folder / "sh-151.pkg", ps4_pkg("CUSA00001", "01.51"))
    assert update_retention.superseded(folder, 2, "ps4") == [old]


def test_retention_leaves_dlc_in_the_wrong_folder_alone(tmp_path):
    folder = tmp_path / "update"
    write(folder / f"Space Hunter [{UPDATE_ID}][v131072].nsp", b"x")
    write(folder / "Season Pass.nsp", nsp(DLC_ID, 65536))
    assert update_retention.superseded(folder, 1, "switch") == []


# -- hidden extensions -----------------------------------------------------

@pytest.mark.parametrize("name,real", [
    ("x_v131072.nsp.hdf", "x_v131072.nsp"), ("X.NSZ.HDF", "X.NSZ"),
    ("Workbench.hdf", "Workbench.hdf"), ("x.nsp.hdf.txt", "x.nsp.hdf.txt"),
])
def test_real_name(name, real):
    assert real_name(name) == real


def test_a_disguised_package_is_imported_under_its_real_name(tmp_path):
    write(tmp_path / "dl" / "sub" / "x_v131072.nsp.hdf", nsp(UPDATE_ID, 131072))
    write(tmp_path / "dl" / "x.nfo", b"notes")
    write(tmp_path / "lib" / "switch" / "Space Hunter" / f"Space Hunter [{BASE_ID}].nsp", b"x")
    outcome, = import_rom(tmp_path / "dl", by_slug("switch"), tmp_path / "lib",
                          package_folders=True, game_title="Space Hunter")
    assert outcome.ok, outcome.reason
    assert outcome.destination == (tmp_path / "lib" / "switch" / "Space Hunter" / "update"
                                   / "x_v131072.nsp")


def test_a_reviewed_package_is_imported_under_its_real_name(tmp_path):
    write(tmp_path / "dl" / "x.nsp.hdf", b"no table to read")
    outcome, = import_rom(tmp_path / "dl", by_slug("switch"), tmp_path / "lib", package_folders=True,
                          game_title="Space Hunter", package_roles={"x.nsp.hdf": UPDATE})
    assert outcome.ok and outcome.destination.parts[-3:] == ("Space Hunter", "update", "x.nsp")


def test_a_package_and_its_disguised_copy_are_one(tmp_path):
    write(tmp_path / "dl" / "x.nsp", nsp(UPDATE_ID, 131072))
    write(tmp_path / "dl" / "x.nsp.hdf", nsp(UPDATE_ID, 131072))
    assert pick_rom_set(["x.nsp.hdf", "x.nsp"], by_slug("switch")).primary == "x.nsp"
    assert pick_rom_set(["x.nsp.hdf"], by_slug("switch")).primary == "x.nsp.hdf"
    outcome, = import_rom(tmp_path / "dl", by_slug("switch"), tmp_path / "lib")
    assert outcome.ok and outcome.destination.name == "x.nsp"


# -- what the package says decides where it goes ----------------------------

def preview(tmp_path, name, data, **kw):
    write(tmp_path / "dl" / name, data)
    return preview_import(tmp_path / "dl", by_slug("switch"), tmp_path / "lib", **kw)


@pytest.mark.parametrize("suffix", [".nsp", ".nsz", ".nsp.hdf"])
def test_a_nameless_update_joins_its_game(tmp_path, suffix):
    base = write(tmp_path / "lib" / "switch" / "Space Hunter" / f"g [{BASE_ID}][v0].nsp", b"x")
    shown = preview(tmp_path, "x_v131072" + suffix, nsp(UPDATE_ID), switch_extras=True)
    item, = shown["items"]
    assert (item["role"], item["family"], item["version"]) == (UPDATE, BASE_ID, "title:131072")
    assert not shown["requires_review"]
    outcome, = import_rom(tmp_path / "dl", by_slug("switch"), tmp_path / "lib", switch_extras=True)
    assert outcome.ok and str(outcome.destination) == item["destination"]
    assert outcome.destination.parent == base.parent / "update"


@pytest.mark.parametrize("name,data", [
    (f"x [{OTHER_UPDATE}][v131072].nsp", nsp(UPDATE_ID, 131072)),      # another game
    (f"x [{BASE_ID}][v0].nsp", nsp(UPDATE_ID, 131072)),                # another part
    (f"x [{OTHER_UPDATE}][v131072].nsz", nsp(UPDATE_ID, 131072)),
])
def test_a_name_that_contradicts_the_package_goes_to_review(tmp_path, name, data):
    assert preview(tmp_path, name, data)["requires_review"]


def test_the_library_is_scanned_once_for_a_pack(tmp_path, monkeypatch):
    write(tmp_path / "lib" / "switch" / "Space Hunter" / f"g [{BASE_ID}][v0].nsp", b"x")
    for number in range(1, 5):
        write(tmp_path / "dl" / f"d{number}.nsp", nsp(f"0100abcd1234100{number}", 0))
    scans = []
    real = switch_attach.scan_folder
    monkeypatch.setattr(switch_attach, "scan_folder", lambda *a, **kw: scans.append(a) or real(*a, **kw))
    outcomes = import_rom(tmp_path / "dl", by_slug("switch"), tmp_path / "lib", switch_extras=True)
    assert len(outcomes) == 4 and all(o.destination.parent.name == "dlc" for o in outcomes)
    assert len(scans) == 1


def test_updates_for_two_games_go_to_review(tmp_path):
    write(tmp_path / "dl" / "b.nsp", nsp(OTHER_UPDATE, 65536))
    shown = preview(tmp_path, "a.nsp", nsp(UPDATE_ID, 65536))
    assert shown["requires_review"] and {i["role"] for i in shown["items"]} == {"unknown"}


def test_a_reviewed_romm_bundle_uses_the_real_name():
    shown = {"romm_routing": True, "platform_root": "/nowhere", "existing_games": [{"name": "Space Hunter"}]}
    routes = route_selection(shown, {"existing_game": "Space Hunter", "choices": [
        {"primary": "sub/x_v131072.nsp.hdf", "role": "update"}]})
    assert routes == {"sub/x_v131072.nsp.hdf": "Space Hunter/update/x_v131072.nsp"}
