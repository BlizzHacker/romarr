"""Offline Discord command, request and import regressions."""

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from romarr import app, hub
from romarr.discord_bot import Config, DiscordBot
from romarr.libraries import Game
from romarr.library import ImportResult
from romarr.store import QueueItem, Store, WantedItem


@pytest.fixture
def env():
    """A synthetic server, role, channel and token."""
    return {
        "ROMARR_DISCORD_ENABLED": "1", "ROMARR_DISCORD_GUILD_ID": "100",
        "ROMARR_DISCORD_ROLE_ID": "200", "ROMARR_DISCORD_CHANNEL_ID": "300",
        "ROMARR_DISCORD_NOTIFY_CHANNEL_ID": "400", "ROMARR_DISCORD_TOKEN": "synthetic-token",
    }


@pytest.fixture
def service(env, tmp_path):
    """Use the same service and store as the web UI."""
    return app.ROMarr({**env, "ROMARR_DATA": str(tmp_path / "romarr.json"),
                      "ROMARR_API_KEY": "synthetic-api-key"})


def test_disabled_bot_does_not_read_token_file_or_start(monkeypatch):
    """The standard service can boot without Discord or valid Discord settings."""
    read = Mock(side_effect=AssertionError("read configuration for disabled bot"))
    monkeypatch.setattr(Config, "from_env", read)
    bot = DiscordBot(None, {"ROMARR_DISCORD_TOKEN_FILE": "/missing/token"})
    bot.start()
    bot.stop()
    assert bot.status()["state"] == "disabled"
    read.assert_not_called()


def test_config_precedence_and_public_status(env, tmp_path):
    """Use the token file and keep credentials out of the Hub response."""
    private = tmp_path / "discord-token"
    private.write_text("file-token\n")
    env["ROMARR_DISCORD_TOKEN_FILE"] = str(private)
    bot = DiscordBot(None, env)
    assert bot.config.token == "file-token"
    assert "file-token" not in repr(bot.config)
    assert "token" not in json.dumps(bot.status())
    env["ROMARR_DISCORD_ROLE_ID"] = env["ROMARR_DISCORD_GUILD_ID"]
    channel = env.pop("ROMARR_DISCORD_CHANNEL_ID")
    assert DiscordBot(None, env).status()["state"] == "invalid", "@everyone needs a channel"
    env["ROMARR_DISCORD_CHANNEL_ID"] = channel
    assert DiscordBot(None, env).status()["state"] != "invalid"
    env["ROMARR_DISCORD_ROLE_ID"] = "200"
    private.write_text("a" * 4097)
    assert DiscordBot(None, env).status()["state"] == "invalid"


def test_search_and_wishlist_use_shared_library_and_store(service):
    """Search resolves aliases and duplicate requests keep their original monitor state."""
    service._library_cache = ([Game("1", "Chrono Trigger", "Super Nintendo", platform_slug="snes"),
                               Game("2", "Chrono Trigger", "Nintendo DS", platform_slug="nds"),
                               Game("3", "Chrono fan game", "Super Nintendo", origin="cloud")], 0, "")
    bot = service.discord_bot
    assert bot._search("Chrono", "snes", str) == (
        "Showing 1 of 1 matches.\n• Chrono Trigger (Super Nintendo)")
    assert bot._game("Chrono Trigger", "SNES", add=True) == "In the library."
    assert "Added" in bot._game("  EarthBound  ", "SNES", add=True)
    assert "awaiting review" in bot._game("earthbound", "snes", add=True)
    service.store.want("F-Zero", "snes", monitored=True)
    assert "monitored" in bot._game("f zero", "snes", add=True)
    saved = Store(service.store.path)
    assert [(w.game, w.monitored) for w in saved.wanted] == [("EarthBound", False), ("F-Zero", True)]


def test_failed_wishlist_write_can_be_retried(service, monkeypatch):
    """A failed save must never leave a duplicate phantom entry."""
    original = service.store.save
    monkeypatch.setattr(service.store, "save", Mock(side_effect=OSError))
    with pytest.raises(OSError):
        service.discord_bot._game("EarthBound", "SNES", add=True)
    assert not service.store.wanted
    monkeypatch.setattr(service.store, "save", original)
    assert "Added" in service.discord_bot._game("EarthBound", "SNES", add=True)
    assert len(Store(service.store.path).wanted) == 1


def test_plugin_search_uses_enabled_slug_and_omits_source_url(service, monkeypatch):
    """A disabled plugin is never invoked and URLs are kept out of replies."""
    monkeypatch.setattr(hub, "searchable_plugins", lambda: ["homebrew"])
    search = Mock(return_value=([{"title": "Homebrew Game", "url": "https://example.test/private"}], ""))
    monkeypatch.setattr(hub, "search", search)
    bot = service.discord_bot
    assert "enabled search plugin" in bot._plugin_search("disabled", "game", "", str)
    search.assert_not_called()
    assert bot._plugin_search("homebrew", "game", "Game Boy", str) == "• Homebrew Game"
    search.assert_called_once_with("game", platform="gb", limit=6, only="homebrew")


def test_gg_requestz_webhook_enqueues_accepted_then_failed_notice(service, monkeypatch):
    """A real webhook calls the usual request handler without a second intake."""
    finished = threading.Event()
    publish = service.discord_bot.publish

    def record(kind, game, platform):
        """Wait for the background failure event without polling."""
        publish(kind, game, platform)
        if kind == "request_failed":
            finished.set()

    request = Mock(return_value={"ok": False, "error": "private download URL"})
    monkeypatch.setattr(service, "request", request)
    monkeypatch.setattr(service.discord_bot, "publish", record)
    response = service.handle_request_webhook({
        "type": "game_request", "data": {"game_title": "EarthBound", "platforms": ["SNES"]},
    })
    assert response == {"ok": True, "accepted": True, "game": "EarthBound", "platform": "snes"}
    assert finished.wait(3)
    request.assert_called_once_with("EarthBound", "snes")
    queue = service.discord_bot._notices
    assert [queue.get_nowait(), queue.get_nowait()] == [
        ("request", "EarthBound", "snes"), ("request_failed", "EarthBound", "snes"),
    ]


@pytest.mark.parametrize("complete", [True, False])
def test_romm_import_activity_requires_all_confirmed_files(service, tmp_path, monkeypatch, complete):
    """Notify once for a complete import and stay quiet when any file is missing."""
    root = tmp_path / "library"
    root.mkdir()
    source = tmp_path / "download.gb"
    source.write_bytes(b"test payload")
    first, second = root / "first.gb", root / "second.gb"
    first.write_bytes(b"test rom")
    if complete:
        second.write_bytes(b"test rom")
    backend = app.Romm(app.RommConfig(base_url="http://unused.test"))
    monkeypatch.setattr(service, "library_for", lambda platform: ({"path": str(root)}, backend))
    monkeypatch.setattr(service, "_rescan_library", Mock())
    monkeypatch.setattr(service, "reconcile_platform", Mock())
    monkeypatch.setattr(app, "import_rom", lambda *args, **kwargs: [
        ImportResult(True, first), ImportResult(True, second)])
    item = QueueItem("Homebrew", "gb", "download", 1, "grabbed", download_id="test-download")
    service.queue.append(item)
    service.clients = [SimpleNamespace(completed=lambda: [
        {"name": "download", "id": "test-download", "content_path": str(source)},
    ])]
    result = service.import_finished()
    assert result[0]["ok"] is complete
    queue = service.discord_bot._notices
    if complete:
        assert queue.get_nowait() == ("romm_import", "Homebrew", "gb")
        assert "completed import" in service.discord_bot._game("Homebrew", "gb", add=False)
    assert queue.empty()


def _interaction(*, guild=100, channel=300, roles=(200,), member=600):
    """A Discord command invocation with isolated reply spies."""
    return SimpleNamespace(
        guild_id=guild, channel_id=channel,
        user=SimpleNamespace(id=member, roles=[SimpleNamespace(id=r) for r in roles]),
        response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def test_real_sdk_command_registration_and_private_access(service, env, monkeypatch):
    """Exercise the SDK command schema, allowlist and response flags offline."""
    discord = pytest.importorskip("discord")
    env["ROMARR_DISCORD_AI_ENABLED"] = "1"
    bot = DiscordBot(service, env)
    sync = AsyncMock()
    monkeypatch.setattr(discord.app_commands.CommandTree, "sync", sync)

    async def exercise():
        """Register and invoke actual application command callbacks."""
        async with bot._make_client(discord) as client:
            assert client.intents.guilds and not client.intents.message_content
            await client.setup_hook()
            guild = discord.Object(id=100)
            sync.assert_awaited_once_with(guild=guild)
            tree = client._connection._command_tree
            assert not tree.get_commands()
            group = tree.get_command("romarr", guild=guild)
            assert {row["name"] for row in group.to_dict(tree)["options"]} == {
                "search", "plugin-search", "request", "status", "chat", "clear-chat",
            }
            request = group.get_command("request").callback
            for invocation in (_interaction(guild=None), _interaction(guild=900),
                               _interaction(roles=(999,)), _interaction(channel=999)):
                await request(invocation, "EarthBound", "snes")
                assert invocation.response.send_message.await_args.kwargs["ephemeral"]
                invocation.response.defer.assert_not_called()
            assert not service.store.wanted
            allowed = _interaction()
            await request(allowed, "EarthBound", "snes")
            assert allowed.response.defer.await_args.kwargs["ephemeral"]
            reply = allowed.followup.send.await_args
            assert reply.args[0] == "Added to the ROMarr Wishlist for review."
            assert reply.kwargs["ephemeral"] and reply.kwargs["suppress_embeds"]
            assert reply.kwargs["allowed_mentions"].to_dict() == {"parse": []}

    asyncio.run(exercise())


def test_gateway_worker_stops_when_romarr_stops(env, monkeypatch):
    """A disconnected or slow Gateway can be cancelled during server shutdown."""
    discord = pytest.importorskip("discord")
    started, closed = threading.Event(), threading.Event()

    async def start(client, token):
        """Stand in for an active Gateway connection."""
        assert token == "synthetic-token"
        started.set()
        try:
            await asyncio.Future()
        finally:
            closed.set()

    monkeypatch.setattr(discord.Client, "start", start)
    bot = DiscordBot(None, env)
    bot.start()
    try:
        assert started.wait(3)
    finally:
        bot.stop()
    assert closed.is_set() and not bot._thread.is_alive()


def test_activity_posts_only_to_configured_guild_channel(env):
    """A wrong-guild channel never receives private library activity."""
    discord = pytest.importorskip("discord")
    bot = DiscordBot(None, env)
    bot.publish("romm_import", "Test @everyone", "snes")
    channel = Mock(spec=discord.TextChannel, guild=SimpleNamespace(id=999, me=object()))
    channel.permissions_for.return_value = SimpleNamespace(send_messages=True)
    channel.send = AsyncMock(side_effect=asyncio.CancelledError())
    client = Mock(get_channel=Mock(return_value=channel), is_ready=Mock(return_value=True))

    async def exercise():
        """Check both the wrong and correct guild using the same queued notice."""
        task = asyncio.create_task(bot._send_notices(discord, client, OSError))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        channel.send.assert_not_called()
        assert not bot.status()["notification_channel_available"]
        channel.guild.id = 100
        with pytest.raises(asyncio.CancelledError):
            await bot._send_notices(discord, client, OSError)
        assert bot.status()["notification_channel_available"]
        client.get_channel.assert_called_with(400)
        assert channel.send.await_args.args == ("Imported **Test @everyone** (snes) into the RomM library.",)
        assert channel.send.await_args.kwargs["allowed_mentions"].to_dict() == {"parse": []}

    asyncio.run(exercise())


def test_webhook_only_posts_without_gateway_and_keeps_url_private(monkeypatch, tmp_path):
    """An explicitly configured Discord webhook works in the standard install."""
    url = "https://" + "discord.com/api/webhooks/1234/" + "synthetic"
    secret = tmp_path / "webhook"
    secret.write_text(url + "\n")
    bot = DiscordBot(None, {"ROMARR_DISCORD_WEBHOOK_URL_FILE": str(secret)})
    sent = threading.Event()
    conn = MagicMock()
    response = conn.getresponse.return_value.__enter__.return_value
    response.status = 200
    conn.close.side_effect = sent.set
    construct = Mock(return_value=conn)
    monkeypatch.setattr("romarr.discord_bot.http.client.HTTPSConnection", construct)
    bot.start()
    try:
        bot.publish("romm_import", "Demo", "snes")
        assert sent.wait(3)
    finally:
        bot.stop()
    assert bot._thread is None
    assert bot.status()["webhook"]["state"] == "ready"
    assert url not in json.dumps(bot.status())
    construct.assert_called_once_with("discord.com", timeout=10)
    assert conn.request.call_args.args == ("POST", "/api/webhooks/1234/synthetic?wait=true")
    payload = json.loads(conn.request.call_args.kwargs["body"])
    assert payload["allowed_mentions"] == {"parse": []}
    assert payload["content"] == "Imported **Demo** (snes) into the RomM library."


def test_webhook_rejects_other_hosts_without_echoing_input():
    """The activity sender only contacts the intended Discord origin."""
    url = "https://test.example/private"
    bot = DiscordBot(None, {"ROMARR_DISCORD_WEBHOOK_URL": url})
    assert bot.status()["webhook"]["state"] == "invalid"
    assert not bot.status()["notifications"]
    assert url not in json.dumps(bot.status())


def test_everyone_role_admits_any_member_but_only_in_its_channel(env):
    """@everyone (the server's ID) admits members with no roles, in one channel."""
    from types import SimpleNamespace as NS
    env["ROMARR_DISCORD_ROLE_ID"] = env["ROMARR_DISCORD_GUILD_ID"]
    config = DiscordBot(None, env).config
    guild, channel = int(env["ROMARR_DISCORD_GUILD_ID"]), int(env["ROMARR_DISCORD_CHANNEL_ID"])
    member = NS(roles=())
    assert config.allows(NS(guild_id=guild, channel_id=channel, user=member))
    assert not config.allows(NS(guild_id=guild, channel_id=channel + 1, user=member))
    assert not config.allows(NS(guild_id=guild + 1, channel_id=channel, user=member))


def test_a_dedicated_role_is_still_required_to_hold(env):
    from types import SimpleNamespace as NS
    config = DiscordBot(None, env).config
    guild, channel = int(env["ROMARR_DISCORD_GUILD_ID"]), int(env["ROMARR_DISCORD_CHANNEL_ID"])
    assert not config.allows(NS(guild_id=guild, channel_id=channel, user=NS(roles=())))
    assert config.allows(NS(guild_id=guild, channel_id=channel,
                            user=NS(roles=(NS(id=int(env["ROMARR_DISCORD_ROLE_ID"])),))))


def test_plugin_search_keeps_rows_when_another_plugin_errors(service, monkeypatch):
    """An Archive.org login error must not hide homebrew results."""
    monkeypatch.setattr(hub, "searchable_plugins", lambda: ["homebrew"])
    monkeypatch.setattr(hub, "search", Mock(return_value=(
        [{"title": "Homebrew Game"}], "archive-org: authentication failed")))
    assert service.discord_bot._plugin_search("homebrew", "game", "", str) == "• Homebrew Game"
    monkeypatch.setattr(hub, "search", Mock(return_value=([], "archive-org: authentication failed")))
    assert "could not complete" in service.discord_bot._plugin_search("homebrew", "game", "", str)


def test_a_durable_want_saves_an_entry_it_already_had(service, monkeypatch):
    """A row another thread added but failed to save is written before it is reported."""
    service.store.wanted.append(WantedItem(game="EarthBound", platform="snes", monitored=False))
    saves = []
    monkeypatch.setattr(service.store, "save", lambda **kw: saves.append(kw))
    service.store.want("EarthBound", "snes", monitored=False, durable=True)
    assert saves == [{"raise_on_error": True}]


# -- the public server: setup help only, no access to this ROMarr ------------------

def test_public_server_is_optional_and_must_differ_from_the_private_one(env):
    assert DiscordBot(None, env).config.public_guild is None
    env["ROMARR_DISCORD_PUBLIC_GUILD_ID"] = env["ROMARR_DISCORD_GUILD_ID"]
    assert DiscordBot(None, env).status()["state"] == "invalid"
    env["ROMARR_DISCORD_PUBLIC_GUILD_ID"], env["ROMARR_DISCORD_PUBLIC_CHANNEL_ID"] = "900", "901"
    config = DiscordBot(None, env).config
    assert (config.public_guild, config.public_channel) == (900, 901)


def test_public_help_is_allowed_only_in_its_server_and_channel(env):
    env["ROMARR_DISCORD_PUBLIC_GUILD_ID"], env["ROMARR_DISCORD_PUBLIC_CHANNEL_ID"] = "900", "901"
    config = DiscordBot(None, env).config
    nobody = SimpleNamespace(roles=())
    assert config.allows_public(SimpleNamespace(guild_id=900, channel_id=901, user=nobody))
    assert not config.allows_public(SimpleNamespace(guild_id=900, channel_id=902, user=nobody))
    assert not config.allows_public(SimpleNamespace(guild_id=100, channel_id=901, user=nobody))
    # Public members never pass the private commands' check.
    assert not config.allows(SimpleNamespace(guild_id=900, channel_id=901, user=nobody))


def test_public_help_runs_the_model_with_no_tools(service, monkeypatch):
    from romarr import chat_agent
    seen = {}

    def fake_chat(svc, identity, text, **options):
        seen.update(identity=identity, **options)
        return iter([{"type": "text", "delta": "Mount /roms and open Settings → Libraries."},
                     {"type": "done"}])

    monkeypatch.setattr(chat_agent, "chat", fake_chat)
    monkeypatch.setattr(chat_agent, "config", lambda svc: {"enabled": True})
    bot = service.discord_bot
    object.__setattr__(bot.config, "public_guild", 900)
    assert "Settings → Libraries" in bot._public_help(7, "How do I add my ROM folder?")
    assert seen["allowed_tools"] == frozenset()
    assert seen["identity"] == "discord-public:900:7"
    assert "no access to anyone's ROMarr server" in seen["system_prompt"]
    assert "groups.google.com/g/romarr-testers" in seen["system_prompt"]


def test_public_help_without_a_configured_agent_points_to_the_docs(service, monkeypatch):
    from romarr import chat_agent
    monkeypatch.setattr(chat_agent, "config", lambda svc: {"enabled": False})
    assert "GETTING-STARTED" in service.discord_bot._public_help(7, "help")


def test_no_tool_set_means_no_tools_reach_the_provider(service, monkeypatch):
    """The empty allowlist yields no tool specs at all, not every tool."""
    from romarr import chat_agent
    sent = {}

    def fake_stream(cfg, wire, tools, **kw):
        sent["tools"] = tools
        yield ("text", "ok")

    monkeypatch.setattr(chat_agent.providers, "stream", fake_stream)
    cfg = {**chat_agent.DEFAULTS, "enabled": True, "tool_mode": "native"}
    list(chat_agent._loop(service, "u", cfg, [{"role": "user", "content": "hi"}],
                          allowed_tools=frozenset(), system_prompt="x"))
    assert not sent["tools"]


def test_the_public_server_gets_only_the_help_command(service, env, monkeypatch):
    """/romarr (library, requests, private chat) is never registered in the public server."""
    discord = pytest.importorskip("discord")
    env.update(ROMARR_DISCORD_AI_ENABLED="1", ROMARR_DISCORD_PUBLIC_GUILD_ID="900",
               ROMARR_DISCORD_PUBLIC_CHANNEL_ID="901")
    bot = DiscordBot(service, env)
    sync = AsyncMock()
    monkeypatch.setattr(discord.app_commands.CommandTree, "sync", sync)

    async def exercise():
        async with bot._make_client(discord) as client:
            await client.setup_hook()
            private, public = discord.Object(id=100), discord.Object(id=900)
            assert sync.await_count == 2
            tree = client._connection._command_tree
            assert not tree.get_commands()
            assert [c.name for c in tree.get_commands(guild=private)] == ["romarr"]
            assert [c.name for c in tree.get_commands(guild=public)] == ["romarr-help"]
            wrong_channel = _interaction(guild=900, channel=999)
            await tree.get_command("romarr-help", guild=public).callback(wrong_channel, "help?")
            assert wrong_channel.response.send_message.await_args.kwargs["ephemeral"]
            wrong_channel.response.defer.assert_not_called()

    asyncio.run(exercise())
