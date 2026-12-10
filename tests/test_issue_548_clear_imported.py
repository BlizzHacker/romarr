"""Clear imported rows from the queue, by hand or after a set time (#548)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from romarr.store import QueueItem


def _service(tmp_path):
    from romarr.app import ROMarr

    return ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"),
                   "LIBRARY_PATH": str(tmp_path / "roms")})


def _row(state, *, at, imported_at=""):
    return QueueItem(game=f"{state} {at}", platform="snes", release="r", seeders=1,
                     state=state, at=at, imported_at=imported_at)


def test_clear_button_removes_only_imported_rows(tmp_path):
    service = _service(tmp_path)
    now = datetime.now(timezone.utc).isoformat()
    service.queue[:] = [_row("imported", at=now), _row("grabbed", at=now),
                        _row("failed", at=now)]
    assert service.clear_queue("imported") == {"ok": True, "removed": 1}
    assert sorted(q.state for q in service.queue) == ["failed", "grabbed"]


def test_imported_rows_clear_after_the_configured_hours(tmp_path):
    service = _service(tmp_path)
    now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    old = (now - timedelta(hours=30)).isoformat()
    recent = (now - timedelta(hours=2)).isoformat()
    service.queue[:] = [
        _row("imported", at=old, imported_at=old),
        _row("imported", at=old, imported_at=recent),   # grabbed long ago, imported lately
        _row("imported", at=old),                       # predates imported_at
        _row("grabbed", at=old),
    ]
    assert service.clear_old_imported(now) == 0         # off by default
    service.store.update_settings({"auto_clear_imported_queue_hours": 24})
    assert service.clear_old_imported(now) == 2
    assert sorted((q.state, q.imported_at) for q in service.queue) == [
        ("grabbed", ""), ("imported", recent)]


@pytest.mark.parametrize("bad", [-1, 9000, "soon"])
def test_the_setting_is_validated(tmp_path, bad):
    service = _service(tmp_path)
    with pytest.raises(ValueError):
        service.store.update_settings({"auto_clear_imported_queue_hours": bad})
