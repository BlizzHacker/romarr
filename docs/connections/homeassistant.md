# Home Assistant connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Fires an event on Home Assistant's event bus for everything ROMarr does (`romarr_grab`, `romarr_import`, `romarr_failure` and the rest), carrying the title, details, platform and link as event data, so your automations can send a phone notification, announce an import on a speaker or flash a light. It can also keep an entity such as `sensor.romarr` showing the latest event for a dashboard card.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[What gets sent](#what-gets-sent)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

| Event | What happens in Home Assistant |
|---|---|
| `grab` | `romarr_grab` fires with **Grabbed Chrono Trigger (USA)**, the platform and indexer, and the scorer's reasons |
| `import`, `upgrade` | `romarr_import` or `romarr_upgrade` fires with the import and whether the bytes verified against a DAT |
| `bad-dump` | `romarr_bad_dump` fires: the file was imported but does not match its DAT entry |
| `failure` | `romarr_failure` fires with what failed and why |
| `update` | `romarr_update` fires: a newer ROMarr is out |

Dashes in event names become underscores, as Home Assistant event types usually are. The event data has the fields `event`, `title`, `body`, `reasons` (a list), `url`, `platform`, `external_request_id` and `assets` (a list). When ROMarr knows its public address (**Settings > General > Public URL**), `url` links to the page the event is about.

With **Entity ID** set, ROMarr also sets that entity's state to the event's title (cut to Home Assistant's 255-character limit) and its attributes to the event data. The **Test** button fires `romarr_test`, so it does not run the automations you built for real events.

A ready-to-paste automation that shows a notification in Home Assistant for every import. In Home Assistant open **Settings > Automations & scenes > Create automation > Create new automation**, open the three-dot menu, choose **Edit in YAML** and replace the contents with:

```yaml
alias: "ROMarr: tell me about imports"
description: "Shows a notification when ROMarr imports a game."
triggers:
  - trigger: event
    event_type: romarr_import
actions:
  - action: persistent_notification.create
    data:
      title: "{{ trigger.event.data.title }}"
      message: "{{ trigger.event.data.body }} {{ trigger.event.data.url }}"
mode: queued
```

Swap `persistent_notification.create` for your phone's `notify` action to get a push notification instead, or list several event types under `event_type` (for example `[romarr_import, romarr_bad_dump]`).

## Turn it on

1. In ROMarr open **Settings > Connections**, find **Home Assistant** under **More connection types > Home automation** and select **Turn on**.
2. Select **Add Connection > Home Assistant** and fill in the settings below.
3. Select **Test**. ROMarr checks that Home Assistant's API answers, then fires `romarr_test` (and sets the entity, if you gave one). To watch it arrive, open **Developer tools > Events** in Home Assistant and listen to `romarr_test` before you press Test.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Home Assistant connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | The address you open Home Assistant at, e.g. `http://homeassistant.local:8123`. An address ending in `/api` works too. |
| `token` | secret | yes | A long-lived access token. In Home Assistant open your user profile > **Security** > **Long-lived access tokens** > **Create token**. The user must be an administrator: Home Assistant lets only administrators fire events and set states. |
| `entity` | text | no | An entity id such as `sensor.romarr` to keep the latest event in: lowercase letters, digits and underscores, with one dot. Use an id that no integration owns. |
| `events` | list | no | Which events to send. Empty sends all of them. |

## What gets sent

`POST {url}/api/events/romarr_{event}` with `Authorization: Bearer {token}` and the event data as a JSON body: `event`, `title`, `body`, `reasons`, `url`, `platform`, `external_request_id` and `assets`, the same fields ROMarr's generic webhook sends. With `entity` set, then `POST {url}/api/states/{entity}` with `{"state": "<title, at most 255 characters>", "attributes": <the same fields>}`. The Test button first sends `GET {url}/api/` and expects `{"message": "API running."}`. Nothing else leaves ROMarr.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. It needs network access from ROMarr to Home Assistant.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local HTTP server (`tests/test_connectors_homeassistant.py`) |
| Windows, macOS | Same tests run in ROMarr's cross-platform CI |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **HTTP 401 "Unauthorized":** the token was deleted, copied with a missing character, or belongs to a user who is not an administrator. Create a new token while signed in as an administrator.
- **Every request fails after a few bad tokens:** with IP banning on, Home Assistant bans an address after repeated failed logins and records it in `ip_bans.yaml` in its configuration folder. Remove ROMarr's entry from that file and restart Home Assistant.
- **Requests through a reverse proxy are refused:** Home Assistant blocks requests from a reverse proxy until its `http` settings trust it (`use_x_forwarded_for` and `trusted_proxies`). Point ROMarr at Home Assistant's own address and port 8123, or add the proxy to those settings.
- **`sensor.romarr` is gone after a restart:** a state set through the API is not an integration's entity, so Home Assistant does not keep it across restarts. It comes back with ROMarr's next event, or press **Test**. For a sensor Home Assistant keeps, use the [MQTT connection](mqtt.md) with Home Assistant discovery.
- **The automation never runs:** listen to the event type under **Developer tools > Events** and press **Test**. If `romarr_test` arrives, check the automation's `event_type` is spelled with underscores (`romarr_bad_dump`, not `romarr_bad-dump`).

## Credits

Home Assistant is an open-source project of the Open Home Foundation ([REST API](https://developers.home-assistant.io/docs/api/rest/)). This connector is written for ROMarr against that public API; no third-party code is included.
