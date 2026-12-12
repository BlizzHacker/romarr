"""Plugins that run inside ROMarr itself, next to the ROM Hub catalogue.

ROM Hub plugins run in a sandbox: their own subprocess, HTTPS to the hosts
their manifest names, no filesystem mount and no LAN. That is the right home
for a search source or a metadata provider, and the wrong one for work that
has to hardlink files inside the library, talk to a RomM on the LAN or drive
rclone to a handheld over SFTP. Compressatorium and Mister Download Manager
already solve that by keeping their work in ROMarr and only their settings in
ROM Hub; a built-in plugin goes one step further and needs no ROM Hub at all.

A built-in plugin is code shipped with ROMarr that stays off until an operator
turns it on. This module is the small registry that makes that true:

* ``PLUGINS`` lists each one with its credit and the page it adds.
* ``enabled`` / ``set_enabled`` read and write the switch, kept in
  ``settings["builtin_plugins"]`` so it is part of a backup and a restore.
* ``catalogue`` is what the Plugins page shows.

A plugin's routes check ``enabled`` themselves (see ``handheld_routes``), so
turning one off closes its API as well as hiding its page.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

#: settings key holding {slug: bool}.
SETTINGS_KEY = "builtin_plugins"


@dataclass(frozen=True)
class BuiltinPlugin:
    """One plugin ROMarr ships, off until enabled."""

    slug: str
    name: str
    summary: str
    #: The ROMarr page that opens the plugin's own UI.
    page: str
    #: Who the idea or workflow comes from, in their own words where possible.
    credit: str
    upstream_url: str = ""
    #: How the plugin relates to the upstream licence, stated plainly.
    licence_note: str = ""
    default_enabled: bool = False
    #: The connector category (``connectors.CATEGORIES``) for a plugin that
    #: adds a connection type; empty for any other kind of built-in plugin.
    category: str = ""
    #: The connection type a connector plugin adds, e.g. "matrix".
    connection_type: str = ""
    #: The plugin's README in the ROMarr repository.
    doc: str = ""
    #: For a "send to" target: frontend, emulator, handheld, fpga, flashcart
    #: or ode (see romarr.targets.base.KINDS). Empty for other plugins.
    kind: str = ""


PLUGINS: dict[str, BuiltinPlugin] = {
    "handheld-sync": BuiltinPlugin(
        slug="handheld-sync",
        name="Handheld Sync (RetroBridge workflow)",
        summary=("Curate in RomM, project per-device ROM and BIOS folders with "
                 "zero-copy hardlinks, and push them to handhelds over SFTP. "
                 "Adds RomM collection tools and read-only curation audits."),
        page="handheld",
        credit=("The curate, project and deploy workflow comes from RetroBridge "
                "by Tokumeino (https://github.com/gerpy/retrobridge)."),
        upstream_url="https://github.com/gerpy/retrobridge",
        licence_note=("RetroBridge is GPL-3.0 and ROMarr is MIT, so this plugin "
                      "contains none of RetroBridge's code or data: it is written "
                      "for ROMarr from RetroBridge's documented behaviour."),
    ),
}


def _connector_plugins() -> dict[str, BuiltinPlugin]:
    """One built-in plugin per add-on connection type (``connectors``).

    Each is off until switched on; while off, its connection type is hidden
    from the Connections editor and saved connections of that type are
    skipped, so turning a plugin off closes it the same way Handheld Sync's
    routes close.
    """
    from . import connectors
    out = {}
    for connector in connectors.CONNECTORS.values():
        out[connector.slug] = BuiltinPlugin(
            slug=connector.slug, name=connector.label, summary=connector.summary,
            page="connections", credit=connector.credit,
            upstream_url=connector.upstream_url,
            licence_note=("Written for ROMarr against the service's public API; "
                          "no third-party code is included."),
            category=connector.category, connection_type=connector.type,
            doc=connector.doc)
    return out


PLUGINS.update(_connector_plugins())


def _add_send_to_targets() -> None:
    """Every "send to" target (romarr/targets) as a built-in plugin.

    Each one is its own switch, off until enabled, so the Plugins list names
    every device, frontend and emulator ROMarr can fill, and turning one off
    closes its routes as well as its card on the Send to devices page.
    """
    from .targets import LOAD_PROBLEMS, registry

    for target in registry().values():
        if target.slug in PLUGINS:
            LOAD_PROBLEMS.append(f"{target.slug}: clashes with built-in plugin of that name")
            continue
        PLUGINS[target.slug] = BuiltinPlugin(
            slug=target.slug, name=target.name, summary=target.summary,
            page="targets", credit=target.credit, upstream_url=target.upstream_url,
            licence_note=target.licence_note, kind=target.kind)


_add_send_to_targets()


def _table(settings: dict) -> dict:
    table = settings.get(SETTINGS_KEY)
    return table if isinstance(table, dict) else {}


def enabled(settings: dict, slug: str) -> bool:
    """Whether built-in plugin `slug` is on. Unknown slugs are always off."""
    plugin = PLUGINS.get(slug)
    if plugin is None:
        return False
    value = _table(settings).get(slug)
    return plugin.default_enabled if value is None else bool(value)


def set_enabled(settings: dict, slug: str, on: bool) -> dict:
    """The switch table with `slug` turned on or off; the caller saves it.

    `settings` itself is not changed, so the caller can write the new table
    through the store's own locked update.
    """
    if slug not in PLUGINS:
        raise KeyError(slug)
    table = dict(_table(settings))
    table[slug] = bool(on)
    return table


def describe(settings: dict, slug: str) -> dict:
    """One plugin as the Plugins page shows it."""
    out = asdict(PLUGINS[slug])
    out["enabled"] = enabled(settings, slug)
    out["builtin"] = True
    return out


def catalogue(settings: dict) -> list[dict]:
    """Every built-in plugin with its switch, in registry order."""
    return [describe(settings, slug) for slug in PLUGINS]


def connector_catalogue(settings: dict) -> list[dict]:
    """The connector plugins grouped by category, for the Connections page.

    ``[{"category": "Chat apps", "plugins": [describe(...), ...]}, ...]`` in
    the page order ``connectors.CATEGORIES`` sets.
    """
    from . import connectors
    return [{"category": label,
             "plugins": [describe(settings, c.slug) for c in members]}
            for label, members in connectors.by_category()]
