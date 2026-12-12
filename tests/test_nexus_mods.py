"""Trending mods from Nexus Mods, with the user's own key (#469)."""

import json
import shutil
import subprocess

import pytest
import requests

from romarr import nexus_mods as nm
from romarr.ui import JS

GAMES = [
    {"domain_name": "skyrimspecialedition", "name": "Skyrim Special Edition", "downloads": 9},
    {"domain_name": "skyrim", "name": "Skyrim", "downloads": 5},
    {"domain_name": "baldursgate3", "name": "Baldur's Gate 3", "downloads": 7},
    {"domain_name": "bad domain", "name": "Hades", "downloads": 1},
]
MODS = [
    {"mod_id": 1, "name": "Better UI", "summary": "<b>Cleaner</b> menus", "author": "a",
     "endorsement_count": 120, "available": True},
    {"mod_id": 2, "name": "Hidden", "available": False},
    {"mod_id": 3, "name": "Adult", "contains_adult_content": True},
    {"mod_id": "x", "name": "Bad id"},
]


def test_matching_a_title_to_a_game_domain():
    assert nm.find_domain(GAMES, "Baldur's Gate 3") == "baldursgate3"
    assert nm.find_domain(GAMES, "baldurs gate 3 (GOG)") == "baldursgate3"
    assert nm.find_domain(GAMES, "Skyrim") == "skyrim"
    assert nm.find_domain(GAMES, "Hades") == "", "a malformed domain is never used"
    assert nm.find_domain(GAMES, "Unknown Game") == ""
    assert nm.find_domain(GAMES, "") == ""


def test_summaries_drop_hidden_adult_and_malformed_mods():
    out = nm.summarize("baldursgate3", MODS)
    assert out == [{"name": "Better UI", "summary": "Cleaner menus", "author": "a",
                    "endorsements": 120, "url": "https://www.nexusmods.com/baldursgate3/mods/1"}]


def test_headers_name_the_app_and_carry_the_key():
    h = nm.headers("k", "1.25.0")
    assert h["apikey"] == "k" and h["Application-Name"] == "ROMarr"
    assert h["Application-Version"] == "1.25.0"


def test_off_without_a_key():
    tm = nm.TrendingMods(fetch=lambda *a: pytest.fail("called"))
    assert tm.get("", "Skyrim") == {"configured": False, "mods": []}


def test_lookups_are_cached():
    calls = []

    def fetch(path, key, version):
        calls.append(path)
        return GAMES if path == "/games.json" else MODS

    now = [0.0]
    tm = nm.TrendingMods("1.0", clock=lambda: now[0], fetch=fetch)
    out = tm.get("key", "Baldur's Gate 3")
    assert out["domain"] == "baldursgate3" and len(out["mods"]) == 1
    assert out["page"] == "https://www.nexusmods.com/baldursgate3/mods/trending"
    tm.get("key", "Baldur's Gate 3")
    assert calls == ["/games.json", "/games/baldursgate3/mods/trending.json"]
    tm.get("key", "Skyrim")
    assert calls[-1] == "/games/skyrim/mods/trending.json"
    assert calls.count("/games.json") == 1, "the game list is cached for a week"
    now[0] = nm.TTL_FOUND + 1
    tm.get("key", "Baldur's Gate 3")
    assert calls.count("/games/baldursgate3/mods/trending.json") == 2


def test_errors_are_reported_and_not_cached():
    def refused(path, key, version):
        raise PermissionError("Nexus Mods refused the API key")
    assert nm.TrendingMods(fetch=refused).get("k", "Skyrim")["error"].startswith("Nexus Mods refused")

    def down(path, key, version):
        raise requests.ConnectionError("boom")
    tm = nm.TrendingMods(fetch=down)
    assert tm.get("k", "Skyrim")["error"] == "Nexus Mods did not answer"
    assert tm._cache == {}


def test_fetch_json_reads_status_codes():
    class Resp:
        def __init__(self, code, body=None):
            self.status_code = code
            self._body = body

        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.HTTPError(str(self.status_code))

        def json(self):
            return self._body

    seen = {}

    def get(url, headers, timeout):
        seen.update(url=url, headers=headers, timeout=timeout)
        return Resp(200, [1])

    assert nm.fetch_json("/games.json", "k", "1", get=get) == [1]
    assert seen["url"] == "https://api.nexusmods.com/v1/games.json"
    with pytest.raises(PermissionError):
        nm.fetch_json("/games.json", "k", "1", get=lambda *a, **k: Resp(401))
    with pytest.raises(RuntimeError):
        nm.fetch_json("/games.json", "k", "1", get=lambda *a, **k: Resp(429))


def test_key_is_hidden_from_config_and_validated(tmp_path):
    from romarr.store import Store
    store = Store(str(tmp_path / "romarr.json"))
    store.update_settings({"nexus_mods_api_key": "  abc123==  "})
    assert store.settings["nexus_mods_api_key"] == "abc123=="
    with pytest.raises(ValueError):
        store.update_settings({"nexus_mods_api_key": "has space"})


def test_ui_lists_mods_and_escapes_them():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    start = JS.index("function trendingModsHtml(")
    end = JS.index("async function gameTrendingMods(", start)
    esc = "const esc=s=>String(s==null?'':s).replace(/[&<>\"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;'}[c]));"
    r = {"mods": [{"name": "<x>", "url": "https://www.nexusmods.com/g/mods/1", "author": "a",
                   "endorsements": 3, "summary": "s"}], "page": "https://www.nexusmods.com/g/mods/trending"}
    src = esc + JS[start:end] + f"process.stdout.write(JSON.stringify([trendingModsHtml({json.dumps(r)}),trendingModsHtml({{mods:[]}})]));"
    html, empty = json.loads(subprocess.run([node, "-"], input=src, encoding="utf-8", capture_output=True, text=True, check=True).stdout)
    assert "&lt;x&gt;" in html and "<x>" not in html
    assert "Trending mods" in html and "More on Nexus Mods" in html
    assert empty == ""


def test_the_settings_api_keeps_the_key_write_only(tmp_path):
    from romarr.app import ROMarr
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k"})
    svc.store.update_settings({"nexus_mods_api_key": "nexus_secret_42"})
    safe = svc.safe_settings()
    assert "nexus_mods_api_key" not in safe and "nexus_secret_42" not in str(safe)
    assert safe["nexus_mods_api_key_set"] is True
    calls = []
    svc.trending_mods_cache.fetch = lambda path, key, version: calls.append(key) or []
    assert svc.trending_mods("Skyrim")["configured"] is True
    assert calls == ["nexus_secret_42"]
