"""1.30.0 additions: database state, Redis cache, Discord status, DBI over USB,
stats card, leaderboard and the artwork compositor (#579 to #585).

Everything here runs without Redis, Discord, a Switch or a database server:
each module takes its transport as an argument, so the tests drive the real
protocol code against in-memory fakes on every platform CI runs.
"""
from __future__ import annotations

import io
import json
import secrets
import struct
import threading
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from romarr import (art_compose, dbi_usb, discord_presence, shared_cache, state_db,
                    stats_card)
from romarr.store import Store
from romarr.time_to_beat import TimeToBeat


# -- #579 state database ------------------------------------------------------

def test_parse_urls_and_hide_passwords(tmp_path):
    password = secrets.token_hex(16)
    url = state_db.parse_url(f"postgresql://romarr:{password}@db:5432/romarr")
    assert (url.kind, url.host, url.port, url.name) == ("postgresql", "db", 5432, "romarr")
    assert url.password == password
    assert password not in repr(url)
    assert password not in state_db.describe(url)
    assert state_db.parse_url("mariadb://u:p@db/romarr").kind == "mysql"
    lite = state_db.parse_url(f"sqlite:///{tmp_path}/state.db")
    assert state_db.describe(lite) == "SQLite (state.db)"
    assert state_db.describe(None) == "romarr.json file"
    with pytest.raises(ValueError):
        state_db.parse_url("ftp://nowhere")


def test_store_moves_json_into_sqlite_and_keeps_saving_there(tmp_path, monkeypatch):
    state = tmp_path / "romarr.json"
    first = Store(state, database=None)
    first.update_settings({"max_queue": 777})
    monkeypatch.setenv(state_db.ENV_VAR, f"sqlite:///{tmp_path}/state.db")
    moved = Store(state)
    assert moved.database is not None
    assert moved.settings["max_queue"] == 777  # copied across on first start
    assert state.exists()                     # the file is kept as a backup
    moved.update_settings({"max_queue": 900})
    again = Store(state)
    assert again.settings["max_queue"] == 900
    assert json.loads(state.read_text())["settings"]["max_queue"] == 777


# -- #583 shared cache ---------------------------------------------------------

class FakeRedis:
    """A socket that answers RESP like a one-key-space Redis."""

    def __init__(self):
        self.data: dict[bytes, bytes] = {}
        self.sent: list[list[bytes]] = []
        self._out = io.BytesIO()

    def settimeout(self, _):
        pass

    def makefile(self, _mode):
        return self

    def readline(self, _limit):
        return self._out.readline()

    def read(self, size):
        return self._out.read(size)

    def close(self):
        pass

    def sendall(self, raw: bytes):
        parts = raw.split(b"\r\n")
        args = [parts[i] for i in range(2, len(parts) - 1, 2)]
        self.sent.append(args)
        cmd = args[0].upper()
        if cmd == b"GET":
            value = self.data.get(args[1])
            reply = b"$-1\r\n" if value is None else b"$%d\r\n%s\r\n" % (len(value), value)
        elif cmd == b"SET":
            self.data[args[1]] = args[2]
            reply = b"+OK\r\n"
        elif cmd in (b"PING",):
            reply = b"+PONG\r\n"
        elif cmd in (b"AUTH", b"SELECT", b"DEL"):
            reply = b"+OK\r\n"
        else:
            reply = b"-ERR unknown\r\n"
        pos = self._out.tell()
        self._out.seek(0, io.SEEK_END)
        self._out.write(reply)
        self._out.seek(pos)


def test_redis_client_speaks_resp_with_auth_and_db():
    sock = FakeRedis()
    client = shared_cache.RedisClient("redis://cache:6380/2", "pw",
                                      connect=lambda addr, timeout: sock)
    assert client.command("SET", "k", "v") == "OK"
    assert client.command("GET", "k") == b"v"
    assert sock.sent[0] == [b"AUTH", b"pw"]
    assert sock.sent[1] == [b"SELECT", b"2"]


def test_shared_cache_uses_memory_without_redis_and_falls_back_when_down():
    clock = [100.0]
    cache = shared_cache.SharedCache(clock=lambda: clock[0])
    cache.set("a", {"x": 1}, 10)
    assert cache.get("a") == {"x": 1}
    clock[0] += 11
    assert cache.get("a") is None
    cache.configure("redis://127.0.0.1:1/0")
    cache._client._connect_fn = lambda *a, **k: (_ for _ in ()).throw(OSError("refused"))
    cache.set("b", [1], 60)          # Redis down: kept in memory instead
    assert cache.get("b") == [1]
    assert cache.status()["ok"] is False
    with pytest.raises(ValueError):
        shared_cache.parse_redis_url("http://nope")


def test_time_to_beat_reads_and_writes_the_redis_layer():
    class Shared:
        backend = "redis"

        def __init__(self):
            self.values = {}

        def get(self, key):
            return self.values.get(key)

        def set(self, key, value, ttl):
            self.values[key] = value

    shared = Shared()
    calls = []
    first = TimeToBeat(fetch=lambda cfg, t: calls.append(t) or {"main": 10}, shared=shared)
    assert first.get({"k": 1}, "Celeste")["main"] == 10
    second = TimeToBeat(fetch=lambda cfg, t: calls.append(t) or {}, shared=shared)
    assert second.get({"k": 1}, "Celeste")["main"] == 10
    assert calls == ["Celeste"]  # the second instance never asked IGDB


# -- #580 Discord presence -----------------------------------------------------

def test_discord_frames_and_paths():
    frame = discord_presence.encode_frame(1, {"cmd": "SET_ACTIVITY"})
    op, size = discord_presence.decode_header(frame[:8])
    assert op == 1 and json.loads(frame[8:8 + size]) == {"cmd": "SET_ACTIVITY"}
    linux = discord_presence.ipc_paths({"XDG_RUNTIME_DIR": "/run/user/1000"}, "linux")
    assert "/run/user/1000/discord-ipc-0" in linux
    assert any("com.discordapp.Discord" in p for p in linux)
    assert discord_presence.ipc_paths({}, "win32")[0].startswith("\\\\")
    payload = discord_presence.activity_payload("Celeste", "PC", 1000.0, pid=42)
    assert payload["args"]["activity"]["details"] == "Celeste"


def test_presence_is_off_unless_enabled_with_an_id():
    assert discord_presence.on_launch({}, "Game", "SNES", None) is False
    assert discord_presence.on_launch({"discord_presence_enabled": True,
                                       "discord_presence_client_id": "abc"},
                                      "Game", "SNES", None) is False


# -- #581 DBI over USB ---------------------------------------------------------

class FakeSwitch:
    """Plays the DBI side: sends requests, collects ROMarr's answers."""

    def __init__(self, requests: list[bytes]):
        self._in = io.BytesIO(b"".join(requests))
        self.out = bytearray()

    def read(self, size):
        return self._in.read(size)

    def write(self, data):
        self.out += data


def _req(cmd, size=0):
    return dbi_usb.header(dbi_usb.TYPE_REQUEST, cmd, size)


def _ack(cmd):
    return dbi_usb.header(dbi_usb.TYPE_ACK, cmd, 0)


def test_dbi_lists_and_sends_a_range(tmp_path):
    game = tmp_path / "Game [0100000000010000].nsp"
    game.write_bytes(bytes(range(256)) * 8)
    (tmp_path / "notes.txt").write_text("never offered")
    files = dbi_usb.FileSet([game, tmp_path / "notes.txt"])
    assert files.names == [game.name]
    name = game.name.encode()
    body = dbi_usb.RANGE.pack(100, 50, len(name)) + name
    switch = FakeSwitch([
        _req(dbi_usb.CMD_LIST), _ack(dbi_usb.CMD_LIST),
        _req(dbi_usb.CMD_FILE_RANGE, len(body)), body, _ack(dbi_usb.CMD_FILE_RANGE),
        _req(dbi_usb.CMD_EXIT)])
    session = dbi_usb.Session(switch, files)
    assert session.serve() == "the Switch ended the session"
    assert files.listing() in bytes(switch.out)
    assert game.read_bytes()[50:150] in bytes(switch.out)
    assert session.sent_bytes == 100


def test_dbi_refuses_unoffered_names_and_bad_ranges(tmp_path):
    game = tmp_path / "a.xci"
    game.write_bytes(b"x" * 10)
    files = dbi_usb.FileSet([game])
    for name, offset, size in ((b"../etc/passwd", 0, 1), (b"a.xci", 5, 50)):
        body = dbi_usb.RANGE.pack(size, offset, len(name)) + name
        switch = FakeSwitch([_req(dbi_usb.CMD_FILE_RANGE, len(body)), body,
                             _ack(dbi_usb.CMD_FILE_RANGE)])
        with pytest.raises(dbi_usb.DbiError):
            dbi_usb.Session(switch, files).serve()


def test_dbi_server_runs_one_session_and_stops(tmp_path):
    game = tmp_path / "b.nsz"
    game.write_bytes(b"y" * 4)
    gate = threading.Event()

    class Idle:
        def read(self, size):
            gate.wait(0.01)
            return b""

        def write(self, data):
            pass

    server = dbi_usb.DbiServer(transport_factory=Idle)
    assert server.start([game])["running"] is True
    with pytest.raises(ValueError):
        server.start([game])
    server.stop()
    server._thread.join(2)
    assert server.status()["running"] is False
    with pytest.raises(ValueError):
        dbi_usb.DbiServer(transport_factory=Idle).start([tmp_path / "missing.nsp"])


# -- #582 / #585 stats card and leaderboard -------------------------------------

def test_stats_card_escapes_and_parses():
    stats = {"library_on_disk": 1200, "statuses": {"completed": 40, "playing": 3},
             "events": {"imported": 900},
             "imported_by_platform": {"<script>": 5, "SNES": 9}}
    card = stats_card.summary(stats, {"minutes": 600}, name="Wade's <box>")
    assert card["hours"] == 10.0 and card["games"] == 1200
    svg = stats_card.render_svg(card)
    ET.fromstring(svg)
    assert "<script>" not in svg and "<box>" not in svg


def test_leaderboard_puts_private_rows_last():
    rows = stats_card.leaderboard([
        {"name": "b", "shared": True, "completed": 5},
        {"name": "a", "shared": False},
        {"name": "c", "shared": True, "completed": 9}])
    assert [r["name"] for r in rows] == ["c", "b", "a"]
    assert [r["rank"] for r in rows] == [1, 2, None]


# -- #584 artwork compositor ----------------------------------------------------

PNG = (b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)


@pytest.mark.parametrize("layout", list(art_compose.LAYOUTS))
def test_every_layout_is_valid_svg_at_its_size(layout):
    svg = art_compose.compose("A <Long> Game Title & More", "Super Nintendo", layout, PNG)
    root = ET.fromstring(svg)
    width, height, _ = art_compose.LAYOUTS[layout]
    assert root.get("width") == str(width) and root.get("height") == str(height)
    assert "data:image/png;base64," in svg
    assert "<Long>" not in svg


def test_art_without_a_real_image_still_makes_a_card():
    svg = art_compose.compose("Game", "", "grid", b"<html>not an image</html>")
    assert "data:" not in svg
    assert art_compose.cover_bytes("") == b""
    assert art_compose.cover_bytes("http://x", fetch=lambda u: (_ for _ in ()).throw(OSError())) == b""
    with pytest.raises(ValueError):
        art_compose.compose("Game", "", "poster")
    assert art_compose.compose("Game", "", "grid", accent="red;stroke:url(x)").count("#7c5cff") == 1


# -- the routes, end to end -----------------------------------------------------

def test_new_routes_answer_and_stay_behind_auth(tmp_path, monkeypatch):
    from http.server import ThreadingHTTPServer

    import requests

    from romarr import dbi_usb as dbi
    from romarr.app import ROMarr, make_handler

    library = tmp_path / "library"
    (library / "switch").mkdir(parents=True)
    (library / "switch" / "Game.nsp").write_bytes(b"z" * 8)
    (tmp_path / "outside.nsp").write_bytes(b"z")
    started = []

    class Recorder:
        def start(self, paths):
            started.append([Path(p).name for p in paths])
            return {"running": True}

        def status(self):
            return {"running": False, "usb_ready": False}

        def stop(self):
            return {"running": False}

    monkeypatch.setattr(dbi, "server", lambda: Recorder())
    real = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_API_KEY": "k130",
                   "LIBRARY_PATH": str(library)})
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(real))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base = f"http://127.0.0.1:{server.server_port}/api/v1"
    h = {"X-Api-Key": "k130"}
    try:
        for path in ("/stats/summary", "/stats/card.svg", "/leaderboard",
                     "/system/storage", "/switch/dbi", "/game/art.svg?title=x"):
            assert requests.get(base + path, timeout=5).status_code == 401, path
        card = requests.get(base + "/stats/card.svg?theme=light", headers=h, timeout=5)
        assert card.status_code == 200 and card.headers["Content-Type"].startswith("image/svg+xml")
        ET.fromstring(card.text)
        board = requests.get(base + "/leaderboard", headers=h, timeout=5).json()
        assert board["items"][0]["me"] is True and board["sharing"] is False
        storage = requests.get(base + "/system/storage", headers=h, timeout=5).json()
        assert storage["state"] == "romarr.json file" and storage["cache"]["backend"] == "memory"
        art = requests.get(base + "/game/art.svg?title=Celeste&layout=wide", headers=h, timeout=5)
        assert art.status_code == 200 and 'width="920"' in art.text
        assert requests.get(base + "/game/art.svg?title=C&layout=poster", headers=h,
                            timeout=5).status_code == 400
        escape = requests.post(base + "/switch/dbi/start", headers=h, timeout=5,
                               json={"platform": "switch", "files": ["../../outside.nsp"]})
        assert escape.status_code == 403
        ok = requests.post(base + "/switch/dbi/start", headers=h, timeout=5,
                           json={"platform": "switch", "files": ["Game.nsp"]})
        assert ok.status_code == 200 and started == [["Game.nsp"]]
        saved = requests.put(base.replace("/api/v1", "/api/v1/config"), headers=h, timeout=5,
                             json={"redis_url": "redis://:pw@cache:6379/0"}).json()
        assert saved["redis_url"] == "********"
    finally:
        # The cache is process-wide; leave it in memory for later tests.
        shared_cache.shared().configure("")
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


def test_friends_see_stats_only_when_shared(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from romarr.app import ROMarr

    real = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"),
                   "LIBRARY_PATH": str(tmp_path / "lib")})
    friend = SimpleNamespace(name="Sam", peer_id="p1", confirmed=True)
    card, why = real.peer_stats(friend)
    assert card is None and why
    real.store.update_settings({"share_stats_with_friends": True})
    card, why = real.peer_stats(friend)
    assert why == "" and "top_platforms" not in card
    monkeypatch.setattr(real.federation, "peers", {"p1": friend})
    monkeypatch.setattr(real, "_call_friend", lambda peer, m, path, timeout=6: (
        {"stats": {"completed": "99", "hours": 1.5, "games": -4}}, ""))
    rows = real.leaderboard("completed")["items"]
    assert rows[0]["name"] == "Sam" and rows[0]["completed"] == 99 and rows[0]["games"] == 0
