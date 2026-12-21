"""Test isolation for shared GitHub metadata state."""

import weakref
from collections import OrderedDict

import pytest


@pytest.fixture(scope="session", autouse=True)
def disable_background_github_update_checks():
    """Keep disposable services from running background update checks during tests."""
    from romarr.scheduler import Scheduler

    original_due = Scheduler._due

    def due(scheduler, job):
        # Explicit invocations still exercise the update jobs.
        return job.name not in ("UpdateCheck", "PluginUpdateCheck") and original_due(scheduler, job)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Scheduler, "_due", due)
        yield


@pytest.fixture(scope="session", autouse=True)
def unpaced_grabs():
    """Grab without the two-second pause per host; tests of the pacing set it themselves.

    Yields the interval as shipped, for the test of the default.
    """
    from romarr.app import ROMarr

    shipped = ROMarr.GRAB_INTERVAL
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ROMarr, "GRAB_INTERVAL", 0.0)
        yield shipped


_services: "weakref.WeakSet" = weakref.WeakSet()


@pytest.fixture(scope="session", autouse=True)
def track_services():
    """Remember every ROMarr service a test builds, so it can be closed."""
    from romarr.app import ROMarr

    original_init = ROMarr.__init__

    def init(service, *args, **kwargs):
        _services.add(service)
        original_init(service, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ROMarr, "__init__", init)
        yield


@pytest.fixture(scope="module", autouse=True)
def close_services(track_services):
    """Stop the background threads of each module's services when it ends.

    Each service keeps two idle threads. The suite builds thousands of
    services, and macOS refuses new threads past a few thousand per process,
    so without this the later test files fail with "can't start new thread".
    Closed per module, not per test, because some modules share one service
    across their tests.
    """
    yield
    for service in list(_services):
        service.close()
    _services.clear()


@pytest.fixture(autouse=True)
def isolate_github_metadata_state(monkeypatch):
    """Prevent one fake GitHub response from changing another test."""
    from romarr import github_metadata

    monkeypatch.setattr(github_metadata, "_rate_pause_until", 0.0)
    monkeypatch.setattr(github_metadata, "_token_pauses", {})
    monkeypatch.setattr(github_metadata, "_secondary_backoff", OrderedDict())
    monkeypatch.setattr(github_metadata, "_validators", OrderedDict())

    def fetch(url, deadline, headers, validator=None):
        return github_metadata.requests.get(
            url, timeout=github_metadata._remaining(url, deadline),
            headers=github_metadata._conditional_headers(headers, url, validator),
            stream=True, allow_redirects=False)

    monkeypatch.setattr(github_metadata, "_fetch_response", fetch)


@pytest.fixture
def unmanaged_update_channel(monkeypatch):
    """Exercise saved update settings independently of the CI checkout channel."""
    from romarr.app import ROMarr

    monkeypatch.setattr(ROMarr, "_installed_update_channel", lambda self: None)


@pytest.fixture
def managed_chromium():
    """Launch the configured Chromium or Playwright's managed headless shell."""
    import os

    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as manager:
        executable = os.environ.get("ROMARR_TEST_CHROMIUM")
        # The managed runner installs the headless shell, which is distinct
        # from Playwright's full Chromium executable_path. Test the actual
        # headless launch and only skip a genuinely missing executable.
        try:
            browser = manager.chromium.launch(executable_path=executable)
        except pw.Error as exc:
            if "Executable doesn't exist" not in str(exc) or executable:
                raise
            pytest.skip("Chromium is not installed")
        try:
            yield pw, browser
        finally:
            browser.close()
