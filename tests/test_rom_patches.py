"""Raw program-shaped fixtures, real patch checksums, and HTTP publishing."""
from __future__ import annotations

import base64
import hashlib
import os
import stat
import subprocess
import sys
import threading
import zlib
from http.server import ThreadingHTTPServer

import pytest
import requests

from romarr.app import ROMarr, make_handler
from romarr import rom_patches as rp
from romarr import retroachievements as ra
from romarr.libraries import FolderConfig, FolderLibrary, Game
from romarr.store import Store

def windows_junction(link, target):
    # Use CPython's native directory junction helper without starting PowerShell.
    # Keep the subprocess bounded; paths are arguments, not executable syntax.
    subprocess.run([sys.executable, "-I", "-S", "-c",
                    "import _winapi, sys; _winapi.CreateJunction(sys.argv[1], sys.argv[2])",
                    str(target), str(link)],
                   capture_output=True, check=True, timeout=10)
    assert os.lstat(link).st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT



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
SNES_BASE = bytes(range(256)) * 32
SNES_TARGET = SNES_BASE[:100] + b"ENGLISH" + SNES_BASE[107:]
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
                assert detail["patch_retroachievements_hash"] is True, "NES is hashed"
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


@pytest.fixture
def snes_game(tmp_path):
    """One loose SNES ROM in a folder library, as the patch form sees it."""
    root = tmp_path / "roms"
    root.mkdir()
    original = root / "Base.sfc"
    original.write_bytes(SNES_BASE)
    state = tmp_path / "state.json"
    service = ROMarr({"ROMARR_DATA": str(state), "ROMARR_API_KEY": "patch-test-only"})
    config = {"id": "folder1", "name": "ROMs", "path": str(root)}
    service.game_libraries = [(config, FolderLibrary(FolderConfig(root=str(root))))]
    service._library_cache = ([Game(str(original), "Base", platform="snes", library_id="folder1",
                                    source="ROMs", local_path=str(original), file_name=original.name)],
                              0, "")
    body = {"id": str(original), "library_id": "folder1", "filename": "English.ups",
            "data": base64.b64encode(ups(SNES_BASE, SNES_TARGET)).decode()}
    return service, original, state, body


def test_expected_retroachievements_hash_gates_the_patched_output(snes_game):
    service, original, state, body = snes_game
    wanted = hashlib.md5(SNES_TARGET, usedforsecurity=False).hexdigest()
    with pytest.raises(rp.PatchError, match="32 hexadecimal"):
        service.patch_game({**body, "expected_retroachievements_hash": "not-a-hash"})
    with pytest.raises(rp.PatchError, match=wanted):
        service.patch_game({**body, "expected_retroachievements_hash": "0" * 32})
    assert list(original.parent.iterdir()) == [original]
    result = service.patch_game({**body, "expected_retroachievements_hash": "  " + wanted.upper()})
    assert result["variant"]["retroachievements_hash"] == wanted
    assert original.with_name("Base [English].sfc").read_bytes() == SNES_TARGET
    assert original.read_bytes() == SNES_BASE
    event = Store(state).history(10, "patched")[0]
    assert event["patch"]["retroachievements_hash"] == wanted
    assert f"RetroAchievements hash: {wanted}" in event["detail"]


def test_patched_output_records_its_hash_without_an_expectation(snes_game):
    service, original, state, body = snes_game
    detail = service.game_detail("snes", str(original), "", "", "folder1")
    assert detail["patchable"] is True and detail["patch_retroachievements_hash"] is True
    result = service.patch_game(body)
    assert result["variant"]["retroachievements_hash"] == hashlib.md5(
        SNES_TARGET, usedforsecurity=False).hexdigest()


def test_expected_retroachievements_hash_refuses_platforms_it_cannot_hash(configured, monkeypatch):
    service, original, state = configured
    from romarr import retroachievements as ra
    monkeypatch.setattr(ra, "CARTRIDGES", ra.CARTRIDGES - {"nes"})
    with pytest.raises(rp.PatchError, match="cannot compute a RetroAchievements hash"):
        service.patch_game({"id": str(original), "library_id": "folder1", "filename": "Hack.ups",
                            "data": base64.b64encode(ups(BASE, TARGET_IPS)).decode(),
                            "expected_retroachievements_hash": "0" * 32})
    assert list(original.parent.iterdir()) == [original]
    result = service.patch_game({"id": str(original), "library_id": "folder1", "filename": "Hack.ups",
                                 "data": base64.b64encode(ups(BASE, TARGET_IPS)).decode()})
    assert "retroachievements_hash" not in result["variant"]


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


@pytest.fixture
def manual_patch_http(tmp_path):
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    library = tmp_path / "library"
    library.mkdir()
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"),
                  "ROMARR_API_KEY": "test-key", "LIBRARY_KIND": "folder",
                  "LIBRARY_PATH": str(library), "ROMARR_MANUAL_PATCH_ROOTS": str(incoming)})
    source = incoming / "Example.nes"
    source.write_bytes(BASE)
    svc.store.update_settings({"rescan_after_import": False})
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}/api/v1/manualimport"
    try:
        yield svc, base, source, library, {"X-Api-Key": "test-key"}
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize("suffix,patch,expected", [
    ("ips", IPS, SHA),
    ("ups", ups(BASE, TARGET_IPS), ""),
    ("bps", bps_commands(BASE, TARGET_IPS, command(1, len(TARGET_IPS)) + TARGET_IPS), ""),
])
def test_manual_patch_reviews_and_imports_copy(manual_patch_http, suffix, patch, expected):
    svc, api, src, lib, auth = manual_patch_http
    sidecar = src.with_suffix("." + suffix)
    sidecar.write_bytes(patch)
    body = {"path": str(src), "platform": "nes", "sidecar": sidecar.name,
            "expected_sha256": expected}
    assert requests.post(api + "/patch", json=body, timeout=3).status_code == 401
    scanned = requests.get(api, params={"path": str(src.parent)}, headers=auth, timeout=3).json()
    assert scanned["candidates"][0]["patch_sidecars"] == [sidecar.name]
    if suffix == "ips":
        no_checksum = requests.post(api + "/patch", json={**body, "expected_sha256": ""},
                                    headers=auth, timeout=3)
        assert no_checksum.status_code == 400 and "no base checksum" in no_checksum.json()["error"]

    no_review = requests.post(api + "/patch", json={**body, "confirm": True}, headers=auth, timeout=3)
    assert no_review.status_code == 400
    preview = requests.post(api + "/patch", json=body, headers=auth, timeout=3).json()
    assert preview["preview"]["output_sha256"] == hashlib.sha256(TARGET_IPS).hexdigest(), preview
    assert list(lib.rglob("*.nes")) == []
    confirmed = {**body, "confirm": True, "review": preview["review"]}
    result = requests.post(api + "/patch", json=confirmed, headers=auth, timeout=3)
    assert result.status_code == 200, result.text
    destination = lib / "nes" / "Translations" / f"Example [Patched {suffix.upper()}].nes"
    assert destination.read_bytes() == TARGET_IPS
    assert src.read_bytes() == BASE and sidecar.read_bytes() == patch
    assert any("manual patched import" in event.detail for event in svc.store.events)
    assert requests.post(api + "/patch", json=confirmed, headers=auth, timeout=3).status_code == 409
    assert destination.read_bytes() == TARGET_IPS


def test_manual_patch_refuses_changed_review_and_symlinks(manual_patch_http, tmp_path):
    _, api, src, lib, auth = manual_patch_http
    sidecar = src.with_suffix(".ups")
    sidecar.write_bytes(ups(BASE, TARGET_IPS))
    body = {"path": str(src), "platform": "nes", "sidecar": sidecar.name}

    def send(data):
        return requests.post(api + "/patch", json=data, headers=auth, timeout=3)

    preview = send(body).json()
    assert preview["ok"]
    sidecar.write_bytes(ups(BASE, BASE[:-1] + b"!"))
    rejected = send({**body, "confirm": True, "review": preview["review"]})
    assert rejected.status_code == 400
    assert "changed" in rejected.json()["error"]
    assert list(lib.rglob("*.nes")) == []

    outside = tmp_path / "outside"
    outside.mkdir()
    target_link = lib / "nes"
    if sys.platform == "win32":
        windows_junction(target_link, outside)
        assert target_link.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
    else:
        target_link.symlink_to(outside, target_is_directory=True)
    preview = send(body).json()
    assert send({**body, "confirm": True, "review": preview["review"]}).status_code == 400
    assert not list(outside.iterdir())
    untrusted = outside / sidecar.name
    sidecar.rename(untrusted)
    try:
        sidecar.symlink_to(untrusted)
    except OSError as exc:
        if sys.platform != "win32" or exc.winerror != 1314:
            raise
        # An unprivileged runner cannot create file symlinks. A real NTFS
        # reparse directory still proves the submitted source cannot escape.
        (outside / src.name).write_bytes(BASE)
        linked_source = src.parent / "linked-source"
        windows_junction(linked_source, outside)
        assert linked_source.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        assert send({**body, "path": str(linked_source / src.name)}).status_code == 400
    else:
        assert send(body).status_code == 400
    assert send({**body, "sidecar": "Other.ups"}).status_code == 400


@pytest.mark.skipif(sys.platform != "win32", reason="Windows directory identity binding")
@pytest.mark.parametrize("when", ["between_request", "after_scan"])
def test_manual_patch_bound_destination_rejects_stale_directory(manual_patch_http, monkeypatch, when):
    svc, api, src, lib, auth = manual_patch_http
    sidecar = src.with_suffix(".ups")
    sidecar.write_bytes(ups(BASE, TARGET_IPS))
    body = {"path": str(src), "platform": "nes", "sidecar": sidecar.name}

    def send(data):
        return requests.post(api + "/patch", json=data, headers=auth, timeout=3)

    receipt = send(body).json()
    assert receipt["ok"]
    old = lib.with_name("prior-library")
    # Model an ordinary operator replacing the synthetic configured folder.
    def replace_library():
        lib.rename(old)
        lib.mkdir()
        (lib / "keep.txt").write_text("replacement")

    if when == "between_request":
        replace_library()
    else:
        def checks_then_folder_rotation(*args):
            replace_library()
            return None
        monkeypatch.setattr(svc, "_virus_check", checks_then_folder_rotation)
    rejected = send({**body, "confirm": True, "review": receipt["review"]})
    assert rejected.status_code == 400
    assert "changed" in rejected.json()["error"]
    assert [p.name for p in lib.iterdir()] == ["keep.txt"]
    assert list(old.iterdir()) == []


def test_normal_manual_import_does_not_apply_sidecar(manual_patch_http):
    _, api, src, lib, auth = manual_patch_http
    src.with_suffix(".ips").write_bytes(IPS)
    normal = requests.post(api, json={"path": str(src), "platform": "nes"}, headers=auth, timeout=3)
    assert normal.json()["ok"], normal.text
    assert (lib / "nes" / src.name).read_bytes() == BASE
    assert not (lib / "nes" / "Translations").exists()


def test_manual_patch_is_off_by_default_and_scanner_can_refuse(manual_patch_http, monkeypatch):
    svc, api, src, lib, auth = manual_patch_http
    src.with_suffix(".ups").write_bytes(ups(BASE, TARGET_IPS))
    body = {"path": str(src), "platform": "nes", "sidecar": "Example.ups"}
    with monkeypatch.context() as patcher:
        patcher.delitem(svc._env, "ROMARR_MANUAL_PATCH_ROOTS")
        assert requests.post(api + "/patch", json=body, headers=auth, timeout=3).status_code == 400
    preview = requests.post(api + "/patch", json=body, headers=auth, timeout=3).json()
    monkeypatch.setattr(svc, "_virus_check", lambda *a, **k: {"reason": "Fixture scanner refused"})
    refused = requests.post(api + "/patch", json={**body, "confirm": True, "review": preview["review"]},
                            headers=auth, timeout=3)
    assert refused.status_code == 400 and "scanner refused" in refused.json()["error"]
    assert not list(lib.rglob("*.nes"))


SNES_OTHER = SNES_BASE[:100] + b"ESPANOL" + SNES_BASE[107:]
FETCH_URL = "https://github.com/RetroAchievements/RAPatches/raw/main/SNES/Translation/English/1-Base-English.zip"


@pytest.fixture
def fetching(snes_game, monkeypatch):
    service, original, state, body = snes_game
    service._ra_key = "operator-key"
    wanted = hashlib.md5(SNES_TARGET, usedforsecurity=False).hexdigest()
    looked_up, downloaded = [], []
    status = {"status": "available", "game_id": 1, "name": "Base (En).sfc", "url": FETCH_URL}
    patches = [("Base (Es).ups", ups(SNES_BASE, SNES_OTHER)), ("readme.bps", b"BPS1 not a patch"),
               ("Base (En).ups", ups(SNES_BASE, SNES_TARGET))]

    def patch_for(_self, platform, key, digest):
        looked_up.append((platform, key, digest))
        return dict(status)

    def fetch_patches(url, suffixes, limit):
        downloaded.append(url)
        if isinstance(patches, Exception):
            raise patches
        return list(patches)

    monkeypatch.setattr(ra.Catalogue, "patch_for", patch_for)
    monkeypatch.setattr(ra, "fetch_patches", fetch_patches)
    request = {"id": body["id"], "library_id": "folder1", "expected_retroachievements_hash": wanted, "fetch": True}
    return service, original, state, request, wanted, looked_up, downloaded, status, patches


def test_fetch_applies_the_one_downloaded_patch_that_makes_the_release(fetching):
    service, original, state, request, wanted, looked_up, downloaded, _, _ = fetching
    saved = service.patch_game(request)
    variant = saved["variant"]
    assert variant["patch_filename"] == "Base (En).ups", "the matching patch is chosen, not the first"
    assert variant["retroachievements_hash"] == wanted and variant["patch_url"] == FETCH_URL
    assert original.with_name(variant["filename"]).read_bytes() == SNES_TARGET
    assert original.read_bytes() == SNES_BASE
    assert looked_up == [("snes", "operator-key", wanted)] and downloaded == [FETCH_URL]
    detail = [e for e in service.store.events if e.kind == "patched"][-1].detail
    assert f"Patch source: {FETCH_URL}" in detail and f"RetroAchievements hash: {wanted}" in detail


def test_fetch_accepts_ips_because_the_output_hash_is_checked(fetching):
    service, original, _, request, wanted, _, _, _, patches = fetching
    ips = b"PATCH" + (100).to_bytes(3, "big") + (7).to_bytes(2, "big") + b"ENGLISH" + b"EOF"
    patches[:] = [("Base (En).ips", ips)]
    saved = service.patch_game(request)
    assert original.with_name(saved["variant"]["filename"]).read_bytes() == SNES_TARGET


def test_fetch_writes_nothing_when_no_patch_makes_the_release(fetching):
    service, original, _, request, wanted, _, _, _, patches = fetching
    patches[:] = [("Base (Es).ups", ups(SNES_BASE, SNES_OTHER))]
    base_hash = hashlib.md5(SNES_BASE, usedforsecurity=False).hexdigest()
    with pytest.raises(rp.PatchError) as refused:
        service.patch_game(request)
    assert wanted in str(refused.value) and base_hash in str(refused.value)
    assert list(original.parent.iterdir()) == [original]


def test_fetch_refusals(fetching):
    service, original, _, request, _, looked_up, downloaded, status, patches = fetching
    cases = [({**request, "data": "AAAA"}, "one patch source"),
             ({**request, "beside": True}, "one patch source"),
             ({**request, "expected_retroachievements_hash": ""}, "Choose a RetroAchievements release")]
    for body, message in cases:
        with pytest.raises(rp.PatchError, match=message):
            service.patch_game(body)
    assert looked_up == [] and downloaded == [], "nothing is looked up or downloaded for a bad request"
    for kind, message in (("no_patch", "lists no patch"), ("no_match", "does not list this hash"),
                          ("unavailable", "could not be reached")):
        status["status"] = kind
        with pytest.raises(rp.PatchError, match=message):
            service.patch_game(request)
    status["status"] = "busy"
    with pytest.raises(BlockingIOError):
        service.patch_game(request)
    assert downloaded == []
    status["status"] = "available"
    patches[:] = []
    with pytest.raises(rp.PatchError, match="contains no IPS, BPS or UPS"):
        service.patch_game(request)
    service._ra_key = ""
    with pytest.raises(rp.PatchError, match="not configured"):
        service.patch_game(request)
    assert list(original.parent.iterdir()) == [original]


def test_fetch_download_failures_are_refused_without_writing(fetching, monkeypatch):
    service, original, _, request, *_ = fetching

    def broken(url, suffixes, limit):
        raise OSError("https://github.com/... connection reset")

    monkeypatch.setattr(ra, "fetch_patches", broken)
    with pytest.raises(rp.PatchError, match="could not be downloaded"):
        service.patch_game(request)
    assert list(original.parent.iterdir()) == [original]


def test_source_of_reads_the_base_a_ups_patch_is_made_for():
    import zlib
    from romarr.rom_patches import source_of
    patch = ups(SNES_BASE, SNES_TARGET)
    assert source_of(patch, ".ups") == (len(SNES_BASE), zlib.crc32(SNES_BASE))
    assert source_of(patch, ".ips") is None, "the suffix must match the format"
    assert source_of(b"PATCH" + patch[5:], ".ips") is None, "IPS records no base"
    damaged = bytearray(patch)
    damaged[6] ^= 1
    assert source_of(bytes(damaged), ".ups") is None, "a damaged patch names no base"
