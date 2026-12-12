# Connections for ROMarr

ROMarr's **Settings > Connections** page tells other apps what ROMarr did: a grab, an import (with its DAT verdict), an upgrade, a failure, a bad dump or a new ROMarr release. Nine types are always there: Discord, Slack, a signed webhook, ntfy, Gotify, Telegram, Pushover, Apprise and Notifiarr. The connections below are built-in plugins. Each ships with ROMarr, stays off until you turn it on under **More connection types**, and is standard-library Python, so it runs on Windows, macOS, Linux, Docker and Android alike.

## Chat apps

| Connection | What turning it on gets you |
|---|---|
| [DingTalk](dingtalk.md) | Posts grabs, imports and failures into a DingTalk group through a custom robot. |
| [Feishu / Lark](lark.md) | Posts grabs, imports and failures into a Feishu or Lark group through a custom bot. |
| [Google Chat](googlechat.md) | Posts grabs, imports and failures into a Google Chat space through an incoming webhook. |
| [Matrix](matrix.md) | Posts grabs, imports and failures into a Matrix room, formatted, from any homeserver. |
| [Mattermost](mattermost.md) | Posts grabs, imports and failures into a Mattermost channel through an incoming webhook. |
| [Microsoft Teams](msteams.md) | Posts grabs, imports and failures into a Teams channel as a card, through a Workflows webhook. |
| [Rocket.Chat](rocketchat.md) | Posts grabs, imports and failures into a Rocket.Chat room through an incoming webhook. |
| [Webex](webex.md) | Posts grabs, imports and failures into a Webex space as a bot, formatted with Markdown. |
| [WeCom (WeChat Work)](wecom.md) | Posts grabs, imports and failures into a WeCom group through a group robot. |
| [Zulip](zulip.md) | Posts grabs, imports and failures into a Zulip channel topic, or as direct messages, through a bot. |

## Push and mail

| Connection | What turning it on gets you |
|---|---|
| [Bark](bark.md) | Pushes grabs, imports and failures to an iPhone or iPad with the Bark app, through the public server or your own bark-server. |
| [Email (SMTP)](email.md) | Mails grabs, imports and failures to one or more addresses through any SMTP server: Gmail, Outlook, your own server or your router's relay. |
| [Join](join.md) | Pushes grabs, imports and failures to your Android devices, PCs and browsers through Join by joaoapps. |
| [LINE](line.md) | Pushes grabs, imports and failures from your LINE Official Account to you or a group, through the Messaging API. |
| [Prowl](prowl.md) | Pushes grabs, imports and failures to iPhone and iPad through Prowl, with a priority you choose. |
| [Pushbullet](pushbullet.md) | Pushes grabs, imports and failures to every device signed in to your Pushbullet account, or to one device or channel. |
| [Pushcut](pushcut.md) | Sends grabs, imports and failures as a Pushcut notification on iPhone, iPad or Mac, tappable to open the ROMarr page. |
| [Signal](signal.md) | Sends grabs, imports and failures as Signal messages to people or groups, through your own signal-cli-rest-api. |
| [Simplepush](simplepush.md) | Pushes grabs, imports and failures to the Simplepush app, with the current API token or a previous-app key. |

## Media servers

| Connection | What turning it on gets you |
|---|---|
| [Emby](emby.md) | Scans Emby libraries after ROMarr imports soundtracks, trailers or manuals. |
| [Jellyfin](jellyfin.md) | Scans Jellyfin libraries after ROMarr imports soundtracks, trailers or manuals. |
| [Kavita](kavita.md) | Scans Kavita libraries after ROMarr imports game manuals kept as PDFs or comic archives. |
| [Kodi](kodi.md) | Shows ROMarr's events on your TV through Kodi and can rescan Kodi's video or music library after an import. |
| [Komga](komga.md) | Scans Komga libraries after ROMarr imports game manuals kept as PDFs or comic archives. |
| [Navidrome / Subsonic](subsonic.md) | Rescans Navidrome, Airsonic-Advanced, gonic or Subsonic after ROMarr imports game soundtracks. |
| [Plex Media Server](plex.md) | Refreshes Plex libraries after ROMarr imports soundtracks, trailers or manuals. |

## Home automation

| Connection | What turning it on gets you |
|---|---|
| [Domoticz](domoticz.md) | Shows the latest grab, import or failure on a Domoticz Text device and can add it to the Domoticz log. |
| [Home Assistant](homeassistant.md) | Fires a romarr_<event> event in Home Assistant for every grab, import and failure, so automations can react, and can keep a sensor with the latest one. |
| [Hubitat](hubitat.md) | Hands each grab, import and failure to a Hubitat hub through Maker API: sets a hub variable, or sends it to a device such as the Hubitat mobile app. |
| [ioBroker](iobroker.md) | Writes each grab, import and failure as text into an ioBroker state through the simple-api adapter, for scripts, Blockly and dashboards. |
| [MQTT](mqtt.md) | Publishes every event as JSON to an MQTT broker (romarr/import, romarr/grab ...), with the latest one retained, and can announce a Home Assistant sensor. |
| [openHAB](openhab.md) | Sends each grab, import and failure as a command to an openHAB String item, so openHAB rules can announce or act on it. |

## Monitoring and logs

| Connection | What turning it on gets you |
|---|---|
| [Cronitor](cronitor.md) | Reports each event to a Cronitor monitor: complete for grabs and imports, fail for failures and bad dumps, with the event as the message. |
| [Datadog](datadog.md) | Posts each event to Datadog's event stream, tagged romarr and by event and platform, with failures as error events. |
| [Grafana Loki](loki.md) | Pushes each event to Grafana Loki as a JSON log line labelled app="romarr" and the event name, ready for Grafana. |
| [Graylog (GELF)](gelf.md) | Sends each event to Graylog as a GELF 1.1 message over HTTP, UDP or TCP, with the event and platform as searchable fields. |
| [Healthchecks.io](healthchecks.md) | Pings a Healthchecks.io check on every event and signals a failure the moment a download fails or a bad dump is imported. |
| [InfluxDB](influxdb.md) | Writes one point per event into an InfluxDB bucket, tagged by event and platform, so Grafana can graph grabs, imports and failures over time. |
| [PagerDuty](pagerduty.md) | Opens a PagerDuty alert when a download fails or a bad dump is imported; repeats of the same title join the open alert. |
| [Splunk](splunk.md) | Sends each event to Splunk's HTTP Event Collector as a JSON event with the title, reasons and platform. |
| [Syslog](syslog.md) | Sends each event as an RFC 5424 syslog message over UDP, TCP or TLS to rsyslog, syslog-ng, Graylog or any SIEM. |
| [Uptime Kuma](uptimekuma.md) | Pushes every event to an Uptime Kuma Push monitor: failures and bad dumps mark it down, everything else marks it up. |

## Automation

| Connection | What turning it on gets you |
|---|---|
| [IFTTT](ifttt.md) | Triggers an IFTTT Webhooks applet for each grab, import and failure, with the title, details and link as its three values. |

## Adding one

A connection type is one module in `romarr/connectors/` defining `CONNECTORS`, plus its name in `_MODULES`, a test file `tests/test_connectors_<module>.py` and a page here. `tests/test_connectors_framework.py` checks every module for a complete declaration, secret field names, standard-library imports only, a test file and a page.
