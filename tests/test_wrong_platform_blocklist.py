"""A finished download with no ROM for the platform is not taken twice.

`Bionicle Heroes (us)` names no console. Grabbed for a GBA request it held the
DS game, the import refused it, and nothing blamed the release, so every later
search scored the same results the same way and downloaded the same file again.

It is a good release of the DS game, so it is blocked for the platform that
refused it and not for the other.
"""

from __future__ import annotations

import zipfile
from dataclasses import asdict

import pytest

from romarr.app import QueueItem, ROMarr
from romarr.downloaders import SabConfig, SABnzbd
from romarr.library import import_rom
from romarr.platforms import by_slug
from romarr.profiles import Blocklist, platform_block_id, release_id
from romarr.selection import Release, judge

GBA, NDS = by_slug("gba"), by_slug("nds")
TITLE = "Bionicle Heroes (us)"
JOB = "d20296b6-8928-4f64-b6e8-2c3f3331f712"  # as SABnzbd 5 names a job


def release(title=TITLE, size=34_478_809):
    return Release(title=title, size=size, seeders=0, categories=(1000,),
                   download_url="http://indexer/nzb/1", protocol="usenet", indexer="Usenet")


class Response:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        """Every answer here is a 200."""

    def json(self):
        return self.body


class FakeSab:
    """A SABnzbd that has finished one job."""

    def __init__(self, storage):
        self.slots = [{"nzo_id": JOB, "name": TITLE, "status": "Completed", "storage": str(storage)}]

    def get(self, _url, params=None, **_kw):
        if params["mode"] != "history":
            return Response({"version": "5.2.0"})
        if params.get("name") == "delete":
            self.slots = [s for s in self.slots if s["nzo_id"] != params["value"]]
            return Response({"status": True})
        return Response({"history": {"slots": list(self.slots)}})


def service(tmp_path, files):
    """A folder library, one GBA request, and its finished download."""
    root, folder = tmp_path / "library", tmp_path / "complete" / TITLE
    root.mkdir()
    folder.mkdir(parents=True)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    app = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"),
                  "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(root)})
    app.store.put_item("libraries", {"type": "folder", "name": "Shelf", "enable": True,
                                     "path": str(root), "is_default": True})
    app.reload_libraries()
    app.store.settings["rescan_after_import"] = False
    app.store.settings["reconcile_after_import"] = False
    client = SABnzbd(SabConfig("http://sab", "k"), session=FakeSab(folder))
    client.romarr_id = "sab-1"
    app.clients = [client]
    row = QueueItem("Bionicle Heroes", "gba", TITLE, 0, "grabbed", release_id=release_id(release()),
                    indexer="Usenet", size=34_478_809, download_id=JOB, download_client="sab-1")
    app.queue.append(row)
    return app, row


def test_the_wrong_consoles_game_is_blocked_after_one_download(tmp_path):
    app, row = service(tmp_path, {"Bionicle Heroes (us).nds": b"\x00" * 4096})

    assert not app.import_finished()[0]["ok"]
    assert row.state == "import-failed" and row.release_fault
    assert row.detail == "no Game Boy Advance ROM among 1 file(s)"
    assert app.retire_dead_downloads()["blocklisted"] == 1

    verdict = judge(release(), "Bionicle Heroes", GBA, blocklist=app.blocklist)
    assert not verdict.accepted
    assert "blocklisted: no Game Boy Advance ROM" in verdict.verdict


def test_the_same_release_stays_available_to_its_own_console(tmp_path):
    app, _row = service(tmp_path, {"Bionicle Heroes (us).nds": b"\x00" * 4096})
    app.import_finished()
    app.retire_dead_downloads()

    assert app.blocklist.refuses(release(), "gba")
    assert not app.blocklist.refuses(release(), "nds")
    assert release() not in app.blocklist
    assert "blocklisted" not in judge(release(), "Bionicle Heroes", NDS, blocklist=app.blocklist).verdict


def test_the_block_survives_a_restart_and_can_be_lifted(tmp_path):
    app, row = service(tmp_path, {"Bionicle Heroes (us).nds": b"\x00" * 4096})
    app.import_finished()
    assert QueueItem(**asdict(row)).failure_platform == "gba"
    app.retire_dead_downloads()

    again = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json")})
    assert again.blocklist.refuses(release(), "gba")
    entry = platform_block_id(release_id(release()), "gba")
    assert again.blocklist.get(entry)["platform"] == "gba"
    assert again.unblock(entry)
    assert not again.blocklist.refuses(release(), "gba")


def test_an_empty_folder_is_not_the_fault_of_the_release(tmp_path):
    app, row = service(tmp_path, {})

    app.import_finished()

    assert app.retire_dead_downloads()["blocklisted"] == 0
    assert not row.failure_platform and len(app.blocklist) == 0


@pytest.mark.parametrize("name", [
    "part.rar", "game.7z", "game.7z.002", "game.r00", "game.z01", "game.001"])
def test_an_archive_nobody_opened_does_not_blame_the_release(tmp_path, monkeypatch, name):
    """An unopened archive or a lone volume may hold the ROM."""
    from romarr import library

    class Source:
        def names(self):
            return [name, "readme.nfo"]

        def rom_sets(self, _platform):
            return []

        def close(self):
            """Nothing is open."""

    monkeypatch.setattr(library, "_source_for", lambda *_a, **_k: Source())
    (tmp_path / "dl").mkdir()
    [result] = import_rom(tmp_path / "dl", GBA, tmp_path / "lib")
    assert not result.ok and not result.no_rom


@pytest.mark.parametrize("name", ["Game.gba.partial", "Game.gba.part", "Game.gba.!qB", "Game.tmp"])
def test_a_file_still_being_written_does_not_blame_the_release(tmp_path, name):
    folder = tmp_path / "dl"
    folder.mkdir()
    (folder / name).write_bytes(b"\x00" * 64)
    [result] = import_rom(folder, GBA, tmp_path / "lib")
    assert not result.ok and not result.no_rom


def test_a_finished_archives_tmp_member_is_no_excuse(tmp_path):
    """Everything in an archive that was read is complete, whatever its name."""
    archive = tmp_path / "g.zip"
    with zipfile.ZipFile(archive, "w") as out:
        out.writestr("Bionicle Heroes (us).nds", b"\x00" * 64)
        out.writestr("readme.tmp", b"x")
    [result] = import_rom(archive, GBA, tmp_path / "lib")
    assert result.no_rom


@pytest.mark.parametrize("name", ["game.zip.partial", "game.7z.001.part"])
def test_an_archive_inside_an_archive_is_not_vouched_for(tmp_path, name):
    archive = tmp_path / "g.zip"
    with zipfile.ZipFile(archive, "w") as out:
        out.writestr(name, b"\x00" * 64)
    [result] = import_rom(archive, GBA, tmp_path / "lib")
    assert not result.ok and not result.no_rom


@pytest.mark.parametrize("keep_row", [True, False])
def test_an_unblocked_release_that_fails_again_is_blocked_again(tmp_path, keep_row):
    """The row comes back under the release's own id, not under the block's."""
    app, row = service(tmp_path, {"Bionicle Heroes (us).nds": b"\x00" * 4096})
    app.store.settings["auto_clear_failed_queue"] = not keep_row
    finished = list(app.clients[0]._session.slots)
    app.import_finished()
    app.retire_dead_downloads()
    entry = platform_block_id(row.release_id, "gba")

    app.clients[0]._session.slots = finished   # the download is still there
    assert app.unblock_and_recover(entry)["requeued"]
    assert not app.blocklist.refuses(release(), "gba")
    assert {q.release_id for q in app.queue if q.download_id} == {row.release_id}

    app.import_finished(retry_failed=True)
    assert app.retire_dead_downloads()["blocklisted"] == 1
    assert app.blocklist.refuses(release(), "gba") and app.blocklist.get(entry)


def test_only_a_download_that_was_read_reports_no_rom(tmp_path):
    archive = tmp_path / "g.zip"
    with zipfile.ZipFile(archive, "w") as out:
        out.writestr("Bionicle Heroes (us).nds", b"\x00" * 64)
    [read] = import_rom(archive, GBA, tmp_path / "lib")
    [missing] = import_rom(tmp_path / "gone.zip", GBA, tmp_path / "lib")
    assert read.no_rom and not missing.no_rom


def test_a_file_of_a_collection_is_blocked_for_the_platform_alone(tmp_path):
    """Neither the DS request nor the collection's other files lose anything."""
    def member(path):
        return Release(title="Handheld Collection", size=9_000_000_000, seeders=9, categories=(1000,),
                       download_url="magnet:?xt=urn:btih:" + "a" * 40, protocol="torrent",
                       indexer="T", torrent_file_path=path, file_selection_required=True)

    app = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json")})
    picked, other = member("Set/Bionicle Heroes.zip"), member("Set/Contra Advance.zip")
    app.queue.append(QueueItem(
        "Bionicle Heroes", "gba", picked.title, 9, "import-failed", release_id=release_id(picked),
        release_fault=True, failure_platform="gba", file_selection_required=True,
        selected_file={"path": "Set/Bionicle Heroes.zip"}, detail="no Game Boy Advance ROM"))

    assert app.retire_dead_downloads()["blocklisted"] == 1
    assert app.blocklist.refuses(picked, "gba")
    assert not app.blocklist.refuses(picked, "nds")
    assert not app.blocklist.refuses(other, "gba")


@pytest.mark.parametrize("keep_row", [True, False])
def test_an_unblocked_file_of_a_collection_keeps_its_scope(tmp_path, keep_row):
    """Recovered, it is still one file of that torrent, and is blocked as one again."""
    class Client:
        name = romarr_id = "client-1"
        protocol, configured = "torrent", True

        def completed(self, *_a, **_k):
            return []

        def torrents(self, *_a, **_k):
            return [{"id": "job-1", "hash": "a" * 40, "name": "Handheld Collection", "progress": 0.5}]

    app = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json")})
    app.clients = [Client()]
    app.store.settings["auto_clear_failed_queue"] = not keep_row
    base, scope = "btih:" + "a" * 40, "Set/Bionicle Heroes.zip"
    app.queue.append(QueueItem(
        "Bionicle Heroes", "gba", "Handheld Collection", 9, "import-failed", release_id=base,
        release_fault=True, failure_platform="gba", file_selection_required=True,
        failure_scope=scope, download_id="job-1", download_client="client-1",
        manual=True, detail="no Game Boy Advance ROM"))
    assert app.retire_dead_downloads()["blocklisted"] == 1
    [entry] = app.blocklist.as_items()
    assert entry["id"] == f"{base}#{entry['failure_scope']}@platform:gba"

    assert app.unblock_and_recover(entry["id"])["requeued"]
    [row] = [q for q in app.queue if q.download_id]
    assert (row.release_id, row.failure_scope) == (base, entry["failure_scope"])

    row.state, row.release_fault, row.failure_platform = "import-failed", True, "gba"
    assert app.retire_dead_downloads()["blocklisted"] == 1
    assert [e["id"] for e in app.blocklist.as_items()] == [entry["id"]]


def test_a_retry_starts_without_the_last_attempts_blame(tmp_path, monkeypatch):
    """The path mapping was wrong, was fixed, and then the disc was full."""
    from romarr import app as app_module
    from romarr.library import ImportResult

    app, row = service(tmp_path, {"Bionicle Heroes (us).nds": b"\x00" * 4096})
    app.import_finished()
    assert row.release_fault and row.failure_platform == "gba"

    monkeypatch.setattr(app_module, "import_rom",
                        lambda *_a, **_k: [ImportResult(False, None, "No space left on device")])
    app.import_finished(retry_failed=True)

    assert row.state == "import-failed"
    assert not row.release_fault and not row.failure_platform
    assert app.retire_dead_downloads()["blocklisted"] == 0


def test_an_outright_block_still_covers_every_platform():
    blocked = Blocklist()
    blocked.add(release(), reason="stalled")
    assert all(blocked.refuses(release(), slug) for slug in ("", "gba", "nds"))
    assert blocked.reason_for(release(), "nds") == "stalled"
