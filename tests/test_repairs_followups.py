"""After a repair: hash refusals do not block a release for good, and RomM's leftover entries are hidden."""

import pytest

from romarr.app import ROMarr
from romarr.libraries import Game
from romarr.store import Event
from tests.test_repairs_single_action import (_release, history, md5, patching, picker,  # noqa: F401 - fixtures
                                              sweep)
from tests.test_rom_patches import SNES_BASE, SNES_TARGET


# -- blocklist ---------------------------------------------------------------

def _refuse_base(svc, tmp, old):
    """The old flow: a request without bases refuses the clean base, which is blocklisted."""
    svc.request_replacement("Clock Tower", "snes", str(old), [md5(SNES_TARGET)])
    item = sweep(svc, tmp, "Clock Tower", "Clock Tower (Japan).sfc", SNES_BASE)
    assert item.state == "import-failed" and item.refused_hash == md5(SNES_BASE)
    item.release_id = "hub:test|clock tower (japan)|0"
    svc._remove_dead_from_client = lambda row: None
    assert svc._blocklist_row(item, "download import-failed")
    return item


def test_a_hash_refusal_is_blocklisted_with_the_refused_hash(patching):
    svc, lib, old, listed, patches, calls, tmp = patching
    _refuse_base(svc, tmp, old)
    [entry] = svc.blocklist.as_items()
    assert entry["refused_hash"] == md5(SNES_BASE), entry
    assert svc.store.list_items("blocklist")[0]["refused_hash"] == md5(SNES_BASE), "the hash is saved"


def test_a_repair_that_wants_the_refused_hash_lifts_the_block(patching):
    svc, lib, old, listed, patches, calls, tmp = patching
    _refuse_base(svc, tmp, old)
    code, out = svc.request_replacement("Clock Tower", "snes", str(old), [md5(SNES_TARGET)],
                                        names=["Clock Tower (Japan)"], bases=[md5(SNES_BASE)])
    assert code == 200 and out["unblocked"] == ["Clock Tower"], out
    assert len(svc.blocklist) == 0 and svc.store.list_items("blocklist") == []
    wanted = history(svc, "wanted")[0]["detail"]
    assert "lifted the block on Clock Tower" in wanted, wanted


def test_other_blocks_stay(patching):
    svc, lib, old, listed, patches, calls, tmp = patching
    svc.block_id("a", title="Other hash", game="Clock Tower", platform="snes", refused_hash="f" * 32)
    svc.block_id("b", title="Other game", game="Alien 3", platform="snes", refused_hash=md5(SNES_BASE))
    svc.block_id("c", title="Bad file", game="Clock Tower", platform="snes")
    code, out = svc.request_replacement("Clock Tower", "snes", str(old), [md5(SNES_TARGET)],
                                        bases=[md5(SNES_BASE)])
    assert code == 200 and out["unblocked"] == []
    assert {e["id"] for e in svc.blocklist.as_items()} == {"a", "b", "c"}


def test_a_failed_search_says_how_many_results_are_blocklisted(picker):
    svc, old, grabbed, monkeypatch = picker
    blocked = _release("Alien 3 (USA).zip")
    svc.blocklist.add(blocked, "download import-failed")
    svc.store.request_replacement("Alien 3", "snes", str(old), [md5(b"usa")])
    monkeypatch.setattr(svc, "_search_releases", lambda g, p: [blocked])
    out = svc.request("Alien 3", "snes")
    assert not out["ok"] and "1 is on the blocklist" in out["error"], out


# -- RomM's leftover entries -------------------------------------------------

class EndRefresh(Exception):
    pass


class Server:
    BACKGROUND_TIMEOUT = 5
    name = "RomM"

    def __init__(self, rows):
        self.rows = rows

    def fingerprint(self):
        return ("a",)

    def count(self):
        return len(self.rows)

    def games(self, limit=60, offset=0, timeout=None):
        return [] if offset else list(self.rows)


def _shelf(tmp_path, rows, before=lambda svc, root: None):
    root = tmp_path / "romm" / "roms"
    (root / "snes").mkdir(parents=True)
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(tmp_path / "local"),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    before(svc, root)
    svc.game_libraries = [({"name": "RomM", "id": "r1", "type": "romm", "path": str(root)}, Server(rows))]

    def wait(seconds):
        raise EndRefresh()

    svc._wait = wait
    with pytest.raises(EndRefresh):
        svc._refresh_counts()
    return {g.file_name for g in svc._library_cache[0]}, svc


ROWS = [Game(id="1", name="Alien 3", platform="snes", file_name="Alien 3 (USA) (Rev 1).zip", origin="cloud"),
        Game(id="2", name="Alien 3", platform="snes", file_name="Alien 3 (USA).sfc", origin="local"),
        Game(id="3", name="Catalogued", platform="snes", file_name="Catalogued (USA).zip", origin="cloud")]


def test_the_entry_a_replacement_left_behind_is_hidden(tmp_path):
    def retire(svc, root):
        svc._remember_retired(str(root / "snes" / "Alien 3 (USA) (Rev 1).zip"), "snes")
    shown, svc = _shelf(tmp_path, ROWS, retire)
    assert shown == {"Alien 3 (USA).sfc", "Catalogued (USA).zip"}, "other catalogued entries stay"
    assert svc._count_cache[0] == 2, "the count leaves the hidden entry out"


def test_replacements_recorded_only_in_history_are_hidden_too(tmp_path):
    def replaced(svc, root):
        old, new = root / "snes" / "Alien 3 (USA) (Rev 1).zip", root / "snes" / "Alien 3 (USA).sfc"
        svc.store.record(Event(kind="replaced", game="Alien 3", platform="snes", detail=f"{old} replaced by {new}"))
    shown, _ = _shelf(tmp_path, ROWS, replaced)
    assert "Alien 3 (USA) (Rev 1).zip" not in shown


def test_a_retired_name_back_on_disk_is_shown(tmp_path):
    rows = [Game(id="1", name="Alien 3", platform="snes", file_name="Alien 3 (USA) (Rev 1).zip", origin="local")]

    def retire(svc, root):
        svc._remember_retired(str(root / "snes" / "Alien 3 (USA) (Rev 1).zip"), "snes")
    shown, _ = _shelf(tmp_path, rows, retire)
    assert shown == {"Alien 3 (USA) (Rev 1).zip"}


def test_a_file_retired_from_another_library_hides_nothing_here(tmp_path):
    def retire(svc, root):
        svc._remember_retired(str(tmp_path / "local" / "snes" / "Alien 3 (USA) (Rev 1).zip"), "snes")
    shown, _ = _shelf(tmp_path, ROWS, retire)
    assert "Alien 3 (USA) (Rev 1).zip" in shown


def test_a_verified_replacement_remembers_the_file_it_retired(patching):
    svc, lib, old, listed, patches, calls, tmp = patching
    sweep(svc, tmp, "Clock Tower", "Clock Tower (Japan).sfc", SNES_BASE)
    assert not old.exists()
    assert [i["path"] for i in svc.store.list_items("retired_files")] == [str(old)]
