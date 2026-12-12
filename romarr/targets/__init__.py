"""Send games, BIOS, saves and settings to devices, frontends and emulators.

The targets live in ``targets/plugins``; :mod:`.base` says what one is and
:mod:`.engine` is the single writer they share. This module is the registry:
it imports every listed target once, refuses any whose declaration is wrong,
and hands the rest to ROMarr's built-in plugin switch so each one shows on the
Plugins page, off until the operator turns it on.
"""

from __future__ import annotations

import importlib
import logging

from .base import KINDS, Target, validate_target

log = logging.getLogger(__name__)

_REGISTRY: dict[str, Target] | None = None
#: Problems found while loading; tests assert this stays empty.
LOAD_PROBLEMS: list[str] = []


def registry() -> dict[str, Target]:
    """Every shipped target by slug, in name order within each kind."""
    global _REGISTRY
    if _REGISTRY is not None:
        return _REGISTRY
    from .plugins import MODULES

    found: dict[str, Target] = {}
    for module_name in MODULES:
        try:
            module = importlib.import_module(f"{__name__}.plugins.{module_name}")
        except Exception as err:  # one broken target must not hide the rest
            LOAD_PROBLEMS.append(f"{module_name}: {err}")
            log.exception("send-to target %s failed to load", module_name)
            continue
        target = getattr(module, "TARGET", None)
        if not isinstance(target, Target):
            LOAD_PROBLEMS.append(f"{module_name}: no TARGET")
            continue
        problems = validate_target(target)
        if target.slug in found:
            problems.append(f"duplicate slug {target.slug}")
        if problems:
            LOAD_PROBLEMS.extend(problems)
            continue
        found[target.slug] = target
    order = list(KINDS)
    _REGISTRY = dict(sorted(found.items(), key=lambda kv: (
        order.index(kv[1].kind), kv[1].name.casefold())))
    return _REGISTRY


def get(slug: str) -> Target | None:
    return registry().get(str(slug or ""))
