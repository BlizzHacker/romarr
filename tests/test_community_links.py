"""Verify official community and Open Collective links without exposing Open Collective webhook endpoints."""

from __future__ import annotations

import pathlib

from romarr import notify, ui
from romarr.openapi import DESCRIPTIONS


ROOT = pathlib.Path(__file__).resolve().parents[1]
COMMUNITY_URL = "https://github.com/BlizzHacker/romarr/discussions"
OPENCOLLECTIVE_URL = "https://opencollective.com/romarr"


def test_in_app_ui_links_official_community_and_opencollective_without_webhook_relay():
    html = ui.page()
    assert COMMUNITY_URL in html
    assert OPENCOLLECTIVE_URL in html
    assert 'id="community-link"' in html
    assert 'id="opencollective-link"' in html
    assert "romarr.app/opc" not in html
    assert "/api/v1/webhook/opencollective" not in html


def test_no_public_opencollective_webhook_endpoint_in_core_or_docs():
    assert "opencollective" not in notify.EVENTS
    assert "/api/v1/webhook/opencollective" not in DESCRIPTIONS
    assert not (ROOT / "website" / "opc").exists()

    for rel in (
        ".github/FUNDING.yml",
        "README.md",
        "docs/OFFICIAL-DISTRIBUTION.md",
        "docs/FEATURES.md",
        "website/index.html",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "/opc" not in text, f"/opc leaked into {rel}"
        assert "/api/v1/webhook/opencollective" not in text

    funding = (ROOT / ".github" / "FUNDING.yml").read_text(encoding="utf-8")
    assert "open_collective: romarr" in funding
    assert "discord.gg/" not in funding

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert COMMUNITY_URL in readme
    assert "discord.gg/" not in readme
    assert OPENCOLLECTIVE_URL in readme
