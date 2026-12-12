"""Raw program-shaped fixtures, real patch checksums, and HTTP publishing."""
from __future__ import annotations

import base64
import hashlib
import threading
import zlib
from http.server import ThreadingHTTPServer

import pytest
import requests

from romarr.app import ROMarr, make_handler
from romarr import rom_patches as rp
from romarr.libraries import FolderConfig, FolderLibrary, Game
from romarr.store import Store


def number(value: int) -> bytes:
    result = bytearray()
    while value >= 128:
        result.append(value % 128)
        value = value // 128 - 1
    result.append(value + 128)
    return bytes(result)


def checksummed(blob, source, target):
    for payload in (source, target):
        blob += zlib.crc32(payload).to_bytes(4, "little")
    return blob + zlib.crc32(blob).to_bytes(4, "little")


def ups(source, target):
    encoded = b"UPS1" + number(len(source)) + number(len(target))
    width = max(len(source), len(target))
    xor = bytes(a ^ b for a, b in zip(source.ljust(width, b"\0"),
                                      target.ljust(width, b"\0")))
    last = 0
    pos = 0
    while pos < width:
        if not xor[pos]:
            pos += 1
            continue
        start = pos
        while pos < width and xor[pos]:
            pos += 1
        encoded += number(start - last) + xor[start:pos] + b"\0"
        last = pos + 1
    return checksummed(encoded, source, target)


BASE = b"NES\x1a" + bytes(12) + b"ORIGINAL GAME\0" + bytes(range(256)) * 4
SHA = hashlib.sha256(BASE).hexdigest()
IPS = (b"PATCH" + (16).to_bytes(3, "big") + b"\0\x0b" + b"TRANSLATION"
       + (40).to_bytes(3, "big") + b"\0\0\0\x05!" + b"EOF")
TARGET_IPS = BASE[:16] + b"TRANSLATION" + BASE[27:40] + b"!!!!!" + BASE[45:]


def bps_commands(source, output, data, meta=b""):
    prefix = b"BPS1" + number(len(source)) + number(len(output)) + number(len(meta)) + meta
    return checksummed(prefix + data, source, output)


def command(kind, length):
    return number(4 * (length - 1) + kind)


def test_ips_literal_rle_and_truncation_with_exact_hash():
    assert rp.apply(BASE, IPS, ".ips", SHA) == TARGET_IPS
    assert rp.apply(BASE, IPS + (120).to_bytes(3, "big"), ".ips", SHA) == TARGET_IPS[:120]
    with pytest.raises(rp.PatchError, match="no base checksum"):
        rp.apply(BASE, IPS, ".ips")
    with pytest.raises(rp.PatchError, match="SHA-256"):
        rp.apply(BASE[:-1] + b"?", IPS, ".ips", SHA)


def test_bps_all_four_modes_with_overlapping_copy_and_negative_delta():
    # Original header, translation text, two base fragments (one seek
    # backward), then a one-byte overlapping target repeat.
    literal = b"TRANSLATION\n"
    target = BASE[:16] + literal + BASE[18:22] + BASE[16:18] + b"!" * 4097
    stream = (command(0, 16) + command(1, len(literal)) + literal
              + command(2, 4) + number(18 << 1)
              + command(2, 2) + number(6 << 1 | 1)
              + command(1, 1) + b"!" + command(3, 4096)
              + number((16 + len(literal) + 6) << 1))
    patch = bps_commands(BASE, target, stream, meta=b"JP to EN")
    assert rp.apply(BASE, patch, ".bps") == target
    with pytest.raises(rp.PatchError, match="Wrong base"):
        rp.apply(BASE[:-1] + b"?", patch, ".bps")
    with pytest.raises(rp.PatchError, match="Patch checksum"):
        rp.apply(BASE, patch[:-1] + bytes([patch[-1] ^ 255]), ".bps")
    with pytest.raises(rp.PatchError, match="target checksum"):
        rp.apply(BASE, bps_commands(BASE, b"?" + target[1:], stream), ".bps")


@pytest.mark.parametrize("target", [
    BASE[:523] + b"Translated" + BASE[533:] + b"ROM expansion!",
    BASE[:301] + b"Translated" + BASE[311:522],
    BASE,
])
def test_ups_round_trip_sparse_changes_expansion_and_truncation(target):
    patch = ups(BASE, target)
    assert rp.apply(BASE, patch, ".ups") == target
    with pytest.raises(rp.PatchError, match="Wrong base"):
        rp.apply(BASE[:-1] + b"?", patch, ".ups")


def test_malformed_and_oversized_commands_fail_closed(monkeypatch):
    with pytest.raises(rp.PatchError, match="truncated"):
        rp.apply(BASE, IPS[:-3], ".ips", SHA)
    with pytest.raises(rp.PatchError, match="target copy"):
        rp.apply(BASE, bps_commands(BASE, b"abc", command(3, 3)+number(0)), ".bps")
    with pytest.raises(rp.PatchError, match="output size"):
        rp.apply(BASE, bps_commands(BASE, b"abc", command(0, 4)), ".bps")
    monkeypatch.setattr(rp, "MAX_ROM", 1100)
    with pytest.raises(rp.PatchError, match="size limit"):
        rp.apply(BASE, ups(BASE, BASE + b"extra" * 30), ".ups")


@pytest.fixture
def configured(tmp_path):
    root = tmp_path / "roms"
    root.mkdir()
    original = root / "Base.nes"
    original.write_bytes(BASE)
    state = tmp_path / "state.json"
    service = ROMarr({"ROMARR_DATA": str(state), "ROMARR_API_KEY": "patch-test-only"})
    config = {"id": "folder1", "name": "ROMs", "path": str(root)}
    service.game_libraries = [(config, FolderLibrary(FolderConfig(root=str(root))))]
    service._library_cache = ([Game(str(original), "Base", platform="nes", library_id="folder1",
                                    source="ROMs", local_path=str(original), file_name=original.name)],
                              0, "")
    return service, original, state


def test_patch_api_upload_sidecar_hashes_history_and_exclusive_output(configured):
    service, original, state = configured
    payload = {"id": str(original), "library_id": "folder1", "filename": "English.ips",
               "data": base64.b64encode(IPS).decode(), "base_sha256": SHA}
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service)) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with requests.Session() as session:
                session.headers["X-Api-Key"] = "patch-test-only"
                fail = session.post(base + "/api/v1/game/patch",
                                    json={**payload, "base_sha256": "0"*64}, timeout=5)
                assert fail.status_code == 400
                assert list(original.parent.iterdir()) == [original]
                ok = session.post(base + "/api/v1/game/patch", json=payload, timeout=5)
                assert ok.status_code == 200, ok.text
                assert ok.json()["warning"] == ""
                assert original.with_name("Base [English].nes").read_bytes() == TARGET_IPS
                assert original.read_bytes() == BASE
                again = session.post(base + "/api/v1/game/patch", json=payload, timeout=5)
                assert again.status_code == 409
                original.with_name("Hack.ups").write_bytes(ups(BASE, TARGET_IPS))
                del payload["data"]
                sidecar = session.post(base + "/api/v1/game/patch", json={
                    **payload, "filename": "Hack.ups", "beside": True,
                }, timeout=5)
                assert sidecar.status_code == 200, sidecar.text
                detail = session.get(base + "/api/v1/game/detail", params={
                    "platform":"nes", "id":str(original), "library_id":"folder1",
                }, timeout=5).json()
                assert detail["patchable"] is True
                assert [v["filename"] for v in detail["patch_variants"]] == [
                    "Base [Hack].nes", "Base [English].nes",
                ]
                denied = requests.post(base + "/api/v1/game/patch", json=payload, timeout=5)
                assert denied.status_code == 401
        finally:
            server.shutdown()
    events = Store(state).history(10, "patched")
    assert len(events) == 2
    assert events[1]["patch"]["base_sha256"] == SHA
    assert events[1]["patch"]["patch_sha256"] == hashlib.sha256(IPS).hexdigest()
    assert events[1]["patch"]["output_sha256"] == hashlib.sha256(TARGET_IPS).hexdigest()
    assert "Base SHA-256" in events[1]["detail"]


def test_path_controls_refuse_traversal_symlinks_and_non_folder_games(configured):
    service, original, state = configured
    outside = state.parent / "outside.ips"
    outside.write_bytes(IPS)
    sidecar = original.with_name("sidecar.ips")
    try:
        sidecar.symlink_to(outside)
    except OSError:
        pytest.skip("test host cannot create symlinks")
    body = {"id": str(original), "library_id": "folder1", "beside": True, "base_sha256": SHA}
    with pytest.raises(rp.PatchError, match="filename"):
        service.patch_game({**body, "filename": "../outside.ips"})
    with pytest.raises(rp.PatchError, match="symlink"):
        service.patch_game({**body, "filename": "sidecar.ips"})
    with pytest.raises(rp.PatchError, match="identify"):
        service.patch_game({**body, "id": str(outside), "filename": "plain.ips"})
    outside_rom = state.parent / "Other.nes"
    outside_rom.write_bytes(BASE)
    with pytest.raises(rp.PatchError, match="outside"):
        rp.base_path(str(outside_rom), original.parent)
    assert original.read_bytes() == BASE
    assert not list(original.parent.glob("*[*"))
