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


ACCENTED = b"""<?xml version="1.0" encoding="utf-8"?>
<LaunchBox>
 <Game><DatabaseID>10</DatabaseID><Name>Pok\xc3\xa9mon Emerald Version</Name><Platform>Nintendo Game Boy Advance</Platform>
 <Overview>Hoenn, third version.</Overview></Game>
 <Game><DatabaseID>11</DatabaseID><Name>Pok\xc3\xa9mon FireRed Version</Name><Platform>Nintendo Game Boy Advance</Platform></Game>
 <Game><DatabaseID>12</DatabaseID><Name>\xc5\x8ckami</Name><Platform>Sony Playstation 2</Platform></Game>
 <Game><DatabaseID>13</DatabaseID><Name>Chrono Trigger</Name><Platform>Super Nintendo Entertainment System</Platform></Game>
</LaunchBox>"""


def test_launchbox_key_ignores_latin_accents_but_not_other_marks():
    assert cm._lb_key("Pok\u00e9mon Emerald Version") == cm._lb_key("Pokemon Emerald Version") == "pokemon emerald version"
    assert cm._lb_key("\u014ckami") == "okami"
    assert cm._lb_key("Pok\u00e9mon - FireRed Version") == "pokemon firered version"
    # Decomposed input (e + combining acute) folds the same way as the precomposed letter.
    assert cm._lb_key("Poke\u0301mon") == cm._lb_key("Pok\u00e9mon")
    # MobyGames and generic platform matching retain their existing keys.
    assert cm._key("Pok\u00e9mon") != cm._key("Pokemon")
    # The dakuten tells two different kana apart; it is not an accent to drop.
    assert cm._lb_key("\u30ac") == "\u30ac" and cm._lb_key("\u30ac") != cm._lb_key("\u30ab")
    # Titles without Latin accents keep the key they always had.
    for title in ("Chrono Trigger+", "Mario & Luigi", "\uff26\uff26\uff36\uff29", "\u30c9\u30e9\u30b4\u30f3\u30af\u30a8\u30b9\u30c8"):
        assert cm._lb_key(title) == " ".join("".join(
            c if c.isalnum() else (f" {c} " if c in "+&" else " ")
            for c in cm.unicodedata.normalize("NFKC", title).casefold()).split())


def test_launchbox_finds_accented_titles_from_unaccented_names(tmp_path):
    archive = tmp_path / "a.zip"
    archive.write_bytes(zip_payload(ACCENTED))
    catalog = cm.LaunchBoxCatalog(tmp_path / "launchbox.sqlite3")
    cm._index(archive, catalog.path, "")
    gba = "Nintendo Game Boy Advance"
    for asked in ("Pokemon Emerald Version", "Pok\u00e9mon Emerald Version", "POKEMON EMERALD VERSION"):
        assert catalog.lookup(asked, gba).title == "Pok\u00e9mon Emerald Version"
    assert catalog.lookup("Pokemon FireRed Version", gba).title == "Pok\u00e9mon FireRed Version"
    assert catalog.lookup("Okami", "Sony Playstation 2").title == "\u014ckami"
    assert not catalog.lookup("Pokemon Emerald", gba).found
    # No-Intro names, as ROMarr parses them from a file, reach the same entries.
    chain = metadata.Metadata([{"type": "launchbox"}], catalog)
    for filename, title in (("Pokemon - Emerald Version (USA, Europe).gba", "Pok\u00e9mon Emerald Version"),
                            ("Pokemon - FireRed Version (USA, Europe) (Rev 1).gba", "Pok\u00e9mon FireRed Version")):
        answer = chain.identify(filename=filename, platform="gba")
        assert answer.title == title and answer.source == "LaunchBox Games Database"


def test_launchbox_literal_title_still_separates_accent_twins(tmp_path):
    twins = ACCENTED.replace(b"<Name>Chrono Trigger</Name><Platform>Super Nintendo Entertainment System</Platform>",
                             b"<Name>Pokemon Emerald Version</Name><Platform>Nintendo Game Boy Advance</Platform>")
    archive = tmp_path / "a.zip"
    archive.write_bytes(zip_payload(twins))
    catalog = cm.LaunchBoxCatalog(tmp_path / "launchbox.sqlite3")
    cm._index(archive, catalog.path, "")
    gba = "Nintendo Game Boy Advance"
    assert catalog.lookup("Pok\u00e9mon Emerald Version", gba).title == "Pok\u00e9mon Emerald Version"
    assert catalog.lookup("Pokemon Emerald Version", gba).title == "Pokemon Emerald Version"
    assert catalog.lookup("Poke\u0301mon Emerald Version", gba).title == "Pok\u00e9mon Emerald Version"
    # Neither spelling matches literally: two entries share the key, so nothing is guessed.
    assert not catalog.lookup("Pokemon - Emerald Version", gba).found


def test_launchbox_rebuilds_an_index_from_an_older_release(tmp_path, monkeypatch):
    catalog = cm.LaunchBoxCatalog(tmp_path / "index.sqlite3")
    archive = tmp_path / "a.zip"
    twins = ACCENTED.replace(b"<Name>Chrono Trigger</Name><Platform>Super Nintendo Entertainment System</Platform>",
                             b"<Name>Pokemon Emerald Version</Name><Platform>Nintendo Game Boy Advance</Platform>")
    archive.write_bytes(zip_payload(twins))
    cm._index(archive, catalog.path, '"same-etag"')
    with cm.contextlib.closing(cm.sqlite3.connect(catalog.path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == cm.LB_INDEX_VERSION
        db.executemany("UPDATE games SET key=? WHERE id=?", [
            (cm._key(title), game_id)
            for game_id, title in db.execute("SELECT id,title FROM games").fetchall()
        ])
        db.execute("PRAGMA user_version=0")        # actual legacy index keys and header
        db.commit()
    gba = "Nintendo Game Boy Advance"
    assert catalog.lookup("Pok\u00e9mon Emerald Version", gba).title == "Pok\u00e9mon Emerald Version"
    assert catalog.lookup("Pokemon Emerald Version", gba).title == "Pokemon Emerald Version"
    with cm.contextlib.closing(cm.sqlite3.connect(catalog.path)) as db:
        db.execute("PRAGMA user_version=99")
    assert not catalog.lookup("Pokemon Emerald Version", gba).found
    with cm.contextlib.closing(cm.sqlite3.connect(catalog.path)) as db:
        db.execute("PRAGMA user_version=0")
    monkeypatch.setattr(catalog, "_background", lambda: None)   # schedule() alone, no download thread
    assert catalog.schedule() == "LaunchBox catalog refresh started"
    catalog.running = False
    seen = []

    def get(url, **kwargs):
        seen.append(kwargs["headers"])
        return Response(zip_payload(twins), headers={"ETag": '"same-etag"'})

    monkeypatch.setattr(cm.requests, "get", get)
    catalog._refresh()
    assert "If-None-Match" not in seen[0]            # an unchanged archive must not answer 304 here
    assert catalog._current_format()
    assert catalog.lookup("Pokemon Emerald Version", "Nintendo Game Boy Advance").found
    assert "current" in catalog.schedule()
    catalog._refresh()
    assert seen[1]["If-None-Match"] == '"same-etag"'   # once rebuilt, the normal ETag check returns



def test_folder_cover_miss_waits_for_a_material_launchbox_rebuild(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from romarr.libraries import Game
    from romarr.scheduler import Scheduler
    from romarr.store import Store

    monkeypatch.setattr(Scheduler, "start", lambda self: None)
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "app.json")})
    catalog = service.launchbox_catalog
    service.metadata = metadata.Metadata([{"type": "launchbox"}], catalog)
    name = "Pokemon Emerald Version"
    game = Game("fixture", name, file_name=name + ".gba")
    outcomes = iter([
        Response(zip_payload(), headers={"ETag": '"before"'}),
        Response(status=304),
        Response(zip_payload(ACCENTED.replace(
            b"</LaunchBox>", b"<GameImage><DatabaseID>10</DatabaseID><Type>Box - Front</Type>"
            b"<FileName>fixture.jpg</FileName></GameImage></LaunchBox>",
        )), headers={"ETag": '"after"'}),
    ])
    seen = []

    def get(url, **kwargs):
        assert url == cm.LB_ARCHIVE
        seen.append(kwargs["headers"])
        return next(outcomes)

    queued = []
    monkeypatch.setattr(cm.requests, "get", get)
    monkeypatch.setattr(service, "_cover_lookup_worker", lambda: SimpleNamespace(
        paused_until=lambda: 0, request=lambda _, job: queued.append(job),
    ))
    try:
        catalog._refresh()
        service._request_cover_lookup(game, "gba")
        [job] = queued
        queued.clear()
        service._cover_lookup(job)
        before = service.store.cover_lookup("gba", name)
        assert before["launchbox_generation"] == catalog.cover_generation("gba")
        assert not service.store.game_meta("gba", name)
        service.store.save()
        assert Store(service.store.path).cover_lookup("gba", name) == before

        catalog._refresh()
        assert seen[-1]["If-None-Match"] == '"before"'
        assert catalog.cover_generation("gba") == before["launchbox_generation"]
        service._request_cover_lookup(game, "gba")
        assert not queued

        catalog._refresh()
        assert catalog.cover_generation("gba") != before["launchbox_generation"]
        service._request_cover_lookup(game, "gba")
        [job] = queued
        queued.clear()
        service._cover_lookup(job)
        assert service.store.game_meta("gba", name)["identity"]["cover_url"].endswith("/fixture.jpg")

        # A saved miss with no active LaunchBox provider keeps its ordinary TTL.
        service.metadata = metadata.Metadata([{"type": "mobygames", "api_key": "fixture"}], catalog)
        service.store.note_cover_miss("gba", name, before["checked"], before["term"], before["revision"])
        service._request_cover_lookup(game, "gba")
        assert not queued
    finally:
        service.close()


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
    monkeypatch.setattr(cm, "_moby_scopes", [])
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
    assert "fixture+secret" not in repr(cm._moby_scopes)


def test_moby_cache_and_backoff_are_isolated_by_opaque_credential_scope(moby, monkeypatch):
    """Different credentials neither share a cached answer nor inherit backoff."""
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
    scopes = cm._moby_scopes
    assert len(scopes) == 2
    assert {key[0] for key in cm._moby_cache} == {scope.identity for scope in scopes}
    assert all(type(scope.identity) is object for scope in scopes)
    assert scopes[0]._credential is first and scopes[1]._credential is second
    for credential in (first, second):
        assert credential not in repr(scopes)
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


def test_moby_preview_capacity_does_not_starve_saved_provider_or_discard_backoff(moby, monkeypatch):
    """Unsaved previews have their own cap and cannot evict another key's quota."""
    monkeypatch.setattr(cm, "MOBY_PREVIEW_SCOPES", 1)
    now = [10.0]
    monkeypatch.setattr(cm.time, "monotonic", lambda: now[0])
    seen = []

    def get(url, **kwargs):
        key = kwargs["params"]["api_key"]
        seen.append(key)
        if key == "rate-limited-preview":
            return Response(status=429, headers={"Retry-After": "600"})
        return Response(json.dumps({"games": [moby]}).encode())

    monkeypatch.setattr(cm.requests, "get", get)
    def lookup(key, configured=False, game="Chrono Trigger"):
        return cm._moby({"api_key": key}, game,
                        {"platform": "snes", "moby_configured": configured})

    assert not lookup("rate-limited-preview").found
    assert not lookup("additional-preview").found
    assert seen == ["rate-limited-preview"]
    assert lookup("configured-key", configured=True).found
    assert lookup("configured-key").found  # a test using a saved key shares its cache
    assert not lookup("configured-key", game="Another title").found
    assert seen == ["rate-limited-preview", "configured-key"]
    now[0] = 315  # preview TTL elapsed; server-mandated backoff has not
    assert not lookup("additional-preview").found
    assert not lookup("rate-limited-preview").found
    assert len(cm._moby_scopes) == 2
    now[0] = 611
    assert lookup("additional-preview").found
    assert seen == ["rate-limited-preview", "configured-key", "additional-preview"]
    assert len(cm._moby_scopes) == 2
    assert all(scope._credential != "rate-limited-preview" for scope in cm._moby_scopes)


def test_rotate_saved_moby_credential_over_http_uses_new_scope(moby, tmp_path, monkeypatch, caplog):
    """Exercise normal identify, masked Test, and API key rotation on the real handler."""
    monkeypatch.setattr(cm, "MOBY_PREVIEW_SCOPES", 0)
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "romarr.json"), "ROMARR_API_KEY": "local-fixture"})
    seen = []
    first, second = "saved-fictional-first", "saved-fictional-second"

    def get(url, **kwargs):
        credential = kwargs["params"]["api_key"]
        seen.append(credential)
        game = {**moby, "description": "old answer" if credential == first else "new answer"}
        return Response(json.dumps({"games": [game]}).encode())

    monkeypatch.setattr(cm.requests, "get", get)
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service)) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}/api/v1/metadataprovider"
        try:
            with requests.Session() as client:
                client.trust_env = False
                client.headers["X-Api-Key"] = "local-fixture"

                def save(secret, **extra):
                    response = client.post(base, json={"type": "mobygames", "api_key": secret, **extra},
                                           timeout=5)
                    assert response.status_code == 200 and secret not in response.text
                    saved = response.json()
                    assert saved["api_key"] == "********"
                    return saved["id"]

                rid = save(first)
                # Unsaved test credentials cannot use reserved slots, even if they send a saved ID.
                preview = client.post(base + "/test",
                                      json={"type": "mobygames", "id": rid, "api_key": "unsaved"},
                                      timeout=5)
                assert preview.status_code == 200 and not preview.json()["ok"] and not seen
                masked = client.post(base + "/test", json={"type": "mobygames", "id": rid}, timeout=5)
                assert masked.status_code == 200 and masked.json()["ok"] and seen == [first]
                def identify():
                    """Lookup through the current published provider configuration."""
                    return service.metadata.identify(filename="Chrono Trigger.sfc", platform="snes")

                assert identify().summary == "old answer"
                assert save(second, id=rid) == rid
                assert identify().summary == "new answer"
                assert identify().summary == "new answer"
                assert seen == [first, second]
                assert all(value not in caplog.text for value in (first, second))
        finally:
            server.shutdown()


def test_moby_unexpected_transport_failure_does_not_log_credentials(moby, monkeypatch, caplog):
    """Even an unexpected transport exception cannot print secret-bearing request text."""
    secret = "fixture-secret-in-exception"

    def get(*args, **kwargs):
        raise RuntimeError("network adapter error for " + kwargs["params"]["api_key"])

    monkeypatch.setattr(cm.requests, "get", get)
    chain = metadata.Metadata([{"type": "mobygames", "api_key": secret}])
    assert not chain.identify(filename="Chrono Trigger.sfc", platform="snes").found
    assert "RuntimeError" in caplog.text
    assert secret not in caplog.text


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
