"""One switch: RetroAchievements compatibility turns on the import rule, Repairs, and RA-aware advice."""

import json

import requests

from romarr import ui
from romarr.store import Store
from tests.test_repairs_app import library, served  # noqa: F401 - fixture


def test_the_switch_is_off_by_default_and_keeps_the_old_rule_in_step(tmp_path):
    store = Store(str(tmp_path / "s.json"))
    assert store.settings["retroachievements_compatibility"] is False
    store.update_settings({"retroachievements_compatibility": True})
    assert store.settings["import_require_retroachievements"] is True
    store.update_settings({"retroachievements_compatibility": False})
    assert store.settings["import_require_retroachievements"] is False, "turning it off cannot leave the rule on"
    store.update_settings({"import_require_retroachievements": True})
    assert store.settings["retroachievements_compatibility"] is True, "the old API key still works"


def test_an_install_with_the_old_rule_on_starts_with_the_switch_on(tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"settings": {"import_require_retroachievements": True}}))
    assert Store(str(path)).settings["retroachievements_compatibility"] is True
    path.write_text(json.dumps({"settings": {"import_require_retroachievements": True,
                                             "retroachievements_compatibility": False}}))
    assert Store(str(path)).settings["retroachievements_compatibility"] is False, "a saved choice stands"


def test_restoring_a_backup_with_the_old_rule_turns_the_switch_on(tmp_path):
    path = tmp_path / "s.json"
    store = Store(str(path))
    store.restore_settings({"import_require_retroachievements": True})
    assert store.settings["retroachievements_compatibility"] is True
    assert Store(str(path)).settings["retroachievements_compatibility"] is True, "and it is saved"


def test_repairs_say_how_to_turn_it_on_when_off(library):
    svc, *_ = library
    svc.store.update_settings({"retroachievements_compatibility": False})
    server, url = served(svc)
    try:
        page = requests.get(url + "/api/v1/repairs", headers={"X-Api-Key": "k"}, timeout=5).json()
        assert page == {"enabled": False, "cases": []}
        refused = requests.post(url + "/api/v1/repairs/repair", json={"key": "snes:" + "0" * 32, "hash": "0" * 32},
                                headers={"X-Api-Key": "k"}, timeout=5)
        assert refused.status_code == 409 and "RetroAchievements compatibility" in refused.json()["error"]
        svc.store.update_settings({"retroachievements_compatibility": True})
        page = requests.get(url + "/api/v1/repairs", headers={"X-Api-Key": "k"}, timeout=5).json()
        assert page["enabled"] is True and page["cases"]
    finally:
        server.shutdown()


def test_the_import_rule_follows_the_switch(library):
    svc, *_ = library
    from romarr.platforms import resolve
    snes = resolve("snes")
    svc.store.update_settings({"retroachievements_compatibility": False})
    assert svc._retroachievements_import_check(snes, None) is None, "off: no rule"
    svc.store.update_settings({"retroachievements_compatibility": True})
    assert callable(svc._retroachievements_import_check(snes, None)), "on: the rule checks every staged ROM"


def test_the_sidebar_shows_repairs_only_with_the_switch():
    off, on = ui.page(retroachievements=False), ui.page(retroachievements=True)
    assert 'id="nav-repairs" class="nav" href="#repairs" data-page="repairs" hidden' in off
    assert 'id="nav-repairs" class="nav" href="#repairs" data-page="repairs">' in on
    assert "syncRetroNav()" in ui.JS and "retroachievements_compatibility" in ui.JS
    assert "Release Preferences" in ui.JS, "the criteria sit under the switch"
