"""ROM Hub plugins ROMarr ships preinstalled: installed once, then left alone.

ROMarr publishes some integrations as ROM Hub plugins (Compressatorium for
batch decompression, Mister Download Manager for standalone downloads), so
they sit in the plugin catalogue with their credit, keep secrets in ROM Hub's
secret store, and can be disabled like any other plugin. Each module that owns
one (`compressatorium_plugin`, `mdm_plugin`) calls `preinstall` here with its
slug, repository and pinned release.

Preinstalled, not forced: ROMarr installs a plugin once, the first time it
starts with ROM Hub available, and records that it did. An operator who
disables the plugin or removes its registry entry keeps that change. An
enabled, registered plugin with a missing manifest can be restored from
its managed bundled source or pinned release.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Mapping

from . import hub

log = logging.getLogger(__name__)

#: Where the Docker image and desktop packages put plugins they ship with.
DEFAULT_BUNDLED_DIR = Path("/opt/romarr/bundled-plugins")

#: Inside ROM_HUB_HOME: the plugins ROMarr has preinstalled there, ever.
MARKER_NAME = "romarr-preinstalled.json"

#: Inside ROM_HUB_HOME: the runtime-owned copies bundled plugins install from.
SOURCES_DIR = "bundled-sources"

#: One lock for every preinstalled plugin: they share the marker file, and a
#: read-modify-write of it from two threads would drop one plugin's record.
_lock = threading.Lock()


def bundled_dir(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get("ROMARR_BUNDLED_PLUGINS") or DEFAULT_BUNDLED_DIR)


def _marker(home: Path) -> Path:
    return home / MARKER_NAME


def read_marker(home: Path) -> dict:
    try:
        data = json.loads(_marker(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_marker(home: Path, data: dict) -> None:
    path = _marker(home)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _install_verified_mirror(reg, mirror_repo: str, ref: str, expected_commit: str,
                             home: Path, slug: str) -> None:
    """Clone `mirror_repo` at `ref`, require `HEAD == expected_commit`, then install."""
    with tempfile.TemporaryDirectory(prefix=f".mirror-{slug}-") as tmp:
        checkout = Path(tmp) / slug
        subprocess.run(
            ["git", "clone", "--depth", "1", "--branch", ref, mirror_repo, str(checkout)],
            check=True,
            capture_output=True,
            text=True,
            timeout=120,
        )
        actual = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout.strip()
        if actual != expected_commit:
            raise RuntimeError(
                f"mirror commit mismatch for {slug}@{ref}: got {actual}, expected {expected_commit}"
            )
        _install_bundled(reg, checkout, home, slug)


def preinstall(slug: str, repo: str, ref: str, *, home: Path | None = None,
               env: Mapping[str, str] | None = None,
               fallback: tuple[str, str] | None = None) -> str:
    """Install or repair a managed plugin without resetting its settings.

    The marker preserves an operator's disable or removal. A missing manifest
    can be restored while the same managed source is still registered and enabled.
    When `repo` is unreachable and a verified `(mirror_repo, expected_commit)`
    fallback is configured, clones the mirror only if its tag resolves to the
    exact pinned commit (#932).
    """
    if not hub.available():
        return "no-hub"
    home = Path(home or hub.HOME)
    if fallback is None:
        default_entry = DEFAULT_PLUGIN_FALLBACKS.get(slug)
        if default_entry is not None and any(
            s == slug and r == repo and t == ref for s, r, t in DEFAULT_PLUGINS
        ):
            fallback = default_entry
    with _lock, hub.plugin_update_guard() as acquired:
        if not acquired:
            return "deferred"
        marker = read_marker(home)
        try:
            _, registry = hub._import()
            reg = registry.Registry(home)
            entry = hub._read_plugin_state(home).get(slug)
            source = entry.get("source") if isinstance(entry, dict) else None
            managed_source = source == str(home / SOURCES_DIR / slug) or (
                source == repo and entry.get("ref") == ref)
            missing_manifest = not (home / "plugins" / slug / "manifest.toml").is_file()
            repair = bool(managed_source and entry.get("enabled", True) and missing_manifest)
            if slug in marker and not repair:
                return "offered"
            if entry is not None and not repair:
                reg.get(slug)
                outcome = "present"
            else:
                bundled = bundled_dir(env) / slug
                if (bundled / "manifest.toml").is_file():
                    _install_bundled(reg, bundled, home, slug)
                else:
                    try:
                        reg.install(repo, ref=ref)
                    except Exception as primary_exc:
                        if fallback is None:
                            raise
                        mirror_repo, expected_commit = fallback
                        log.warning(
                            "primary source failed for %s (%s); trying verified mirror %s",
                            slug, primary_exc, mirror_repo,
                        )
                        _install_verified_mirror(reg, mirror_repo, ref, expected_commit, home, slug)
                outcome = "repaired" if repair else "installed"
            marker[slug] = ref
            _write_marker(home, marker)
        except Exception as exc:  # the host is optional; never block startup
            log.warning("could not preinstall the %s plugin: %s", slug, type(exc).__name__)
            return f"failed: {exc}"
    log.info("%s plugin: %s", slug, outcome)
    return outcome


def remove_tree(path: Path) -> None:
    """Delete a plugin checkout, including the read-only files git leaves.

    Git marks every object under .git read-only, and on Windows os.unlink
    refuses a read-only file, so a plain rmtree stopped repairs and removals
    on the Windows app with "Access is denied". Clearing the flag and trying
    again is what `rm -rf` does on every other platform.
    """
    def retry(func, target, *_):
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
        func(target)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry)
    else:  # pragma: no cover - ROMarr runs on 3.12 and newer
        shutil.rmtree(path, onerror=retry)


def _install_bundled(reg, bundled: Path, home: Path, slug: str) -> None:
    """Install the bundled checkout from a copy the runtime user owns.

    The image builds the checkout as root, while ROMarr runs as PUID. Git
    refuses a local clone from a repository another user owns, so installing
    straight from the bundled folder failed on every start. A copy under
    ROM_HUB_HOME avoids that without loosening git's ownership check, and it
    is kept: ROM Hub records it as the plugin's source, and a later plugin
    update clones from it again.
    """
    sources = home / SOURCES_DIR
    sources.mkdir(parents=True, exist_ok=True)
    target = sources / slug
    with tempfile.TemporaryDirectory(prefix=".copy-", dir=sources) as stage:
        staged = Path(stage) / slug
        shutil.copytree(bundled, staged, symlinks=True)
        if target.exists():
            remove_tree(target)
        os.replace(staged, target)
    reg.install(str(target))


#: Source plugins every install gets out of the box, as (slug, repository,
#: pinned release). Each was proven against its live source before it was
#: listed (a real search returning rows), and each offers material its
#: publisher distributes freely: Archive.org's software library, homebrew
#: from its authors, libretro's own content downloads, ScummVM's freeware
#: releases and Universal-DB's homebrew index. Like the other preinstalled
#: plugins they are installed once and can be disabled.
DEFAULT_PLUGINS: tuple[tuple[str, str, str], ...] = (
    ("archive-org", "https://git.romarr.app/romarr/rom-hub-archive-org", "v0.6.0"),
    ("homebrew", "https://git.romarr.app/romarr/rom-hub-homebrew", "v0.3.0"),
    ("libretro-content", "https://git.romarr.app/romarr/rom-hub-libretro-content", "v0.2.0"),
    ("scummvm-freeware", "https://git.romarr.app/romarr/rom-hub-scummvm-freeware", "v0.2.0"),
    ("universal-db", "https://git.romarr.app/romarr/rom-hub-universal-db", "v0.2.0"),
)

#: Verified backup mirrors for `DEFAULT_PLUGINS` (`slug -> (mirror_repo, commit_sha)`).
#: Used only when the primary ROMarr Forge fetch fails, and accepted only when
#: the mirror's tag resolves to the exact same pinned commit (#932).
DEFAULT_PLUGIN_FALLBACKS: dict[str, tuple[str, str]] = {
    "archive-org": ("https://git.moveweight.com/BlizzHacker/rom-hub-archive-org", "e345bf84629efd800552732f8a6a78621c4ebcd9"),
    "homebrew": ("https://git.moveweight.com/BlizzHacker/rom-hub-homebrew", "81f68af9b50f8017280b00927fe6c8e3913a31a1"),
    "libretro-content": ("https://git.moveweight.com/BlizzHacker/rom-hub-libretro-content", "230c41250841beffccea4b7b8f91d3437c661f21"),
    "scummvm-freeware": ("https://git.moveweight.com/BlizzHacker/rom-hub-scummvm-freeware", "3db6fefba7ec65c9acb57d61f73cc9a73383c4b4"),
    "universal-db": ("https://git.moveweight.com/BlizzHacker/rom-hub-universal-db", "15f769be1dcface52db64e645ce469d3d3bd9fb8"),
}


def preinstall_defaults(*, home: Path | None = None,
                        env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Preinstall every default source plugin; {slug: outcome}.

    One failure never stops the rest: each is tried, and a failed one is
    retried on the next start because `preinstall` records only successes.
    """
    return {slug: preinstall(slug, repo, ref, home=home, env=env)
            for slug, repo, ref in DEFAULT_PLUGINS}


def preinstall_defaults_in_background() -> None:
    """`preinstall_defaults` on a daemon thread, after the integrations."""
    threading.Thread(target=preinstall_defaults, name="preinstall-defaults",
                     daemon=True).start()


def preinstall_in_background(slug: str, repo: str, ref: str) -> None:
    """`preinstall` on a daemon thread, so a slow git never delays serving."""
    threading.Thread(target=preinstall, args=(slug, repo, ref),
                     name=f"preinstall-{slug}", daemon=True).start()


def enabled_plugin(slug: str, home: Path):
    """The installed, enabled plugin `slug`, or None."""
    try:
        _, registry = hub._import()
        plugin = registry.Registry(home).get(slug)
    except Exception:
        return None
    return plugin if getattr(plugin, "enabled", True) else None


def secret(slug: str, home: Path, key: str) -> str:
    """One of plugin `slug`'s secrets from ROM Hub's store, or "" if unreadable."""
    try:
        from rom_hub import secrets
        value = secrets.open_store(home).get(slug, key)
    except Exception as exc:
        log.warning("cannot read the %s plugin's %s: %s", slug, key, exc)
        return ""
    return str(value or "")
