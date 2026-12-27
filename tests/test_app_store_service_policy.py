"""Exercise the download-policy service contract without HTTP or clients."""
from types import SimpleNamespace

import pytest

from romarr.app import DOWNLOAD_PLUGIN_REQUIRED, ROMarr


@pytest.mark.parametrize(("entrypoint", "args", "kwargs"), [
    ("search", ("Example Game", "gb"), {}),
    ("run_command", ("ImportCompleted",), {}),
    ("friend_fetch", ("fixture", "Example Game"), {}),
    ("friend_transfer_retry", ("fixture",), {}),
    ("friend_sync_platform", ("fixture", "gb"), {"dry_run": False}),
])
def test_disabled_acquisition_stops_before_client_access(entrypoint, args, kwargs):
    # No network client, config, scheduler, HTTP listener, or datastore exists.
    locked = SimpleNamespace(downloads_allowed=lambda: False)
    assert getattr(ROMarr, entrypoint)(locked, *args, **kwargs) == {
        "ok": False, "error": DOWNLOAD_PLUGIN_REQUIRED,
    }


def test_read_only_comparison_still_uses_validation():
    locked = SimpleNamespace(downloads_allowed=lambda: False)
    assert ROMarr.friend_sync_platform(locked, "fixture", "", dry_run=True) == {
        "ok": False, "error": "choose a platform to compare",
    }

@pytest.mark.parametrize(("capability", "enabled", "expected"), [
    ("search", True, False),
    ("importer", True, True),
    ("torrent", True, True),
    ("torrent", False, False),
])
def test_only_enabled_acquisition_plugins_unlock_downloads(monkeypatch, capability, enabled, expected):
    from romarr import hub

    manifest = SimpleNamespace(capabilities={capability: "offline-fixture"})
    plugin = SimpleNamespace(enabled=enabled, manifest=manifest)
    monkeypatch.setattr(hub, "_import", lambda: (None, object()))
    monkeypatch.setattr(hub, "_inspect_registry", lambda _: ({"fixture": plugin}, {}))
    assert hub.has_download_plugin() is expected


def test_ios_standalone_stays_locked_even_with_existing_plugins(monkeypatch):
    monkeypatch.setattr("romarr.app.hub.has_download_plugin", lambda: True)
    local = SimpleNamespace(ios_local=True, downloads_disabled_by_policy=True)
    assert ROMarr.downloads_allowed(local) is False
    local.ios_local = False
    assert ROMarr.downloads_allowed(local) is True
