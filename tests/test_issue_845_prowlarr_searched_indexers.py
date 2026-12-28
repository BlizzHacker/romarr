"""Regression tests for issue #845: the Indexers page says which Prowlarr indexers are searched."""

from __future__ import annotations

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

from romarr import ui
from romarr.app import ROMarr, make_handler
from romarr.indexers import Prowlarr, ProwlarrConfig

# Prowlarr's /api/v1/indexer rows: two enabled indexers and one disabled.
ROWS = [
    {"id": 3, "name": "GGn", "protocol": "torrent", "enable": True, "privacy": "private"},
    {"id": 5, "name": "1337x", "protocol": "torrent", "enable": True, "privacy": "public"},
    {"id": 7, "name": "NZBgeek", "protocol": "usenet", "enable": False, "privacy": "private"},
]


class FakeResponse:
    def raise_for_status(self):
        return None

    def json(self):
        return ROWS


class FakeSession:
    def get(self, url, headers=None, timeout=None):
        assert url.endswith("/api/v1/indexer")
        return FakeResponse()


def test_845_indexers_mark_the_ones_a_search_reaches():
    # Prowlarr searches its enabled indexers, narrowed to the indexerIds sent.
    cases = [
        ((3, 7), {3: True, 5: False, 7: False}),
        ((), {3: True, 5: True, 7: False}),
    ]
    seen = []
    for indexer_ids, _ in cases:
        client = Prowlarr(
            ProwlarrConfig(base_url="http://prowlarr.local:9696", api_key="secret",
                           indexer_ids=indexer_ids),
            session=FakeSession(),
        )
        seen.append({row["id"]: row["searched"] for row in client.indexers()})
    assert seen == [expected for _, expected in cases]


def test_845_the_indexers_page_serves_and_shows_which_are_searched(tmp_path):
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k"})
    svc.store.put_item("indexers", {
        "type": "prowlarr",
        "name": "Prowlarr",
        "enable": True,
        "url": "http://prowlarr.local:9696",
        "api_key": "secret",
        "indexer_ids": "3, 7",
    })
    svc.reload_clients()
    svc.prowlarr._session = FakeSession()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{httpd.server_address[1]}/api/v1/indexer")
        req.add_header("X-Api-Key", "k")
        body = json.loads(urllib.request.urlopen(req, timeout=10).read())
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert body["error"] is None
    assert [(i["id"], i["enable"], i["searched"]) for i in body["proxied"]] == [
        (3, True, True),
        (5, True, False),
        (7, False, False),
    ]
    assert "<th>Enabled</th><th>Searched</th>" in ui.JS
    assert "${i.searched?'yes':'no'}" in ui.JS
