"""A collection set must wait for room in the Queue, and say so.

A user started a Game Boy Color set while the Queue sat at 500 of 500. Every
scheduled pass still grabbed its slice; the cap then threw out the oldest
rows, downloads still running among them, and those finished in the client
with nothing left to import them. The set looked stuck while work piled up
out of sight. Now the cap never drops a download in progress, a set takes
only as many titles as there is room for, and a waiting set says why.
"""

from __future__ import annotations

from romarr.app import QueueItem
from romarr.collections import Batch

from tests.test_collections_usability import _service


def _fill(service, count, state="grabbed"):
    for n in range(count):
        service.store.enqueue(QueueItem(f"Busy {n}", "gbc", f"Busy {n}", 1, state))


def test_a_set_waits_while_the_queue_is_full_and_says_why(tmp_path):
    service = _service(tmp_path)
    service.store.update_settings({"max_queue": 50})
    _fill(service, 50)
    asked = []
    service.request = lambda name, platform: asked.append(name) or {"ok": True}
    service.store.put_item("batches", Batch(id="n64", platform="n64", queue=["A", "B"]).to_dict())

    result = service.collection_tick()
    assert asked == []
    assert result["stepped"] == 0 and result["waiting"] == 1
    row = service.collection_status()["batches"][0]
    assert row["remaining"] == 2
    assert row["waiting"] == "waiting for room in the Queue (50 of 50 downloads in progress)"
    assert len(service.store.queue) == 50  # nothing in progress was dropped


def test_a_set_takes_only_the_room_there_is_then_resumes(tmp_path):
    service = _service(tmp_path)
    service.store.update_settings({"max_queue": 50})
    _fill(service, 48)
    asked = []
    service.request = lambda name, platform: asked.append(name) or {"ok": True}
    service.store.put_item("batches", Batch(id="b", platform="snes",
                                            queue=["A", "B", "C", "D"], per_pass=5).to_dict())
    service.collection_tick()
    assert asked == ["A", "B"]

    # Two downloads finish and import; the next pass picks up where it stopped.
    for row in service.store.queue[:2]:
        row.state = "imported"
    service.collection_tick()
    assert asked == ["A", "B", "C", "D"]
    assert service.collection_status()["batches"][0]["waiting"] == ""


def test_the_waiting_note_survives_a_restart(tmp_path):
    batch = Batch(id="b", platform="snes", queue=["A"], waiting="waiting for room")
    assert Batch.from_dict(batch.to_dict()).waiting == "waiting for room"
    assert Batch.from_dict({"id": "old", "platform": "snes"}).waiting == ""


def test_sets_in_progress_show_the_waiting_note():
    from romarr import ui
    assert "esc(x.waiting)" in ui.JS
