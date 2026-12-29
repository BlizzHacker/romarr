"""Compatibility tests for ArrDock and *arr mobile/dashboard companions."""
from romarr.app import ROMarr
from romarr.download_monitor import _empty_snapshot, monitor_snapshot


def test_system_status_exposes_arrdock_count_fields(tmp_path):
    app = ROMarr({
        "ROMARR_DATA": str(tmp_path / "app.json"),
        "LIBRARY_PATH": str(tmp_path / "roms"),
    })
    app._count_cache = (42, 0.0)
    app.store.want("Chrono Trigger", "snes")
    status = app.status()
    assert status["version"]
    assert status["games_count"] == 42
    assert status["wanted_count"] == 1
    assert status["queue_count"] == 0


def test_download_monitor_exposes_total_speed_bps_and_total_count(tmp_path):
    empty = _empty_snapshot(enabled=True)
    assert empty["summary"]["total_speed_bps"] == 0
    assert empty["summary"]["total_count"] == 0

    app = ROMarr({
        "ROMARR_DATA": str(tmp_path / "app.json"),
        "LIBRARY_PATH": str(tmp_path / "roms"),
    })
    snap = monitor_snapshot(app, force=True)
    summary = snap["summary"]
    assert "total_speed" in summary
    assert "total_speed_bps" in summary
    assert summary["total_speed_bps"] == summary["total_speed"]
    assert "total_count" in summary
    assert summary["total_count"] == len(snap["downloads"])
