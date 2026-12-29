"""Regression tests for scripts/romm_contract/contract.py rescan_and_wait."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace


def _load_contract():
    path = Path(__file__).resolve().parents[1] / "scripts" / "romm_contract" / "contract.py"
    spec = importlib.util.spec_from_file_location("romm_contract_mod", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class _Resp:
    def __init__(self, *, ok=True, status_code=200, payload=None):
        self.ok = ok
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_rescan_and_wait_falls_back_to_content_probe_for_romm_5_4(monkeypatch):
    """RomM 5.4.0 may return a plain list on /api/roms and empty `files` on detail; stream-probe /content/."""
    mod = _load_contract()
    contract = mod.Contract("http://127.0.0.1:8089", expect_version="5.4.0")
    contract.romm = SimpleNamespace(
        rescan=lambda: True,
        count=lambda: 2,
        _headers=lambda: {"Authorization": "Bearer tok"},
    )
    calls: list[tuple[str, bool]] = []

    def fake_get(url, params=None, headers=None, timeout=None, stream=False):
        calls.append((url, bool(stream)))
        if url.endswith("/api/roms"):
            return _Resp(payload=[{"id": 1, "name": "A"}, {"id": 2, "name": "B"}])
        if url.endswith("/api/roms/1"):
            return _Resp(payload={"id": 1, "files": [], "fs_name": "A.nes"})
        if url.endswith("/api/roms/2"):
            return _Resp(payload={"id": 2, "files": [], "fs_name": "B.gba"})
        if "/content/" in url:
            return _Resp(status_code=200, payload={})
        return _Resp(ok=False, status_code=404, payload={})

    monkeypatch.setattr(mod.requests, "get", fake_get)
    result = contract.rescan_and_wait()
    assert result == "scan found 2 ROMs"
    assert calls == [
        ("http://127.0.0.1:8089/api/roms", False),
        ("http://127.0.0.1:8089/api/roms/1", False),
        ("http://127.0.0.1:8089/api/roms/1/content/A.nes", True),
        ("http://127.0.0.1:8089/api/roms/2", False),
        ("http://127.0.0.1:8089/api/roms/2/content/B.gba", True),
    ]


def test_rescan_and_wait_accepts_list_files_on_romm_5_5(monkeypatch):
    """RomM 5.5.2+ returns `files` directly on /api/roms?with_files=true."""
    mod = _load_contract()
    contract = mod.Contract("http://127.0.0.1:8089", expect_version="5.5.2")
    contract.romm = SimpleNamespace(
        rescan=lambda: True,
        count=lambda: 2,
        _headers=lambda: {"Authorization": "Bearer tok"},
    )
    calls: list[str] = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(url)
        return SimpleNamespace(
            ok=True,
            json=lambda: {
                "items": [
                    {"id": 1, "files": [{"id": 10}]},
                    {"id": 2, "files": [{"id": 20}]},
                ]
            },
        )

    monkeypatch.setattr(mod.requests, "get", fake_get)
    result = contract.rescan_and_wait()
    assert result == "scan found 2 ROMs"
    assert calls == ["http://127.0.0.1:8089/api/roms"]
