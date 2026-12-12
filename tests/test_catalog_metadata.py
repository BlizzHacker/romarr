"""Local fixtures for LaunchBox indexes and documented MobyGames responses."""
from __future__ import annotations

import io
import json
import logging
import threading
import zipfile
from http.server import ThreadingHTTPServer

import pytest
import requests

from romarr import catalog_metadata as cm
from romarr import metadata
from romarr.app import ROMarr, make_handler


CATALOG = b"""<?xml version="1.0" encoding="utf-8"?>
<LaunchBox>
 <Game><DatabaseID>2</DatabaseID><Name>Chrono Trigger</Name><Platform>Super Nintendo Entertainment System</Platform>
 <Overview>A temporal adventure.</Overview><ReleaseDate>1995-03-11T00:00:00</ReleaseDate>
 <Genres>Role-Playing; Adventure</Genres><Developer>Square</Developer></Game>
 <Game><DatabaseID>3</DatabaseID><Name>Chrono Trigger</Name><Platform>Sony Playstation</Platform>
 <Overview>A different port.</Overview></Game>
 <Game><DatabaseID>4</DatabaseID><Name>Chrono Trigger II</Name><Platform>Super Nintendo Entertainment System</Platform></Game>
 <Game><DatabaseID>5</DatabaseID><Name>Chrono Trigger+</Name><Platform>Super Nintendo Entertainment System</Platform></Game>
 <GameImage><DatabaseID>2</DatabaseID><Type>Box - Front</Type><Region>Japan</Region><FileName>jp.jpg</FileName></GameImage>
 <GameImage><DatabaseID>2</DatabaseID><Type>Box - Front</Type><Region>North America</Region><FileName>front box.jpg</FileName></GameImage>
 <GameImage><DatabaseID>2</DatabaseID><Type>Box - Front</Type><Region>World</Region><FileName>../../bad.png</FileName></GameImage>
</LaunchBox>"""


def zip_payload(xml=CATALOG):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Metadata.xml", xml)
        archive.writestr("unused.xml", "not extracted")
    return data.getvalue()


class Response:
    def __init__(self, data=b"", status=200, headers=None):
        self.data = data
        self.status_code = status
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_content(self, chunk_size):
        for offset in range(0, len(self.data), chunk_size):
            yield self.data[offset:offset + chunk_size]


def test_launchbox_indexes_once_accepts_304_and_preserves_old_catalog(tmp_path, monkeypatch):
    catalog = cm.LaunchBoxCatalog(tmp_path / "index.sqlite3")
    outcomes = [Response(zip_payload(), headers={"ETag": '"fixture-etag"'}),
                Response(status=304), Response(b"not a zip")]
    seen = []

    def get(url, **kwargs):
        seen.append((url, kwargs))
        return outcomes.pop(0)

    monkeypatch.setattr(cm.requests, "get", get)
    catalog._refresh()
    info = catalog.lookup("Chrono Trigger", "Super Nintendo Entertainment System")
    assert info.title == "Chrono Trigger" and info.summary == "A temporal adventure."
    assert info.cover_url == "https://images.launchbox-app.com/front%20box.jpg"
    assert info.released == "1995-03-11" and info.genres == ("Role-Playing", "Adventure")
    assert catalog.lookup("Chrono Trigger", "Sony Playstation").summary == "A different port."
    assert not catalog.lookup("Chrono", "Super Nintendo Entertainment System").found
    assert catalog.lookup("Chrono Trigger+", "Super Nintendo Entertainment System").title == "Chrono Trigger+"
    assert "current" in catalog.schedule()
    catalog._refresh()
    assert seen[1][1]["headers"]["If-None-Match"] == '"fixture-etag"'
    catalog._background()
    assert catalog.status()["state"] == "error" and catalog.status()["available"]
    assert catalog.lookup("Chrono Trigger", "Super Nintendo Entertainment System") == info
    assert {url for url, _ in seen} == {cm.LB_ARCHIVE}
    assert all(not kwargs["allow_redirects"] for _, kwargs in seen)
    assert [p.name for p in tmp_path.iterdir()] == ["index.sqlite3"]


def test_launchbox_rejects_entity_archive_and_expansion_limit(tmp_path, monkeypatch):
    archive, database = tmp_path / "z.zip", tmp_path / "i.sqlite3"
    archive.write_bytes(zip_payload(b'<!DOCTYPE LaunchBox [<!ENTITY bad "x">]>' +
                                   CATALOG.split(b"?>")[1]))
    with pytest.raises(cm.CatalogError, match="DTD"):
        cm._index(archive, database, "")
    archive.write_bytes(zip_payload())
    monkeypatch.setattr(cm, "LB_MAX_XML", 80)
    with pytest.raises(cm.CatalogError, match="archive"):
        cm._index(archive, database, "")


def test_screenscraper_miss_falls_back_only_in_existing_provider_order(tmp_path, monkeypatch):
    archive = tmp_path / "a.zip"
    archive.write_bytes(zip_payload())
    catalog = cm.LaunchBoxCatalog(tmp_path / "launchbox.sqlite3")
    cm._index(archive, catalog.path, "")
    called = []
    def screen(cfg, term, context):
        called.append((term, context["platform"]))
        return metadata.GameInfo()
    monkeypatch.setitem(metadata.PROVIDERS["screenscraper"], "lookup", screen)
    chain = metadata.Metadata([{"type": "screenscraper"}, {"type": "launchbox"}], catalog)
    answer = chain.identify(filename="Chrono Trigger (USA).sfc", platform="snes")
    assert called == [("Chrono Trigger", "snes")]
    assert answer.source == "LaunchBox Games Database" and answer.summary
    assert answer.cover_url.endswith("front%20box.jpg")
    monkeypatch.setitem(metadata.PROVIDERS["screenscraper"], "lookup",
                        lambda *a: metadata.GameInfo(title="Screen's title", source="ScreenScraper"))
    assert chain.identify(filename="Chrono Trigger.sfc", platform="snes").source == "ScreenScraper"
    assert not metadata.Metadata([{"type": "launchbox"}], catalog).identify(
        filename="Chrono Trigger.sfc", platform="wrong-platform").found


@pytest.fixture
def moby(monkeypatch):
    monkeypatch.setattr(cm, "_moby_next", cm.collections.OrderedDict())
    monkeypatch.setattr(cm, "_moby_cache", cm.collections.OrderedDict())
    return {
        "title": "Chrono Trigger", "game_id": 12,
        "description": "<p>A time-travelling adventure.</p>",
        "moby_url": "http://www.mobygames.com/game/12/chrono-trigger/",
        "platforms": [{"platform_name": "SNES", "first_release_date": "1995-03-11"}],
        "genres": [{"genre_category": "Basic Genres", "genre_name": "Role-Playing"}],
        "sample_cover": {"image": "https://cdn.mobygames.com/covers/chrono.jpg", "platforms": ["SNES"]},
    }


def test_moby_v2_matches_exact_platform_credits_and_caches(moby, monkeypatch):
    called = []
    def get(url, **kwargs):
        called.append((url, kwargs))
        duplicate = {**moby, "game_id": 13, "platforms": [{"platform_name": "PlayStation"}]}
        response = {"games": [duplicate, {**moby, "title": "Chrono Trigger II"}, moby]}
        return Response(json.dumps(response).encode())
    monkeypatch.setattr(cm.requests, "get", get)
    cfg = {"api_key": "fixture+secret"}
    result = cm._moby(cfg, "Chrono Trigger", {"platform": "snes"})
    assert result.title == "Chrono Trigger" and result.summary == "A time-travelling adventure."
    assert result.cover_url == "https://cdn.mobygames.com/covers/chrono.jpg"
    assert result.source_url == "https://www.mobygames.com/game/12/chrono-trigger/"
    assert result.source == "MobyGames" and result.released == "1995-03-11"
    assert cm._moby(cfg, "Chrono Trigger", {"platform": "snes"}) == result
    assert not cm._moby(cfg, "Another title", {"platform": "snes"}).found
    assert len(called) == 1
    assert called[0][0] == "https://api.mobygames.com/v2/games"
    assert called[0][1]["params"]["api_key"] == "fixture+secret"
    assert called[0][1]["allow_redirects"] is False
    assert "fixture+secret" not in repr(cm._moby_cache)
    assert "fixture+secret" not in repr(cm._moby_next)


def test_moby_cache_and_backoff_are_isolated_by_private_credential_fingerprint(moby, monkeypatch):
    """Different credentials neither share a cached answer nor inherit backoff."""
    import hashlib

    seen = []
    first, second = "fixture-key-a", "fixture-key-b"

    def get(url, **kwargs):
        key = kwargs["params"]["api_key"]
        seen.append(key)
        game = {**moby, "description": "First answer" if key == first else "Second answer"}
        return Response(json.dumps({"games": [game]}).encode())

    monkeypatch.setattr(cm.requests, "get", get)
    context = {"platform": "snes"}
    a = cm._moby({"api_key": first}, "Chrono Trigger", context)
    b = cm._moby({"api_key": second}, "Chrono Trigger", context)
    assert a.summary == "First answer" and b.summary == "Second answer"
    assert cm._moby({"api_key": first}, "Chrono Trigger", context) == a
    assert cm._moby({"api_key": second}, "Chrono Trigger", context) == b
    assert seen == [first, second]
    fingerprints = list(cm._moby_next)
    assert {key[0] for key in cm._moby_cache} == set(fingerprints)
    for credential in (first, second):
        raw = credential.encode()
        assert all(raw not in fp and fp != hashlib.sha256(raw).digest() for fp in fingerprints)
        assert credential not in repr(cm._moby_cache)
    assert not cm._moby({"api_key": "\ud800"}, "Chrono Trigger", context).found
    assert seen == [first, second]


def test_moby_honors_429_does_not_log_key_and_rejects_ambiguous_or_untrusted_data(moby, monkeypatch, caplog):
    statuses = [Response(status=429, headers={"Retry-After": "540"}), None]
    now = [25.0]
    monkeypatch.setattr(cm.time, "monotonic", lambda: now[0])
    def get(*args, **kwargs):
        outcome = statuses.pop(0)
        if outcome is None:
            raise requests.RequestException("unsafe request?api_key=fixture")
        return outcome
    monkeypatch.setattr(cm.requests, "get", get)
    cfg = {"api_key": "fixture"}
    assert not cm._moby(cfg, "Chrono Trigger", {"platform": "snes"}).found
    now[0] += 100
    assert not cm._moby(cfg, "Chrono Trigger", {"platform": "snes"}).found and len(statuses) == 1
    now[0] += 500
    assert not cm._moby(cfg, "Chrono Trigger", {"platform": "snes"}).found
    assert "api_key=fixture" not in caplog.text
    assert not cm._moby_pick([moby, moby], "chrono trigger", {"snes"}).found
    assert not cm._moby_cover("https://cdn.mobygames.com@evil.example/covers/attack.jpg")
    assert not cm._moby_link("https://untrusted.example/game/12")
    assert not cm._moby_cover("https://cdn.mobygames.com/covers/%2e%2e/private.jpg")
    wire_log = logging.LogRecord("urllib3.connectionpool", logging.DEBUG, "x.py", 1,
                                 'GET %s', ("/v2/games?api_key=fixture",), None)
    assert not logging.getLogger("urllib3.connectionpool").filter(wire_log)


def test_provider_http_schema_and_masking(tmp_path, monkeypatch):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "romarr.json"), "ROMARR_API_KEY": "test-api-key"})
    monkeypatch.setattr(service.launchbox_catalog, "schedule", lambda: "not fetching fixture in HTTP tests")
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service)) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}/api/v1"
        try:
            with requests.Session() as client:
                client.headers["X-Api-Key"] = "test-api-key"
                for kind in ("launchbox", "mobygames"):
                    saved = client.post(base + "/metadataprovider", json={"type": kind,
                        "api_key": "fixture-not-a-real-key", "url": "https://invalid.example"},
                        timeout=5)
                    assert saved.status_code == 200
                    assert "fixture-not-a-real-key" not in saved.text
                    assert "invalid.example" not in saved.text
                rows = client.get(base + "/metadataprovider", timeout=5).json()["items"]
                assert [row["type"] for row in rows] == ["launchbox", "mobygames"]
                assert rows[1]["api_key"] == "********"
                schema = client.get(base + "/metadata/schema", timeout=5).json()
                assert {row["name"] for row in schema["providers"]} >= {"launchbox", "mobygames"}
                assert schema["launchbox"]["state"] == "waiting"
        finally:
            server.shutdown()



def test_new_catalog_cover_fetch_denies_redirects_and_bounds_response(monkeypatch):
    safe = "https://images.launchbox-app.com/fixture.jpg"
    called = []
    def get(url, **kwargs):
        called.append(kwargs)
        return Response(b"\x89PNG\r\n\x1a\n")
    monkeypatch.setattr(cm.requests, "get", get)
    with pytest.raises(cm.CatalogError):
        cm.fetch_cover("LaunchBox Games Database", "https://private.invalid/file.jpg", 10)
    assert not called
    with pytest.raises(cm.CatalogError, match="limits"):
        cm.fetch_cover("LaunchBox Games Database", safe, 7)
    assert called[0]["allow_redirects"] is False
    assert cm.fetch_cover("LaunchBox Games Database", safe, 9).startswith(b"\x89PNG")
