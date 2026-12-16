# MQTT connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Publishes everything ROMarr does as JSON to an MQTT broker such as Mosquitto or EMQX: each event to its own topic (`romarr/grab`, `romarr/import` ...) and the latest one, retained, to `romarr/last`. Node-RED, Home Assistant, openHAB, ioBroker and anything else that speaks MQTT can subscribe. With Home Assistant discovery on, Home Assistant shows a `sensor.romarr_last_event` entity without any YAML.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[What gets sent](#what-gets-sent)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

| Event | What is published |
|---|---|
| `grab` | `romarr/grab`: **Grabbed Chrono Trigger (USA)**, the platform and indexer, and the scorer's reasons |
| `import`, `upgrade`, `bad-dump` | `romarr/import`, `romarr/upgrade` or `romarr/bad-dump`: the import and whether the bytes verified against a DAT |
| `failure` | `romarr/failure`: what failed and why |
| `update` | `romarr/update`: a newer ROMarr is out |
| every event | the same JSON again, retained, on `romarr/last` |

Event topics are not retained, so a subscriber that reconnects does not receive old events again and automations do not re-run. `romarr/last` is retained, so a dashboard always has the latest event. When ROMarr knows its public address (**Settings > General > Public URL**), each event carries a link to the page it is about.

With **Home Assistant Discovery** set to `yes`, ROMarr also publishes a retained sensor definition to `homeassistant/sensor/romarr/last_event/config` the first time it connects after starting, and again whenever you press **Test**. Home Assistant's MQTT integration then shows `sensor.romarr_last_event` on a ROMarr device: its state is the latest title (cut to Home Assistant's 255-character limit) and its attributes are the whole event.

## Turn it on

1. In ROMarr open **Settings > Connections**, find **MQTT** under **More connection types > Home automation** and select **Turn on**.
2. Select **Add Connection > MQTT** and fill in the settings below.
3. Select **Test**. ROMarr connects, logs in and publishes a test event to `romarr/test` and `romarr/last`; with discovery on, it also sends the sensor definition. To watch, subscribe first, e.g. `mosquitto_sub -h <broker> -t 'romarr/#' -v`.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved MQTT connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | The broker: `mqtt://host:1883`, or `mqtts://host:8883` for TLS. Only a host and port; a login may be included as `mqtt://user:password@host:1883`. |
| `user` | text | no | A login the broker accepts. Leave empty for a broker that allows anonymous clients. |
| `password` | secret | no | The password for that user name. MQTT sends a password only together with a user name. |
| `prefix` | text | no | The start of every topic, `romarr` by default: events go to `<prefix>/<event>` and `<prefix>/last`. No `+` or `#`, and not starting with `$`. |
| `qos` | text | no | `0` (default) sends each message once; `1` waits for the broker to confirm each message. |
| `discovery` | text | no | `yes` also announces `sensor.romarr_last_event` to Home Assistant through MQTT discovery (discovery prefix `homeassistant`). |
| `events` | list | no | Which events to send. Empty sends all of them. |

## What gets sent

One connection per event, in MQTT 3.1.1, plain TCP for `mqtt://` and TLS with certificate checks for `mqtts://`:

1. CONNECT with a client id of `romarr` and 16 random hexadecimal digits, a clean session, a keep-alive of 60 seconds, and the user name and password when set. ROMarr waits for CONNACK and stops with the broker's reason if it refuses.
2. PUBLISH to `<prefix>/<event>` with the event as JSON: `event`, `title`, `body`, `reasons`, `url`, `platform`, `external_request_id` and `assets`, the same fields ROMarr's generic webhook sends.
3. PUBLISH of the same JSON to `<prefix>/last` with the retain flag.
4. DISCONNECT.

With QoS 1 each PUBLISH carries a packet identifier and ROMarr waits for its PUBACK. With discovery on, the first connection after ROMarr starts (and every Test) publishes the retained sensor definition before the event. A payload looks like this:

```json
{"event": "import", "title": "Imported Chrono Trigger (USA)", "body": "Super Nintendo — verified against DAT as Chrono Trigger (USA)", "reasons": [], "url": "https://romarr.example.com/#history", "platform": "Super Nintendo", "external_request_id": "", "assets": []}
```

Nothing else leaves ROMarr.

## Platforms

Standard-library Python only (`socket` and `ssl`, no MQTT library), so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. It needs network access from ROMarr to the broker.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local TCP server playing the broker, checking every packet byte for byte (`tests/test_connectors_mqtt.py`) |
| Windows, macOS | Same tests run in ROMarr's cross-platform CI |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **"the broker refused the connection: bad user name or password" or "not authorized":** the broker turned the login down (CONNACK return code 4 or 5). Check the user name and password. Mosquitto 2.0 and later refuse anonymous clients unless its configuration says `allow_anonymous true`.
- **"nothing accepted the connection at host:1883":** the broker is not running, listens on another port, or listens only on its own machine. Mosquitto 2.0 and later listen only on localhost until the configuration has a `listener 1883` line.
- **"TLS with host:8883 failed" or "certificate is not trusted":** `mqtts://` needs a TLS listener with a certificate the ROMarr machine trusts, issued for the name in the address. For a self-signed certificate on your own network, use `mqtt://` and the plain port instead.
- **ROMarr says delivered but subscribers see nothing:** check the broker's access control lets this user write `romarr/#` (or your prefix). With QoS 0 a broker that denies a publish drops it without telling the client.
- **`sensor.romarr_last_event` does not appear:** Home Assistant's MQTT integration must use the same broker and the discovery prefix `homeassistant` (the default). Press **Test** to send the definition again. To remove the sensor, set discovery off and publish an empty retained message to its config topic: `mosquitto_pub -h <broker> -r -n -t homeassistant/sensor/romarr/last_event/config`.

## Credits

MQTT 3.1.1 is an OASIS Standard ([specification](https://docs.oasis-open.org/mqtt/mqtt/v3.1.1/os/mqtt-v3.1.1-os.html)); MQTT discovery is part of Home Assistant's MQTT integration ([documentation](https://www.home-assistant.io/integrations/mqtt/)). This connector is written for ROMarr against those public specifications; no third-party code is included.
