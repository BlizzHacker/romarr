"""A download that arrives as a damaged archive: fetched again on a direct lane, blamed on a checked one."""

import io
import json
import zipfile

import pytest

from romarr.app import QueueItem, ROMarr, _damaged_archive
from romarr.downloaders import HubConfig, HubDownloader

ROM = bytes(range(256)) * 64


def _truncated_zip(path):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("Star Ocean (Japan).sfc", ROM + bytes(reversed(ROM)))
    data = buffer.getvalue()
    path.write_bytes(data[: len(data) * 4 // 5])  # cut off before the central directory
    return path


def test_a_cut_off_zip_reads_as_damaged_and_a_format_problem_does_not():
    assert _damaged_archive(zipfile.BadZipFile("File is not a zip file"))
    assert _damaged_archive(ValueError("ZIP end-of-central-directory record missing"))
    assert not _damaged_archive(ValueError("nested archives are not supported"))


# -- the ledger lanes ------------------------------------------------------------

def _hub(tmp_path):
    hub = HubDownloader(HubConfig(save_path=str(tmp_path / "hub")))
    (tmp_path / "hub").mkdir()
    return hub


def test_fetch_again_requeues_the_job_and_removes_the_damaged_copy(tmp_path):
    hub = _hub(tmp_path)
    damaged = _truncated_zip(tmp_path / "hub" / "Star Ocean (Japan).zip")
    ledger = tmp_path / "hub" / hub.LEDGER
    ledger.write_text(json.dumps([{"id": "a", "url": "hub://x", "name": "Star Ocean (Japan)",
                                   "state": "done", "file": str(damaged), "detail": ""}]))
    assert hub.fetch_again(str(damaged), "arrived damaged") is True
    [row] = json.loads(ledger.read_text())
    assert row["state"] == "pending" and row["file"] == "" and row["detail"] == "arrived damaged"
    assert not damaged.exists(), "the next fetch starts over"
    assert hub.completed(fetch=False) == [], "nothing is reported until it is fetched again"


def test_fetch_again_touches_nothing_outside_its_own_folder(tmp_path):
    hub = _hub(tmp_path)
    outside = _truncated_zip(tmp_path / "Star Ocean (Japan).zip")
    (tmp_path / "hub" / hub.LEDGER).write_text(json.dumps([{"id": "a", "url": "hub://x", "state": "done",
                                                             "file": str(outside)}]))
    assert hub.fetch_again(str(outside), "x") is False and outside.exists()
    assert hub.fetch_again(str(tmp_path / "hub" / "unknown.zip"), "x") is False


# -- the import sweep ------------------------------------------------------------

class _Client:
    name = romarr_name = display_name = "fake"
    romarr_id = config_id = "fake-1"
    enabled = configured = True

    def __init__(self, path, protocol):
        self.protocol = protocol
        self.path = path
        self.again = []

    def completed(self):
        return [{"hash": "abc", "name": "Star Ocean (Japan)", "content_path": str(self.path)}]

    def fetch_again(self, content_path, why):
        self.again.append(content_path)
        return True


class _PlainClient(_Client):
    """A client that cannot fetch a finished job again."""

    fetch_again = None


@pytest.fixture
def sweep(tmp_path):
    lib = tmp_path / "roms"
    (lib / "snes").mkdir(parents=True)
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(lib),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    svc.store.put_item("libraries", {"type": "folder", "name": "Local", "path": str(lib),
                                     "is_default": True, "enable": True})
    svc.reload_libraries()
    (tmp_path / "dl").mkdir()
    damaged = _truncated_zip(tmp_path / "dl" / "Star Ocean (Japan).zip")

    def run(protocol, item=None, kind=_Client, path=None):
        item = item or QueueItem(game="Star Ocean", platform="snes", release="Star Ocean (Japan)",
                                 indexer="hub:archive-org", seeders=1, state="grabbed",
                                 download_id="abc", download_client="fake-1")
        client = kind(path or damaged, protocol)
        svc.queue = [item]
        svc.clients = [client]
        svc._import_finished()
        return item, client
    return run


def test_a_damaged_direct_download_is_fetched_again_then_blamed(sweep):
    item, client = sweep("hub")
    assert client.again and item.state == "grabbed" and item.damaged_fetches == 1, item
    assert item.release_fault is False and "fetching it again (attempt 1 of 2)" in item.detail
    item, _ = sweep("hub", item)
    assert item.damaged_fetches == 2 and item.state == "grabbed"
    item, client = sweep("hub", item)
    assert client.again == [] and item.state == "import-failed" and item.release_fault is True, item
    assert "damaged again after 2 fresh download(s)" in item.detail


def test_a_damaged_torrent_is_the_upload_and_the_releases_fault(sweep):
    item, client = sweep("torrent")
    assert client.again == [] and item.state == "import-failed" and item.release_fault is True, item
    assert "could not preview import" in item.detail and "the upload itself is damaged" in item.detail


def test_a_damaged_download_from_any_other_client_stays_a_failed_import(sweep):
    item, _ = sweep("", kind=_PlainClient)
    assert item.state == "import-failed" and item.release_fault is False, item


def test_a_tools_own_diagnostics_decide_not_its_command_line():
    import subprocess
    for said in ("Truncated 7-Zip file body", b"Unexpected end of archive"):
        failure = subprocess.CalledProcessError(1, ["bsdtar", "-tf", "Game.7z"], stderr=said)
        assert _damaged_archive(failure), said
    wrong = subprocess.CalledProcessError(1, ["bsdtar", "-tf", "Truncated Tales.7z"], stderr=b"Wrong password")
    assert not _damaged_archive(wrong), "the file name on the command line never decides it"


def test_a_missing_tool_or_a_file_name_is_never_damage():
    from romarr.library import MissingArchiveTool, UnsupportedNestedArchive
    assert not _damaged_archive(MissingArchiveTool("bsdtar is needed for Metroid Prime 3 Corruption.7z"))
    assert not _damaged_archive(UnsupportedNestedArchive("nested archive in Truncated.zip"))
    assert not _damaged_archive("could not read 'Corrupt Archive Adventure (USA).zip'")


def _bad_crc_zip(path):
    """A zip whose structure is whole but whose member fails its CRC32 when read."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as bundle:
        bundle.writestr("Star Ocean (Japan).sfc", ROM)
    data = bytearray(buffer.getvalue())
    at = data.index(ROM[:64]) + 100
    data[at] ^= 0xFF
    path.write_bytes(bytes(data))
    return path


def test_damage_that_only_shows_while_copying_is_handled_too(sweep, tmp_path):
    """The preview reads the zip's directory; only the copy finds the member failing its CRC."""
    damaged = _bad_crc_zip(tmp_path / "Star Ocean (Japan) (copy).zip")
    item, client = sweep("hub", path=damaged)
    assert client.again == [str(damaged)], (item.state, item.detail)
    assert item.state == "grabbed" and item.damaged_fetches == 1, item
    assert "could not import" in item.detail or "fetching it again" in item.detail


def test_a_job_whose_damaged_copy_cannot_be_removed_is_not_counted_as_fetched_again(tmp_path):
    hub = _hub(tmp_path)
    folder = tmp_path / "hub" / "Disc Game (USA)"
    folder.mkdir()
    ledger = tmp_path / "hub" / hub.LEDGER
    ledger.write_text(json.dumps([{"id": "a", "url": "hub://x", "state": "done", "file": str(folder)}]))
    assert hub.fetch_again(str(folder), "x") is False
    assert json.loads(ledger.read_text())[0]["state"] == "done", "left as it was"
    assert folder.is_dir()


# -- after #905: damage read from the failure, not its text ------------------------

def _bad_header_zip(path):
    """A zip whose directory is whole but whose member's own header is broken."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as bundle:
        bundle.writestr("Star Ocean (Japan).sfc", ROM)
    data = bytearray(buffer.getvalue())
    data[0:4] = b"XXXX"  # the local file header's signature
    path.write_bytes(bytes(data))
    return path


def test_a_broken_member_header_is_damage_by_its_type():
    import subprocess
    from romarr.library import ShortMember, archive_damaged
    assert archive_damaged(zipfile.BadZipFile("Bad magic number for file header"))
    assert archive_damaged(ShortMember("Game.rar: Game.sfc came out as 10 bytes, but the archive lists 20"))
    assert not archive_damaged(RuntimeError("File Game.sfc is encrypted, password required for extraction"))
    locked = subprocess.CalledProcessError(1, ["bsdtar"], stderr=b"Passphrase required for this entry; truncated")
    assert not archive_damaged(locked), "a password is never damage, whatever else the tool says"


def test_a_broken_member_header_found_while_copying_is_fetched_again(sweep, tmp_path):
    damaged = _bad_header_zip(tmp_path / "Star Ocean (Japan) (header).zip")
    item, client = sweep("hub", path=damaged)
    assert client.again == [str(damaged)], (item.state, item.detail)
    assert item.state == "grabbed" and item.damaged_fetches == 1, item


def test_the_importer_marks_the_outcome_damaged_from_the_failure(tmp_path):
    from romarr.library import import_rom as import_download
    from romarr.platforms import resolve
    lib = tmp_path / "roms"
    lib.mkdir()
    out = import_download(_bad_header_zip(tmp_path / "Star Ocean (Japan).zip"), resolve("snes"), lib)
    assert out and not any(o.ok for o in out) and all(o.damaged for o in out), out
    named = tmp_path / "Corrupt Archive Adventure (USA).zip"
    with zipfile.ZipFile(named, "w") as bundle:
        bundle.writestr("Corrupt Archive Adventure (USA).sfc", ROM)
    (lib / "snes").mkdir(exist_ok=True)
    fine = import_download(named, resolve("snes"), lib)
    assert all(not o.damaged for o in fine), "a file name never makes an outcome damaged"


@pytest.mark.skipif(__import__("os").name == "nt", reason="the stand-in tool is a shell script")
@pytest.mark.parametrize("limit", [None, 1 << 20])
def test_a_tools_complaint_while_copying_is_kept_for_the_damage_check(tmp_path, limit):
    from romarr.library import _BsdtarSource, archive_damaged
    tool = tmp_path / "bsdtar"
    tool.write_text("#!/bin/sh\nprintf 'partial' \necho 'Truncated 7-Zip file body' >&2\nexit 1\n")
    tool.chmod(0o755)
    source = _BsdtarSource(tmp_path / "Game.7z", str(tool))
    destination = tmp_path / "out.bin"
    with pytest.raises(__import__("subprocess").CalledProcessError) as caught:
        source.copy("Game.sfc", destination, max_bytes=limit)
    assert b"Truncated 7-Zip file body" in caught.value.stderr
    assert archive_damaged(caught.value) and not destination.exists()


def test_a_fresh_copy_that_imports_no_longer_says_it_is_fetching_again(sweep, tmp_path):
    item, _ = sweep("hub")
    assert "fetching it again" in item.detail
    good = tmp_path / "dl" / "Star Ocean (Japan) (whole).zip"
    with zipfile.ZipFile(good, "w") as bundle:
        bundle.writestr("Star Ocean (Japan).sfc", ROM)
    item, _ = sweep("hub", item, path=good)
    assert item.state == "imported", (item.state, item.detail)
    assert "fetching it again" not in item.detail and item.damaged_fetches == 1


def test_a_vanished_file_check_never_overwrites_a_retry(tmp_path):
    hub = _hub(tmp_path)
    gone = tmp_path / "hub" / "Star Ocean (Japan).zip"
    ledger = tmp_path / "hub" / hub.LEDGER
    row = {"id": "a", "url": "hub://x", "name": "Star Ocean (Japan)", "state": "done", "file": str(gone)}
    # fetch_again put the row back to pending between the read and the write.
    ledger.write_text(json.dumps([{**row, "state": "pending", "file": "", "detail": "arrived damaged"}]))
    hub._mark_vanished({__import__("romarr.downloaders", fromlist=["_ledger_key"])._ledger_key(row): str(gone)})
    [now] = json.loads(ledger.read_text())
    assert now["state"] == "pending" and now["detail"] == "arrived damaged", now
    ledger.write_text(json.dumps([row]))
    assert hub.completed() == []
    [now] = json.loads(ledger.read_text())
    assert now["state"] == "failed", "a file that vanished without a retry still fails the row"


@pytest.mark.skipif(__import__("os").name == "nt", reason="the stand-in tool is a shell script")
def test_a_member_named_like_a_password_problem_is_still_damage(tmp_path):
    from romarr.library import _BsdtarSource, archive_damaged
    tool = tmp_path / "7z"
    tool.write_text("#!/bin/sh\necho 'Encrypted Adventure (USA).sfc : Error : CRC Failed' >&2\nexit 2\n")
    tool.chmod(0o755)
    source = _BsdtarSource(tmp_path / "Password Quest.7z", str(tool))
    with pytest.raises(__import__("subprocess").CalledProcessError) as caught:
        source.copy("Encrypted Adventure (USA).sfc", tmp_path / "out.bin", max_bytes=1 << 20)
    assert b"Encrypted" not in caught.value.stderr and archive_damaged(caught.value)
    wrong = tmp_path / "7z-wrong"
    wrong.write_text("#!/bin/sh\necho 'ERROR: Wrong password : Game.sfc' >&2\nexit 2\n")
    wrong.chmod(0o755)
    with pytest.raises(__import__("subprocess").CalledProcessError) as caught:
        _BsdtarSource(tmp_path / "Game.7z", str(wrong)).copy("Game.sfc", tmp_path / "out.bin")
    assert not archive_damaged(caught.value), "a real password message is still not damage"


def _crc_corrupt_zip(path):
    """A zip whose listing is whole but whose member's bytes no longer match its CRC."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as bundle:
        bundle.writestr("Star Ocean (Japan).sfc", ROM)
    data = bytearray(buffer.getvalue())
    data[data.index(ROM[:64]) + 100] ^= 0xFF
    path.write_bytes(bytes(data))
    return path


def test_damage_found_by_the_duplicate_check_is_still_damage(tmp_path):
    """Scheduled imports pass the hash index, which reads the member before the copy does."""
    from romarr.hashes import HashIndex
    from romarr.library import import_rom as import_download
    from romarr.platforms import resolve
    lib = tmp_path / "roms"
    (lib / "snes").mkdir(parents=True)
    index = HashIndex(tmp_path / "hashes.json")
    index.add("0" * 40, "Something Else (USA).sfc", "snes")
    assert len(index)
    for hash_index in (None, index):
        out = import_download(_crc_corrupt_zip(tmp_path / "Star Ocean (Japan).zip"), resolve("snes"), lib,
                              hash_index=hash_index, duplicate_roots=(lib,))
        assert out and not any(o.ok for o in out) and all(o.damaged for o in out), (hash_index, out)
    assert "duplicate check failed" in out[0].reason


def test_damage_found_while_verifying_is_still_damage(tmp_path, monkeypatch):
    from romarr import library
    from romarr.platforms import resolve
    lib = tmp_path / "roms"
    (lib / "snes").mkdir(parents=True)

    def broken(*args, **kwargs):
        raise EOFError("Compressed file ended before the end-of-stream marker was reached")

    monkeypatch.setattr(library, "verify_set", broken)
    out = library.import_rom(_crc_corrupt_zip(tmp_path / "Star Ocean (Japan).zip"), resolve("snes"), lib)
    assert out and not any(o.ok for o in out) and all(o.damaged for o in out), out
    assert "verification failed" in out[0].reason
