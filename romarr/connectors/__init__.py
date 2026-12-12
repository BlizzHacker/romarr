"""Add-on connections: built-in plugins that teach ROMarr a new service.

ROMarr's Connections page already speaks Discord, Slack, ntfy, Gotify,
Telegram, Pushover, Apprise, Notifiarr and a signed webhook (``notify.py``).
Everything else people run beside an *arr -- a Matrix room, a Plex server
that should rescan, Home Assistant, an MQTT broker, Uptime Kuma, a SIEM -- is
one more connection type, so each of those lives here as a small module.

Why built-in plugins and not ROM Hub plugins: a ROM Hub plugin runs in a
sandbox that may only reach the HTTPS hosts its manifest names. Most of these
services sit on the operator's own LAN (a Plex server, Home Assistant, a
broker), so the sandbox is the wrong home for them, exactly as it is for
Handheld Sync. A connector here is ordinary ROMarr code that stays off until
the operator turns its plugin on (``builtin_plugins``), and then shows up as a
connection type on the Connections page.

Every connector is the Python standard library only, so it runs wherever
ROMarr does: Windows, macOS, Linux, Docker and the Android app.

A connector module defines ``CONNECTORS``, a tuple of :class:`Connector`.
The package lists its modules explicitly in ``_MODULES`` instead of scanning
the folder, because the Android app imports ROMarr from inside its APK, where
a directory scan finds nothing.
"""

from __future__ import annotations

import importlib
import logging
from dataclasses import dataclass, field
from typing import Callable

log = logging.getLogger(__name__)

#: Connector categories, in the order the Connections page shows them.
CATEGORIES: dict[str, str] = {
    "chat": "Chat apps",
    "push": "Push and mail",
    "media-server": "Media servers",
    "home-automation": "Home automation",
    "monitoring": "Monitoring and logs",
    "automation": "Automation",
}

#: Field names whose values are credentials. ROMarr's connection API masks
#: exactly these (``app.py`` and ``store.py`` keep the same set), so a
#: connector must keep every secret in one of them.
SECRET_FIELDS = frozenset({"url", "urls", "token", "password", "key", "secret"})


@dataclass(frozen=True)
class Connector:
    """One connection type a built-in plugin adds."""

    #: The connection ``type`` stored with each saved connection, e.g. "matrix".
    type: str
    #: The service's own name, e.g. "Matrix".
    label: str
    #: A key of :data:`CATEGORIES`.
    category: str
    #: One sentence for the plugin card: what turning this on gets you.
    summary: str
    #: Help for the first field (usually the URL), as the editor shows it.
    help: str
    #: The settings the editor shows, in order. Secrets must use a name in
    #: :data:`SECRET_FIELDS`.
    fields: tuple[str, ...]
    #: ``send(cfg, message) -> bool``: deliver one :class:`notify.Message`.
    send: Callable
    #: Fields that must be filled before the Test button tries anything.
    required: tuple[str, ...] = ()
    #: Labels and help text per field, shown in the editor.
    field_labels: dict = field(default_factory=dict)
    field_help: dict = field(default_factory=dict)
    #: Optional ``test(cfg) -> (ok, detail)`` for the Test button. Without
    #: one the button sends a test message through ``send``. A media server
    #: has one so testing checks the server instead of starting a rescan.
    test: Callable | None = None
    #: Events this connection acts on when its event list is left empty,
    #: shown as the editor's default. ``None`` means every event.
    default_events: tuple[str, ...] | None = None
    #: The service's own API documentation.
    upstream_url: str = ""
    #: Who the service or the idea comes from.
    credit: str = ""

    @property
    def slug(self) -> str:
        """The built-in plugin slug that switches this connector on."""
        return f"connect-{self.type}"

    @property
    def doc(self) -> str:
        """The repository path of this connector's README."""
        return f"docs/connections/{self.type}.md"

    def spec(self) -> dict:
        """The shape ``notify.NOTIFIERS`` uses, plus what the editor needs."""
        return {"label": self.label, "send": self.send, "fields": self.fields,
                "help": self.help, "required": self.required,
                "field_labels": dict(self.field_labels),
                "field_help": dict(self.field_help), "test": self.test,
                "default_events": self.default_events,
                "plugin": self.slug, "category": self.category}


#: Connector modules, one per service family. Listed rather than discovered:
#: see the module docstring.
_MODULES: tuple[str, ...] = (
    "bark",
    "cronitor",
    "datadog",
    "dingtalk",
    "domoticz",
    "emby_jellyfin",
    "gelf",
    "googlechat",
    "healthchecks",
    "homeassistant",
    "hubitat",
    "ifttt",
    "influxdb",
    "iobroker",
    "join",
    "kavita",
    "kodi",
    "komga",
    "lark",
    "line",
    "loki",
    "matrix",
    "mattermost",
    "mqtt",
    "msteams",
    "openhab",
    "pagerduty",
    "plex",
    "prowl",
    "pushbullet",
    "pushcut",
    "rocketchat",
    "signal_cli",
    "simplepush",
    "smtp",
    "splunk",
    "subsonic",
    "syslog_rfc5424",
    "uptimekuma",
    "webex",
    "wecom",
    "zulip",
)

CONNECTORS: dict[str, Connector] = {}


def _load() -> None:
    for name in _MODULES:
        try:
            module = importlib.import_module(f"{__name__}.{name}")
        except Exception:                 # one broken module must not hide the rest
            log.exception("connector module %s failed to load", name)
            continue
        for connector in getattr(module, "CONNECTORS", ()):
            if connector.type in CONNECTORS:
                raise ValueError(f"connector type {connector.type!r} is defined twice")
            CONNECTORS[connector.type] = connector


_load()

#: Connection type -> notify-style spec. Read through ``notify.spec_for``.
SPECS: dict[str, dict] = {name: c.spec() for name, c in CONNECTORS.items()}


def by_category() -> list[tuple[str, list[Connector]]]:
    """Every connector grouped under its category label, in page order."""
    out = []
    for key, label in CATEGORIES.items():
        members = sorted((c for c in CONNECTORS.values() if c.category == key),
                         key=lambda c: c.label.lower())
        if members:
            out.append((label, members))
    return out
