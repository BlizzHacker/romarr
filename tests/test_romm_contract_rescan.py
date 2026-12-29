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


def test_rescan_and_wait_falls_back_to_content_probe_for_romm_5_4(monkeypatch):
    """RomM 5.4.0 returns empty `files` for single-file ROMs; probe /content/."""
    mod = _load_contract()
    contract = mod.Contract("http://127.0.0.1:8089", expect_version="5.4.0")
    contract.romm = SimpleNamespace(
        rescan=lambda: True,
        count=lambda: 2,
        _headers=lambda: {"Authorization": "Bearer tok"},
    )
    calls: list[str] = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(url)
        if url.endswith("/api/roms"):
            return SimpleNamespace(
                ok=True,
                status_code=200,
                json=lambda: {"items": [{"id": 1, "name": "A"}, {"id": 2, "name": "B"}]},
            )
        if url.endswith("/api/roms/1"):
            return SimpleNamespace(
                ok=True, status_code=200, json=lambda: {"id": 1, "files": [], "fs_name": "A.nes"}
            )
        if url.endswith("/api/roms/2"):
            return SimpleNamespace(
                ok=True, status_code=200, json=lambda: {"id": 2, "files": [], "fs_name": "B.gba"}
            )
        if "/content/" in url:
            return SimpleNamespace(ok=True, status_code=206, json=lambda: {})
        return SimpleNamespace(ok=False, status_code=404, json=lambda: {})

    monkeypatch.setattr(mod.requests, "get", fake_get)
    result = contract.rescan_and_wait()
    assert result == "scan found 2 ROMs"
    assert calls == [
        "http://127.0.0.1:8089/api/roms",
        "http://127.0.0.1:8089/api/roms/1",
        "http://127.0.0.1:8089/api/roms/1/content/A.nes",
        "http://127.0.0.1:8089/api/roms/2",
        "http://127.0.0.1:8089/api/roms/2/content/B.gba",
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
