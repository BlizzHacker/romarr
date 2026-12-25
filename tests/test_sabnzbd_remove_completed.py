"""Remove Completed: an imported SABnzbd job takes its own folder with it.

SABnzbd keeps a completed job's files whatever its API is asked, so every
grabbed game stayed on disk twice. ROMarr deletes the folder itself, and these
tests are mostly about the folders it must never delete.
"""

from __future__ import annotations

import os

import pytest

from romarr.app import QueueItem, ROMarr
from romarr.completed_cleanup import job_folder
from romarr.downloaders import CLIENT_TYPES, SabConfig, SABnzbd, build_client

JOB = "SABnzbd_nzo_abc123"
NAME = "Contra.USA.NES-GRP"


class Response:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        """Every answer here is a 200."""

    def json(self):
        return self.body


class FakeSab:
    """SABnzbd's history as its API behaves: it never deletes completed files."""

    def __init__(self, *slots):
        self.slots, self.deletes, self.refuse = list(slots), [], False

    def get(self, _url, params=None, **_kw):
        if params["mode"] != "history":
            return Response({"version": "5.2.0"})
        if params.get("name") != "delete":
            return Response({"history": {"slots": list(self.slots)}})
        self.deletes.append(params)
        if self.refuse:
            return Response({"status": False})
        self.slots = [s for s in self.slots if s["nzo_id"] != params["value"]]
        return Response({"status": True})


def slot(storage, name=NAME, job=JOB):
    return {"nzo_id": job, "name": name, "status": "Completed", "storage": str(storage)}


def service(tmp_path, *slots, remove=True, job=JOB, local=None):
    """A folder library, one grabbed row, and a SABnzbd that has finished it."""
    root = tmp_path / "library"
    root.mkdir()
    app = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"),
                  "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(root)})
    app.store.put_item("libraries", {"type": "folder", "name": "Shelf", "enable": True,
                                     "path": str(root), "is_default": True})
    app.reload_libraries()
    app.store.settings["rescan_after_import"] = False
    app.store.settings["reconcile_after_import"] = False
    sab = FakeSab(*slots)
    client = SABnzbd(SabConfig("http://sab", "k", remove_completed=remove), session=sab)
    client.romarr_id = "sab-1"
    if local:
        client.romarr_path_mapping = local
    app.clients = [client]
    row = QueueItem("Contra", "nes", NAME, 0, "grabbed", download_id=job, download_client="sab-1")
    app.queue.append(row)
    return app, sab, row, root


def download(tmp_path, folder=NAME, file="Contra (USA).nes"):
    where = tmp_path / "complete" / folder
    where.mkdir(parents=True)
    (where / file).write_bytes(b"NES\x1a" + b"\x01" * 4096)
    return where


# --- the import sweep -------------------------------------------------------

@pytest.mark.parametrize("job", [JOB, "d20296b6-8928-4f64-b6e8-2c3f3331f712"])
def test_an_imported_job_loses_its_folder_and_its_history_entry(tmp_path, job):
    """With the ids of SABnzbd 4 and of SABnzbd 5."""
    folder = download(tmp_path)
    app, sab, row, root = service(tmp_path, slot(folder, job=job), job=job)
    assert app.import_finished()[0]["ok"]
    assert row.state == "imported" and (root / "nes" / "Contra (USA).nes").is_file()
    assert not folder.exists() and folder.parent.is_dir()
    assert [(d["value"], d["archive"]) for d in sab.deletes] == [(job, 1)]


def test_it_is_off_unless_chosen(tmp_path):
    field = next(f for f in CLIENT_TYPES["sabnzbd"]["fields"] if f["name"] == "remove_completed")
    assert field["default"] is False
    assert not build_client({"type": "sabnzbd"}).remove_completed
    assert build_client({"type": "sabnzbd", "remove_completed": True}).remove_completed
    folder = download(tmp_path)
    app, sab, row, _root = service(tmp_path, slot(folder), remove=False)
    assert app.import_finished()[0]["ok"] and row.state == "imported"
    assert folder.is_dir() and not sab.deletes


def test_the_path_mapping_decides_which_folder_is_deleted(tmp_path):
    folder = download(tmp_path)
    app, sab, _row, _root = service(
        tmp_path, slot("D:\\Downloads\\" + NAME),
        local={"remote": "D:\\Downloads", "local": str(tmp_path / "complete")})
    assert app.import_finished()[0]["ok"]
    assert not folder.exists() and folder.parent.is_dir() and sab.deletes


def test_an_old_entry_for_the_same_release_does_not_keep_the_folder(tmp_path):
    """Its files were deleted earlier, so SABnzbd reused the folder's name."""
    folder = download(tmp_path)
    app, sab, _row, _root = service(tmp_path, slot(folder), slot(folder, job=JOB + "old"))
    assert app.import_finished()[0]["ok"]
    assert not folder.exists() and [d["value"] for d in sab.deletes] == [JOB]


def test_a_folder_another_release_reports_is_kept(tmp_path):
    folder = download(tmp_path)
    app, sab, row, _root = service(
        tmp_path, slot(folder), slot(folder / "disc2", name="Super C", job=JOB + "2"))
    app.import_finished()
    assert row.state == "imported" and folder.is_dir() and not sab.deletes


def test_a_failed_import_keeps_the_download(tmp_path):
    folder = download(tmp_path, file="readme.txt")
    app, sab, row, _root = service(tmp_path, slot(folder))
    assert not app.import_finished()[0]["ok"]
    assert row.state == "import-failed" and folder.is_dir() and not sab.deletes


def test_a_job_matched_only_by_title_is_kept(tmp_path):
    folder = download(tmp_path)
    app, sab, row, _root = service(tmp_path, slot(folder), job="")
    app.import_finished()
    assert row.state == "imported" and folder.is_dir() and not sab.deletes


def test_a_job_another_request_waits_for_is_kept(tmp_path):
    folder = download(tmp_path)
    app, sab, row, _root = service(tmp_path, slot(folder))
    app.queue.append(QueueItem("Super C", "nes", NAME, 0, "import-review",
                               download_id=JOB, download_client="sab-1"))
    app.import_finished()
    assert row.state == "imported" and folder.is_dir() and not sab.deletes


def test_nothing_is_deleted_when_the_import_could_not_be_saved(tmp_path, monkeypatch):
    folder = download(tmp_path)
    app, sab, _row, _root = service(tmp_path, slot(folder))
    save = app.store.save

    def full_disk(*args, raise_on_error=False, **kw):
        if raise_on_error:
            raise OSError("no space left")
        return save(*args, **kw)

    monkeypatch.setattr(app.store, "save", full_disk)
    app.import_finished()
    assert folder.is_dir() and not sab.deletes


def test_a_folder_that_cannot_be_deleted_keeps_its_history_entry(tmp_path, monkeypatch):
    folder = download(tmp_path)
    app, sab, row, _root = service(tmp_path, slot(folder))

    def refuse(_folder):
        raise PermissionError("read-only")

    monkeypatch.setattr("romarr.app.delete_folder", refuse)
    app.import_finished()
    assert row.state == "imported" and folder.is_dir() and not sab.deletes


def test_a_refused_history_delete_does_not_fail_the_import(tmp_path):
    folder = download(tmp_path)
    app, sab, row, _root = service(tmp_path, slot(folder))
    sab.refuse = True
    assert app.import_finished()[0]["ok"]
    assert row.state == "imported" and not folder.exists()


# --- which folder is the job's ----------------------------------------------

def test_a_single_file_is_reported_as_the_file_in_its_folder(tmp_path):
    folder = download(tmp_path)
    file = folder / "Contra (USA).nes"
    assert job_folder(str(file), file, NAME) == (folder, "")


@pytest.mark.parametrize("folder, job", [
    ("Game.1", "Game"),                          # the name was taken
    ("Ratchet - Clank", "Ratchet: Clank"),       # refused by the file system
])
def test_sabnzbds_own_changes_to_the_name_are_recognised(tmp_path, folder, job):
    where = download(tmp_path, folder)
    assert job_folder(str(where), where, job) == (where, "")


@pytest.mark.parametrize("job", [NAME, "", "...", "complet"])
def test_a_folder_shared_by_jobs_is_never_deleted(tmp_path, job):
    """A category folder ending in * puts every job straight into it."""
    shared = download(tmp_path).parent
    (shared / "game.nes").write_bytes(b"x")
    assert job_folder(str(shared), shared, job)[0] is None
    assert job_folder(str(shared / "game.nes"), shared / "game.nes", job)[0] is None


def test_a_folder_another_job_uses_is_kept(tmp_path):
    where = download(tmp_path)
    assert job_folder(str(where), where, NAME, others=[str(where / "disc2")])[0] is None
    assert job_folder(str(where), where, NAME, others=[str(where) + ".1", ""])[0] == where


def test_a_folder_that_overlaps_the_library_is_kept(tmp_path):
    where = download(tmp_path)
    for place in (where, where / "library", where.parent):
        assert job_folder(str(where), where, NAME, keep=[place])[0] is None


def test_a_climbing_path_is_refused(tmp_path):
    where = download(tmp_path)
    climbing = where / ".." / NAME
    assert job_folder(str(climbing), climbing, NAME)[0] is None


@pytest.mark.skipif(os.name == "nt", reason="links need a privilege on Windows")
def test_links_are_neither_deleted_through_nor_followed(tmp_path):
    outside = download(tmp_path, "keep")
    link = tmp_path / "complete" / NAME
    link.symlink_to(outside, target_is_directory=True)
    assert job_folder(str(link), link, NAME)[0] is None
    link.unlink()
    folder = download(tmp_path)
    (folder / "linked").symlink_to(outside, target_is_directory=True)
    app, _sab, _row, _root = service(tmp_path, slot(folder))
    assert app.import_finished()[0]["ok"]
    assert not folder.exists() and (outside / "Contra (USA).nes").is_file()


@pytest.mark.parametrize("job_id", ["all", "All", "completed", "failed", "", f"{JOB},{JOB}2", None])
def test_only_a_single_job_id_is_ever_sent(job_id):
    """SABnzbd reads "all" as the whole history."""
    sab = FakeSab()
    assert not SABnzbd(SabConfig("http://sab", "k"), session=sab).forget_completed(job_id)
    assert not sab.deletes


def test_mounted_descendant_directory_refuses_cleanup(tmp_path, monkeypatch):
    from pathlib import Path
    import romarr.completed_cleanup as cc

    where = download(tmp_path)
    mounted_sub = where / "mounted_sub"
    mounted_sub.mkdir()
    real_ismount = os.path.ismount
    monkeypatch.setattr(os.path, "ismount", lambda p: Path(p) == mounted_sub or real_ismount(p))
    folder, why = job_folder(str(where), where, NAME)
    assert folder is None and "mounted" in why

    # Same-device Linux bind mount detected via /proc/self/mountinfo even when os.path.ismount returns False.
    monkeypatch.setattr(os.path, "ismount", lambda _p: False)
    monkeypatch.setattr(cc.sys, "platform", "linux")
    monkeypatch.setattr(cc, "_linux_mount_points", lambda: [mounted_sub.resolve()])
    folder2, why2 = job_folder(str(where), where, NAME)
    assert folder2 is None and "mount" in why2

    # Unreadable mount table on Linux fails closed.
    monkeypatch.setattr(cc, "_linux_mount_points", lambda: None)
    folder3, why3 = job_folder(str(where), where, NAME)
    assert folder3 is None and "mount" in why3


def test_legacy_unassigned_queue_row_and_secondary_library_keep_download(tmp_path):
    # Legacy pending row with empty download_client prevents deletion of shared job_id.
    where = download(tmp_path)
    app, sab, row, _root = service(tmp_path, slot(where))
    from romarr.store import QueueItem
    app.queue.append(QueueItem(
        id="legacy-pending", game=row.game, platform=row.platform,
        release=row.release, release_id="legacy-rel", indexer="nzb",
        seeders=0, state="grabbed", download_client="", download_id=JOB,
    ))
    assert app.import_finished()[0]["ok"]
    assert where.exists() and not sab.deletes

    # Another configured library inside the job folder must also be protected.
    where2 = download(tmp_path / "run2")
    other_lib = where2 / "other-library"
    other_lib.mkdir()
    app2, sab2, _row2, _root2 = service(tmp_path / "run2", slot(where2))
    app2.store.put_item("libraries", {"id": "lib-extra", "type": "folder", "name": "Extra", "path": str(other_lib), "enable": True})
    assert app2.import_finished()[0]["ok"]
    assert where2.exists() and other_lib.exists() and not sab2.deletes
