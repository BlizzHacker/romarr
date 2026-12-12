# Discord bot

The optional Discord bot lets members of a role search your library and enabled ROM Hub plugins, request games, and track progress. You can also enable AI chat and post GG Requestz and import activity to a Discord channel. Check the connection under **Hub → Plugins → Discord bot**.

## Set up the bot

1. Create a dedicated Discord application and bot. Use **Server Install** with the `bot` and `applications.commands` scopes, then install it in your server. Leave privileged Gateway intents off and leave the **Interactions Endpoint URL** blank. ROMarr connects to Discord over the Gateway. [Discord app setup](https://docs.discord.com/developers/quick-start/getting-started).
2. Turn on Discord **Developer Mode** and copy the server ID and the ID of a role you want to grant access. Assign that role to permitted members. Optionally copy a text channel ID to restrict where commands run and an activity channel ID for notifications. The bot needs **View Channel** and **Send Messages** in the activity channel. Members need **Use Application Commands** where they run slash commands.
3. Install the optional dependency with the Python that runs ROMarr.

   ```sh
   python -m pip install -r requirements-discord.txt
   ```

   Official 64-bit Docker releases include the slash-command dependency. To build it locally from source, use:

   ```sh
   docker build --build-arg ROMARR_WITH_DISCORD=1 -t romarr-discord:local .
   ```

   Set `image: romarr-discord:local` on the ROMarr service in `docker-compose.yml`. For the browser edition, build with `-f Dockerfile.browser` as well. The webhook works with the standard dependencies on every architecture.

4. Set these values in the ROMarr service environment, or in the Compose project's `.env`, and restart ROMarr.

   | Setting | Purpose |
   | --- | --- |
   | `ROMARR_DISCORD_ENABLED=1` | Starts the bot. Defaults to off. |
   | `ROMARR_DISCORD_GUILD_ID` | Discord server ID. Required. |
   | `ROMARR_DISCORD_ROLE_ID` | Role allowed to use all ROMarr commands. Required. To open the bot to every member, use the server ID (its `@everyone` role); that requires `ROMARR_DISCORD_CHANNEL_ID`, so open access stays in one channel. |
   | `ROMARR_DISCORD_TOKEN_FILE` | Path to a file containing the bot token, readable by the ROMarr service account. Takes precedence over an environment token. |
   | `ROMARR_DISCORD_TOKEN` | Bot token if you use an environment secret. Required when a token file is absent. |
   | `ROMARR_DISCORD_CHANNEL_ID` | Optional exact channel restriction for commands. Threads have their own channel IDs. |
   | `ROMARR_DISCORD_NOTIFY_CHANNEL_ID` | Optional text channel in the same server for activity posts. |
   | `ROMARR_DISCORD_AI_ENABLED=1` | Registers AI chat commands. Also requires a configured, enabled [Chat Agent](CHAT-AGENT.md) in ROMarr. |

   For Docker, mount the token file into the ROMarr container read-only and use the **container** path for `ROMARR_DISCORD_TOKEN_FILE`. Keep the token file and any Compose `.env` containing a token private. Run one ROMarr instance per Discord bot application.

5. Open **Hub → Plugins** and confirm the bot is connected. In Discord, select `/romarr search`. Commands and suggestions are served only to members matching the configured server, role and channel rules. Replies are visible only to the member who ran the command.

## Commands

| Command | What it does |
| --- | --- |
| `/romarr search title [platform]` | Searches the cached library for games on disk. |
| `/romarr plugin-search plugin query [platform]` | Searches an enabled ROM Hub plugin by its slug. Returns result titles. |
| `/romarr request title platform` | Adds a game to **Wanted → Wishlist** for review. The operator can monitor it or start a search from ROMarr. |
| `/romarr status title platform` | Shows whether the game is available, downloading, on Wanted or on the Wishlist. It can also show a recent import outcome. |
| `/romarr chat message` | Uses the configured model to answer questions about the library, Wanted, downloads and plugins. The agent can search enabled plugins. Use `/romarr request` to add a game to the Wishlist. |
| `/romarr clear-chat` | Clears your Discord conversation history from ROMarr. |

If AI chat is enabled, the configured provider receives the member's questions and the results of the chat tools it calls. The bot keeps conversations per member in ROMarr's local chat store and gives the Discord agent read-only tools.

## A public help server

The same bot can answer setup questions in a second, public server without exposing this ROMarr. Set `ROMARR_DISCORD_PUBLIC_GUILD_ID` to that server and, optionally, `ROMARR_DISCORD_PUBLIC_CHANNEL_ID` to the one channel it answers in. Install the bot there with the `bot` and `applications.commands` scopes.

The public server gets a single command, `/romarr-help question`. It never sees `/romarr`, so members there cannot search the library, request games, see downloads or use the private chat. The answer comes from the configured [Chat Agent](CHAT-AGENT.md) with **no tools**, a system prompt limited to ROMarr's bundled setup reference (`romarr/public_help.md`), and a separate conversation history. Replies are posted in the channel so others can read them. Each member can ask once every 20 seconds, and the bot answers one question at a time.

## Webhook-only activity

Create an incoming webhook for your Discord activity channel. Set `ROMARR_DISCORD_WEBHOOK_URL_FILE` to a file containing the URL, or use the `ROMARR_DISCORD_WEBHOOK_URL` environment secret. Mount the file read-only when using Docker. Restart ROMarr and check **Hub → Plugins → Discord bot** after the first activity event.

The webhook works without a bot application or the optional Python dependency. The webhook takes precedence over `ROMARR_DISCORD_NOTIFY_CHANNEL_ID` when both are configured.

## GG Requestz and imports

Set up the existing [GG Requestz webhook](INSTALL.md#connect-gg-requestz) and configure the activity webhook or set `ROMARR_DISCORD_NOTIFY_CHANNEL_ID`. The bot posts when ROMarr accepts a GG Requestz game request or cannot start its download. Discord requests go to ROMarr's Wishlist.

The bot posts a success message after ROMarr confirms that the completed download's files landed in the configured library. The message names RomM when that library is the destination. This reports the file import. RomM picks up the files on its rescan, which may complete later. Activity posts contain the game and platform, so choose a channel the intended audience can see. Delivery is best effort and does not delay requests or imports.

To turn off the bot, set `ROMARR_DISCORD_ENABLED=0` and restart ROMarr. Remove the app from your Discord server to remove its command menu.

## Show what you are playing (Rich Presence)

ROMarr can set your Discord status to the game it launched on the same computer, with the platform and how long you have played. It clears the status when the emulator closes.

1. Make an application in the Discord developer portal and copy its Application ID.
2. In ROMarr, open Settings, General, **Discord, friends and shared cache**.
3. Tick **Show what I am playing in Discord** and paste the Application ID.

It needs the Discord desktop app open on the same computer that runs the game. It works on Windows, macOS and Linux, including the Flatpak and Snap builds of Discord. Android cannot show it, because Discord on Android has no local connection for other apps. Nothing is sent anywhere but your own Discord app.

The search and request flows were inspired by [RomM-ComM](https://github.com/idio-sync/romm-comm).
