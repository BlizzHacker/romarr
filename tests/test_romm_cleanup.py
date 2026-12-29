"""After a verified replacement, RomM's entry for the old file is removed when nothing is attached to it."""

import zipfile

import requests

from romarr.app import ROMarr
from romarr.clients import Romm, RommConfig
from romarr.libraries import Game


class Response:
    def __init__(self, status, payload):
        self.status_code, self._payload = status, payload
        self.ok = 200 <= status < 300

    def json(self):
        return self._payload


class Session:
    def __init__(self, rom=None, delete_status=200):
        self.rom, self.delete_status, self.posts = rom, delete_status, []

    def get(self, url, **kw):
        return Response(200, self.rom)

    def post(self, url, **kw):
        self.posts.append((url, kw.get("json"), kw.get("headers")))
        return Response(self.delete_status, {"successful_items": 1, "failed_ids": [], "errors": []})


def _client(session):
    return Romm(RommConfig(base_url="http://romm", api_token="rmm_test"), session=session)


ROW = {"id": 1776, "missing_from_fs": True, "all_user_saves": [], "all_user_states": [],
       "all_user_screenshots": [], "all_user_notes": [], "user_collections": []}


def test_the_client_reads_attachments_and_deletes_only_the_entry():
    session = Session(dict(ROW, all_user_saves=[{"id": 1}], all_user_notes=[{}, {}]))
    client = _client(session)
    assert client.rom_attachments("1776") == {"missing": True, "attached": {"saves": 1, "notes": 2}}
    assert client.delete_rom_entry("1776") is True
    url, body, headers = session.posts[0]
    assert url == "http://romm/api/roms/delete" and body == {"roms": [1776], "delete_from_fs": []}, \
        "never the file"
    assert headers["Authorization"] == "Bearer rmm_test"


def test_the_client_refuses_answers_it_does_not_understand():
    assert _client(Session(dict(ROW, id=9))).rom_attachments("1776") is None, "another entry's answer"
    assert _client(Session(dict(ROW, all_user_saves="?"))).rom_attachments("1776") is None
    assert _client(Session(ROW, delete_status=403)).delete_rom_entry("1776") is False
    for name in Romm.ATTACHMENTS:
        absent = {k: v for k, v in ROW.items() if k != name}
        assert _client(Session(absent)).rom_attachments("1776") is None, f"no {name}: unknown, not empty"
        assert _client(Session(dict(ROW, **{name: None}))).rom_attachments("1776") is None, f"null {name}"


def test_a_failed_token_request_does_not_escape_the_delete(monkeypatch):
    client = _client(Session(ROW))

    def unreachable():
        raise requests.ConnectionError("down")

    monkeypatch.setattr(client, "write_token", unreachable)
    assert client.delete_rom_entry("1776") is False


class FakeRomm:
    """A RomM backend: what is attached to each entry, and what was deleted."""

    def __init__(self, rows):
        self.rows, self.deleted = rows, []

    def rom_attachments(self, rom_id):
        return self.rows.get(rom_id)

    def delete_rom_entry(self, rom_id):
        self.deleted.append(rom_id)
        return True


def _service(tmp_path, rows):
    root = tmp_path / "romm" / "roms"
    (root / "gba").mkdir(parents=True)
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(tmp_path / "local"),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    backend = FakeRomm(rows)
    svc.game_libraries = [({"id": "romm", "name": "RomM", "type": "romm", "path": str(root)}, backend)]
    return svc, root, backend


def _old_file(root, name="Final Fantasy VI Advance (USA).zip"):
    old = root / "gba" / name
    with zipfile.ZipFile(old, "w") as bundle:
        bundle.writestr(name.replace(".zip", ".gba"), b"usa" * 4096)
    return old


def _replace(svc, root, backend):
    old = _old_file(root)
    new = root / "gba" / "Final Fantasy VI Advance (Europe).gba"
    new.write_bytes(b"eu" * 4096)
    svc._library_cache = ([Game("55", "Final Fantasy VI Advance", platform="gba", library_id="romm", source="RomM",
                                file_name=old.name)], 0, "")
    return old, svc._retire_file(old, [new], root, game="Final Fantasy VI Advance", slug="gba", label="RomM",
                                 release="Final Fantasy VI Advance (Europe)")


def test_a_verified_replacement_removes_the_old_entry_once_romm_reports_it_missing(tmp_path):
    svc, root, backend = _service(tmp_path, {"55": {"missing": True, "attached": {}}})
    old, result = _replace(svc, root, backend)
    assert result.ok and not old.exists()
    assert backend.deleted == ["55"]
    assert any(e["kind"] == "cleaned" and "removed RomM's entry" in e["detail"] for e in svc.store.history(20))


def test_an_entry_romm_still_reports_present_waits_for_a_refresh(tmp_path):
    svc, root, backend = _service(tmp_path, {"55": {"missing": False, "attached": {}}})
    old, result = _replace(svc, root, backend)
    assert result.ok and not old.exists()
    assert backend.deleted == [], "ROMarr deleting the file is not RomM reporting it missing"
    backend.rows["55"] = {"missing": True, "attached": {}}
    svc._romm_leftovers = [("romm", "55", old.name)]
    svc._clean_replaced_entries()
    assert backend.deleted == ["55"], "the refresh after RomM's rescan removes it"


def test_an_entry_with_saves_is_kept(tmp_path):
    svc, root, backend = _service(tmp_path, {"55": {"missing": True, "attached": {"saves": 2}}})
    old = _old_file(root)
    new = root / "gba" / "New.gba"
    new.write_bytes(b"eu" * 4096)
    svc._library_cache = ([Game("55", "X", platform="gba", library_id="romm", source="RomM", file_name=old.name)], 0, "")
    svc._retire_file(old, [new], root, game="X", slug="gba", label="RomM", release="New")
    assert backend.deleted == []
    assert any(e["kind"] == "cleaned" and "it holds 2 saves" in e["detail"] for e in svc.store.history(20))


def test_leftovers_are_cleaned_after_a_refresh_only_when_missing(tmp_path):
    svc, root, backend = _service(tmp_path, {"1": {"missing": True, "attached": {}},
                                             "2": {"missing": False, "attached": {}},
                                             "3": {"missing": True, "attached": {"states": 1}}})
    svc._romm_leftovers = [("romm", "1", "A.zip"), ("romm", "2", "B.zip"), ("romm", "3", "C.zip")]
    svc._clean_replaced_entries()
    assert backend.deleted == ["1"], "only an entry RomM itself reports missing, with nothing attached"
    svc._clean_replaced_entries()
    assert backend.deleted == ["1"], "a settled entry is not asked about again"
    kept = [e for e in svc.store.history(20) if e["kind"] == "cleaned" and e["detail"].startswith("kept")]
    assert len(kept) == 1, "a kept entry is reported once, not on every refresh"
    backend.rows["2"] = {"missing": True, "attached": {}}
    svc._clean_replaced_entries()
    assert backend.deleted == ["1", "2"], "an entry not yet missing is asked about again"


def test_an_undecided_entry_is_retried_without_starving_the_rest(tmp_path):
    rows = {str(n): None for n in range(25)}
    rows["24"] = {"missing": True, "attached": {}}
    svc, root, backend = _service(tmp_path, rows)
    svc._romm_leftovers = [("romm", str(n), f"{n}.zip") for n in range(25)]
    svc._clean_replaced_entries()
    assert backend.deleted == [], "RomM could not be read for the first 20"
    svc._clean_replaced_entries()
    assert backend.deleted == ["24"], "entries tried fewer times go first"
    backend.rows["0"] = {"missing": True, "attached": {}}
    svc._clean_replaced_entries()
    assert "0" in backend.deleted, "an entry RomM could not answer for is retried"
