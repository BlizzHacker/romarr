"""Instrumented ROM Hub checks for the opt-in Android debug build."""
import json
from pathlib import Path


class _NoNetwork:
    """A fetcher that refuses everything: starting a plugin needs no network."""

    def __getattr__(self, name):
        def refuse(*_args, **_kwargs):
            raise RuntimeError("the plugin proof allows no plugin network traffic")
        return refuse


def plugin_handshakes():
    """Start every installed ROM Hub plugin the way ROMarr does; report each.

    Android runs plugins on a thread of this interpreter (there is no second
    Python to start), so this proves on a device what the desktop proof shows
    with separate processes: each plugin answers the host's handshake, says
    it is unconfined, and every capability its manifest names imports with
    its own modules, even where two plugins use the same module names.
    """
    import importlib
    from rom_hub import registry
    from rom_hub.broker.host import PluginProcess
    from rom_hub.broker.inprocess import ImportScope
    from romarr import hub

    report = {}
    for plugin in registry.Registry(hub.HOME).installed():
        row = {"capabilities": {}}
        try:
            with PluginProcess(plugin.path, plugin.manifest, dict(plugin.config or {}),
                               _NoNetwork(), timeout=60, allow_unsandboxed=True) as proc:
                row.update(started=True, sandboxed=proc.sandboxed, reason=proc.sandbox_reason)
        except Exception as err:  # noqa: BLE001 - reported per plugin
            row.update(started=False, error=f"{type(err).__name__}: {err}")
        for capability, entrypoint in sorted(plugin.manifest.capabilities.items()):
            module = entrypoint.partition(":")[0]
            try:
                with ImportScope(plugin.path).active():
                    loaded = importlib.import_module(module)
                    origin = getattr(loaded, "__file__", None)
                    if not origin or not Path(origin).resolve().is_relative_to(Path(plugin.path).resolve()):
                        raise ImportError(f"{module} came from outside the plugin")
                row["capabilities"][capability] = "ok"
            except BaseException as err:  # noqa: BLE001 - a plugin's import is its own
                row["capabilities"][capability] = f"{type(err).__name__}: {err}"
        report[plugin.slug] = row
    return json.dumps(report)
