"""A job list briefly held by another thread on Windows is read and replaced once it is free.

Windows refuses to open a file that another thread is replacing, and to replace
one that another thread has open, with PermissionError, for as long as that
read or write lasts. The hub's background worker writes its ledger while the
import sweep reads it, and a Windows CI runner failed
`test_platform_evidence.py::test_an_item_that_can_never_import_gives_way_to_the_next`
twice with "LedgerUnreadable: .romarr-hub.json could not be read (PermissionError)".
"""

import json
import os

import pytest

from romarr import mdm


class _Held:
    """Raise PermissionError the first `times` calls, as Windows does while another thread holds the file."""

    def __init__(self, real, times):
        self.real, self.times, self.calls = real, times, 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        if self.calls <= self.times:
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return self.real(*args, **kwargs)

    def method(self):
        """The same, as a method to set on a class."""
        def held(this, *args, **kwargs):
            return self(this, *args, **kwargs)
        return held


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(mdm, "_WINDOWS", True)
    monkeypatch.setattr(mdm, "SHARING_WAIT", 0)


def test_a_list_being_replaced_is_read_once_it_is_free(tmp_path, monkeypatch, windows):
    path = tmp_path / ".romarr-hub.json"
    path.write_text(json.dumps({"job": {"state": "queued"}}), encoding="utf-8")
    held = _Held(type(path).read_text, 3)
    monkeypatch.setattr(type(path), "read_text", held.method())
    assert mdm.read_ledger(path, dict) == {"job": {"state": "queued"}}
    assert held.calls == 4


def test_a_list_being_read_is_replaced_once_it_is_free(tmp_path, monkeypatch, windows):
    ledger = mdm._MdmLedger(tmp_path / ".romarr-mdm.json")
    held = _Held(os.replace, 2)
    monkeypatch.setattr(mdm.os, "replace", held)
    ledger.upsert("job", {"state": "queued"})
    assert held.calls == 3
    assert json.loads((tmp_path / ".romarr-mdm.json").read_text())["job"]["state"] == "queued"


def test_the_hubs_queue_being_read_is_replaced_once_it_is_free(tmp_path, monkeypatch, windows):
    from romarr.downloaders import HubConfig, HubDownloader

    client = HubDownloader(HubConfig(save_path=str(tmp_path / "hub")), fetch=lambda row, dest: {"ok": True})
    held = _Held(type(tmp_path).replace, 2)
    monkeypatch.setattr(type(tmp_path), "replace", held.method())
    assert client._write([{"id": "job"}])
    assert held.calls == 3 and client._read() == [{"id": "job"}]


def test_a_list_held_for_good_is_still_unreadable(tmp_path, monkeypatch, windows):
    path = tmp_path / ".romarr-hub.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(type(path), "read_text", _Held(type(path).read_text, 10 ** 6).method())
    with pytest.raises(mdm.LedgerUnreadable, match="PermissionError"):
        mdm.read_ledger(path, dict)


def test_elsewhere_a_permission_error_is_not_tried_again(tmp_path, monkeypatch):
    monkeypatch.setattr(mdm, "_WINDOWS", False)
    path = tmp_path / ".romarr-hub.json"
    path.write_text("{}", encoding="utf-8")
    held = _Held(type(path).read_text, 1)
    monkeypatch.setattr(type(path), "read_text", held.method())
    with pytest.raises(mdm.LedgerUnreadable):
        mdm.read_ledger(path, dict)
    assert held.calls == 1
