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
