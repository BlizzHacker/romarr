"""Tests for Downloader Plugins UI card and System Status GG Requestz deduplication."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_download_clients_ui_includes_downloader_plugins_hub_and_quick_add():
    ui = (ROOT / "romarr" / "ui.py").read_text(encoding="utf-8")
    assert "/api/v1/downloaders/plugins" in ui
    assert 'id="dl-plugins-card"' in ui
    assert "dl-plugin-install" in ui
    assert "dl-quick-add" in ui
    assert 'id="c-refresh-test"' in ui


def test_system_status_deduplicates_gg_requestz_when_library_exists():
    ui = (ROOT / "romarr" / "ui.py").read_text(encoding="utf-8")
    assert "const hasGgLib=(h.libraries||[]).some(l=>String(l.type||'').toLowerCase()==='ggrequestz');" in ui
    assert "...(hasGgLib ? [] : [row('GG Requestz page'" in ui
