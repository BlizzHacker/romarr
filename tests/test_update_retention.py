"""Keep only the newest N updates of a game (competitor gap #4)."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from romarr import update_retention as ur
from romarr.store import Store

SW_BASE = "0100abcd12340000"
SW_UPD = "0100abcd12340800"
OTHER_UPD = "0100ffff00000800"


@pytest.mark.parametrize("name,key", [
    ("Zelda [0100abcd12340800][v131072]", (131072,)),
    ("UP0102-CUSA12345_00-GAME000000000000-A0105-V0100", (1, 5)),
    ("Game Update v1.05", (1, 5)),
    ("Game Update 1.0.12", (1, 0, 12)),
    ("Game Update", None),
    ("Game 1.05 for 2.0 base", None),
])
def test_version_key(name, key):
    assert ur.version_key(name) == key


def test_version_ordering_is_numeric_not_text():
    assert ur.version_key("Game v1.10") > ur.version_key("Game v1.9")


def _touch(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(b"x")
    return path


def test_keeps_newest_n_per_game_and_never_touches_unversioned(tmp_path):
    upd = tmp_path / "Zelda" / "update"
    old = _touch(upd, f"Zelda [{SW_UPD}][v65536].nsp")
    mid = _touch(upd, f"Zelda [{SW_UPD}][v131072].nsp")
    new = _touch(upd, f"Zelda [{SW_UPD}][v196608].nsp")
    other_old = _touch(upd, f"Other [{OTHER_UPD}][v65536].nsp")
    other_new = _touch(upd, f"Other [{OTHER_UPD}][v131072].nsp")
    unknown = _touch(upd, "Zelda latest update.nsp")
    assert ur.superseded(upd, 1, "switch") == sorted([old, mid, other_old])
    assert ur.superseded(upd, 2, "switch") == [old]
    assert ur.superseded(upd, 0, "switch") == []
    removed, failed = ur.prune([upd, upd], 1, "switch", protect=[new])
    assert failed == [] and sorted(removed) == sorted([old, mid, other_old])
    assert sorted(p.name for p in upd.iterdir()) == sorted([new.name, other_new.name, unknown.name])


def test_base_games_dlc_links_and_protected_files_are_kept(tmp_path):
    folder = tmp_path / "Game" / "update"
    base = _touch(tmp_path / "Game", f"Game [{SW_BASE}][v0].nsp")
    old = _touch(folder, "Game Update v1.00.pkg")
    newer = _touch(folder, "Game Update v1.02.pkg")
    target = _touch(tmp_path, "elsewhere v0.90.pkg")
    link = folder / "Game Update v0.50.pkg"
    try:
        os.symlink(target, link)
    except OSError:
        link = None
    # A just-written older file (an import of an old version) is never removed.
    assert ur.superseded(folder, 1, "ps4", protect=[old]) == []
    assert ur.superseded(folder, 1, "ps4") == [old]
    assert ur.superseded(base.parent, 1, "switch") == []
    assert newer.exists() and (link is None or link.is_symlink())


def test_ties_are_both_kept(tmp_path):
    folder = tmp_path / "update"
    a = _touch(folder, "Game Update v1.05 (EU).pkg")
    b = _touch(folder, "Game Update v1.05 (US).pkg")
    _touch(folder, "Game Update v1.06.pkg")
    assert ur.superseded(folder, 2, "ps4") == []
    assert sorted(ur.superseded(folder, 1, "ps4")) == sorted([a, b])


def test_setting_is_validated_on_save(tmp_path):
    store = Store(tmp_path / "s.json")
    assert store.settings[ur.SETTING_KEY] == 0
    store.update_settings({ur.SETTING_KEY: "3"})
    assert store.settings[ur.SETTING_KEY] == 3
    for bad in (-1, 100, "many"):
        with pytest.raises(ValueError):
            store.update_settings({ur.SETTING_KEY: bad})
    assert store.settings[ur.SETTING_KEY] == 3


def test_service_prunes_only_folders_an_update_import_filed_into(tmp_path):
    from types import SimpleNamespace

    from romarr.app import ROMarr
    from romarr.platforms import by_slug

    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k"})
    upd = tmp_path / "lib" / "switch" / "Zelda" / "update"
    old = _touch(upd, f"Zelda [{SW_UPD}][v65536].nsp")
    new = _touch(upd, f"Zelda [{SW_UPD}][v131072].nsp")
    outcome = SimpleNamespace(ok=True, destination=new)
    platform = by_slug("switch")
    assert service._retain_updates("Zelda", platform, [outcome]) == []  # off by default
    service.store.update_settings({ur.SETTING_KEY: 1})
    assert service._retain_updates("Zelda", platform, [outcome]) == [old.name]
    assert not old.exists() and new.exists()
    events = service.store.history(kind="update")
    assert events and events[0]["release"] == old.name
    # Retro platforms have no updates, so nothing is ever pruned there.
    assert service._retain_updates("Zelda", by_slug("snes"), [outcome]) == []
