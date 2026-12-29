"""Zipped SNES ROMs can be checked against RetroAchievements in the library and on Manual Import."""

import hashlib
import zipfile

from romarr import retroachievements as ra
from romarr.app import ROMarr
from romarr.libraries import Game

ROM = bytes(range(256)) * 32


def md5(data):
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def make(tmp_path, monkeypatch):
    monkeypatch.setattr(ROMarr, "_refresh_counts", lambda self: None)
    media = tmp_path / "media"
    (media / "snes").mkdir(parents=True)
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "config.json"), "ROMARR_API_KEY": "k",
                  "ROMARR_RETROACHIEVEMENTS_API_KEY": "never-return-this-key",
                  "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(media)})
    return svc, media


def zipped(path, name="Alien 3 (USA).sfc", data=ROM):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr(name, data)
    return path


def test_the_library_check_hashes_a_zipped_rom(tmp_path, monkeypatch):
    svc, media = make(tmp_path, monkeypatch)
    bundle = zipped(media / "snes" / "Alien 3 (USA).zip")
    row = Game(id="7", name="Alien 3", platform_slug="snes", file_name=bundle.name,
               local_path=str(bundle), library_id=str(svc.game_libraries[0][0]["id"]))
    svc._library_cache = ([row], 0, "")
    seen = []
    monkeypatch.setattr(ra.Catalogue, "check", lambda _s, p, k, digest: seen.append(digest) or {
        "status": "available", "game_id": 273, "achievements": 30})
    assert svc.retroachievements_check("snes", "7", "", row.library_id)["status"] == "available"
    assert seen == [md5(ROM)], "the member's hash, not the archive's"


def test_manual_import_of_a_zip_checks_the_expected_hash(tmp_path, monkeypatch):
    svc, media = make(tmp_path, monkeypatch)
    staged = tmp_path / "staged"
    staged.mkdir()
    wrong = svc.adopt(str(zipped(staged / "Alien 3 (USA).zip")), "snes",
                      expected_retroachievements_hash="0" * 32)
    assert not wrong.get("ok") and wrong.get("retroachievements_hash") == md5(ROM), wrong
    assert not list((media / "snes").glob("*"))
    done = svc.adopt(str(staged / "Alien 3 (USA).zip"), "snes", expected_retroachievements_hash=md5(ROM))
    assert done.get("ok"), done
    filed = [p for p in (media / "snes").rglob("*") if p.is_file()]
    assert len(filed) == 1 and ra.rom_hash(filed[0], "snes", media) == md5(ROM), filed
