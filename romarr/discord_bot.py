"""Opt-in Discord Gateway plugin backed by ROMarr's library and Chat Agent."""

import asyncio
import http.client
import json
import logging
import re
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, Full, Queue
from urllib.parse import urlsplit

from .platforms import PLATFORMS, resolve

log = logging.getLogger(__name__)
SEARCH_LIMIT = 6
GAME_STATES = {
    "library": "In the library",
    "downloading": "Download in progress",
    "monitored": "On Wanted (monitored)",
    "unmonitored": "On the Wishlist (awaiting review)",
}
NOTICES = {
    "request": "GG Requestz request accepted for {game}.",
    "request_failed": "Could not start the GG Requestz download for {game}.",
    "import": "Imported {game} into the library.",
    "romm_import": "Imported {game} into the RomM library.",
}


def _enabled(env, name):
    """Read an opt-in flag, off by default."""
    return str(env.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


def _id(env, name, *, required=False):
    """Read a Discord snowflake without echoing a malformed value."""
    value = str(env.get(name) or "").strip()
    if not value and not required:
        return None
    if not re.fullmatch(r"[1-9][0-9]{0,19}", value) or int(value) >= 2**64:
        raise ValueError(f"Set {name} to a Discord ID.")
    return int(value)


PUBLIC_COOLDOWN = 20.0  # seconds between one member's public questions
PUBLIC_QUESTION_MAX = 1000
SETUP_GUIDE = "https://github.com/BlizzHacker/romarr/blob/main/docs/GETTING-STARTED.md"


@dataclass(frozen=True)
class Config:
    """Deployment-owned Discord credentials and access rules."""

    guild: int
    role: int
    channel: int | None
    notify_channel: int | None
    ai: bool
    token: str = field(repr=False)
    public_guild: int | None = None
    public_channel: int | None = None

    @classmethod
    def from_env(cls, env):
        """Validate the enabled plugin's settings and load its token."""
        prefix = "ROMARR_DISCORD_"
        guild = _id(env, prefix + "GUILD_ID", required=True)
        role = _id(env, prefix + "ROLE_ID", required=True)
        channel = _id(env, prefix + "CHANNEL_ID")
        # The server's own ID is its @everyone role. Opening the bot to every
        # member is allowed only inside one channel the operator chose.
        if guild == role and channel is None:
            raise ValueError("@everyone needs ROMARR_DISCORD_CHANNEL_ID; "
                             "otherwise use a dedicated role for ROMARR_DISCORD_ROLE_ID.")
        notify = _id(env, prefix + "NOTIFY_CHANNEL_ID")
        token_file = str(env.get(prefix + "TOKEN_FILE") or "").strip()
        if token_file:
            try:
                path = Path(token_file)
                if not path.is_file():
                    raise ValueError
                with path.open(encoding="utf-8") as handle:
                    raw = handle.read(4097)
                if len(raw) > 4096:
                    raise ValueError
                token = raw.strip()
            except (OSError, UnicodeError, ValueError):
                raise ValueError("Could not read ROMARR_DISCORD_TOKEN_FILE.") from None
        else:
            token = str(env.get(prefix + "TOKEN") or "").strip()
        if not token or len(token) > 4096 or not token.isascii() or any(c.isspace() for c in token):
            raise ValueError("Set ROMARR_DISCORD_TOKEN_FILE or ROMARR_DISCORD_TOKEN to a bot token.")
        public_guild = _id(env, prefix + "PUBLIC_GUILD_ID")
        public_channel = _id(env, prefix + "PUBLIC_CHANNEL_ID")
        if public_guild is not None and public_guild == guild:
            raise ValueError("ROMARR_DISCORD_PUBLIC_GUILD_ID must be a different server.")
        return cls(guild, role, channel, notify, _enabled(env, prefix + "AI_ENABLED"), token,
                   public_guild, public_channel)

    def allows(self, interaction):
        """Check the server, channel and member's role on every interaction.

        Discord leaves @everyone out of a member's role list, so that role
        (ID equal to the server's) matches every member of the server.
        """
        if interaction.guild_id != self.guild:
            return False
        if self.channel is not None and interaction.channel_id != self.channel:
            return False
        if self.role == self.guild:
            return True
        return any(role.id == self.role for role in getattr(interaction.user, "roles", ()))

    def allows_public(self, interaction):
        """The public server's help command: its server and, if set, its one channel."""
        return (self.public_guild is not None and interaction.guild_id == self.public_guild
                and (self.public_channel is None or interaction.channel_id == self.public_channel))


def _activity_webhook(env):
    """Load a Discord webhook secret and accept only Discord's HTTPS endpoint."""
    key = "ROMARR_DISCORD_WEBHOOK_URL"
    filename = str(env.get(key + "_FILE") or "").strip()
    url = str(env.get(key) or "").strip()
    if filename:
        try:
            path = Path(filename)
            if not path.is_file():
                raise ValueError
            with path.open(encoding="utf-8") as handle:
                url = handle.read(1025)
            if len(url) > 1024:
                raise ValueError
            url = url.strip()
        except (OSError, ValueError):
            raise ValueError("Could not read ROMARR_DISCORD_WEBHOOK_URL_FILE.") from None
    if url and not re.fullmatch(
            r"https://discord\.com/api/(?:v[0-9]+/)?webhooks/[1-9][0-9]{0,19}/[A-Za-z0-9_-]{1,200}", url):
        raise ValueError("Set ROMARR_DISCORD_WEBHOOK_URL to a Discord webhook URL.")
    return url


def _format_notice(kind, game, platform, escape):
    """Render an activity event without exposing internal paths or URLs."""
    title = f"**{escape(game)}** ({escape(platform)})"
    return NOTICES[kind].format(game=title)


def _line(value, limit):
    """Bound and flatten display text supplied by users or library backends."""
    return " ".join(str(value).split())[:limit]


def _daemon_call(func, *args):
    """Run blocking ROMarr work without tying Gateway pings or shutdown to it."""
    future = Future()

    def run():
        """Resolve the future from a daemon worker."""
        if future.set_running_or_notify_cancel():
            try:
                future.set_result(func(*args))
            except Exception as err:  # noqa: BLE001 - isolate the optional integration
                future.set_exception(err)

    threading.Thread(target=run, name="romarr-discord-command", daemon=True).start()
    return asyncio.wrap_future(future)


class DiscordBot:
    """Manage one outbound Discord client and a bounded activity queue."""

    def __init__(self, service, env):
        """Read startup policy without importing the optional SDK."""
        self.service = service
        self.config = None
        self._thread = None
        self._stop = Future()
        self._webhook = ""
        self._webhook_thread = None
        self._webhook_stop = threading.Event()
        self._webhook_status = ("disabled", "")
        try:
            self._webhook = _activity_webhook(env)
        except ValueError as err:
            self._webhook_status = ("invalid", str(err))
            log.warning("Discord webhook configuration: %s", err)
        else:
            if self._webhook:
                self._webhook_status = ("configured", "Waiting for the first activity event.")
        self._notices = Queue(maxsize=64)
        self._notification_channel_available = False
        self._status = ("disabled", "Enable the bot in the ROMarr service environment.")
        if _enabled(env, "ROMARR_DISCORD_ENABLED"):
            try:
                self.config = Config.from_env(env)
            except ValueError as err:
                self._status = ("invalid", str(err))
                log.warning("Discord bot configuration: %s", err)
            else:
                self._status = ("starting", "Connecting to Discord.")

    def status(self):
        """Return only the state and a credential-free explanation."""
        state, detail = self._status
        return {"state": state, "detail": detail,
                "ai": bool(self.config and self.config.ai),
                "notifications": bool(self._webhook or (self.config and self.config.notify_channel)),
                "notification_channel_available": self._notification_channel_available,
                "webhook": {"state": self._webhook_status[0], "detail": self._webhook_status[1]}}

    def start(self):
        """Start the optional Gateway client alongside the HTTP service."""
        if self._webhook and self._webhook_thread is None:
            self._webhook_thread = threading.Thread(target=self._send_webhook_notices,
                                                    name="romarr-discord-webhook", daemon=True)
            self._webhook_thread.start()
        if self.config is not None and self._thread is None:
            self._thread = threading.Thread(target=self._worker, name="romarr-discord", daemon=True)
            self._thread.start()

    def stop(self):
        """Request Gateway shutdown and wait briefly for the client to close."""
        self._webhook_stop.set()
        if self._webhook_thread is not None:
            self._webhook_thread.join(timeout=1)
        if self._thread is not None and not self._stop.done():
            self._stop.set_result(None)
            self._thread.join(timeout=3)

    def publish(self, kind, game, platform):
        """Queue a sanitized activity event without blocking request or import work."""
        gateway_available = (self.config and self.config.notify_channel
                             and self._status[0] in ("starting", "ready", "reconnecting"))
        if not self._webhook and not gateway_available:
            return
        try:
            self._notices.put_nowait((kind, _line(game, 150), _line(platform, 45)))
        except Full:
            log.warning("Discord activity queue full; dropped an event")

    def _send_webhook_notices(self):
        """Deliver activity without the optional Gateway SDK or any bot token."""
        def escape(value):
            """Escape Discord markup before formatting one event."""
            return re.sub(r"([\\\\*_`~|\[\]<>])", r"\\\1", value)

        endpoint = urlsplit(self._webhook)
        while not self._webhook_stop.is_set():
            try:
                notice = self._notices.get(timeout=0.5)
            except Empty:
                continue
            payload = {"content": _format_notice(*notice, escape), "allowed_mentions": {"parse": []},
                       "flags": 4}
            connection = http.client.HTTPSConnection(endpoint.hostname, timeout=10)
            try:
                connection.request("POST", endpoint.path + "?wait=true",
                                   body=json.dumps(payload).encode(),
                                   headers={"Content-Type": "application/json", "User-Agent": "ROMarr"})
                with connection.getresponse() as response:
                    status = response.status
            except (OSError, http.client.HTTPException) as err:
                log.warning("Discord activity webhook delivery failed (%s)", type(err).__name__)
                self._webhook_status = ("failed", "Could not reach Discord.")
                continue
            finally:
                connection.close()
            if status in (200, 204):
                self._webhook_status = ("ready", "Discord accepted the last activity message.")
            else:
                log.warning("Discord activity webhook delivery failed (HTTP %d)", status)
                self._webhook_status = ("failed", f"Discord returned HTTP {status}.")

    def _worker(self):
        """Keep dependency and connection failures independent of HTTP serving."""
        try:
            import discord
            from aiohttp import ClientError
        except ImportError:
            self._status = ("unavailable", "Install the optional Discord dependencies and restart.")
            log.warning("Discord bot requires requirements-discord.txt")
            return
        # Gateway debug output can contain raw interaction payloads and tokens.
        logging.getLogger("discord").setLevel(logging.WARNING)
        try:
            asyncio.run(self._run(discord, ClientError))
        except discord.LoginFailure:
            self._status = ("failed", "Discord rejected the bot token.")
        except discord.Forbidden:
            self._status = ("failed", "Install the bot in the configured server with application commands.")
        except Exception as err:  # noqa: BLE001 - isolate the optional integration
            self._status = ("failed", "Could not start the Discord bot. Check the service log.")
            log.warning("Discord bot stopped (%s)", type(err).__name__)

    async def _run(self, discord, client_error):
        """Close the Gateway on shutdown, including during a connection attempt."""
        stop = asyncio.wrap_future(self._stop)
        connection = asyncio.create_task(self._connect(discord, client_error))
        try:
            await asyncio.wait((stop, connection), return_when=asyncio.FIRST_COMPLETED)
            if connection.done():
                await connection
                if not stop.done():
                    self._status = ("failed", "Discord disconnected. Restart ROMarr to reconnect.")
        finally:
            connection.cancel()
            await asyncio.gather(connection, return_exceptions=True)

    async def _connect(self, discord, client_error):
        """Retry transient startup failures with a delay between connections."""
        while True:
            client = self._make_client(discord)
            try:
                async with client:
                    sender = asyncio.create_task(self._send_notices(discord, client, client_error))
                    try:
                        await client.start(self.config.token)
                        return
                    finally:
                        sender.cancel()
                        await asyncio.gather(sender, return_exceptions=True)
            except discord.HTTPException as err:
                if err.status not in (429, 500, 502, 503, 504):
                    raise
            except (OSError, client_error):
                pass
            self._status = ("reconnecting", "Discord is unavailable. Retrying in 30 seconds.")
            self._notification_channel_available = False
            await asyncio.sleep(30)

    async def _send_notices(self, discord, client, client_error):
        """Deliver queued events only to the configured server's text channel."""
        if self.config.notify_channel is None or self._webhook:
            return
        mentions = discord.AllowedMentions.none()
        escape = discord.utils.escape_markdown
        while True:
            channel = client.get_channel(self.config.notify_channel) if client.is_ready() else None
            available = (isinstance(channel, discord.TextChannel)
                         and channel.guild.id == self.config.guild
                         and channel.guild.me is not None
                         and channel.permissions_for(channel.guild.me).send_messages)
            self._notification_channel_available = available
            if available:
                try:
                    kind, game, platform = self._notices.get_nowait()
                except Empty:
                    pass
                else:
                    try:
                        await channel.send(_format_notice(kind, game, platform, escape),
                                           allowed_mentions=mentions, suppress_embeds=True)
                    except (discord.HTTPException, OSError, client_error) as err:
                        log.warning("Could not send Discord activity (%s)", type(err).__name__)
            await asyncio.sleep(1)

    def _make_client(self, discord):
        """Register private slash commands with a guild-scoped command tree."""
        plugin, cfg = self, self.config
        guild = discord.Object(id=cfg.guild)
        public = discord.Object(id=cfg.public_guild) if cfg.public_guild else None
        mentions = discord.AllowedMentions.none()
        app_commands = discord.app_commands

        class Client(discord.Client):
            """Gateway callbacks for command registration and connection status."""

            async def setup_hook(self):
                """Register commands once per login in the configured servers."""
                await tree.sync(guild=guild)
                if public is not None:
                    await tree.sync(guild=public)

            async def on_ready(self):
                """Report a ready session to ROMarr."""
                plugin._status = ("ready", "Connected. Slash commands are ready.")

            async def on_resumed(self):
                """Restore the connected state after Discord resumes the session."""
                await self.on_ready()

            async def on_disconnect(self):
                """Report a Gateway reconnect without losing activity already queued."""
                if plugin._status[0] == "ready":
                    plugin._status = ("reconnecting", "Waiting for Discord to reconnect.")
                    plugin._notification_channel_available = False

        client = Client(intents=discord.Intents(guilds=True), allowed_mentions=mentions)
        tree = app_commands.CommandTree(client, fallback_to_global=False)
        group = app_commands.Group(name="romarr", description="Search, request and chat about games")
        catalogue_lock, plugin_lock, chat_lock = asyncio.Lock(), asyncio.Lock(), asyncio.Lock()

        async def respond(interaction, func, *args, lock=catalogue_lock):
            """Authorize, defer and answer without allowing public replies or mentions."""
            if not cfg.allows(interaction):
                await interaction.response.send_message(
                    "This command requires the configured ROMarr role and channel.", ephemeral=True)
                return
            if lock.locked():
                await interaction.response.send_message(
                    "ROMarr is handling another command. Try again shortly.", ephemeral=True)
                return
            async with lock:
                await interaction.response.defer(ephemeral=True, thinking=True)
                try:
                    answer = await _daemon_call(func, *args)
                except Exception as err:  # noqa: BLE001 - isolate the optional integration
                    log.warning("Discord command failed (%s)", type(err).__name__)
                    answer = "ROMarr could not complete the command. Check the service log."
            encoded = answer.encode("utf-16-le", errors="replace")
            if len(encoded) > 3800:
                answer = encoded[:3798].decode("utf-16-le", errors="ignore") + "…"
            await interaction.followup.send(answer, ephemeral=True, allowed_mentions=mentions,
                                            suppress_embeds=True)

        async def platforms(interaction: discord.Interaction, current: str):
            """Suggest up to 25 supported platforms to authorized members."""
            if not cfg.allows(interaction):
                return []
            needle = current.strip().casefold()
            matches = [p for p in PLATFORMS if needle in p.slug or needle in p.name.casefold()]
            return [app_commands.Choice(name=p.name[:100], value=p.slug) for p in matches[:25]]

        @group.command(description="Find games in the ROMarr library")
        @app_commands.describe(title="Game title or part of it", platform="Limit results to a platform")
        @app_commands.autocomplete(platform=platforms)
        async def search(interaction: discord.Interaction, title: app_commands.Range[str, 1, 160],
                         platform: app_commands.Range[str, 1, 100] = ""):
            """Search the library by title and optional platform."""
            await respond(interaction, self._search, title, platform, discord.utils.escape_markdown)

        @group.command(name="plugin-search", description="Search an enabled ROM Hub plugin")
        @app_commands.describe(plugin="Plugin slug from Hub → Plugins", query="What to search for",
                               platform="Optional platform")
        @app_commands.autocomplete(platform=platforms)
        async def plugin_search(interaction: discord.Interaction, plugin: app_commands.Range[str, 1, 64],
                                query: app_commands.Range[str, 1, 160],
                                platform: app_commands.Range[str, 1, 100] = ""):
            """Search one enabled plugin through ROM Hub's normal dispatcher."""
            await respond(interaction, self._plugin_search, plugin, query, platform,
                          discord.utils.escape_markdown, lock=plugin_lock)

        @group.command(description="Add a game to the ROMarr Wishlist for review")
        @app_commands.describe(title="Game title", platform="Platform for the requested game")
        @app_commands.autocomplete(platform=platforms)
        async def request(interaction: discord.Interaction, title: app_commands.Range[str, 1, 160],
                          platform: app_commands.Range[str, 1, 100]):
            """Save a game to the unmonitored Wishlist."""
            await respond(interaction, self._game, title, platform, True)

        @group.command(description="Check a game's library, download or Wishlist status")
        @app_commands.describe(title="Game title", platform="Platform for the game")
        @app_commands.autocomplete(platform=platforms)
        async def status(interaction: discord.Interaction, title: app_commands.Range[str, 1, 160],
                         platform: app_commands.Range[str, 1, 100]):
            """Look up a game without changing its state."""
            await respond(interaction, self._game, title, platform, False)

        if cfg.ai:
            @group.command(description="Ask the ROMarr Chat Agent about games or plugins")
            @app_commands.describe(message="Your question for the Chat Agent")
            async def chat(interaction: discord.Interaction, message: app_commands.Range[str, 1, 1800]):
                """Reply with the configured AI agent's answer."""
                await respond(interaction, self._chat, interaction.user.id, message, lock=chat_lock)

            @group.command(name="clear-chat", description="Clear your Discord conversation with ROMarr")
            async def clear_chat(interaction: discord.Interaction):
                """Delete this member's local Discord chat history."""
                await respond(interaction, self._clear_chat, interaction.user.id, lock=chat_lock)

        @tree.error
        async def on_command_error(interaction, err):
            """Keep Discord exceptions and interaction payloads out of logs."""
            log.warning("Discord interaction failed (%s)", type(err).__name__)
            if not interaction.response.is_done():
                await interaction.response.send_message("ROMarr could not handle that command.", ephemeral=True)

        tree.add_command(group, guild=guild)
        if public is not None:
            tree.add_command(self._public_help_command(discord, cfg, mentions), guild=public)
        return client

    def _public_help_command(self, discord, cfg, mentions):
        """/romarr-help: the only command in the public server. It has no library access."""
        app_commands = discord.app_commands
        lock, last_asked = asyncio.Lock(), {}

        @app_commands.command(name="romarr-help", description="Ask how to install, set up or fix ROMarr")
        @app_commands.describe(question="Your ROMarr setup question")
        async def romarr_help(interaction: discord.Interaction,
                              question: app_commands.Range[str, 1, PUBLIC_QUESTION_MAX]):
            if not cfg.allows_public(interaction):
                await interaction.response.send_message(
                    "Ask in the ROMarr help channel.", ephemeral=True)
                return
            member, now = interaction.user.id, time.monotonic()
            if now - last_asked.get(member, -PUBLIC_COOLDOWN) < PUBLIC_COOLDOWN:
                await interaction.response.send_message(
                    "One question at a time; try again in a moment.", ephemeral=True)
                return
            if lock.locked():
                await interaction.response.send_message(
                    "The helper is answering someone else. Try again shortly.", ephemeral=True)
                return
            last_asked[member] = now
            async with lock:
                await interaction.response.defer(thinking=True)
                try:
                    answer = await _daemon_call(self._public_help, member, question)
                except Exception as err:  # noqa: BLE001 - isolate the optional integration
                    log.warning("Discord help failed (%s)", type(err).__name__)
                    answer = "The helper could not answer right now."
            quoted = _line(question, 200).replace("\n", " ")
            reply = f"> {quoted}\n{answer}"
            encoded = reply.encode("utf-16-le", errors="replace")
            if len(encoded) > 3800:
                reply = encoded[:3798].decode("utf-16-le", errors="ignore") + "…"
            await interaction.followup.send(reply, allowed_mentions=mentions, suppress_embeds=True)

        return romarr_help

    def _public_help(self, member_id, question):
        """Answer one public setup question. No tools, separate history namespace."""
        from . import chat_agent

        if not chat_agent.config(self.service)["enabled"]:
            return "The ROMarr helper is not configured yet. See the setup guide: " + SETUP_GUIDE
        identity = f"discord-public:{self.config.public_guild}:{member_id}"
        answer = []
        for event in chat_agent.public_help_chat(self.service, identity, question):
            if event["type"] == "text":
                answer.append(event["delta"])
            elif event["type"] == "error":
                return "The helper could not finish its reply. See the setup guide: " + SETUP_GUIDE
        return "".join(answer).strip() or "The helper returned an empty reply."

    def _search(self, title, platform, escape):
        """Return a small page of game titles, without paths, URLs or backend errors."""
        title = _line(title, 160)
        if not any(c.isalnum() for c in title):
            return "Enter a game title."
        selected = resolve(platform) if platform else None
        if platform and selected is None:
            return "Choose a supported platform."
        results = self.service.library_view(q=title, origin="local", limit=SEARCH_LIMIT,
                                            platform_slug=selected.slug if selected else "")
        if results["loading"]:
            return "ROMarr could not read the library yet." if results.get("error") else "The library is loading."
        rows = results["items"]
        if not rows:
            if results.get("partial"):
                return "No matching games in the part of the library ROMarr has read."
            return "No matching games in the library."
        text = [f"Showing {len(rows)} of {results['total']} matches"
                + (" in the cached part of the library." if results.get("partial") else ".")]
        text.extend(f"• {escape(_line(row['name'], 100))} ({escape(_line(row['platform'], 35))})"
                    for row in rows)
        return "\n".join(text)

    def _plugin_search(self, plugin, query, platform, escape):
        """Search a single enabled source and show result titles without source URLs."""
        from . import hub

        slug, query = plugin.strip().lower(), _line(query, 160)
        selected = resolve(platform) if platform else None
        if not query:
            return "Enter a search query."
        if platform and selected is None:
            return "Choose a supported platform."
        if slug not in hub.searchable_plugins():
            return "Choose an enabled search plugin from Hub → Plugins."
        rows, error = hub.search(query, platform=selected.slug if selected else None,
                                 limit=SEARCH_LIMIT, only=slug)
        if not rows:
            if error:
                return "ROM Hub could not complete the search. Check the plugin in ROMarr."
            return "The plugin returned no matches."
        return "\n".join(f"• {escape(_line(row['title'], 100))}" for row in rows[:SEARCH_LIMIT])

    def _game(self, title, platform, add):
        """Check shared ROMarr status and optionally add an unmonitored entry."""
        title = _line(title, 160)
        if not any(c.isalnum() for c in title):
            return "Enter a game title."
        selected = resolve(platform)
        if selected is None:
            return "Choose a supported platform."
        state = self.service._game_state(title, selected.slug)
        if state:
            return GAME_STATES[state] + "."
        if add:
            entry = self.service.store.want(title, selected.slug, monitored=False, durable=True)
            if entry.monitored:
                return GAME_STATES["monitored"] + "."
            return "Added to the ROMarr Wishlist for review."
        key = self.service._title_key(title)
        latest = next((q for q in reversed(self.service.store.queue)
                       if q.platform == selected.slug and self.service._title_key(q.game) == key), None)
        if latest is not None:
            status = {
                "imported": "ROMarr recorded a completed import.",
                "import-review": "The import is awaiting review in ROMarr.",
                "import-failed": "The last import attempt failed.",
                "failed": "The last download attempt failed.",
            }
            if latest.state in status:
                return status[latest.state]
        return "ROMarr has no tracked status for that game."

    def _chat_identity(self, member_id):
        """Keep Discord conversations separate from browser and other Discord users."""
        return f"discord:{self.config.guild}:{member_id}"

    def _chat(self, member_id, message):
        """Run the read-only tools and return the answer without provider diagnostics."""
        from . import chat_agent

        if not chat_agent.config(self.service)["enabled"]:
            return "Enable and configure Chat Agent in ROMarr first."
        answer = []
        for event in chat_agent.discord_chat(self.service, self._chat_identity(member_id), message):
            if event["type"] == "text":
                answer.append(event["delta"])
            elif event["type"] == "error":
                return "The Chat Agent could not finish its reply. Check its settings in ROMarr."
        return "".join(answer).strip() or "The Chat Agent returned an empty reply."

    def _clear_chat(self, member_id):
        """Clear the local conversation for a single Discord user."""
        from . import chat_agent

        chat_agent.clear_history(self.service, chat_agent.user_key(self._chat_identity(member_id)),
                                 raise_on_error=True)
        return "Cleared your Discord chat history."
