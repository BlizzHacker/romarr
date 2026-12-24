"""Module containing 6 test declarations, including health ui partial score not green."""
import json
from types import SimpleNamespace

from test_health_ui import REPORT, pytestmark as requires_node, run_health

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


@requires_node
def test_health_ui_partial_score_not_green():
    """Keep partial scores and zero issue counts neutral, while warning for known issues."""
    doc = _partial_doctor_response()
    result = run_health(REPORT, "doctor", doctor=doc)
    html = result["doctor"]
    assert "Partial Health Score" in html
    assert "100/100" in html
    assert 'style="color:var(--ok)">100/100' not in html
    for label in ("Broken Cue Sheets", "Empty Files", "Duplicate Groups"):
        assert f"<b>0</b><span>{label}</span>" in html
    doc["summary"]["broken_cues"] = 1
    html = run_health(REPORT, "doctor", doctor=doc)["doctor"]
    assert '<b style="color:var(--warn)">1</b><span>Broken Cue Sheets</span>' in html


@requires_node
def test_health_ui_complete_score_green_unchanged():
    """Preserve green scores and zero issue counts for complete scans."""
    doc = _partial_doctor_response()
    doc["coverage_complete"] = True
    result = run_health(REPORT, "doctor", doctor=doc)
    html = result["doctor"]
    assert "Health Score" in html
    assert "100/100" in html
    assert 'style="color:var(--ok)">100/100' in html
    for label in ("Broken Cue Sheets", "Empty Files", "Duplicate Groups"):
        assert f'<b style="color:var(--ok)">0</b><span>{label}</span>' in html


def test_chat_agent_preserves_coverage_complete_partial(monkeypatch):
    """Keep partial coverage visible in tool JSON without leaking cover data."""
    fake_rep = _partial_doctor_response()
    monkeypatch.setattr(
        "romarr.library_doctor.scan_library_health",
        lambda *a, **k: fake_rep,
    )
    svc = SimpleNamespace(library="/library")
    fake_rep["duplicate_groups"] = [{"title": "Example", "coverage_complete": False,
                                     "cover_url": "https://example.invalid/cover",
                                     "cover_data": "private cover data"}]
    tool = {item["name"]: item for item in chat_agent.tools()}["library_doctor_scan"]
    ok, raw = chat_agent.execute(svc, tool, {}, "owner")
    assert ok
    out = json.loads(raw)
    assert out["coverage_complete"] is False
    assert out["truncated"] is False
    assert out["health_score"] == 100
    assert "cover_url" not in out["duplicate_groups"][0]
    assert "cover_data" not in out["duplicate_groups"][0]


def test_chat_agent_preserves_coverage_complete_complete(monkeypatch):
    """Keep complete coverage visible through the chat tool execution path."""
    fake_rep = _partial_doctor_response()
    fake_rep["coverage_complete"] = True
    monkeypatch.setattr(
        "romarr.library_doctor.scan_library_health",
        lambda *a, **k: fake_rep,
    )
    svc = SimpleNamespace(library="/library")
    tool = {item["name"]: item for item in chat_agent.tools()}["library_doctor_scan"]
    ok, raw = chat_agent.execute(svc, tool, {}, "owner")
    assert ok
    assert json.loads(raw)["coverage_complete"] is True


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
