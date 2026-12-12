# Everything ROMarr can do

**Hub → All Capabilities** (`/#capabilities`) lists every capability in one place: ROMarr's built-in features, its built-in plugins, and every ROM Hub plugin, official or community. You can search it, filter it, and turn each capability on from its card.

Open it from the sidebar, from **Quick Launch** (type "everything"), or link straight to one group with `/#capabilities/<group>`, for example `/#capabilities/metadata`.

## What a card shows

- **Name and summary.** What the capability does, in a sentence.
- **Where it works.** One badge each for Windows, macOS, Linux, Docker and Android: a tick works, a half circle works with a limit (hover the badge to read it), a dash does not work there. For plugins, Android shows "server": the Android app lists the plugin, and a ROMarr server you connect to runs it.
- **What it covers.** For plugins, the kinds of work it declares (search, metadata, importer, streaming, cores, and so on) and up to twelve game systems.
- **Status.** Built-in features read **Ready** or **Needs setup**, depending on whether the setting, list or connection they need is present. Plugins read **Not installed**, **Off**, **On**, **Needs repair**, or **Runs on your server** (Android).
- **One button.** It does the one thing that gets the capability going:

| Card | Button | What happens |
|---|---|---|
| Built-in feature, ready | **Open** | Opens its page. |
| Built-in feature, not set up | **Set up** | Opens the page where it is set up. |
| Built-in plugin, off | **Turn on** | Turns it on and opens its page. |
| ROM Hub plugin, not installed | **Install** | Installs it, turns it on, then opens its settings. Community and local plugins ask you to confirm first, because a plugin runs third-party code. |
| ROM Hub plugin, off | **Turn on** | Turns it on and opens its settings. |
| ROM Hub plugin, on | **Set up** | Opens its settings, where you can also try it. |
| ROM Hub plugin, broken | **Repair** | Reinstalls it from its catalogue. |

**Docs** opens the guide for that capability, and **Source** opens a plugin's repository.

## Groups

Every capability sits in one main group: **Find games**, **Download**, **Organise & verify**, **Metadata & artwork**, **Play**, **Devices & sync**, **Friends & sharing**, **Automate & connect**, **Look & feel** and **Keep it healthy**. A plugin that declares several kinds of work also appears under each of their groups. A kind of work ROMarr does not know yet goes under **More**, so a new plugin still shows up.

## Filters

The search box matches names, summaries, keywords, authors, game systems and kinds of work; every word you type must match. The filters narrow by:

- **Kind:** built-in features, built-in plugins, official plugins, community plugins, local plugins, any plugin, or anything unofficial (community and local).
- **Works on:** one of the five platforms.
- **Status:** works here, ready to use, or needs something from you.
- **Game system:** any system a plugin names.

## New plugins appear by themselves

The directory reads two lists of plugins:

1. The catalogue ROM Hub has installed, which includes the official catalogue as it was when ROM Hub was installed, plus any community catalogues you added.
2. The official catalogue as published now, read from the `BlizzHacker/rom-hub` repository and kept for six hours.

A plugin in the second list but not the first is marked **New**. When you install one, ROMarr first adds the published official catalogue to ROM Hub as a source called `official-live`, then installs the plugin through ROM Hub as usual. ROM Hub reads that source as untrusted input: it cannot replace a plugin already in the bundled catalogue, and it cannot widen the hosts a plugin declares. If a source called `official-live` already points somewhere else, ROMarr stops and tells you to remove it with `rom-hub catalog remove official-live`.

If the published catalogue cannot be read (for example, offline), the directory shows what ROM Hub has and tries again ten minutes later.

## Platforms

| ROMarr | Built-in features | ROM Hub plugins |
|---|---|---|
| Windows app | All, except the ones marked otherwise on their card | Install and run |
| macOS | All, except the ones marked otherwise on their card | Install and run |
| Linux (source, LXC) | All | Install and run (confined where the host supports it) |
| Docker (amd64, arm64) | All, except ones that need a desktop, such as Discord presence | Install and run |
| Docker (32-bit ARM) | All | Listed; ROM Hub is not in this image, so install from another host |
| Android app | Most; the card says what is limited | Listed from the official catalogue; a ROMarr server runs them |

## API

`GET /api/v1/capabilities` returns the directory. Every query parameter is optional: `q` (search words), `group`, `kind`, `os`, `platform`, `status`, and `live=0` to skip the published catalogue. The answer holds `items`, `matched`, `facets` (counts for every filter), `summary`, `here` (the platform this ROMarr runs on), `hub_runtime` and `notice`.

`POST /api/v1/capabilities/activate` with `{"id": "plugin:<slug>"}` (or `feature:<id>`, `builtin:<slug>`) does what the card's button does. It answers `{"ok": true, "next": {"page": "..."}}` or `{"ok": true, "next": {"configure": "<slug>"}}`, and `{"ok": false, "error": "..."}` when it could not finish. Both need the API key, like the rest of the API.

## Adding a built-in feature

Built-in features live in `romarr/capabilities_builtin.json`. Each entry has an `id`, `name`, `summary`, `group`, the `page` that sets it up, `keywords`, an `os` entry for each of the five platforms (`yes`, `limited` or `no`), optional `os_note` and `android_note`, a `docs` file, and a `setup` check. A setup check is data, not code:

- `{"list": "indexers"}`: the list has a row; add `"field"` and `"equals"` to require a type.
- `{"setting": "dat_path"}`: the setting is set; add `"path"` to look inside it.
- `{"env": "ROMM_URL"}`: the environment variable is set.
- `{"builtin": "handheld-sync"}`: that built-in plugin is on.
- `{"hub": true}` or `{"hub_search": true}`: ROM Hub runs here, or has a searchable plugin.
- `{"any": [...]}`: at least one of the checks passes.
- `{}`: always ready.

`tests/test_capabilities.py` checks every entry: unique ids, a known group, a page that exists, and a known setup check.
