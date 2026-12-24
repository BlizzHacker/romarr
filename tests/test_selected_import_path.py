"""Collection imports use persisted client identity, never collection-root guessing."""
from pathlib import Path
import zipfile
from copy import deepcopy
from types import SimpleNamespace
import pytest
from romarr.app import ROMarr
from romarr.store import QueueItem, Store
from romarr.selective_import import selected_import_path
from romarr.library import import_rom
from romarr.platforms import resolve


@pytest.fixture
def selected(tmp_path):
    root = tmp_path / "downloads"
    path = root / "Collection" / "Sony - PlayStation 2" / "fixture.zip"
    path.parent.mkdir(parents=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("fixture.iso", b"x" * (8 * 1024 * 1024))
    identity = {"path": path.relative_to(root).as_posix(), "index": 3,
                "size": path.stat().st_size, "hash": "abc123"}
    queue = QueueItem("Fixture", "ps2", "Collection", 1, "grabbed",
                      file_selection_required=True, selected_file=identity)
    row = {"index": 3, "name": identity["path"], "size": identity["size"],
           "progress": 1, "priority": 1}
    torrent = {"hash": "abc123", "name": "Collection", "save_path": str(root),
               "content_path": str(root / "Collection")}
    client = SimpleNamespace(torrent_files=lambda _: [row])
    return queue, torrent, client, row, path


@pytest.mark.parametrize("prefix", ["", "extra-top-folder/"])
def test_imports_only_exact_nested_zip_with_unrelated_archives(selected, tmp_path, prefix):
    queue, torrent, client, row, path = selected
    if prefix:
        new = Path(torrent["save_path"]) / prefix / queue.selected_file["path"]
        new.parent.mkdir(parents=True)
        path.rename(new)
        path = new
        queue.selected_file["path"] = prefix + queue.selected_file["path"]
        row["name"] = queue.selected_file["path"]
    other = path.parent / "unrelated.zip"
    with zipfile.ZipFile(other, "w") as archive:
        archive.writestr("other.iso", b"x" * (8 * 1024 * 1024))
    source = selected_import_path(queue, torrent, client)
    assert source == path
    outcomes = import_rom(source, resolve("ps2"), tmp_path / "library")
    assert len(outcomes) == 1 and outcomes[0].ok
    assert path.exists() and other.exists()
    assert not list((tmp_path / "library").rglob("other.iso"))


@pytest.mark.parametrize("change", ["missing", "duplicate", "index", "name", "size", "incomplete", "deselected", "hash", "root", "legacy"])
def test_invalid_or_changed_identity_fails_closed(selected, change):
    queue, torrent, client, row, path = selected
    if change == "missing": client.torrent_files = lambda _: []
    elif change == "duplicate": client.torrent_files = lambda _: [row, deepcopy(row)]
    elif change == "index": row["index"] = 4
    elif change == "name": row["name"] = "different.zip"
    elif change == "size": row["size"] += 1
    elif change == "incomplete": row["progress"] = .9
    elif change == "deselected": row["priority"] = 0
    elif change == "hash": torrent["hash"] = "wrong"
    elif change == "root": torrent["save_path"] = ""
    elif change == "legacy": queue.selected_file = {}
    with pytest.raises(ValueError):
        selected_import_path(queue, torrent, client)
    assert path.exists()


@pytest.mark.parametrize("unsafe", ["../outside.zip", "/outside.zip", "C:/outside.zip", "folder/../../outside.zip"])
def test_traversal_refused(selected, unsafe):
    queue, torrent, client, row, path = selected
    queue.selected_file["path"] = row["name"] = unsafe
    with pytest.raises(ValueError, match="unsafe"):
        selected_import_path(queue, torrent, client)


def test_symlink_escape_refused(selected, tmp_path):
    queue, torrent, client, row, path = selected
    outside = tmp_path / "outside.zip"
    path.rename(outside)
    path.symlink_to(outside)
    with pytest.raises(ValueError, match="escapes"):
        selected_import_path(queue, torrent, client)


def test_selection_survives_restart(selected, tmp_path):
    queue, torrent, client, row, path = selected
    state = tmp_path / "state.json"
    store = Store(state)
    store.enqueue(queue)
    loaded = Store(state).queue[0]
    assert loaded.file_selection_required
    assert loaded.selected_file == queue.selected_file
    assert selected_import_path(loaded, torrent, client) == path


def test_legacy_minerva_queue_is_flagged_without_importing_collection(selected, tmp_path):
    queue, torrent, client, row, path = selected
    queue.file_selection_required = False
    queue.selected_file = {}
    queue.indexer = "hub:minerva-archive"
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json")})
    service.queue.append(queue)
    client.configured = True
    client.completed = lambda: [torrent]
    service.clients = [client]
    result = service.import_finished()
    assert queue.state == "import-failed"
    assert "identity is missing" in result[0]["reason"]
    assert path.exists()


def test_import_sweep_opens_exact_archive_above_platform_directory(selected, tmp_path):
    queue, torrent, client, row, path = selected
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"),
                      "LIBRARY_PATH": str(tmp_path / "library"), "LIBRARY_KIND": "folder"})
    service.store.settings.update(rescan_after_import=False, reconcile_after_import=False)
    service.queue.append(queue)
    client.configured = True
    client.completed = lambda: [torrent]
    service.clients = [client]
    results = service.import_finished()
    assert results[0]["ok"] is True
    assert queue.state == "imported"
    assert queue.imported_paths and Path(queue.imported_paths[0]).exists()
    assert path.exists()


def test_remote_save_root_mapping_is_applied_before_member_resolution(selected):
    queue, torrent, client, row, path = selected
    local = torrent["save_path"]
    torrent["save_path"] = "/remote/downloads"
    mappings = [{"remote": "/remote/downloads", "local": local}]
    assert selected_import_path(queue, torrent, client, mappings) == path


def test_missing_local_member_never_falls_back_to_collection_root(selected):
    queue, torrent, client, row, path = selected
    path.unlink()
    with pytest.raises(FileNotFoundError, match="selected file not found"):
        selected_import_path(queue, torrent, client)


def test_unmapped_missing_save_root_names_remote_path_mapping(selected, tmp_path):
    queue, torrent, client, row, path = selected
    torrent["save_path"] = str(tmp_path / "missing-remote-root")
    with pytest.raises(FileNotFoundError, match="Remote Path Mapping"):
        selected_import_path(queue, torrent, client)


def test_empty_mapped_save_root_reports_empty_mount_hint(selected, tmp_path):
    queue, torrent, client, row, path = selected
    empty_mount = tmp_path / "empty-downloads"
    empty_mount.mkdir()
    torrent["save_path"] = "/remote-client-data"
    mappings = [{"remote": "/remote-client-data", "local": str(empty_mount)}]
    with pytest.raises(FileNotFoundError, match="and is empty"):
        selected_import_path(queue, torrent, client, mappings)


def test_subfolder_remote_path_mapping_beats_broader_mapping(selected, tmp_path):
    queue, torrent, client, row, path = selected
    local_collection = Path(torrent["save_path"]) / "Collection"
    wrong_global = tmp_path / "wrong-global"
    wrong_global.mkdir()
    remote_root = (tmp_path / "remote-root").as_posix()
    torrent["save_path"] = remote_root
    mappings = [
        {"remote": remote_root, "local": str(wrong_global)},
        {"remote": f"{remote_root}/Collection", "local": str(local_collection)},
    ]
    assert selected_import_path(queue, torrent, client, mappings) == path


def test_windows_backslash_subfolder_mapping_beats_broader_mapping(selected, tmp_path):
    queue, torrent, client, row, path = selected
    local_collection = Path(torrent["save_path"]) / "Collection"
    wrong_global = tmp_path / "wrong-global"
    wrong_global.mkdir()
    torrent["save_path"] = r"C:\data"
    mappings = [
        {"remote": r"C:\data", "local": str(wrong_global)},
        {"remote": r"C:\data\Collection", "local": str(local_collection)},
    ]
    assert selected_import_path(queue, torrent, client, mappings) == path


def test_posix_save_path_with_literal_backslash_keeps_posix_separator(selected):
    queue, torrent, client, row, path = selected
    local_collection = Path(torrent["save_path"]) / "Collection"
    torrent["save_path"] = r"/data/Games\ROMs"
    mappings = [{"remote": r"/data/Games\ROMs/Collection", "local": str(local_collection)}]
    assert selected_import_path(queue, torrent, client, mappings) == path


def test_map_remote_path_preserves_literal_backslash_in_posix_paths():
    import os
    from romarr.library import map_remote_path

    mapped = map_remote_path(
        r"/data/Games\ROMs/Collection/game.sfc",
        [{"remote": "/data", "local": "/mnt"}],
    )
    assert mapped == Path("/mnt") / r"Games\ROMs/Collection/game.sfc"
    if os.name == "posix":
        assert r"Games\ROMs" in mapped.parts


def test_complete_save_path_shown_in_missing_file_diagnostic(selected, tmp_path):
    queue, torrent, client, row, path = selected
    mapped_root = tmp_path / "mapped-downloads"
    (mapped_root / "complete").mkdir(parents=True)
    torrent["save_path"] = "/data/complete"
    mappings = [{"remote": "/data", "local": str(mapped_root)}]
    with pytest.raises(FileNotFoundError) as exc_info:
        selected_import_path(queue, torrent, client, mappings)
    assert "'/data/complete'" in str(exc_info.value)


def test_per_client_subfolder_mapping_beats_longer_global_mapping(selected, tmp_path):
    queue, torrent, client, row, path = selected
    local_collection = Path(torrent["save_path"]) / "Collection"
    # Place an identically sized decoy file under a deeper global mapping so
    # falling through to the global mapping would silently import the wrong ROM.
    decoy_dir = tmp_path / "other-client"
    decoy_dir.mkdir()
    decoy_zip = decoy_dir / "fixture.zip"
    with zipfile.ZipFile(decoy_zip, "w") as archive:
        archive.writestr("decoy01.iso", b"y" * (8 * 1024 * 1024))
    assert decoy_zip.stat().st_size == path.stat().st_size

    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"),
                      "LIBRARY_PATH": str(tmp_path / "library"), "LIBRARY_KIND": "folder"})
    service.store.settings.update(
        rescan_after_import=False,
        reconcile_after_import=False,
        remote_path_mappings=[
            {"remote": "/data/Collection/Sony - PlayStation 2", "local": str(decoy_dir)},
        ],
    )
    torrent["save_path"] = "/data"
    torrent["content_path"] = "/data/Collection"
    client.configured = True
    client.romarr_id = "qbt-main"
    client.romarr_path_mapping = {"remote": "/data/Collection", "local": str(local_collection)}
    client.completed = lambda: [torrent]
    queue.download_client = "qbt-main"
    service.queue.append(queue)
    service.clients = [client]

    # Verify both preview and import_finished select the per-client file, not the decoy.
    plan = service.queue_import_plan(0, {}, row_id=queue.id)
    assert plan.get("error") is None
    primaries = [entry["primary"] for entry in plan["preview"]["items"]]
    assert primaries == ["fixture.iso"]

    results = service.import_finished()
    assert results[0]["ok"] is True
    assert queue.state == "imported"
    imported = [Path(p) for p in queue.imported_paths]
    assert any(p.name == "fixture.iso" for p in imported)
    assert not any(p.name == "decoy01.iso" for p in imported)
