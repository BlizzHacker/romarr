"""#744: alternative / localized titles for search and release matching.

A game can be released under other names: Pokemon Black Version is
"Pokemon - Schwarze Edition" in Germany. The operator's "Additional titles"
and the alternative/localized names IGDB lists are tried as aliases, both as
extra search terms and at the title gate of the scorer. No test here reaches
a live indexer or IGDB.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from romarr import app as app_module
from romarr import metadata
from romarr.app import (
    ALIAS_SEARCH_TERMS,
    ROMarr,
    _catalog_identity,
    _identity_row,
    clean_additional_titles,
    make_handler,
    order_alias_titles,
)
from romarr.platforms import by_slug, resolve
from romarr.profiles import ReleaseProfile
from romarr.selection import (
    MAX_ALIAS_TITLES,
    Release,
    best_release,
    clean_aliases,
    judge,
    matched_title,
    score,
)
from romarr.store import DEFAULT_SETTINGS, Store
from tests.test_issue_153_scoring import KB, MB, _usenet

NDS = by_slug("nds")
WANTED = "Pokemon Black Version"
GERMAN = "Pokemon - Schwarze Edition (Germany).nds"


# --- matching ---------------------------------------------------------------

def test_localized_release_is_accepted_only_with_the_alias():
    """The German dump matches through its alias and is refused without one."""
    assert matched_title(GERMAN, WANTED, ["Pokemon Schwarze Edition"]) == "Pokemon Schwarze Edition"
    assert matched_title(GERMAN, WANTED) == ""
    assert matched_title(GERMAN, WANTED, []) == ""
    profile = ReleaseProfile.from_settings(DEFAULT_SETTINGS, NDS)
    release = _usenet(GERMAN, 256 * MB)
    assert score(release, WANTED, NDS, profile=profile) < 0
    assert score(release, WANTED, NDS, profile=profile,
                 aliases=["Pokemon Schwarze Edition"]) > 0
    verdict = judge(release, WANTED, NDS, profile=profile)
    assert not verdict.accepted and "title does not match" in verdict.verdict


def test_numbered_localized_release_matches_through_the_alias():
    assert matched_title("5591 - Pokemon - Schwarze Edition (Germany).nds", WANTED,
                         ["Pokemon Schwarze Edition"]) == "Pokemon Schwarze Edition"


def test_the_wanted_title_is_always_tried_first():
    """Adding aliases never changes how a release that already matched is read."""
    assert matched_title("Pokemon Black Version (USA).nds", WANTED,
                         ["Pokemon Schwarze Edition"]) == WANTED


def test_a_wrong_sequel_is_still_rejected_with_aliases():
    aliases = ["Pokemon Schwarze Edition", "Pokemon Black"]
    for title in ("Pokemon Black Version 2 (USA).nds",
                  "Pokemon - Schwarze Edition 2 (Germany).nds",
                  "6149 - Pokemon Black Version 2 (USA).nds",
                  "Pokemon Black II (USA).nds"):
        assert matched_title(title, WANTED, aliases) == "", title


def test_a_revision_number_after_an_alias_is_not_a_sequel():
    assert matched_title("Pokemon Black (Rev 2).nds", WANTED, ["Pokemon Black"]) == "Pokemon Black"
    assert matched_title("Pokemon.Black.Rev.2.nds", WANTED, ["Pokemon Black"]) == "Pokemon Black"


def test_another_game_is_not_accepted_by_an_unrelated_alias():
    assert matched_title("Pokemon - Weisse Edition (Germany).nds", WANTED,
                         ["Pokemon Schwarze Edition"]) == ""


def test_clean_aliases_drops_noise_and_caps():
    raw = ["", "  ", WANTED, "pokemon black version", "BW", {"name": "Pokemon Schwarze Edition"},
           "Pokemon  Schwarze   Edition", 42, None,
           *(f"Alias Number {n}" for n in range(40))]
    cleaned = clean_aliases(WANTED, raw)
    assert cleaned[0] == "Pokemon Schwarze Edition"
    assert "BW" not in cleaned and WANTED not in cleaned
    assert len(cleaned) == MAX_ALIAS_TITLES
    assert clean_aliases(WANTED, None) == ()
    assert clean_aliases(WANTED, "Pokemon Schwarze Edition") == ("Pokemon Schwarze Edition",)


def test_frozen_localized_nds_exact_ranking():
    """Real-style DS titles: the alias admits the German dump, nothing else changes."""
    profile = ReleaseProfile.from_settings(DEFAULT_SETTINGS, NDS)
    usa = _usenet("Pokemon Black Version (USA).nds", 256 * MB)
    numbered_usa = _usenet("5585 - Pokemon Black Version (USA).nds", 256 * MB + KB)
    germany = _usenet("5591 - Pokemon - Schwarze Edition (Germany).nds", 256 * MB + 2 * KB)
    wrong_sequel = _usenet("6149 - Pokemon Black Version 2 (USA).nds", 512 * MB)
    wrong_german_sequel = _usenet("6150 - Pokemon - Schwarze Edition 2 (Germany).nds", 512 * MB)
    wrong_other = _usenet("5592 - Pokemon - Weisse Edition (Germany).nds", 256 * MB)
    wrong_compilation = _usenet("Pokemon Black Version + Pokemon White Version (USA).nds", 512 * MB)
    pool = [wrong_compilation, germany, wrong_sequel, wrong_german_sequel,
            wrong_other, numbered_usa, usa]
    aliases = ["Pokemon Schwarze Edition", "Pokemon Black"]

    def ranked(with_aliases):
        rows = sorted(
            [(score(r, WANTED, NDS, profile=profile, aliases=with_aliases), r) for r in pool],
            key=lambda pair: (-pair[0], pair[1].size))
        return [r for s, r in rows if s > 0], {r.title: s for s, r in rows}

    accepted, _ = ranked(None)
    assert accepted == [usa, numbered_usa]
    accepted, scores = ranked(aliases)
    assert accepted == [usa, numbered_usa, germany]
    for wrong in (wrong_sequel, wrong_german_sequel, wrong_other, wrong_compilation):
        assert scores[wrong.title] < 0, wrong.title
    assert best_release(pool, WANTED, NDS, profile=profile, aliases=aliases) is usa
    # Only the localized dump on offer: the alias is what finds a usable release.
    assert best_release([germany, wrong_german_sequel, wrong_other], WANTED, NDS,
                        profile=profile) is None
    assert best_release([germany, wrong_german_sequel, wrong_other], WANTED, NDS,
                        profile=profile, aliases=aliases) is germany


# --- IGDB parsing (mocked) --------------------------------------------------

IGDB_ROW = {
    "id": 9273, "name": "Pokemon Black Version",
    "alternative_names": [{"id": 1, "name": "Pokemon Black"},
                          {"id": 2, "name": "pokemon black version"},
                          {"id": 3, "name": "Pocket Monsters Black"}],
    "game_localizations": [{"id": 7, "name": "Pokemon Schwarze Edition",
                            "region": {"id": 1, "name": "Europe"}},
                           {"id": 8, "name": "Pocket Monsters Black", "region": 5},
                           {"id": 9, "name": "", "region": 2},
                           "garbage"],
}


def test_igdb_alternative_titles_parse_localizations_first():
    assert metadata.igdb_alternative_titles(IGDB_ROW) == [
        {"name": "Pokemon Schwarze Edition", "region": "Europe"},
        {"name": "Pocket Monsters Black", "region": "Japan"},
        {"name": "Pokemon Black", "region": ""},
    ]
    assert metadata.igdb_alternative_titles({"name": "X"}) == []


def test_igdb_catalog_search_requests_and_returns_alternative_titles(monkeypatch):
    seen = {}

    def fake_query(cfg, endpoint, body, *, strict=False):
        seen["body"] = body
        return [IGDB_ROW]

    monkeypatch.setattr(metadata, "igdb_query", fake_query)
    rows, _ = metadata.igdb_catalog_search({"client_id": "c", "token": "t"}, WANTED, 5, 0)
    assert "alternative_names.name" in seen["body"]
    assert "game_localizations.name" in seen["body"]
    assert "game_localizations.region" in seen["body"]
    assert rows[0]["alternativeTitles"][0] == {"name": "Pokemon Schwarze Edition",
                                               "region": "Europe"}


def test_igdb_identify_keeps_alternative_titles(monkeypatch):
    seen = {}

    def fake_query(cfg, endpoint, body, *, strict=False):
        seen["body"] = body
        return [IGDB_ROW]

    monkeypatch.setattr(metadata, "igdb_query", fake_query)
    info = metadata._igdb({"client_id": "c", "token": "t"}, WANTED)
    assert "alternative_names.name" in seen["body"]
    assert info.alternative_titles[0]["name"] == "Pokemon Schwarze Edition"
    row = _identity_row(info)
    assert row["alternative_titles"][0] == {"name": "Pokemon Schwarze Edition", "region": "Europe"}
    json.dumps(row)  # stored state must stay JSON


def test_igdb_alternative_titles_for_needs_an_exact_name(monkeypatch):
    near = {"id": 1, "name": "Pokemon Black Version 2",
            "game_localizations": [{"name": "Pokemon Schwarze Edition 2", "region": 1}]}
    monkeypatch.setattr(metadata, "igdb_query", lambda *a, **k: [near, IGDB_ROW])
    found = metadata.igdb_alternative_titles_for({}, "Pokémon Black Version")
    assert found[0]["name"] == "Pokemon Schwarze Edition"
    # Asked by a localized name: the canonical name comes back as an alias.
    found = metadata.igdb_alternative_titles_for({}, "Pokemon Schwarze Edition")
    assert found[0] == {"name": "Pokemon Black Version", "region": ""}
    assert all(t["name"] != "Pokemon Schwarze Edition" for t in found)
    monkeypatch.setattr(metadata, "igdb_query", lambda *a, **k: [near])
    assert metadata.igdb_alternative_titles_for({}, WANTED) == []


def test_catalog_identity_keeps_cleaned_alternative_titles():
    known = _catalog_identity({"title": WANTED, "alternative_titles": [
        {"name": "Pokemon Schwarze Edition", "region": "Europe"}, {"name": ""}, 5,
        "Pokemon Black", {"name": "pokemon black"}]})
    assert known["alternative_titles"] == [
        {"name": "Pokemon Schwarze Edition", "region": "Europe"},
        {"name": "Pokemon Black", "region": ""}]
    assert "alternative_titles" not in _catalog_identity({"title": WANTED})


def test_add_wanted_learns_alternative_titles_from_igdb(tmp_path, monkeypatch):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    service.store.put_item("metadata_providers", {"type": "igdb", "client_id": "c",
                                                  "token": "t", "enable": True})
    asked = []
    monkeypatch.setattr(app_module, "igdb_alternative_titles_for",
                        lambda cfg, title: asked.append(title) or metadata.igdb_alternative_titles(IGDB_ROW))
    assert service.add_wanted(WANTED, "nds", monitored=False)["ok"]
    service._identify_pool.shutdown(wait=True)
    assert asked == [WANTED]
    identity = service.store.game_meta("nds", WANTED)["identity"]
    assert identity["alternative_titles"][0]["name"] == "Pokemon Schwarze Edition"
    assert service._title_aliases(WANTED, NDS)[0] == "Pokemon Schwarze Edition"


def test_old_state_without_alternative_titles_still_loads(tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"settings": {"game_meta": {
        "nds/pokemon black version": {"game": WANTED, "platform": "nds",
                                      "identity": {"title": WANTED}}}}}))
    service = ROMarr({"ROMARR_DATA": str(path)})
    assert service._title_aliases(WANTED, NDS) == []


# --- alias order ------------------------------------------------------------

def test_manual_titles_come_first_then_preferred_regions():
    provider = [{"name": "Pocket Monsters Black", "region": "Japan"},
                {"name": "Pokemon Black", "region": ""},
                {"name": "Pokemon Schwarze Edition", "region": "Europe"}]
    assert order_alias_titles(["My Title", "pokemon black"], provider,
                              ["USA", "Europe", "Japan"]) == [
        "My Title", "pokemon black", "Pokemon Schwarze Edition", "Pocket Monsters Black"]
    assert order_alias_titles([], [{"name": "A", "region": "North America"},
                                   {"name": "B", "region": "Japan"}], ["Japan", "USA"]) == ["B", "A"]


# --- search fan-out (mocked indexer) ----------------------------------------

def _release(title, url):
    return Release(title=title, download_url=url, size=256 * MB, seeders=5,
                   categories=(1000,), protocol="torrent", indexer="test")


def test_search_fans_out_to_alias_terms_with_a_cap(tmp_path):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    service.store.set_game_meta("nds", WANTED, additional_titles=[
        "Pokemon Schwarze Edition", "BW", "Pokemon Black Version"])
    service.store.set_game_identity("nds", WANTED, {"title": WANTED, "alternative_titles": [
        {"name": f"Extra Title {n}", "region": ""} for n in range(10)]})
    terms = []
    lock = threading.Lock()

    def search(term):
        with lock:
            terms.append(term)
        if term == "Pokemon Schwarze Edition":
            return [_release(GERMAN, "de")]
        return []

    service.prowlarr = SimpleNamespace(search=search)
    service.indexers = []
    service._hub_releases = lambda *a, **k: []
    found = service._search_releases(WANTED, NDS)
    assert [r.title for r in found] == [GERMAN]
    assert WANTED in terms and f"{WANTED} {NDS.name}" in terms
    extra = [t for t in terms if t not in (WANTED, f"{WANTED} {NDS.name}")]
    assert len(extra) == ALIAS_SEARCH_TERMS
    assert extra[0] == "Pokemon Schwarze Edition" or "Pokemon Schwarze Edition" in extra
    assert "BW" not in terms  # too short to search or match on
    assert terms.count(WANTED) == 1


def test_search_without_aliases_asks_only_the_usual_terms(tmp_path):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    terms = []
    service.prowlarr = SimpleNamespace(search=lambda term: terms.append(term) or [])
    service.indexers = []
    service._hub_releases = lambda *a, **k: []
    service._search_releases(WANTED, NDS)
    assert sorted(terms) == sorted([WANTED, f"{WANTED} {NDS.name}"])
    terms.clear()
    service._search_releases(WANTED, None)
    assert terms == [WANTED]


def test_candidates_accept_the_localized_release_through_the_alias(tmp_path):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    service.prowlarr = SimpleNamespace(search=lambda term: [_release(GERMAN, "de")])
    service.indexers = []
    service._hub_releases = lambda *a, **k: []
    rows = service.candidates(WANTED, "nds")["items"]
    assert rows and not rows[0]["accepted"]
    service.store.set_game_meta("nds", WANTED, additional_titles=["Pokemon Schwarze Edition"])
    rows = service.candidates(WANTED, "nds")["items"]
    assert rows[0]["title"] == GERMAN and rows[0]["accepted"]


# --- the edit endpoint ------------------------------------------------------

def test_clean_additional_titles():
    assert clean_additional_titles(["  A  b ", "", "a B", "C"]) == ["A b", "C"]
    assert clean_additional_titles("One\nTwo; Three") == ["One", "Two", "Three"]
    with pytest.raises(ValueError):
        clean_additional_titles([1])
    with pytest.raises(ValueError):
        clean_additional_titles(["x" * 201])
    with pytest.raises(ValueError):
        clean_additional_titles([f"T{n}" for n in range(11)])


def test_store_keeps_and_clears_additional_titles(tmp_path):
    s = Store(tmp_path / "s.json")
    s.set_game_meta("nds", WANTED, additional_titles=["Pokemon Schwarze Edition"])
    s.set_game_meta("nds", WANTED, notes="german copy")
    assert Store(tmp_path / "s.json").game_meta("nds", WANTED)["additional_titles"] == [
        "Pokemon Schwarze Edition"]
    s.set_game_meta("nds", WANTED, notes="", additional_titles=[])
    assert s.game_meta("nds", WANTED) == {}


@pytest.fixture
def server(tmp_path):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", service
    httpd.shutdown()
    httpd.server_close()


def _call(base, path, body):
    req = urllib.request.Request(base + path, method="POST",
                                 data=json.dumps(body).encode(),
                                 headers={"X-Api-Key": "k", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def test_edit_endpoint_persists_manual_aliases(server):
    base, svc = server
    code, out = _call(base, "/api/v1/game/meta", {
        "platform": "nds", "game": WANTED,
        "additional_titles": ["Pokemon Schwarze Edition", " ", "pokemon schwarze edition"]})
    assert code == 200 and out["additional_titles"] == ["Pokemon Schwarze Edition"]
    assert svc.store.game_meta("nds", WANTED)["additional_titles"] == ["Pokemon Schwarze Edition"]
    assert svc._title_aliases(WANTED, resolve("nds")) == ["Pokemon Schwarze Edition"]
    # A request that leaves the field out keeps it.
    assert _call(base, "/api/v1/game/meta", {"platform": "nds", "game": WANTED,
                                             "rating": 8})[0] == 200
    assert svc.store.game_meta("nds", WANTED)["additional_titles"] == ["Pokemon Schwarze Edition"]
    code, out = _call(base, "/api/v1/game/meta", {"platform": "nds", "game": WANTED,
                                                  "additional_titles": [3]})
    assert code == 400 and "additional_titles" in out["error"]
    assert _call(base, "/api/v1/game/meta", {"platform": "nds", "game": WANTED,
                                             "additional_titles": []})[0] == 200
    assert "additional_titles" not in svc.store.game_meta("nds", WANTED)


def test_the_shelf_editor_offers_additional_titles():
    from romarr.ui import JS
    assert 'data-f="additional_titles"' in JS
    assert "additional_titles:String(f.additional_titles" in JS
