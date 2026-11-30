"""Prepare native NAS templates without the store packaging PR."""

from __future__ import annotations

from pathlib import Path

from rel_packaging import ASUSTOR_LOG, DIGESTS, VERSIONED, Tree, _digests, _prepend_changelog, detect_version, swap
from rel_versions import ReleaseError

PREFIXES = tuple(f"packaging/{platform}/" for platform in (
    "asustor", "openmediavault", "qnap", "synology", "terramaster", "ugreen",
))


def prepare(root: Path, version: str, source: dict[str, str]) -> list[str]:
    """Update only the tagged native NAS and NAS Compose inputs."""
    old = detect_version(root)
    tree = Tree(root)
    for relative in VERSIONED:
        if not relative.startswith(PREFIXES):
            continue
        text = tree.read(relative)
        updated = swap(text, old, version)
        if old != version and updated == text:
            raise ReleaseError(f"{relative}: expected the NAS template version {old}.")
        tree.write(relative, updated)
    tree.write(DIGESTS, _digests(version, source))
    tree.edit(ASUSTOR_LOG, lambda text: _prepend_changelog(text, version))
    return tree.commit()
