# Domoticz connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Shows the latest thing ROMarr did (a grab, an import with its DAT verdict, a failure, an update) on a Domoticz Text device, and can write each one to the Domoticz log. Domoticz events, dzVents scripts and dashboards can then react to the device changing.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[What gets sent](#what-gets-sent)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

| Event | What the Text device shows |
|---|---|
| `grab` | **Grabbed Chrono Trigger (USA) — Super Nintendo — from RetroWithin** |
| `import`, `upgrade`, `bad-dump` | The import and whether the bytes verified against a DAT |
| `failure` | What failed and why |
| `update` | A newer ROMarr is out |

The title and body go on one line, cut to 255 characters. With **Also Log** set to `yes`, the same line is written to the Domoticz log as `ROMarr: ...`, at error level for failures and bad dumps and at status level for everything else. The **Test** button writes **ROMarr test notification** to the device.

## Turn it on

1. In Domoticz open **Setup > Hardware** and add a hardware of type **Dummy (Does nothing, use for Virtual switches only)** if you do not have one. On that hardware select **Create Virtual Sensors**, choose the sensor type **Text** and name it, e.g. ROMarr.
2. Note the new device's number in the **Idx** column of **Setup > Devices**.
3. In ROMarr open **Settings > Connections**, find **Domoticz** under **More connection types > Home automation** and select **Turn on**.
4. Select **Add Connection > Domoticz** and fill in the settings below.
5. Select **Test**. ROMarr reads Domoticz's version, checks that the idx is a Text device, then writes a test line to it.
6. Select **Save**.

Turning the plugin off hides the type and pauses saved Domoticz connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | The address you open Domoticz at, e.g. `http://domoticz:8080`. |
| `user` | text | no | A Domoticz user that may update the device. Leave empty when ROMarr's address is in Domoticz's Trusted Networks. |
| `password` | secret | no | The password of that user. |
| `idx` | text | yes | The Idx of the Text device, from **Setup > Devices**. |
| `log` | text | no | `yes` also writes each event to the Domoticz log. |
| `events` | list | no | Which events to send. Empty sends all of them. |

## What gets sent

`GET {url}/json.htm?type=command&param=udevice&idx={idx}&nvalue=0&svalue={text}`, and with **Also Log**, `GET {url}/json.htm?type=command&param=addlogmessage&message=ROMarr: {text}&level={2 or 4}`. Every value is percent-encoded. With a user set, each request carries `Authorization: Basic` with the user and password. ROMarr counts a request as delivered only when Domoticz answers `"status": "OK"`. The Test button first sends `param=getversion` and `param=getdevices&rid={idx}`. These are the `type=command` calls Domoticz has used since 2023.2. Nothing else leaves ROMarr.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. It needs network access from ROMarr to Domoticz.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local HTTP server (`tests/test_connectors_domoticz.py`) |
| Windows, macOS | Same tests run in ROMarr's cross-platform CI |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **HTTP 401 over `http://`:** Domoticz accepts a user name and password only over HTTPS unless **Allow Basic Authentication over plain HTTP** is turned on in its settings (API Protection). Turn that on, use the HTTPS address, or add ROMarr's address to **Trusted Networks** and leave the user empty.
- **"answered status ERR":** Domoticz turned the call down; most often the idx belongs to no device this user can update. Check the Idx column under **Setup > Devices**.
- **"is a Light/Switch device" (or another type):** the idx is not a Text device. Create a Text virtual sensor as in [Turn it on](#turn-it-on) and use its idx.
- **"certificate verify failed" with `https://`:** Domoticz's built-in certificate is self-signed, so ROMarr does not trust it. Use the plain `http://` address on your own network (with the setting above), or give Domoticz a certificate from a trusted authority.
- **Calls fail after upgrading an old Domoticz:** Domoticz 2025.1 removed the old `type=devices`-style calls; ROMarr already uses the `type=command&param=...` form, so update a Domoticz older than 2023.2.

## Credits

Domoticz is an open-source home automation system by the Domoticz team ([JSON API](https://wiki.domoticz.com/Domoticz_API/JSON_URL%27s)). This connector is written for ROMarr against that public API; no third-party code is included.
