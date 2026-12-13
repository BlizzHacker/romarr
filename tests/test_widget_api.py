"""Dashboard JSON and its API key contract through a live HTTP server."""

import json

import pytest

from romarr.store import Event, QueueItem
from test_auth_http import get, server


def test_widget_returns_only_counts_and_import_timestamp(server):
    """The dashboard needs no raw history, game names, or download metadata."""
    base, service = server
    url = base + "/api/v1/widget"
    code, body, _ = get(url, key="testkey")
    assert code == 200
    assert json.loads(body) == {
        "games": None, "wanted": 0, "queued": 0, "failed": 0, "last_import": None,
    }
    service._count_cache = (24, 0)
    service.store.want("example game", "snes", monitored=False)
    for state in ("queued", "grabbed", "import-review", "failed", "import-failed", "imported"):
        service.store.enqueue(QueueItem(state, "snes", state, 0, state))
    imported = service.store.record(Event("imported", "example game", "snes"))
    service.store.record(Event("failed", "another game", "snes"))
    code, body, headers = get(url, key="testkey")
    assert code == 200
    assert headers["Cache-Control"] == "private, no-store"
    assert json.loads(body) == {
        "games": 24, "wanted": 1, "queued": 3, "failed": 2, "last_import": imported.at,
    }


@pytest.mark.parametrize("auth_enabled", [True, False])
def test_widget_always_requires_api_key_header(server, auth_enabled):
    """A query key or a missing header cannot open the dashboard endpoint."""
    base, service = server
    service.auth.enabled = auth_enabled
    url = base + "/api/v1/widget"
    assert get(url)[0] == 401
    assert get(url, key="wrong")[0] == 401
    assert get(url + "?apikey=testkey")[0] == 401
    assert get(url, key="testkey")[0] == 200
    assert get(url, key="testkey", method="POST", body={})[0] in (404, 405)


def test_shipped_homarr_example_uses_only_a_secret_free_read_request():
    """Keep the importable definition aligned with the authenticated widget contract."""
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "contrib" / "dashboard" / "homarr-romarr-widget.json"
    definition = json.loads(path.read_text(encoding="utf-8"))
    assert definition["$schema"] == "homarr-custom-widget-v2"
    assert definition["sources"] == {"default": {
        "name": "ROMarr",
        "baseUrl": "https://romarr.example.invalid",
        "auth": {"type": "apiKeyHeader", "name": "X-Api-Key"},
    }}
    assert definition["requests"] == {"counts": {
        "method": "GET",
        "path": "/api/v1/widget",
        "permission": "view",
        "cacheSeconds": 0,
    }}
    assert definition["options"] == {}
    assert set(definition) == {"$schema", "name", "description", "sources", "requests", "options", "template"}
    for field in ("games", "wanted", "queued", "failed", "last_import"):
        assert f"data.counts.{field}" in definition["template"]
