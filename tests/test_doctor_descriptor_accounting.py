"""Check ordinary read accounting with a tiny local fixture."""
from romarr import library_doctor as doctor


def test_failed_read_still_counts(tmp_path, monkeypatch):
    """Verifies that a read failure after partial consumption still decrements the inventory budget."""
    path = tmp_path/"sample.cue"
    path.write_bytes(b"test")
    budget = doctor._InventoryBudget(descriptor_bytes=200)
    called = []

    def fail_after_read(base, path, expected, identity, limit):
        """Simulates a read operation that records the filename before raising an OSError."""
        called.append(path.name)
        raise OSError("fixture: an error was reported after reading four bytes")

    monkeypatch.setattr(doctor, "_read_inventory_descriptor", fail_after_read)
    report = doctor.scan_library_health(tmp_path, inventory_budget=budget)
    assert called == ["sample.cue"]
    assert report["coverage_complete"] is False
    assert 0 <= budget.descriptor_bytes <= 196


def test_success_charges_actual_bytes(tmp_path):
    """Confirms that a successful read deducts the exact number of bytes from the budget."""
    data = b'FILE "track.bin" BINARY\n'
    (tmp_path/"sample.cue").write_bytes(data)
    (tmp_path/"track.bin").write_bytes(b"track")
    budget = doctor._InventoryBudget(descriptor_bytes=200)
    report = doctor.scan_library_health(tmp_path, inventory_budget=budget)
    assert report["coverage_complete"] is True
    assert budget.descriptor_bytes == 200 - len(data)


def test_file_and_bounded_parsers_agree(tmp_path):
    """Ensures that file-based and line-bounded parsers return identical track lists for supported formats."""
    fixtures = {
        "cue": ('FILE "first.bin" BINARY\nFILE "second.bin" BINARY\n', ["first.bin", "second.bin"]),
        "gdi": ('2\n1 0 4 2352 "first.bin" 0\n2 10 4 2352 "second.bin" 0\n', ["first.bin", "second.bin"]),
        "m3u": ("# playlist\nfirst.bin\nsecond.bin\n", ["first.bin", "second.bin"]),
    }
    for ext, (text, names) in fixtures.items():
        path = tmp_path / f"sample.{ext}"
        path.write_text(text)
        assert getattr(doctor, f"_parse_{ext}_tracks")(path) == names
        assert getattr(doctor, f"_parse_{ext}_lines")(text.splitlines(), stop_after=1) == names[:1]


def test_scoped_descriptor_snapshot_matches_open_file(tmp_path):
    """The shared snapshot and opened stream use comparable file identity."""
    import os

    base = tmp_path.resolve()
    descriptor = base / "ordinary.cue"
    payload = b'FILE "track.bin" BINARY\n'
    descriptor.write_bytes(payload)
    root = base.stat()
    identity = (root.st_dev, root.st_ino)
    snapshot = doctor._scoped_stat(base, descriptor, identity)
    assert os.path.samestat(snapshot, descriptor.stat())
    assert doctor._read_inventory_descriptor(base, descriptor, snapshot, identity, 256) == payload


def test_directory_budget_reports_truncated_without_losing_admitted_files(tmp_path):
    """Directory admission limits mark coverage partial while retaining scanned files."""
    (tmp_path / "root.bin").write_bytes(b"root")
    for name in ("first", "second"):
        child = tmp_path / name
        child.mkdir()
        (child / f"{name}.bin").write_bytes(b"child")

    report = doctor.scan_library_health(tmp_path, inventory_budget=doctor._InventoryBudget(directories=2))

    assert report["truncated"] is True
    assert report["coverage_complete"] is False
    assert report["total_files"] == 2
    assert report["health_score"] == 100


def test_directory_budget_exact_fit_is_complete(tmp_path):
    """An admitted child at the exact directory limit does not truncate traversal."""
    child = tmp_path / "child"
    child.mkdir()
    (child / "track.bin").write_bytes(b"data")
    report = doctor.scan_library_health(tmp_path, inventory_budget=doctor._InventoryBudget(directories=2))
    assert report["truncated"] is False
    assert report["coverage_complete"] is True
    assert report["total_files"] == 1
    assert report["health_score"] == 100


def test_directory_budget_root_only_preserves_root_files(tmp_path):
    """A rejected child cannot prevent counting an already admitted root file."""
    (tmp_path / "root.bin").write_bytes(b"data")
    (tmp_path / "child").mkdir()
    report = doctor.scan_library_health(tmp_path, inventory_budget=doctor._InventoryBudget(directories=1))
    assert report["truncated"] is True
    assert report["coverage_complete"] is False
    assert report["total_files"] == 1


def test_descriptor_modified_without_size_change_is_not_read(tmp_path):
    """A descriptor replaced in place with same-size content has a different snapshot."""
    import os

    import pytest

    base = tmp_path.resolve()
    path = base / "game.cue"
    path.write_bytes(b'FILE "one.bin" BINARY\n')
    st = base.stat()
    identity = (st.st_dev, st.st_ino)
    expected = doctor._scoped_stat(base, path, identity)
    path.write_bytes(b'FILE "two.bin" BINARY\n')
    os.utime(path, ns=(expected.st_atime_ns, expected.st_mtime_ns + 2_000_000_000))
    with pytest.raises(ValueError, match="Descriptor changed"):
        doctor._read_inventory_descriptor(base, path, expected, identity, 256)
