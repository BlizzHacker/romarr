"""Test isolation for shared GitHub metadata state."""

from collections import OrderedDict

import pytest


@pytest.fixture(autouse=True)
def isolate_github_metadata_state(monkeypatch):
    """Prevent one fake GitHub response from changing another test."""
    from romarr import github_metadata

    monkeypatch.setattr(github_metadata, "_rate_pause_until", 0.0)
    monkeypatch.setattr(github_metadata, "_token_pauses", {})
    monkeypatch.setattr(github_metadata, "_validators", OrderedDict())
