"""Module containing 6 test declarations, including health ui partial score not green."""
import json
from types import SimpleNamespace

from test_health_ui import REPORT, run_health

from romarr import chat_agent
from romarr.library_doctor import _InventoryBudget
from romarr.openapi import spec


def _partial_doctor_response():
    """Function partial doctor response with no declared parameters."""
    return {
        "ok": True,
        "root": "/library",
        "total_files": 10,
        "health_score": 100,
        "truncated": False,
        "coverage_complete": False,
        "summary": {
            "broken_cues": 0,
            "empty_files": 0,
            "duplicate_groups": 0,
            "duplicate_reclaimable_bytes": 0,
            "compressible_disc_count": 0,
            "compressible_bytes": 0,
            "estimated_compression_savings_bytes": 0,
        },
        "broken_cues": [],
        "empty_files": [],
        "duplicate_groups": [],
        "compressible_discs": [],
    }


def test_health_ui_partial_score_not_green():
    """Test health ui partial score not green with 3 assertion statements."""
    doc = _partial_doctor_response()
    result = run_health(REPORT, "doctor", doctor=doc)
    html = result["doctor"]
    assert "Partial Health Score" in html
    assert "100/100" in html
    assert 'style="color:var(--ok)">100/100' not in html


def test_health_ui_complete_score_green_unchanged():
    """Test health ui complete score green unchanged with 3 assertion statements."""
    doc = _partial_doctor_response()
    doc["coverage_complete"] = True
    result = run_health(REPORT, "doctor", doctor=doc)
    html = result["doctor"]
    assert "Health Score" in html
    assert "100/100" in html
    assert 'style="color:var(--ok)">100/100' in html


def test_chat_agent_preserves_coverage_complete_partial(monkeypatch):
    """Test chat agent preserves coverage complete partial with 3 assertion statements."""
    fake_rep = _partial_doctor_response()
    monkeypatch.setattr(
        "romarr.library_doctor.scan_library_health",
        lambda *a, **k: fake_rep,
    )
    svc = SimpleNamespace(library="/library")
    out = chat_agent._library_doctor_scan(svc, {}, "owner")
    assert out["coverage_complete"] is False
    assert out["truncated"] is False
    assert out["health_score"] == 100


def test_chat_agent_preserves_coverage_complete_complete(monkeypatch):
    """Test chat agent preserves coverage complete complete with 1 assertion statement."""
    fake_rep = _partial_doctor_response()
    fake_rep["coverage_complete"] = True
    monkeypatch.setattr(
        "romarr.library_doctor.scan_library_health",
        lambda *a, **k: fake_rep,
    )
    svc = SimpleNamespace(library="/library")
    out = chat_agent._library_doctor_scan(svc, {}, "owner")
    assert out["coverage_complete"] is True


def test_openapi_documents_coverage_complete():
    """Test openapi documents coverage complete with 1 assertion statement."""
    doc = spec("1.0.0")
    path_item = doc["paths"]["/api/v1/doctor/scan"]
    get_op = path_item["get"]
    resp = get_op["responses"]["200"]
    text = json.dumps(resp)
    assert "coverage_complete" in text


def test_inventory_budget_defaults_unchanged():
    """This test verifies that the inventory budget defaults match the expected constants."""
    b = _InventoryBudget()
    assert b.directories == 250000
    assert b.entries == 500000
    assert b.descriptor_bytes == 64 * 1024 * 1024
    assert b.references == 200000
