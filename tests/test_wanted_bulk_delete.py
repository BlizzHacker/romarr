"""Tests for multi-select bulk deletion of Monitored / Wishlist items (#793)."""

import http.client
import json
from http.server import ThreadingHTTPServer
from threading import Thread

from romarr.app import ROMarr, make_handler
from romarr.store import WantedItem
from romarr.ui import JS


def _post_json(port: int, path: str, payload: dict, api_key: str) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    body = json.dumps(payload).encode("utf-8")
    conn.request(
        "POST",
        path,
        body=body,
        headers={
            "Content-Type": "application/json",
            "Content-Length": str(len(body)),
            "X-Api-Key": api_key,
        },
    )
    resp = conn.getresponse()
    raw = resp.read()
    status = resp.status
    conn.close()
    return status, json.loads(raw.decode("utf-8"))


def test_bulk_delete_mixed_monitored_and_wishlist(tmp_path):
    """POST /api/v1/wanted/missing/bulk-delete drops selected items and keeps others."""
    api_key = "test-bulk-key-123"
    app = ROMarr({
        "ROMARR_DATA": str(tmp_path / "app.json"),
        "LIBRARY_PATH": str(tmp_path / "roms"),
        "ROMARR_API_KEY": api_key,
    })
    app.store.want("Chrono Trigger", "snes", monitored=True)
    app.store.want("EarthBound", "snes", monitored=False)
    app.store.want("Super Metroid", "snes", monitored=True)
    app.store.want("Minish Cap", "gba", monitored=False)

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, data = _post_json(
            server.server_port,
            "/api/v1/wanted/missing/bulk-delete",
            {
                "items": [
                    {"game": "chrono trigger", "platform": "Super Nintendo"},
                    {"game": "EarthBound", "platform": "snes"},
                    {"game": "Does Not Exist", "platform": "gba"},
                ]
            },
            api_key,
        )
        assert status == 200
        assert data == {"ok": True, "deleted": 2, "requested": 3}
        remaining = {(w["game"], w["platform"]) for w in app.store.missing()}
        assert remaining == {("Super Metroid", "snes"), ("Minish Cap", "gba")}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_bulk_delete_800_wishlist_items_in_one_call(tmp_path):
    """Clearing 800 wishlist items succeeds in one request and records one summary event."""
    api_key = "test-bulk-800-key"
    app = ROMarr({
        "ROMARR_DATA": str(tmp_path / "app.json"),
        "LIBRARY_PATH": str(tmp_path / "roms"),
        "ROMARR_API_KEY": api_key,
    })
    for i in range(800):
        app.store.wanted.append(WantedItem(game=f"Game {i}", platform="gba", monitored=False))
    app.store.save()

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        payload = {"items": [{"game": f"Game {i}", "platform": "gba"} for i in range(800)]}
        status, data = _post_json(
            server.server_port,
            "/api/v1/wanted/missing/bulk-delete",
            payload,
            api_key,
        )
        assert status == 200
        assert data == {"ok": True, "deleted": 800, "requested": 800}
        assert app.store.missing() == []
        ignored = [e for e in app.store.history() if e["kind"] == "ignored"]
        assert len(ignored) == 1
        assert "800" in ignored[0]["detail"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_bulk_delete_validation_errors(tmp_path):
    """Invalid payloads return 400 with clear errors."""
    api_key = "test-bulk-val-key"
    app = ROMarr({
        "ROMARR_DATA": str(tmp_path / "app.json"),
        "LIBRARY_PATH": str(tmp_path / "roms"),
        "ROMARR_API_KEY": api_key,
    })
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, _ = _post_json(server.server_port, "/api/v1/wanted/missing/bulk-delete", {"items": []}, api_key)
        assert status == 400

        status, _ = _post_json(
            server.server_port,
            "/api/v1/wanted/missing/bulk-delete",
            {"items": [{"game": "Only Game"}]},
            api_key,
        )
        assert status == 400

        status, _ = _post_json(
            server.server_port,
            "/api/v1/wanted/missing/bulk-delete",
            {"items": [{"game": f"G{i}", "platform": "gba"} for i in range(5001)]},
            api_key,
        )
        assert status == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_wanted_ui_includes_multiselect_controls():
    """Wanted/Wishlist view exposes multi-select checkboxes and bulk delete endpoint."""
    assert 'id="w-sel-all"' in JS
    assert 'class="w-sel"' in JS
    assert 'id="w-bulk-drop"' in JS
    assert "/api/v1/wanted/missing/bulk-delete" in JS
