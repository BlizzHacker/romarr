"""Offline Steam VDF merge preserves unknown data and never alters originals."""
from __future__ import annotations

import json
import struct
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest

from romarr.portable_exports import render
from scripts import steam_shortcuts as vdf

ROOT = Path(__file__).resolve().parents[1]
EMPTY = b"\0shortcuts\0\x08\x08"
CORE = "/home/deck/cores/snes9x_libretro.so"
ROM = "/home/deck/ROMs/A & B (USA).sfc"


def source(profile="flatpak"):
    return {"version": 1, "profile": profile, "core": CORE,
            "entries": [{"name": "Fixture cartridge", "rom": ROM}]}


def field(kind, name, data):
    return bytes([kind]) + name + b"\0" + data


def existing(key=b"4", appid=0xA134CDEF):
    # Fixed-width unknown types, UTF-16, byte-valued legacy string, and nested
    # metadata. None may be decoded and reserialized by the merge.
    return field(0, key, (
        field(2, b"appid", struct.pack("<I", appid))
        + field(1, b"AppName", b"Existing\xff\0")
        + field(1, b"Exe", b'"/home/deck/existing"\0')
        + field(1, b"LaunchOptions", b"--unrelated\0")
        + field(3, b"future-Float", struct.pack("<f", 1.25))
        + field(4, b"future-Pointer", b"\x02\x01\0\0")
        + field(5, b"FutureWide", "futura \u03a9".encode("utf-16") + b"\0\0")
        + field(6, b"FutureColor", b"\x0b\x7f\xfe\xff")
        + field(7, b"FutureUINT64", struct.pack("<Q", 2**56 + 7))
        + field(10, b"FutureINT64", struct.pack("<q", -999))
        + field(0, b"UnknownTags", field(1, b"0", b"keep\0") + b"\x08")
        + b"\x08"
    ))


def wrap(*entries):
    return (field(1, b"TopFuture", b"keep top\0") +
            field(0, b"shortcuts", b"".join(entries) + b"\x08") +
            field(1, b"TailFuture", b"keep tail\0") + b"\x08")


def test_exact_existing_bytes_and_unknown_fields_survive_idempotent_merge():
    original = wrap(existing())
    container, next_index, original_ids, _ = vdf.inspect_vdf(original)
    merged, summary = vdf.merge(original, source())
    assert summary["added"] == ["Fixture cartridge"] and not summary["already_present"]
    result, following, ids, _ = vdf.inspect_vdf(merged)
    assert next_index == 5 and following == 6 and original_ids < ids
    assert merged[:container.end] == original[:container.end]
    assert merged[result.end:] == original[container.end:]
    assert existing() in merged
    added = result.fields[b"5"].value.fields
    assert added[b"exe"].value == b'"/usr/bin/flatpak"'
    assert added[b"launchoptions"].value.decode() == f'run org.libretro.RetroArch -L "{CORE}" "{ROM}"'
    assert struct.unpack("<I", added[b"appid"].value)[0] >= 2**31
    twice, next_summary = vdf.merge(merged, source())
    assert twice == merged and next_summary["already_present"] == ["Fixture cartridge"]


@pytest.mark.parametrize("bad", [
    b"", EMPTY[:-1], EMPTY + b"x",
    wrap(existing(b"4"), existing(b"4", 0xFFFF0000)),
    wrap(existing(b"4"), existing(b"5")),  # duplicate persisted AppID
    wrap(existing(b"4"), existing(b"5", 0xFFFF0000)),  # duplicate identity
    wrap(existing(b"0004")),
    field(0, b"shortcuts", field(1, b"0", b"bad\0") + b"\x08\x08"),
    field(9, b"unknown type", b"ignored\x08"),
    field(0, b"Shortcuts", b"\x08") + field(0, b"shortcuts", b"\x08\x08"),
])
def test_invalid_existing_vdf_is_rejected(bad):
    with pytest.raises(ValueError):
        vdf.merge(bad, source())


@pytest.mark.parametrize("bad_path", [
    "https://wrong.example/game.sfc", "-option", "/roms/../file.sfc", "/roms/foo%command%.sfc",
    "/roms/$(run).sfc", "/roms/" + chr(96) + "tick.sfc", "/roms/line\nbreak.sfc",
    '/roms/quote".sfc',
])
def test_bad_deck_path_cannot_create_shell_or_field_code_options(bad_path):
    manifest = source()
    manifest["entries"][0]["rom"] = bad_path
    with pytest.raises(ValueError):
        vdf.merge(EMPTY, manifest)


def test_manifest_duplicates_and_unexpected_commands_fail_closed():
    manifest = source()
    manifest["entries"].append({"name": "Same file with different label", "rom": ROM})
    with pytest.raises(ValueError, match="Duplicate shortcut"):
        vdf.merge(EMPTY, manifest)
    manifest = source()
    manifest["entries"][0]["exe"] = "/bin/sh"
    with pytest.raises(ValueError, match="Malformed ROMarr Deck entry"):
        vdf.merge(EMPTY, manifest)


def test_real_export_and_cli_keep_normal_and_symbolic_original_paths_untouched(tmp_path):
    output_zip = tmp_path / "deck.zip"
    output_zip.write_bytes(render([{"title": "Fixture cartridge", "path": ROM}],
                                  "steam-deck", "snes", core_path=CORE, steam="native").data)
    real_name = tmp_path / "shortcuts.vdf"
    original = wrap(existing())
    real_name.write_bytes(original)
    output = tmp_path / "preview.merged.vdf"
    def run(*extra):
        return subprocess.run([sys.executable, str(ROOT/"scripts/steam_shortcuts.py"),
                               str(real_name), str(output_zip), *map(str, extra)],
                              capture_output=True, text=True, timeout=5)
    preview = run()
    assert preview.returncode == 0 and not output.exists()
    assert json.loads(preview.stdout)["added"] == ["Fixture cartridge"]
    made = run("--output", output)
    assert made.returncode == 0
    assert json.loads(made.stdout) == json.loads(preview.stdout)
    merged = output.read_bytes()
    node, _, _, _ = vdf.inspect_vdf(merged)
    assert node.fields[b"5"].value.fields[b"exe"].value == b'"/usr/bin/retroarch"'
    assert run("--output", output).returncode == 1
    assert output.read_bytes() == merged
    assert run("--output", real_name).returncode == 1
    alias = tmp_path / "alias.merged.vdf"
    try:
        alias.symlink_to(real_name)
    except OSError:
        pytest.skip("symlinks not supported here")
    assert run("--output", alias).returncode == 1
    assert real_name.read_bytes() == original


def test_manifest_duplicate_members_and_json_keys_are_refused(tmp_path):
    archive = tmp_path / "malformed.zip"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr(vdf.MANIFEST, '{"version":1,"version":2}')
    with pytest.raises(ValueError, match="Duplicate field"):
        vdf.read_manifest(archive)
    with ZipFile(archive, "w") as bundle:
        bundle.writestr(vdf.MANIFEST, "{}")
        with pytest.warns(UserWarning, match="Duplicate name"):
            bundle.writestr(vdf.MANIFEST, "{}")
    with pytest.raises(ValueError, match="duplicate members"):
        vdf.read_manifest(archive)


def test_offline_id_collision_is_refused_without_renumbering_existing_ids():
    first, _ = vdf.merge(EMPTY, source())
    _, _, ids, _ = vdf.inspect_vdf(first)
    collision, = ids
    original = wrap(existing(appid=collision))
    with pytest.raises(ValueError, match="ID collides"):
        vdf.merge(original, source())
    _, _, untouched, _ = vdf.inspect_vdf(original)
    assert untouched == {collision}
