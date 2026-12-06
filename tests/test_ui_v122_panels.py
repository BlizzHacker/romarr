"""Verify v1.22 UI panels (Backlog Roulette, Library Doctor, Revision Upgrades) are wired."""

from __future__ import annotations

from romarr import ui


def test_ui_contains_backlog_roulette_panel():
    assert 'id="lib-roulette"' in ui.JS
    assert "/api/v1/backlog/roulette" in ui.JS
    assert "/api/v1/backlog" in ui.JS
    assert "PCGamingWiki" in ui.JS
    assert "ProtonDB" in ui.JS


def test_ui_contains_library_doctor_and_revision_upgrades_cards():
    assert 'id="run-library-doctor"' in ui.JS
    assert "/api/v1/doctor/scan" in ui.JS
    assert 'id="run-rev-upgrades"' in ui.JS
    assert "/api/v1/upgrades/revisions" in ui.JS
