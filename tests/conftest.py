"""Test isolation for shared GitHub metadata state."""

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
