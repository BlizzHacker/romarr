"""Play journal and screenshot gallery per game (competitor gap #7)."""
from __future__ import annotations

import base64
import datetime as dt
import json
import sqlite3
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from romarr.app import ROMarr, make_handler
from romarr.play_journal import MAX_IMAGE_BYTES, PlayJournal, image_type

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 16


@pytest.fixture
def journal(tmp_path):
    return PlayJournal(tmp_path / "backlog.db", tmp_path / "screenshots")


def test_image_type_trusts_bytes_not_names():
    assert image_type(PNG) == ("image/png", "png")
    assert image_type(JPEG) == ("image/jpeg", "jpg")
    assert image_type(WEBP) == ("image/webp", "webp")
    assert image_type(b"<svg onload=alert(1)>") is None
    assert image_type(b"<html>") is None


def test_entries_are_dated_newest_first_and_validated(journal):
    key = journal.key(title="Ocarina of Time", platform="N64")
    assert key == "n64:ocarina of time"
    journal.add_entry(title="Ocarina of Time", platform="n64", played_on="2026-12-01", minutes=90, note="Forest Temple")
    journal.add_entry(game_key=key, played_on="2026-12-05", note="Water Temple, finally")
    rows = journal.entries(key)
    assert [(r["played_on"], r["minutes"]) for r in rows] == [("2026-12-05", 0), ("2026-12-01", 90)]
    today = journal.add_entry(game_key=key, minutes="30")
    assert today["played_on"] == dt.date.today().isoformat()
    future = (dt.date.today() + dt.timedelta(days=5)).isoformat()
    for bad in ({"played_on": "yesterday", "note": "x"}, {"played_on": future, "note": "x"},
                {"minutes": -1}, {"minutes": 5000}, {"minutes": True}, {"note": "  "}):
        with pytest.raises(ValueError):
            journal.add_entry(game_key=key, **bad)
    with pytest.raises(ValueError):
        journal.add_entry(note="no game")
    assert journal.delete_entry(rows[0]["id"]) and not journal.delete_entry(rows[0]["id"])


def test_screenshots_store_serve_and_delete(journal, tmp_path):
    key = journal.key(title="Metroid", platform="nes")
    a = journal.add_screenshot(data=PNG, game_key=key, caption="Mother Brain")
    b = journal.add_screenshot(data=PNG, game_key=key)  # same bytes, one file
    assert [s["id"] for s in journal.screenshots(key)] == [b["id"], a["id"]]
    assert journal.screenshot_file(a["id"]) == (PNG, "image/png")
    files = list((tmp_path / "screenshots").rglob("*.png"))
    assert len(files) == 1
    assert journal.delete_screenshot(a["id"]) and files[0].exists()
    assert journal.delete_screenshot(b["id"]) and not files[0].exists()
    assert journal.screenshot_file(b["id"]) is None
    with pytest.raises(ValueError, match="PNG, JPEG"):
        journal.add_screenshot(data=b"GIF8 nope", game_key=key)
    with pytest.raises(ValueError, match="at most"):
        journal.add_screenshot(data=PNG + b"\x00" * MAX_IMAGE_BYTES, game_key=key)


def test_a_tampered_row_cannot_serve_a_file_outside_the_folder(journal, tmp_path):
    shot = journal.add_screenshot(data=PNG, title="x")
    (tmp_path / "secret.png").write_bytes(PNG)
    with sqlite3.connect(journal.db_path) as con:
        con.execute("UPDATE play_screenshots SET file = '../secret.png' WHERE id = ?", (shot["id"],))
    assert journal.screenshot_file(shot["id"]) is None


@pytest.fixture
def server(tmp_path):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def call(base, path, body=None, raw=False):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method="POST" if data else "GET")
    req.add_header("X-Api-Key", "k")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            payload = r.read()
            return r.status, (r.headers, payload) if raw else json.loads(payload)
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def test_routes_round_trip(server):
    game = {"title": "Super Metroid", "platform": "snes"}
    code, out = call(server, "/api/v1/backlog/journal", {**game, "played_on": "2026-12-06", "minutes": 45, "note": "Kraid"})
    assert code == 200 and out["item"]["minutes"] == 45
    code, out = call(server, "/api/v1/backlog/screenshot",
                     {**game, "caption": "Kraid", "data": base64.b64encode(PNG).decode()})
    assert code == 200, out
    shot = out["item"]["id"]
    code, out = call(server, "/api/v1/backlog/journal?title=Super%20Metroid&platform=snes")
    assert code == 200 and out["game_key"] == "snes:super metroid"
    assert [e["note"] for e in out["entries"]] == ["Kraid"]
    assert [s["caption"] for s in out["screenshots"]] == ["Kraid"]
    code, (headers, payload) = call(server, f"/api/v1/backlog/screenshot?id={shot}", raw=True)
    assert code == 200 and payload == PNG
    assert headers["Content-Type"] == "image/png"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert call(server, "/api/v1/backlog/screenshot?id=999")[0] == 404
    assert call(server, "/api/v1/backlog/screenshot?id=abc")[0] == 404
    assert call(server, "/api/v1/backlog/screenshot/delete", {"id": shot}) == (200, {"ok": True})
    assert call(server, "/api/v1/backlog/journal/delete", {"id": 999})[0] == 404


def test_with_a_database_the_routes_use_it_and_a_stop_leaves_the_file(tmp_path):
    PlayJournal(tmp_path / "backlog.db", tmp_path / "screenshots").add_entry(
        title="Super Metroid", platform="snes", minutes=30)
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k",
                      "ROMARR_DATABASE_URL": f"sqlite:///{tmp_path}/state.db"})
    before = (tmp_path / "backlog.db").read_bytes()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    game = {"title": "Super Metroid", "platform": "snes"}
    try:
        assert call(base, "/api/v1/backlog", {**game, "status": "playing"})[0] == 200
        assert call(base, "/api/v1/backlog", {"title": "Mega Man X", "status": "owned"})[0] == 200
        assert call(base, "/api/v1/backlog/journal", {**game, "minutes": 45})[1]["item"]["id"] == 2
        shot = call(base, "/api/v1/backlog/screenshot", {**game, "data": base64.b64encode(PNG).decode()})
        code, (_, payload) = call(base, f"/api/v1/backlog/screenshot?id={shot[1]['item']['id']}", raw=True)
        assert code == 200 and payload == PNG
        _, out = call(base, "/api/v1/backlog/journal?title=Super%20Metroid&platform=snes")
        assert out["play_time"]["seconds"] == 75 * 60 and len(out["screenshots"]) == 1
        _, out = call(base, "/api/v1/backlog?never_played=1")
        assert [item["title"] for item in out["items"]] == ["Mega Man X"]
        assert call(base, "/api/v1/backlog/roulette?never_played=1")[1]["pick"]["title"] == "Mega Man X"
        assert call(base, "/api/v1/stats")[1]["play_time"]["sessions"] == 2
    finally:
        httpd.shutdown()
        httpd.server_close()
        assert (tmp_path / "backlog.db").read_bytes() == before
        service.store.close()
    left = PlayJournal(tmp_path / "backlog.db", tmp_path / "screenshots")
    assert left.summary() == {"seconds": 75 * 60, "games": 1, "sessions": 2}
    assert left.screenshot_file(1) == (PNG, "image/png")


def test_a_damaged_backlog_does_not_stop_romarr_and_is_left_alone(tmp_path):
    (tmp_path / "backlog.db").write_bytes(b"x" * 5000)
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k",
                      "ROMARR_DATABASE_URL": f"sqlite:///{tmp_path}/state.db"})
    for use in (service.play_journal().summary, service.backlog_store().list_entries):
        with pytest.raises(OSError, match="could not be moved"):
            use()
    service.store.close()
    assert (tmp_path / "backlog.db").read_bytes() == b"x" * 5000


def test_routes_refuse_bad_uploads(server):
    game = {"title": "Zelda", "platform": "nes"}
    code, out = call(server, "/api/v1/backlog/screenshot", {**game, "data": "not base64!!"})
    assert code == 400 and "base64" in out["error"]
    code, out = call(server, "/api/v1/backlog/screenshot",
                     {**game, "data": base64.b64encode(b"<svg/>").decode()})
    assert code == 400 and "PNG" in out["error"]
    code, out = call(server, "/api/v1/backlog/journal", {**game, "minutes": "lots"})
    assert code == 400
    assert call(server, "/api/v1/backlog/journal")[0] == 400


def test_an_oversized_upload_is_refused_before_it_is_read(server):
    big = b"x" * (MAX_IMAGE_BYTES * 4 // 3 + 70 * 1024)
    req = urllib.request.Request(server + "/api/v1/backlog/screenshot", data=big, method="POST")
    req.add_header("X-Api-Key", "k")
    req.add_header("Content-Type", "application/json")
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(req, timeout=20)
    assert exc.value.code == 413
