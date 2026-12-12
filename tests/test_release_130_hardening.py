"""Regression checks for opt-in state storage, Redis startup and Discord IPC."""

from __future__ import annotations

import json
from http.server import ThreadingHTTPServer
from threading import Event, Thread

import pytest
import requests

from romarr import discord_presence as discord
from romarr import shared_cache, state_db
from romarr.app import ROMarr, make_handler
from romarr.store import Store


def test_database_uses_service_env_and_redis_restores_saved_configuration(tmp_path, monkeypatch):
    """Apply operator overrides and initialize the cache after reading stored settings."""
    monkeypatch.delenv(state_db.ENV_VAR, raising=False)
    cache = shared_cache.SharedCache()
    monkeypatch.setattr(shared_cache, "shared", lambda: cache)
    state = tmp_path / "romarr.json"
    sqlite = tmp_path / "state.db"
    origin = Store(state, database=None)
    origin.update_settings({"redis_url": "redis://:not-a-real-password@cache:6379/1"})
    service = ROMarr({"ROMARR_DATA": str(state), "ROMARR_API_KEY": "test-key",
                      state_db.ENV_VAR: f"sqlite:///{sqlite}"})
    assert sqlite.exists()
    assert service.store.database.url.path == str(sqlite)
    assert cache.backend == "redis"  # constructing the Redis client does not connect
    assert service.safe_settings()["redis_url"] == "********"
    assert service.restore_masked_items({"redis_url": "********"})["redis_url"] == origin.settings["redis_url"]
    monkeypatch.setenv(state_db.ENV_VAR, f"sqlite:///{tmp_path}/should-not-exist.db")
    file_service = ROMarr({"ROMARR_DATA": str(tmp_path / "file.json"),
                           "ROMARR_API_KEY": "test-key"})
    assert file_service.store.database is None
    assert cache.backend == "memory"


def test_failed_database_config_write_returns_503_and_rolls_back(tmp_path, monkeypatch):
    """Reject an uncommitted change at HTTP and retain the previous settings."""
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "romarr.json"),
                      "ROMARR_API_KEY": "test-key",
                      state_db.ENV_VAR: f"sqlite:///{tmp_path}/state.db"})
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}/api/v1/config"
    headers = {"X-Api-Key": "test-key"}

    def down(_):
        """Simulate autocommit not being available without any real credentials."""
        raise ConnectionError("synthetic backend unavailable")

    try:
        with monkeypatch.context() as broken:
            broken.setattr(service.store.database, "write", down)
            result = requests.put(endpoint, headers=headers, timeout=5,
                                  json={"list_sync_interval_hours": 19})
            assert result.status_code == 503
            assert "state database" in result.json()["error"]
        assert service.store.settings["list_sync_interval_hours"] != 19
        current = json.loads(service.store.database.read())
        assert current["settings"]["list_sync_interval_hours"] != 19
        saved = requests.put(endpoint, headers=headers, timeout=5,
                             json={"list_sync_interval_hours": 19})
        assert saved.status_code == 200
        assert json.loads(service.store.database.read())["settings"]["list_sync_interval_hours"] == 19
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


class DiscordChannel:
    """Synthetic byte channel that responds to requests with framed messages."""

    def __init__(self, ready=True, denied=False):
        self.ready = ready
        self.denied = denied
        self.incoming = b""
        self.closed = False
        self.pong = False

    def write(self, frame):
        """Send valid READY/ACK, a rejected response, or one unrelated event."""
        kind, length = discord.decode_header(frame[:8])
        payload = json.loads(frame[8:8 + length])
        if kind == discord.OP_HANDSHAKE:
            if self.ready:
                self.incoming += discord.encode_frame(discord.OP_FRAME, {"cmd": "DISPATCH", "evt": "READY"})
            else:
                self.incoming += discord.encode_frame(discord.OP_CLOSE, {"code": 4000})
        elif kind == discord.OP_FRAME:
            self.incoming += discord.encode_frame(discord.OP_PING, {"dummy": True})
            self.incoming += discord.encode_frame(discord.OP_FRAME, {"cmd": "SET_ACTIVITY", "nonce": "unrelated"})
            self.incoming += discord.encode_frame(discord.OP_FRAME, {
                "cmd": "SET_ACTIVITY", "nonce": payload["nonce"],
                "evt": "ERROR" if self.denied else None,
            })
        elif kind == discord.OP_PONG:
            self.pong = payload == {"dummy": True}

    def read(self, length):
        """Read the exact next bytes, as the real transport does."""
        result, self.incoming = self.incoming[:length], self.incoming[length:]
        return result

    def close(self):
        """Record that the failed channel was closed."""
        self.closed = True


def test_discord_rejects_close_handshake_and_waits_for_matching_ack(monkeypatch):
    """CLOSE and ERROR never report presence; a framed, matching ACK does."""
    path = "/synthetic/discord-ipc-0"
    monkeypatch.setattr(discord.os.path, "exists", lambda _: True)
    closes = DiscordChannel(ready=False)
    assert discord.connect("42", paths=[path], opener=lambda _: closes) is None
    assert closes.closed

    denied = DiscordChannel(denied=True)
    good = DiscordChannel()
    channels = iter([denied, good])

    def connect(client_id):
        """Drive the real handshake against both synthetic channels."""
        return discord.connect(client_id, paths=[path], opener=lambda _: next(channels))

    presence = discord.Presence(connector=connect)
    assert not presence.start("42", "Example", "SNES")
    assert presence.status()["showing"] == {}
    assert denied.closed
    assert presence.start("42", "Example", "SNES")
    assert presence.status()["showing"]["title"] == "Example"
    assert good.pong


def test_discord_queues_latest_launch_even_while_ipc_is_unresponsive(monkeypatch):
    """A background queue keeps emulator launches independent of IPC latency."""
    working, release, complete = Event(), Event(), Event()
    seen = []

    def slow_start(_, title, platform, process):
        """Hold the initial IPC update until subsequent launches can queue."""
        seen.append(title)
        if title == "first":
            working.set()
            assert release.wait(5)
        else:
            complete.set()

    presence = discord.Presence()
    monkeypatch.setattr(presence, "start", slow_start)
    monkeypatch.setattr(discord, "_PRESENCE", presence)
    settings = {"discord_presence_enabled": True, "discord_presence_client_id": "42"}
    try:
        assert discord.on_launch(settings, "first", "SNES", None)
        assert working.wait(1)
        assert discord.on_launch(settings, "second", "SNES", None)
        assert discord.on_launch(settings, "third", "SNES", None)
        assert not complete.is_set()
    finally:
        release.set()
    assert complete.wait(1)
    assert seen == ["first", "third"]


def test_windows_pipe_poll_respects_deadline():
    """Verify the pipe wait bound with a fake monotonic clock, not Windows."""
    now = 0.0

    def sleep(advance):
        """Advance the fake monotonic clock."""
        nonlocal now
        now += advance

    with pytest.raises(TimeoutError):
        discord._wait_pipe_bytes(lambda: 0, 0.05, clock=lambda: now, sleep=sleep)
    assert now == 0.05
    assert discord._wait_pipe_bytes(lambda: 8, 0.1, clock=lambda: now, sleep=sleep) == 8
