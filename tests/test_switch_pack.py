"""Switch package tools (romarr/switch_pack.py).

The fixtures are synthetic card images and packages built from the NCA and
NCZ fixtures in test_switch_nsz: no real game, key or network is involved.
"""

from __future__ import annotations

import hashlib
import io
import struct
from pathlib import Path

import pytest

from romarr import switch_crypto, switch_nsz, switch_pack
from romarr.switch_pack import MEDIA_UNIT, PackError, hfs0_header, read_hfs0, read_xci
from tests.test_switch_nsz import make_nca, make_ncz, nca_name, needs_engine, pfs0

ROOT_AT = 0xF000


def hfs0(files: list[tuple[str, bytes]], hashed: int = MEDIA_UNIT) -> bytes:
    header = hfs0_header([(n, len(d), min(hashed, len(d)), hashlib.sha256(d[:hashed]).digest())
                          for n, d in files])
    return header + b"".join(d for _n, d in files)


def xci(partitions: list[tuple[str, bytes]]) -> bytes:
    """A card image: a header pointing at a root HFS0 of partition HFS0s."""
    root_header = hfs0_header([(n, len(d), len(read_head(d)), hashlib.sha256(read_head(d)).digest())
                               for n, d in partitions])
    body = root_header + b"".join(d for _n, d in partitions)
    image = bytearray(b"\0" * ROOT_AT)
    image[0x100:0x104] = b"HEAD"
    end = ROOT_AT + len(body)
    end += -end % MEDIA_UNIT
    struct.pack_into("<QQQ", image, 0x118, end // MEDIA_UNIT - 1, 0, 0)
    struct.pack_into("<QQ", image, 0x130, ROOT_AT, len(root_header))
    image[0x140:0x160] = hashlib.sha256(root_header).digest()
    return bytes(image) + body + b"\xff" * (end - ROOT_AT - len(body))


def read_head(partition: bytes) -> bytes:
    count, table = struct.unpack_from("<II", partition, 4)
    return partition[:0x10 + 0x40 * count + table]


def game_files(*, compressed: bool) -> tuple[list[tuple[str, bytes]], list[tuple[str, bytes]]]:
    """(card files, the same files as plain NCAs)."""
    nca, sections = make_nca(seed=7)
    name = nca_name(nca)
    meta = b"cnmt" * 128
    meta_name = nca_name(meta) + ".cnmt.nca"
    plain = [(name + ".nca", nca), (meta_name, meta)]
    if not compressed:
        return plain, plain
    return [(name + ".ncz", make_ncz(nca, sections, block_exponent=14)), (meta_name, meta)], plain


def firmware() -> list[tuple[str, bytes]]:
    sysnca = b"firmware" * 256
    return [(nca_name(sysnca) + ".nca", sysnca)]


def make_card(tmp_path: Path, name: str, *, compressed: bool) -> tuple[Path, list[tuple[str, bytes]]]:
    files, plain = game_files(compressed=compressed)
    image = xci([("update", hfs0(firmware())), ("normal", hfs0([])),
                 ("secure", hfs0(files))])
    path = tmp_path / name
    path.write_bytes(image)
    return path, plain


def test_hfs0_round_trip():
    data = hfs0([("a.nca", b"x" * 0x300), ("b.tik", b"y" * 0x40)])
    with open_bytes(data) as f:
        table = read_hfs0(f, 0)
    assert [e.name for e in table.entries] == ["a.nca", "b.tik"]
    assert table.header_size % MEDIA_UNIT == 0
    first = table.entries[0]
    assert data[first.offset:first.offset + first.size] == b"x" * 0x300
    assert first.digest == hashlib.sha256(b"x" * 0x200).digest()


def open_bytes(data: bytes):
    return io.BytesIO(data)


def test_unsafe_partition_names_are_refused():
    data = hfs0([("../evil", b"x" * 0x10)])
    with pytest.raises(PackError, match="unsafe"):
        read_hfs0(open_bytes(data), 0)


def test_not_a_card_image_is_refused(tmp_path):
    with pytest.raises(PackError, match="card header"):
        read_xci(open_bytes(b"\0" * 0x400), 0x400)


def test_inspect_reports_partitions_and_titles(tmp_path):
    card, _ = make_card(tmp_path, "Game.xci", compressed=False)
    info = switch_pack.inspect(card)
    assert info["kind"] == "xci" and not info["compressed"]
    assert info["has_firmware"] and info["partitions"]["update"]["files"] == 1
    assert {f["role"] for f in info["files"]} == {"content", "metadata"}
    assert info["conversions"] == ["nsp"]
    nsp = tmp_path / "Pack.nsp"
    nsp.write_bytes(pfs0([("0100000000001000000000000000000a.tik", b"t" * 0x40)]))
    assert switch_pack.inspect(nsp)["title_ids"] == ["0100000000001000"]


def test_xci_becomes_an_nsp_of_its_secure_partition(tmp_path):
    card, plain = make_card(tmp_path, "Game.xci", compressed=False)
    outcome = switch_pack.convert(card, "nsp")
    assert outcome.status == "converted", outcome.error
    assert Path(outcome.output).read_bytes() == pfs0(plain)
    assert outcome.verified == 2
    assert card.exists()


@needs_engine
def test_xcz_becomes_the_matching_nsp_and_nsz(tmp_path):
    card, plain = make_card(tmp_path, "Game.xcz", compressed=True)
    nsp = switch_pack.convert(card, "nsp")
    assert nsp.status == "converted", nsp.error
    assert Path(nsp.output).read_bytes() == pfs0(plain)
    nsz = switch_pack.convert(card, "nsz")
    assert nsz.status == "converted", nsz.error
    assert Path(nsz.output).suffix == ".nsz"
    back = switch_nsz.decompress(Path(nsz.output).rename(tmp_path / "Copy.nsz"))
    assert back.status == "converted", back.error
    assert Path(back.output).read_bytes() == pfs0(plain)


@needs_engine
def test_xcz_becomes_an_xci_with_matching_hashes(tmp_path):
    card, plain = make_card(tmp_path, "Game.xcz", compressed=True)
    outcome = switch_pack.convert(card, "xci")
    assert outcome.status == "converted", outcome.error
    out = Path(outcome.output)
    data = out.read_bytes()
    assert len(data) % MEDIA_UNIT == 0
    with open(out, "rb") as f:
        image = read_xci(f, len(data))
        root_size = struct.unpack_from("<Q", data, 0x138)[0]
        assert data[0x140:0x160] == hashlib.sha256(data[ROOT_AT:ROOT_AT + root_size]).digest()
        assert struct.unpack_from("<Q", data, 0x118)[0] == len(data) // MEDIA_UNIT - 1
        secure = image.partitions["secure"]
        for entry, (name, body) in zip(secure.entries, plain):
            assert entry.name == name
            assert data[entry.offset:entry.offset + entry.size] == body
            assert entry.digest == hashlib.sha256(body[:entry.hashed_size]).digest()
        for root_entry in image.root.entries:
            head = data[root_entry.offset:root_entry.offset + root_entry.hashed_size]
            assert root_entry.digest == hashlib.sha256(head).digest()
    # The plain card it became converts to the same NSP as the XCZ did.
    nsp = switch_pack.convert(out, "nsp")
    assert Path(nsp.output).read_bytes() == pfs0(plain)


def test_conversions_that_are_not_built_in_are_refused(tmp_path):
    path = tmp_path / "Game.nsp"
    path.write_bytes(pfs0([("a.tik", b"t")]))
    outcome = switch_pack.convert(path, "nsz")
    assert outcome.status == "failed" and "cannot be converted" in outcome.error
    keyless = switch_pack.convert(path, "xci")
    assert keyless.status == "failed" and "keys file" in keyless.error


def test_corrupt_card_keeps_nothing(tmp_path):
    card, _ = make_card(tmp_path, "Game.xci", compressed=False)
    data = bytearray(card.read_bytes())
    data[-0x400] ^= 0xFF  # inside the last NCA
    card.write_bytes(bytes(data))
    outcome = switch_pack.convert(card, "nsp")
    assert outcome.status == "failed" and "failed verification" in outcome.error
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Game.xci"]


def test_existing_output_is_left_alone(tmp_path):
    card, _ = make_card(tmp_path, "Game.xci", compressed=False)
    (tmp_path / "Game.nsp").write_bytes(b"mine")
    outcome = switch_pack.convert(card, "nsp")
    assert outcome.status == "skipped"
    assert (tmp_path / "Game.nsp").read_bytes() == b"mine"


@needs_engine
def test_verify_checks_every_kind(tmp_path):
    card, _ = make_card(tmp_path, "Game.xcz", compressed=True)
    assert switch_pack.verify(card).status == "verified"
    plain, _ = make_card(tmp_path, "Plain.xci", compressed=False)
    outcome = switch_pack.verify(plain)
    assert outcome.status == "verified" and outcome.verified == 2


@needs_engine
def test_merge_puts_base_update_and_dlc_in_one_package(tmp_path):
    base, base_plain = make_card(tmp_path, "Base.xcz", compressed=True)
    update_nca = b"update" * 0x100
    dlc_nca = b"dlc" * 0x200
    update = tmp_path / "Update.nsp"
    update.write_bytes(pfs0([(nca_name(update_nca) + ".nca", update_nca),
                             ("0100000000001800000000000000000a.tik", b"t" * 0x40)]))
    dlc = tmp_path / "DLC.nsp"
    dlc.write_bytes(pfs0([(nca_name(dlc_nca) + ".nca", dlc_nca),
                          ("0100000000001800000000000000000a.tik", b"t" * 0x40)]))
    outcome = switch_pack.merge([base, update, dlc], "Game (all)", decompress=True)
    assert outcome.status == "converted", outcome.error
    out = Path(outcome.output)
    assert out.name == "Game (all).nsp"
    info = switch_pack.inspect(out)
    assert len(info["files"]) == 5  # base NCA + meta, update, DLC, one shared ticket
    assert outcome.verified == 4
    kept = switch_pack.merge([base, update], "Game (compressed)")
    assert Path(kept.output).suffix == ".nsz"


def test_merge_refuses_a_conflicting_ticket(tmp_path):
    one = tmp_path / "A.nsp"
    one.write_bytes(pfs0([("0100000000001000000000000000000a.tik", b"t" * 0x40)]))
    two = tmp_path / "B.nsp"
    two.write_bytes(pfs0([("0100000000001000000000000000000a.tik", b"u" * 0x41)]))
    outcome = switch_pack.merge([one, two], "AB")
    assert outcome.status == "failed" and "differs" in outcome.error
    assert switch_pack.merge([one], "A2").status == "failed"
    assert switch_pack.merge([one, two], "../x").status == "failed"


@pytest.mark.parametrize("name", ["Game.nsp", "Game.xci"])
def test_split_then_join_gives_back_the_same_file(tmp_path, name):
    if name.endswith(".xci"):
        source, _ = make_card(tmp_path, name, compressed=False)
    else:
        files, _ = game_files(compressed=False)
        source = tmp_path / name
        source.write_bytes(pfs0(files))
    original = source.read_bytes()
    outcome = switch_pack.split(source, part_size=0x8000)
    assert len(original) > 0x10000
    assert outcome.status == "converted", outcome.error
    folder = Path(outcome.output)
    assert folder.name == "Game split"
    if name.endswith(".nsp"):
        first = folder / "Game.nsp"
        assert sorted(p.name for p in first.iterdir())[:2] == ["00", "01"]
    else:
        first = folder / "Game.xc0"
        assert (folder / "Game.xc1").exists()
    source.rename(tmp_path / ("Old" + source.suffix))
    joined = switch_pack.join(first)
    assert joined.status == "converted", joined.error
    assert Path(joined.output) == tmp_path / name
    assert Path(joined.output).read_bytes() == original


def test_small_files_are_not_split(tmp_path):
    path = tmp_path / "Tiny.nsp"
    path.write_bytes(pfs0([("a.tik", b"t" * 0x40)]))
    assert switch_pack.split(path, part_size=0x8000).status == "skipped"


def test_join_refuses_parts_out_of_order(tmp_path):
    folder = tmp_path / "Game.nsp"
    folder.mkdir()
    (folder / "00").write_bytes(b"a")
    (folder / "02").write_bytes(b"b")
    assert switch_pack.join(folder).status == "failed"


def test_firmware_is_extracted_from_the_update_partition(tmp_path):
    card, _ = make_card(tmp_path, "Game.xci", compressed=False)
    outcome = switch_pack.extract_firmware(card)
    assert outcome.status == "converted", outcome.error
    folder = Path(outcome.output)
    assert folder.name == "Game firmware"
    (name, body), = firmware()
    assert (folder / name).read_bytes() == body
    again = switch_pack.extract_firmware(card)
    assert again.status == "skipped"


@needs_engine
def test_http_routes_inspect_and_queue_package_jobs(tmp_path):
    import threading
    import time
    from http.server import ThreadingHTTPServer

    import requests

    from romarr.app import ROMarr, make_handler

    library = tmp_path / "library"
    folder = library / "switch"
    folder.mkdir(parents=True)
    card, plain = make_card(folder, "Game.xcz", compressed=True)
    update_nca = b"update" * 0x100
    update = folder / "Update.nsp"
    update.write_bytes(pfs0([(nca_name(update_nca) + ".nca", update_nca)]))
    (tmp_path / "outside.xci").write_bytes(b"x")
    real = ROMarr({"ROMARR_DATA": str(tmp_path / "http.json"), "ROMARR_API_KEY": "pack-test-owner",
                   "LIBRARY_PATH": str(library)})
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(real))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base = f"http://127.0.0.1:{server.server_port}/api/v1/switch"
    headers = {"X-Api-Key": "pack-test-owner"}

    def wait(count):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            jobs = requests.get(base + "/nsz", headers=headers, timeout=5).json()["jobs"]
            if len(jobs) >= count and all(j["state"] == "finished" for j in jobs):
                return jobs
            time.sleep(0.1)
        raise AssertionError(jobs)

    try:
        assert requests.post(base + "/package", json={}, timeout=5).status_code == 401
        info = requests.post(base + "/package", headers=headers, timeout=5,
                             json={"platform": "switch", "file": card.name})
        assert info.status_code == 200, info.text
        assert info.json()["conversions"] == ["xci", "nsp", "nsz"]
        escape = requests.post(base + "/package/run", headers=headers, timeout=5,
                               json={"platform": "switch", "file": "../../outside.xci", "action": "verify"})
        assert escape.status_code == 403
        bad = requests.post(base + "/package/run", headers=headers, timeout=5,
                            json={"platform": "switch", "file": card.name, "action": "erase"})
        assert bad.status_code == 400
        queued = requests.post(base + "/package/run", headers=headers, timeout=5,
                               json={"platform": "switch", "file": card.name, "action": "convert", "to": "nsp"})
        assert queued.status_code == 202, queued.text
        assert wait(1)[0]["result"]["status"] == "converted"
        assert (folder / "Game.nsp").read_bytes() == pfs0(plain)
        merged = requests.post(base + "/package/run", headers=headers, timeout=5,
                               json={"action": "merge", "platform": "switch",
                                     "files": ["Game.nsp", "Update.nsp"], "name": "Game (merged)"})
        assert merged.status_code == 202, merged.text
        assert wait(2)[0]["result"]["status"] == "converted"
        assert len(switch_pack.inspect(folder / "Game (merged).nsp")["files"]) == 3
        decompress = requests.post(base + "/nsz/convert", headers=headers, timeout=5,
                                   json={"platform": "switch", "file": card.name, "action": "decompress"})
        assert decompress.status_code == 202, decompress.text
        assert wait(3)[0]["result"]["status"] == "converted"
        assert (folder / "Game.xci").exists()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


# ------------------------------------------------------------ keyed tools --
# Made-up keys: they only have to be consistent with themselves.
HEADER_KEY = bytes(range(32))
TITLEKEK = bytes(range(0x40, 0x50))
AREA_KEY = bytes(range(0x80, 0x90))
TITLE_KEY = bytes(range(0xA0, 0xB0))


def write_keys(tmp_path: Path) -> Path:
    path = tmp_path / "prod.keys"
    path.write_text(f"header_key = {HEADER_KEY.hex()}\ntitlekek_00 = {TITLEKEK.hex()}\n"
                    f"key_area_key_application_00 = {AREA_KEY.hex()}\n")
    return path


def keyed_nca(seed: int, *, title: int, rights: bool, distribution: int, body: int = 0x3000) -> bytes:
    header = bytearray(hashlib.sha256(b"hdr%d" % seed).digest() * (0xC00 // 32))
    header[0x200:0x204] = b"NCA3"
    header[0x204] = distribution
    header[0x206] = header[0x220] = 0
    header[0x207] = 0
    struct.pack_into("<Q", header, 0x210, title)
    header[0x230:0x240] = (title.to_bytes(8, "big") + b"\0" * 8) if rights else b"\0" * 16
    header[0x300:0x340] = b"\0" * 0x40
    encrypted = switch_crypto.xts(HEADER_KEY, bytes(header), 0, encrypt=True)
    return encrypted + hashlib.sha256(b"body%d" % seed).digest() * (body // 32)


def ticket(title: int) -> tuple[str, bytes]:
    data = bytearray(0x2C0)
    struct.pack_into("<I", data, 0, 0x10004)
    data[0x180:0x190] = switch_crypto.ecb_backend().encrypt(TITLEKEK, TITLE_KEY)
    rights = title.to_bytes(8, "big") + b"\0" * 8
    data[0x2A0:0x2B0] = rights
    return rights.hex() + ".tik", bytes(data)


def header_of(keys_path: Path, nca: bytes) -> switch_crypto.NcaHeader:
    return switch_crypto.read_header(switch_crypto.load_keys(keys_path), nca[:0xC00])


def test_xts_matches_ieee_1619():
    # IEEE 1619-2007 vectors 1 and 4 (sector 0, where byte order does not matter).
    assert switch_crypto.xts(b"\0" * 32, b"\0" * 32, 0, encrypt=True, sector_size=32).hex() == (
        "917cf69ebd68b2ec9b9fe9a3eadda692cd43d2f59598ed858c02c2652fbf922e")
    key = bytes.fromhex("27182818284590452353602874713526" "31415926535897932384626433832795")
    out = switch_crypto.xts(key, bytes(range(256)) * 2, 0, encrypt=True)
    assert out[:16].hex() == "27a7479befa1d476489f308cd4cfa6e2"
    assert switch_crypto.xts(key, out, 0, encrypt=False) == bytes(range(256)) * 2


def test_keys_never_show_their_values(tmp_path):
    keys = switch_crypto.load_keys(write_keys(tmp_path))
    assert HEADER_KEY.hex() not in repr(keys) and keys.has("titlekek_00")
    with pytest.raises(switch_crypto.KeyError_, match="titlekek_05"):
        keys.get("titlekek_05")
    with pytest.raises(switch_crypto.KeyError_, match="keys file"):
        switch_crypto.load_keys("")


def test_nsp_becomes_a_game_card_with_its_title_key_restored(tmp_path):
    keys = write_keys(tmp_path)
    nca = keyed_nca(1, title=0x0100000000001000, rights=True, distribution=0)
    meta = keyed_nca(2, title=0x0100000000001000, rights=False, distribution=0, body=0x400)
    tik_name, tik = ticket(0x0100000000001000)
    nsp = tmp_path / "Game.nsp"
    nsp.write_bytes(pfs0([(nca_name(nca) + ".nca", nca), (nca_name(meta) + ".cnmt.nca", meta),
                          (tik_name, tik), (tik_name[:-4] + ".cert", b"c" * 0x700)]))
    outcome = switch_pack.convert(nsp, "xci", keys_path=str(keys))
    assert outcome.status == "converted", outcome.error
    assert outcome.verified == 2 and "game card" in outcome.note
    card = Path(outcome.output)
    data = card.read_bytes()
    with open(card, "rb") as f:
        image = read_xci(f, len(data))
    assert set(image.partitions) == {"update", "normal", "secure"}
    secure = image.partitions["secure"].entries
    assert [e.name for e in secure] == [nca_name(nca) + ".nca", nca_name(meta) + ".cnmt.nca"]
    written = data[secure[0].offset:secure[0].offset + secure[0].size]
    assert written[0xC00:] == nca[0xC00:]
    header = header_of(keys, written)
    assert header.distribution == 1 and not header.has_rights_id
    slot = bytes(header.raw[0x320:0x330])
    assert switch_crypto.ecb_backend().decrypt(AREA_KEY, slot) == TITLE_KEY
    assert secure[0].digest == hashlib.sha256(written[:secure[0].hashed_size]).digest()
    assert header_of(keys, data[secure[1].offset:secure[1].offset + 0xC00]).distribution == 1


def test_a_missing_ticket_or_key_stops_the_card(tmp_path):
    keys = write_keys(tmp_path)
    nca = keyed_nca(3, title=0x0100000000002000, rights=True, distribution=0)
    nsp = tmp_path / "NoTicket.nsp"
    nsp.write_bytes(pfs0([(nca_name(nca) + ".nca", nca)]))
    outcome = switch_pack.convert(nsp, "xci", keys_path=str(keys))
    assert outcome.status == "failed" and "no ticket" in outcome.error
    wrong = tmp_path / "wrong.keys"
    wrong.write_text("header_key = " + bytes(range(1, 33)).hex() + "\n")
    outcome = switch_pack.convert(nsp, "xci", keys_path=str(wrong))
    assert outcome.status == "failed" and "did not decrypt" in outcome.error
    assert not list(tmp_path.glob("*.xci"))


def test_xci_to_nsp_with_keys_marks_content_as_downloaded(tmp_path):
    keys = write_keys(tmp_path)
    nca = keyed_nca(4, title=0x0100000000003000, rights=False, distribution=1)
    card = tmp_path / "Card.xci"
    card.write_bytes(xci([("update", hfs0([])), ("normal", hfs0([])),
                          ("secure", hfs0([(nca_name(nca) + ".nca", nca)]))]))
    plain = switch_pack.convert(card, "nsp")
    assert plain.status == "converted" and "No keys file" in plain.note
    Path(plain.output).unlink()
    outcome = switch_pack.convert(card, "nsp", keys_path=str(keys))
    assert outcome.status == "converted", outcome.error
    assert outcome.verified == 1 and "downloaded" in outcome.note
    with open(outcome.output, "rb") as f:
        entry = switch_nsz.read_pfs0(f).entries[0]
        f.seek(entry.offset)
        written = f.read(entry.size)
    assert header_of(keys, written).distribution == 0
    assert written[0xC00:] == nca[0xC00:]


@needs_engine
def test_nsz_becomes_a_game_card(tmp_path):
    keys = write_keys(tmp_path)
    nca, sections = make_nca(seed=11)
    header = keyed_nca(5, title=0x0100000000004000, rights=True, distribution=0)[:0xC00]
    nca = header + nca[0xC00:]
    tik_name, tik = ticket(0x0100000000004000)
    nsz = tmp_path / "Game.nsz"
    nsz.write_bytes(pfs0([(nca_name(nca) + ".ncz", make_ncz(nca, sections, block_exponent=14)),
                          (tik_name, tik)]))
    outcome = switch_pack.convert(nsz, "xci", keys_path=str(keys))
    assert outcome.status == "converted", outcome.error
    data = Path(outcome.output).read_bytes()
    with open(outcome.output, "rb") as f:
        entry = read_xci(f, len(data)).partitions["secure"].entries[0]
    written = data[entry.offset:entry.offset + entry.size]
    assert entry.name == nca_name(nca) + ".nca"
    assert written[0xC00:] == nca[0xC00:]
    assert not header_of(keys, written).has_rights_id


def test_merge_updates_a_card_with_its_update(tmp_path):
    keys = write_keys(tmp_path)
    base = keyed_nca(6, title=0x0100000000005000, rights=False, distribution=1)
    card = tmp_path / "Base.xci"
    card.write_bytes(xci([("update", hfs0(firmware())), ("normal", hfs0([])),
                          ("secure", hfs0([(nca_name(base) + ".nca", base)]))]))
    update = keyed_nca(7, title=0x0100000000005800, rights=True, distribution=0)
    tik_name, tik = ticket(0x0100000000005800)
    patch = tmp_path / "Update.nsp"
    patch.write_bytes(pfs0([(nca_name(update) + ".nca", update), (tik_name, tik)]))
    refused = switch_pack.merge([card, patch], "Game (updated)", to="xci")
    assert refused.status == "failed" and "keys file" in refused.error
    outcome = switch_pack.merge([card, patch], "Game (updated)", to="xci", keys_path=str(keys))
    assert outcome.status == "converted", outcome.error
    out = Path(outcome.output)
    assert out.name == "Game (updated).xci"
    data = out.read_bytes()
    with open(out, "rb") as f:
        secure = read_xci(f, len(data)).partitions["secure"].entries
    assert len(secure) == 2
    for entry in secure:
        header = header_of(keys, data[entry.offset:entry.offset + 0xC00])
        assert header.distribution == 1 and not header.has_rights_id
