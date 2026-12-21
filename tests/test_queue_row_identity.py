"""Queue actions change exactly the row they were asked about."""

from __future__ import annotations

import threading

import pytest

from romarr.app import QueueItem, ROMarr


def svc(tmp_path):
    return ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json")})


class WatchedLock:
    """A re-entrant lock that says when another thread is about to wait for it."""

    def __init__(self):
        self._lock = threading.RLock()
        self._owner = threading.get_ident()
        self.reached = threading.Event()

    def __enter__(self):
        if threading.get_ident() != self._owner:
            self.reached.set()
        return self._lock.__enter__()

    def __exit__(self, *exc):
        return self._lock.__exit__(*exc)


@pytest.mark.parametrize("act", [
    lambda s: s.queue_action(0, "remove"),
    lambda s: s.queue_action(0, "retry"),
    lambda s: s.clear_queue("failed"),
    lambda s: s.clear_old_imported(),
], ids=["remove", "retry", "clear", "clear-old-imported"])
def test_a_grab_recorded_while_rows_are_removed_keeps_its_row(tmp_path, monkeypatch, act):
    """The removal waits for the store while a grab adds its row."""
    s = svc(tmp_path)
    s.store.settings["auto_clear_imported_queue_hours"] = 1
    monkeypatch.setattr(s, "request", lambda game, platform: {"ok": True})
    s.queue = [QueueItem("Super Metroid", "snes", "", 0, "failed"),
               QueueItem("Mega Man X", "snes", "", 0, "imported",
                         at="2020-01-01T00:00:00+00:00")]
    lock = s.store._lock = WatchedLock()
    remover = threading.Thread(target=act, args=(s,))
    with lock:
        remover.start()
        assert lock.reached.wait(10)
        s.store.enqueue(QueueItem("Space Hunter", "snes", "Space Hunter (USA)", 5, "grabbed"))
    remover.join(10)
    assert not remover.is_alive()
    games = [row.game for row in s.queue]
    assert "Space Hunter" in games
    assert len(games) == 2, "the row it was asked to remove is gone"


def test_a_row_already_removed_is_not_requested_again(tmp_path, monkeypatch):
    """Retry on a row something else just dealt with does not request it twice."""
    s = svc(tmp_path)
    s.queue = [QueueItem("Super Metroid", "snes", "", 0, "failed")]
    lock = s.store._lock = WatchedLock()
    asked, answers = [], []
    monkeypatch.setattr(s, "request", lambda game, platform: asked.append(game) or {"ok": True})
    retry = threading.Thread(target=lambda: answers.append(s.queue_action(0, "retry")))
    with lock:
        retry.start()
        assert lock.reached.wait(10)
        s.store.queue = []
    retry.join(10)
    assert not retry.is_alive()
    assert asked == []
    assert answers == [{"ok": False, "error": "no such queue item"}]
